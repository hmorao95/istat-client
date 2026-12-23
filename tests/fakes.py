"""
This module holds shared fakes for the tests: an in-memory Istat service and streamed answers.

The tests never touch the network: a small in-memory Istat service answers
the client with structure messages and SDMX-CSV answers trimmed from the live
service (``tests/fixtures``, see its ``NOTICE.md``). It is fed to the client
by monkeypatching :meth:`Istat._request` (the single HTTP choke point), or a
fake ``requests.Session`` is put underneath it.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the fixtures folder
from typing import TYPE_CHECKING, Any, cast  # For checker-only imports, Any and casts

import pandas as pd  # For the made-up months
import requests  # For the session type named in the cast
from wrapkit import sdmx  # For the end of a period

from istat import Istat, IstatError  # For the client built on fakes and its error

if TYPE_CHECKING:
    from collections.abc import Iterator  # For the body chunk iterator hint

    import pytest  # For the monkeypatch type hint

FIXTURES = Path(__file__).parent / "fixtures"

FLOW = "151_874"
REF = "IT1,151_874"
KEY = "M.IT.UNEM_R.Y.9.."
LAST2 = "M.IT.UNEM_R.Y.9.Y15-74.2026M12G2"
DIMS = ["FREQ", "REF_AREA", "DATA_TYPE", "ADJUSTMENT", "SEX", "AGE", "EDITION"]


def load(name: str) -> str:
    """This function reads one fixture as text."""
    return (FIXTURES / name).read_text("utf-8")


class FakeIstat:
    """This class is an in-memory stand-in for the Istat SDMX web service."""

    def __init__(self) -> None:
        """This method sets up the fake."""
        self.data: dict[str, str] = {
            f"data/{REF}/{KEY}": "data_unemployment.csv",
            f"data/{REF}/{LAST2}": "data_last2.csv",
        }
        self.revised = False
        self.calls: list[tuple[str, dict[str, str], str | None]] = []

    def data_calls(self) -> list[tuple[str, dict[str, str], str | None]]:
        """This method returns the data requests so far."""
        return [c for c in self.calls if c[0].startswith("data/")]

    def request(
        self,
        path: str,
        params: Any = (),
        *,
        accept: str | None = None,
        missing_ok: bool = False,
    ) -> str:
        """This method answers one request like the service would."""
        query = dict(params)
        self.calls.append((path, query, accept))
        if path == "dataflow/IT1/all/latest":
            return load("dataflows_stubs.xml")
        if path.startswith(f"availableconstraint/{REF}/"):
            return load("structure_151_874.xml")
        if path == f"dataflow/IT1/{FLOW}/latest":
            return load("dataflow_151_874.xml")
        if path in self.data:
            text = load(self.data[path])
            if self.revised:
                # A revised value, and one observation of a later edition.
                text = text.replace("20.267837", "20.3")
                text += "IT1:151_874(1.0),M,IT,UNEM_R,Y,9,Y15-74,2026M12G2,2026-11,6.1,,,,,,,,,,,,\n"
            return text
        if path.startswith("data/") and missing_ok:
            return ""
        msg = f"Istat API error (HTTP 404) for {path}: Could not find Dataflow"
        raise IstatError(msg)


class FakeResponse:
    """This class is a minimal stand-in for a streamed :class:`requests.Response`."""

    def __init__(
        self,
        status: int,
        text: str = "",
        headers: dict[str, str] | None = None,
        *,
        fail: Exception | None = None,
    ) -> None:
        """This method sets up the fake; ``fail`` is raised after the body is sent."""
        self.status_code = status
        self.content = text.encode("utf-8")
        self.reason = "Reason"
        self.headers: dict[str, str] = headers or {}
        self.fail = fail
        self.closed = False

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        """This method yields the body in chunks, then fails if asked to."""
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i : i + chunk_size]
        if self.fail is not None:
            raise self.fail

    def close(self) -> None:
        """This method records the close."""
        self.closed = True


class FakeSession:
    """This class answers GETs from a queue of responses and records the calls."""

    def __init__(self, *responses: FakeResponse) -> None:
        """This method sets up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """This method returns the next queued response."""
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def session_client(session: FakeSession, **kwargs: Any) -> Istat:
    """This function builds a client on a fake session (the throttle's sleeps are recorded)."""
    return Istat(session=cast("requests.Session", session), **kwargs)


class PeriodIstat:
    """
    This class is a fake service with made-up monthly data that honours the period bounds.

    Like the live service, it answers past ``endPeriod``: to the end of the
    next year for a year, one month more for any other bound.
    """

    def __init__(self, editions: dict[str, str], *, first: str = "2020-01") -> None:
        """This method sets up one series per edition, from ``first`` to its last month."""
        self.editions = editions
        self.first = first
        self.extra = ""
        self.calls: list[tuple[str, dict[str, str]]] = []

    def request(self, path: str, params: Any = (), **_: Any) -> str:
        """This method answers a data request as SDMX-CSV."""
        query = dict(params)
        self.calls.append((path, query))
        start = pd.Period(query.get("startPeriod", self.first)[:7], "M")
        end = query.get("endPeriod")
        stop = None
        if end is not None and not end.startswith("9999"):
            stop = pd.Period(sdmx.period_after(end), "M") + (11 if len(end) == 4 else 0)
        wanted = path.rsplit(".", 1)[-1] if "." in path else ""
        rows = []
        for edition, last in self.editions.items():
            months = [
                m
                for m in pd.period_range(self.first, last, freq="M")
                if m >= start and (stop is None or m <= stop)
            ]
            if wanted and edition not in wanted.split("+"):
                continue
            if "firstNObservations" in query:
                months = months[: int(query["firstNObservations"])]
            if "lastNObservations" in query:
                months = months[-int(query["lastNObservations"]) :]
            rows += [
                f"IT1:151_874(1.0),M,IT,UNEM_R,Y,9,NA,{edition},{m},{m.month}.5,,,"
                for m in months
            ]
        head = ",".join(["DATAFLOW", *DIMS, "TIME_PERIOD", "OBS_VALUE", "OBS_STATUS"])
        return "\n".join([f"{head},UNIT_MEAS,UNIT_MULT", *rows]) + "\n" + self.extra


def period_client(monkeypatch: pytest.MonkeyPatch, service: PeriodIstat) -> Istat:
    """This function returns a client answered by a :class:`PeriodIstat`."""
    client = Istat()
    monkeypatch.setattr(client, "_request", service.request)
    return client

"""Unit tests for :mod:`istat`.

The tests never touch the network: a small in-memory Istat service answers
the client with structure messages and SDMX-CSV answers trimmed from the live
service (``tests/fixtures``, see its ``NOTICE.md``). It is fed to the client
by monkeypatching :meth:`Istat._request` (the single HTTP choke point), or a
fake ``requests.Session`` is put underneath it.
"""

from __future__ import annotations

import builtins
import datetime as dt
import json
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import fire
import pandas as pd
import polars as pl
import pytest
import requests
from wrapkit import sdmx

import istat
from istat import (
    AGENCY,
    BASE_URL,
    RATE_LIMIT,
    BotChallengeError,
    Istat,
    IstatError,
    RateLimitError,
    build_key,
    core,
    parse_period,
)
from istat import __main__ as entry

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"

FLOW = "151_874"
REF = "IT1,151_874"
KEY = "M.IT.UNEM_R.Y.9.."
LAST2 = "M.IT.UNEM_R.Y.9.Y15-74.2026M12G2"
_DIMS = ["FREQ", "REF_AREA", "DATA_TYPE", "ADJUSTMENT", "SEX", "AGE", "EDITION"]


def _load(name: str) -> str:
    """Read one fixture as text."""
    return (FIXTURES / name).read_text("utf-8")


# --------------------------------------------------------------------------- #
# A fake Istat service
# --------------------------------------------------------------------------- #
class FakeIstat:
    """An in-memory stand-in for the Istat SDMX web service."""

    def __init__(self) -> None:
        """Set up the fake."""
        self.data: dict[str, str] = {
            f"data/{REF}/{KEY}": "data_unemployment.csv",
            f"data/{REF}/{LAST2}": "data_last2.csv",
        }
        self.revised = False
        self.calls: list[tuple[str, dict[str, str], str | None]] = []

    def data_calls(self) -> list[tuple[str, dict[str, str], str | None]]:
        """The data requests so far."""
        return [c for c in self.calls if c[0].startswith("data/")]

    def request(
        self,
        path: str,
        params: Any = (),
        *,
        accept: str | None = None,
        missing_ok: bool = False,
    ) -> str:
        """Answer one request like the service would."""
        query = dict(params)
        self.calls.append((path, query, accept))
        if path == "dataflow/IT1/all/latest":
            return _load("dataflows_stubs.xml")
        if path.startswith(f"availableconstraint/{REF}/"):
            return _load("structure_151_874.xml")
        if path == f"dataflow/IT1/{FLOW}/latest":
            return _load("dataflow_151_874.xml")
        if path in self.data:
            text = _load(self.data[path])
            if self.revised:
                # A revised value, and one observation of a later edition.
                text = text.replace("20.267837", "20.3")
                text += "IT1:151_874(1.0),M,IT,UNEM_R,Y,9,Y15-74,2026M12G2,2026-11,6.1,,,,,,,,,,,,\n"
            return text
        if path.startswith("data/") and missing_ok:
            return ""
        msg = f"Istat API error (HTTP 404) for {path}: Could not find Dataflow"
        raise IstatError(msg)


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("istat")
    for handler in list(logger.handlers):
        if getattr(handler, core._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture
def fake() -> FakeIstat:
    """The fake service behind the ``client`` fixture."""
    return FakeIstat()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeIstat) -> Istat:
    """A client answered by the fake service."""
    monkeypatch.setattr(
        Istat,
        "_request",
        lambda self, path, params=(), *, accept=None, missing_ok=False: fake.request(
            path, params, accept=accept, missing_ok=missing_ok
        ),
    )
    return Istat()


# --------------------------------------------------------------------------- #
# Periods, flows and keys
# --------------------------------------------------------------------------- #
def test_parse_period_is_wrapkits() -> None:
    """Period labels come from wrapkit.sdmx."""
    assert parse_period("2026-10") == pd.Timestamp("2026-10-01")
    assert parse_period("2025-Q3") == pd.Timestamp("2025-07-01")
    with pytest.raises(ValueError, match="Cannot parse period"):
        parse_period("ottobre")


def test_flow_references() -> None:
    """A bare id belongs to IT1; a version is kept when pinned."""
    assert core._flow(FLOW) == ("IT1", FLOW, None)
    assert core._flow_ref(core._flow(FLOW)) == REF
    assert core._flow_ref(core._flow("IT1,151_874,1.0")) == "IT1,151_874,1.0"
    assert core._flow_ref(core._flow("IT1,151_874,latest")) == REF
    with pytest.raises(ValueError, match="151_874 or IT1,151_874"):
        core._flow("not a flow!")


def test_build_key_and_key_text() -> None:
    """Keys from mappings, and key strings checked."""
    assert build_key(_DIMS, {"sex": ["1", "2"], "AGE": "Y15-74"}) == "....1+2.Y15-74."
    assert core._key(" M.IT.. ") == "M.IT.."
    assert core._key("") == "all"
    with pytest.raises(ValueError, match="not a series key"):
        core._key("M.IT/X")


# --------------------------------------------------------------------------- #
# Browsing
# --------------------------------------------------------------------------- #
def test_dataflows_search_in_both_languages(client: Istat, fake: FakeIstat) -> None:
    """The list is fetched once and searched in English and Italian."""
    flows = client.dataflows()
    assert flows.columns.tolist() == ["agency", "flow", "version", "name", "name_it"]
    assert len(flows) == 6
    assert set(flows["agency"]) == {AGENCY}
    italian = client.dataflows(search="DISOCCUPAZIONE")
    assert italian["flow"].tolist() == [
        "151_874",
        "151_874_DF_DCCV_TAXDISOCCUMENS1_1",
        "151_884",
    ]
    assert (
        client.dataflows(search="consumer prices")["name_it"]
        .str.contains("Prezzi al consumo")
        .all()
    )
    assert client.dataflows(search="101_1015")["name"].tolist() == ["Crops"]
    assert len(fake.calls) == 1
    assert fake.calls[0] == ("dataflow/IT1/all/latest", {"detail": "allstubs"}, None)


def test_dimensions_and_structure_request(client: Istat, fake: FakeIstat) -> None:
    """One availableconstraint request brings the structure, then it is kept."""
    dims = client.dimensions(FLOW)
    assert dims["dimension"].tolist() == _DIMS
    assert dims["position"].tolist() == list(range(1, 8))
    row = dims.set_index("dimension").loc["REF_AREA"]
    assert row["name"] == "Territory"
    assert row["codelist"] == "CL_ITTER107"
    assert dims.set_index("dimension").loc["AGE", "codes"] == 8
    client.dimensions(REF)
    assert fake.calls == [
        (
            f"availableconstraint/{REF}/all/all/all",
            {"mode": "available", "references": "all"},
            None,
        )
    ]


def test_codes(client: Istat, fake: FakeIstat) -> None:
    """Codes with data, searched, and within a partial key."""
    sex = client.codes(FLOW, "sex")
    assert sex["code"].tolist() == ["1", "2", "9"]
    assert sex.set_index("code").loc["9", "name"] == "total"
    assert client.codes(FLOW, "AGE", search="74")["code"].tolist() == [
        "Y15-74",
        "Y50-74",
    ]
    client.codes(FLOW, "sex", key="M.IT...")
    assert fake.calls[-1][0] == f"availableconstraint/{REF}/M.IT.../all/all"
    with pytest.raises(ValueError, match="has no dimension 'region'"):
        client.codes(FLOW, "region")


def test_client_build_key_checks_codes(client: Istat) -> None:
    """Codes are checked against the codes with data, with a case hint."""
    key = client.build_key(FLOW, {"sex": ["1", "2"], "age": "Y15-74"})
    assert key == "....1+2.Y15-74."
    with pytest.raises(
        ValueError, match=r"'y15-74' is not a code .* Did you mean 'Y15-74'"
    ):
        client.build_key(FLOW, {"age": "y15-74"})
    with pytest.raises(ValueError, match="not a code with data"):
        client.build_key(FLOW, {"sex": "7"})
    with pytest.raises(ValueError, match="Unknown dimension"):
        client.build_key(FLOW, {"region": "IT"})
    assert client.build_key(FLOW) == "......"


def test_availability(client: Istat, fake: FakeIstat) -> None:
    """Availability from the constraint, update time from the dataflow."""
    avail = client.availability(FLOW)
    assert avail.flow == REF
    assert avail.updated == pd.Timestamp("2026-12-02T09:04:36.729Z")
    assert avail.observations == 289100
    assert avail.start == pd.Timestamp("2004-01-01")
    assert avail.end == pd.Timestamp("2026-10-31")
    assert avail.codes["ADJUSTMENT"] == ("N", "Y")
    client.availability(FLOW, key="M.IT.UNEM_R.Y...")
    assert fake.calls[-1][0] == f"availableconstraint/{REF}/M.IT.UNEM_R.Y.../all/all"


def test_availability_missing(client: Istat, monkeypatch: pytest.MonkeyPatch) -> None:
    """A message without a constraint is an error."""
    text = _load("structure_151_874.xml")
    start = text.index("<structure:Constraints>")
    end = text.index("</structure:Constraints>") + len("</structure:Constraints>")
    monkeypatch.setattr(Istat, "_request", lambda *a, **k: text[:start] + text[end:])
    with pytest.raises(IstatError, match="no availability for IT1,151_874"):
        Istat().availability(FLOW)


def test_last_updated(client: Istat, fake: FakeIstat) -> None:
    """The dataflow's LAST_UPDATE annotation, in one small request."""
    assert client.last_updated(FLOW) == pd.Timestamp("2026-12-02T09:04:36.729Z")
    assert fake.calls[-1] == (f"dataflow/IT1/{FLOW}/latest", {}, None)


def test_last_update_edge_cases() -> None:
    """No annotation, another dataflow and bad timestamps give None."""
    root = core._xml(_load("dataflow_151_874.xml"))
    assert core._last_update(root, "999_1") is None
    bare = _load("dataflow_151_874.xml").replace('id="LAST_UPDATE"', 'id="OTHER"')
    assert core._last_update(core._xml(bare), FLOW) is None
    assert core._utc("not a time") is None
    assert core._utc("") is None
    assert core._utc("2026-12-02T09:04:36") == pd.Timestamp(
        "2026-12-02 09:04:36", tz="UTC"
    )
    assert core._utc("2026-12-02T10:04:36+01:00") == pd.Timestamp(
        "2026-12-02 09:04:36", tz="UTC"
    )
    with pytest.raises(IstatError, match="Unexpected answer from Istat"):
        core._xml("<html")


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def test_data_long_frame(client: Istat, fake: FakeIstat) -> None:
    """SDMX-CSV 1.0 by content negotiation, typed and sorted."""
    frame = client.data(FLOW, KEY)
    assert len(frame) == 48
    assert frame.columns[:10].tolist() == [
        "key", "freq", "ref_area", "data_type", "adjustment", "sex", "age",
        "edition", "time_period", "date",
    ]  # fmt: skip
    assert {"obs_value", "obs_status", "unit_meas", "unit_mult"} <= set(frame.columns)
    assert frame["key"].iloc[0] == "M.IT.UNEM_R.Y.9.Y15-24.2026M10G1"
    assert frame["date"].iloc[0] == pd.Timestamp("2026-08-01")
    assert frame["obs_value"].dtype == "float64"
    assert frame["obs_value"].iloc[0] == pytest.approx(20.267837)
    path, query, accept = fake.data_calls()[-1]
    assert path == f"data/{REF}/{KEY}"
    assert query == {}
    assert accept == "application/vnd.sdmx.data+csv;version=1.0.0"


def test_data_labels(client: Istat, fake: FakeIstat) -> None:
    """labels=True adds each dimension's English label from the structure."""
    frame = client.data(FLOW, KEY, labels=True)
    assert frame.columns[:5].tolist() == [
        "key", "freq", "freq_label", "ref_area", "ref_area_label",
    ]  # fmt: skip
    assert frame["sex_label"].iloc[0] == "total"
    assert frame["adjustment_label"].iloc[0] == "seasonally adjusted data"
    assert frame["ref_area_label"].iloc[0] == "Italy"
    assert frame["edition_label"].notna().all()
    assert [c[0].split("/")[0] for c in fake.calls] == ["data", "availableconstraint"]
    assert client.data(FLOW, "X.X.X.X.X.X.X", labels=True).empty


def test_with_labels_without_code_list() -> None:
    """A dimension without a code list gets an empty label column."""
    spec = core._parse_structure(_load("structure_151_874.xml"), core._flow(FLOW))
    frame = pd.DataFrame({"key": ["A"], "extra": ["x"], "time_period": ["2026"]})
    out = core._with_labels(frame, ["extra"], spec)
    assert out.columns.tolist() == ["key", "extra", "extra_label", "time_period"]
    assert out["extra_label"].isna().all()


def test_data_bounds_counts_and_mapping(client: Istat, fake: FakeIstat) -> None:
    """Period bounds, counts and a mapping key go into the query."""
    client.data(FLOW, KEY, start="2026-08", end=dt.date(2026, 10, 31))
    assert fake.data_calls()[-1][1] == {
        "startPeriod": "2026-08",
        "endPeriod": "2026-10-31",
    }
    last = client.data("IT1,151_874", LAST2, last_n=2)
    assert last["time_period"].tolist() == ["2026-09", "2026-10"]  # sorted by date
    assert fake.data_calls()[-1][1] == {"lastNObservations": "2"}
    client.data(FLOW, KEY, first_n=1)
    assert fake.data_calls()[-1][1] == {"firstNObservations": "1"}
    client.data(FLOW, {"freq": "M", "ref_area": "IT", "data_type": "UNEM_R",
                       "adjustment": "Y", "sex": "9"})  # fmt: skip
    assert fake.data_calls()[-1][0] == f"data/{REF}/{KEY}"
    client.data("IT1,151_874,1.0")
    assert fake.data_calls()[-1][0] == "data/IT1,151_874,1.0/all"


def test_data_argument_errors(client: Istat) -> None:
    """Bad bounds, counts and shapes are refused before any request."""
    with pytest.raises(ValueError, match="start='ottobre' is not a period"):
        client.data(FLOW, KEY, start="ottobre")
    with pytest.raises(ValueError, match="is after end"):
        client.data(FLOW, KEY, start="2026-08", end="2025")
    with pytest.raises(ValueError, match="last_n must be a positive whole number"):
        client.data(FLOW, KEY, last_n=0)
    yes = True
    with pytest.raises(ValueError, match="first_n must be a positive whole number"):
        client.data(FLOW, KEY, first_n=cast("int", yes))
    with pytest.raises(ValueError, match="Pick one of wide=True and tidy=True"):
        client.data(FLOW, KEY, wide=True, tidy=True)


def test_no_records_is_an_empty_frame(client: Istat) -> None:
    """A key that matches nothing gives an empty frame in every shape."""
    assert client.data(FLOW, "X.X.X.X.X.X.X").empty
    tidy = client.data(FLOW, "X.X.X.X.X.X.X", tidy=True)
    assert tidy.empty
    assert "value" in tidy.columns
    assert client.data(FLOW, "X.X.X.X.X.X.X", wide=True).columns.tolist() == ["date"]


def test_header_only_answer_is_empty() -> None:
    """Istat's csvfilewithlabels answer (a header, no rows) parses as empty."""
    frame, dims = sdmx.typed_frame(
        _load("csvfilewithlabels_header_only.csv"), paired=True
    )
    assert frame.empty
    assert dims == [d.lower() for d in _DIMS]


def test_wide_and_tidy(client: Istat) -> None:
    """One column per series; the tidy shape with Istat's unit attribute."""
    wide = client.data(FLOW, KEY, wide=True)
    assert wide.columns[0] == "date"
    assert len(wide.columns) == 1 + 24
    assert wide["date"].tolist() == [
        pd.Timestamp("2026-08-01"),
        pd.Timestamp("2026-09-01"),
        pd.Timestamp("2026-10-01"),
    ]
    tidy = client.data(FLOW, KEY, tidy=True)
    assert tidy.columns.tolist() == [
        "date", "freq", "ref_area", "data_type", "adjustment", "sex", "age",
        "edition", "value", "unit",
    ]  # fmt: skip
    assert len(tidy) == 48
    assert tidy["unit"].isna().all()  # Istat leaves UNIT_MEAS empty here


def test_tidy_unit_from_unit_meas() -> None:
    """UNIT_MEAS and UNIT_MULT fold into the tidy unit."""
    text = _load("data_last2.csv").replace(",,,,,,,,,,,,\n", ",,,,,,,,,,,PC,3\n")
    frame, _ = sdmx.typed_frame(text)
    assert core._to_tidy(frame)["unit"].tolist() == ["PC thousands", "PC thousands"]


def test_polars_output(client: Istat) -> None:
    """as_polars returns a polars frame."""
    frame = client.data(FLOW, KEY, tidy=True, as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.height == 48


def test_polars_missing_gives_hint(
    client: Istat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without polars, the error names the extra."""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ImportError, match=r"istat-client\[polars\]"):
        client.data(FLOW, KEY, as_polars=True)


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #
class FakeResponse:
    """A minimal stand-in for a streamed :class:`requests.Response`."""

    def __init__(
        self,
        status: int,
        text: str = "",
        headers: dict[str, str] | None = None,
        *,
        fail: Exception | None = None,
    ) -> None:
        """Set up the fake; ``fail`` is raised after the body is sent."""
        self.status_code = status
        self.content = text.encode("utf-8")
        self.reason = "Reason"
        self.headers: dict[str, str] = headers or {}
        self.fail = fail
        self.closed = False

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        """Yield the body in chunks, then fail if asked to."""
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i : i + chunk_size]
        if self.fail is not None:
            raise self.fail

    def close(self) -> None:
        """Record the close."""
        self.closed = True


class FakeSession:
    """Answers GETs from a queue of responses and records the calls."""

    def __init__(self, *responses: FakeResponse) -> None:
        """Set up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """Return the next queued response."""
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def _session_client(session: FakeSession, **kwargs: Any) -> Istat:
    """Build a client on a fake session (the throttle's sleeps are recorded)."""
    return Istat(session=cast("requests.Session", session), **kwargs)


def test_request_streams_decodes_and_never_caches() -> None:
    """Answers are streamed, decoded as UTF-8 (BOM dropped) and never kept."""
    body = "﻿DATAFLOW,X\nIT1:A(1.0),Città\n"
    first, second = FakeResponse(200, body), FakeResponse(200, body)
    session = FakeSession(first, second)
    client = _session_client(session)
    params = [("startPeriod", "2026")]
    assert client._request("data/X/all", params, accept="text/csv") == body[1:]
    call = session.calls[0]
    assert call["url"] == f"{BASE_URL}/data/X/all"
    assert call["params"] == params
    assert call["headers"] == {"Accept": "text/csv"}
    assert call["stream"] is True
    assert call["timeout"] == (30.0, 300.0)
    assert first.closed
    assert "Città" in client._request("dataflow/IT1/all/latest")
    assert session.calls[1]["headers"] is None
    assert len(session.calls) == 2


def test_structure_kept_when_connection_stalls_after_it() -> None:
    """A complete message survives a stalled or dropped connection after it."""
    xml = _load("dataflow_151_874.xml")
    stalled = FakeResponse(200, xml, fail=requests.ConnectionError("Read timed out"))
    session = FakeSession(stalled)
    assert _session_client(session)._request("dataflow/IT1/151_874/latest") == xml
    assert stalled.closed


def test_reading_stops_at_the_closing_tag() -> None:
    """Only a structure message stops at its closing tag; a CSV is read to the end."""
    xml = _load("dataflow_151_874.xml").encode("utf-8")
    resp = FakeResponse(200, fail=AssertionError("read past the closing tag"))
    resp.content = xml + b"\r\n"
    assert (
        core._read(cast("requests.Response", resp), core._STRUCTURE_END) == resp.content
    )
    with pytest.raises(AssertionError, match="read past"):
        core._read(cast("requests.Response", resp), None)


def test_names_by_language() -> None:
    """A name in a missing language is empty."""
    root = core._xml(_load("dataflow_151_874.xml"))
    flow = next(root.iter(f"{{{core._NS['str']}}}Dataflow"))
    assert core._name_in(flow, "it") == "Tasso di disoccupazione  - dati mensili"
    assert not core._name_in(flow, "de")


def test_incomplete_body_raises() -> None:
    """A connection lost before the message is complete is an error."""
    cut = FakeResponse(
        200,
        _load("dataflow_151_874.xml")[:500],
        fail=requests.exceptions.ChunkedEncodingError("cut"),
    )
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        _session_client(FakeSession(cut), max_retries=0)._request("dataflow/IT1/X")
    csv = FakeResponse(200, "DATAFLOW,X\n", fail=requests.ConnectionError("reset"))
    with pytest.raises(requests.ConnectionError):
        core._read(cast("requests.Response", csv), None)


def test_no_records_is_empty() -> None:
    """A 404 NoRecordsFound is empty with missing_ok, an error without."""
    nothing = _load("no_records.txt")
    session = FakeSession(FakeResponse(404, nothing), FakeResponse(404, nothing))
    client = _session_client(session)
    assert not client._request("data/X/Y", missing_ok=True)
    with pytest.raises(IstatError, match=r"HTTP 404\) for data/X/Y: NoRecordsFound$"):
        client._request("data/X/Y")


def test_http_errors_are_short() -> None:
    """Error answers become one short line, with advice where it helps."""
    session = FakeSession(
        FakeResponse(404, "Could not find Dataflow and/or DSD"),
        FakeResponse(422, _load("not_enough_keys.txt")),
        FakeResponse(429, "Too Many Requests"),
        FakeResponse(403, "Forbidden"),
        FakeResponse(500, ""),
    )
    client = _session_client(session, max_retries=0)
    with pytest.raises(IstatError, match="Could not find Dataflow"):
        client._request("data/X,Y/all", missing_ok=True)
    with pytest.raises(IstatError, match=r"HTTP 422.*expecting 7 got 3$"):
        client._request("data/X,Y/M.IT.UNEM_R")
    with pytest.raises(IstatError, match="5 queries a minute"):
        client._request("data/X,Y/all")
    with pytest.raises(IstatError, match=r"HTTP 403.*one to two days"):
        client._request("data/X,Y/all")
    with pytest.raises(IstatError, match=r"HTTP 500\).*Reason"):
        client._request("data/X,Y/all")


@pytest.mark.parametrize(
    "response",
    [
        FakeResponse(403, "<html><body>Please solve the CAPTCHA</body></html>"),
        FakeResponse(503, "<HTML><title>Challenge</title></HTML>"),
        FakeResponse(200, "<html></html>", {"cf-mitigated": "challenge"}),
    ],
)
def test_bot_challenge_is_a_clear_error(response: FakeResponse) -> None:
    """A bot challenge is raised at once, never retried or passed."""
    session = FakeSession(response)
    with pytest.raises(BotChallengeError, match="does not try to pass it"):
        _session_client(session, max_retries=0)._request("data/X/Y")
    assert len(session.calls) == 1


def test_a_plain_error_is_not_a_challenge() -> None:
    """The service's own text errors are normal errors."""
    for status, text in ((422, _load("not_enough_keys.txt")), (403, "Forbidden")):
        resp = FakeResponse(status, text)
        assert not core._is_challenge(cast("requests.Response", resp), resp.content)


def test_server_errors_are_retried_but_429_and_500_are_not(sleeps: list[float]) -> None:
    """A 503 is retried (each attempt throttled); a 429 or 500 is raised at once."""
    session = FakeSession(FakeResponse(503, "busy"), FakeResponse(200, "ok"))
    assert _session_client(session)._request("data/X/Y", accept="x") == "ok"
    assert len(session.calls) == 2
    for status in (429, 500):
        limited = FakeSession(FakeResponse(status, "no"), FakeResponse(200, "ok"))
        with pytest.raises(IstatError, match=f"HTTP {status}"):
            _session_client(limited, max_retries=2)._request("data/X/Y")
        assert len(limited.calls) == 1


def test_rate_limit_default_and_ceiling() -> None:
    """Four a minute by default; slower is kept, faster raises."""
    assert RATE_LIMIT.per_minute == 4
    assert RATE_LIMIT.interval == pytest.approx(15.0)
    assert "sdmx-web-services" in RATE_LIMIT.source
    assert Istat()._throttle.interval == pytest.approx(15.0)
    assert Istat(requests_per_second=1 / 30)._throttle.interval == pytest.approx(30.0)
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        Istat(requests_per_second=1 / 12)


@pytest.mark.parametrize("rate", [None, 0])
def test_rate_limit_cannot_be_disabled(rate: float | None) -> None:
    """``None`` and ``0`` mean the limit's rate, not "no throttle"."""
    assert Istat(requests_per_second=rate)._throttle.interval == pytest.approx(15.0)


def test_every_request_waits_on_shared_throttle(sleeps: list[float]) -> None:
    """Every request, structure or data, waits; clients share one budget."""
    first = FakeSession(FakeResponse(200, "a"))
    second = FakeSession(FakeResponse(200, "b"), FakeResponse(200, "c"))
    assert _session_client(first)._request("data/X/all", accept="x") == "a"
    assert not sleeps  # the first request never waits
    other = _session_client(second)
    assert other._request("data/X/all", accept="x") == "b"
    assert other._request("data/Y/all", accept="x") == "c"
    assert len(sleeps) == 2
    assert all(s == pytest.approx(15.0, abs=1.0) for s in sleeps)


def test_default_session() -> None:
    """The default client sends the package User-Agent and names itself."""
    client = Istat()
    assert "istat-client" in str(client.session.headers["User-Agent"])
    assert repr(client) == "Istat(timeout=300.0)"


# --------------------------------------------------------------------------- #
# Writers and incremental updates
# --------------------------------------------------------------------------- #
def test_writers(client: Istat, tmp_path: Path) -> None:
    """CSV, Excel, Parquet and JSON."""
    assert client.to_csv(tmp_path / "a.csv", FLOW, KEY).exists()
    assert client.to_excel(tmp_path / "a.xlsx", FLOW, KEY, tidy=True).exists()
    assert client.to_parquet(tmp_path / "a.parquet", FLOW, KEY, wide=True).exists()
    path = client.to_json(tmp_path / "a.json", FLOW, KEY, as_polars=True)
    records = json.loads(path.read_text("utf-8"))
    assert records[0]["ref_area"] == "IT"


def test_new_observations(client: Istat, fake: FakeIstat, tmp_path: Path) -> None:
    """Only new and revised rows come back."""
    prior = client.data(FLOW, LAST2)
    assert client.new_observations(prior, FLOW, LAST2).empty
    fake.revised = True
    new = client.new_observations(prior, FLOW, LAST2)
    assert new["time_period"].tolist() == ["2026-11"]
    long_prior = client.data(FLOW, KEY)
    fake.revised = False
    revised = client.new_observations(long_prior, FLOW, KEY)
    assert revised["obs_value"].tolist() == [pytest.approx(20.267837)]
    only_new = client.new_observations(long_prior, FLOW, KEY, include_revisions=False)
    assert only_new.empty
    tidy = client.new_observations(tmp_path / "none.csv", FLOW, KEY, tidy=True)
    assert len(tidy) == 48
    assert client.new_observations(prior, FLOW, "X.X.X.X.X.X.X").empty
    with pytest.raises(ValueError, match="no 'value' column"):
        client.new_observations(prior, FLOW, LAST2, tidy=True)


def test_update_csv_lookback(client: Istat, fake: FakeIstat, tmp_path: Path) -> None:
    """Create, then re-fetch a look-back window and upsert."""
    path = tmp_path / "unemployment.csv"
    first = client.update_csv(path, FLOW, KEY, start="2026-08")
    assert len(first) == 48
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-08"
    assert client.update_csv(path, FLOW, KEY).empty  # nothing changed
    # The earliest last stored date is 2026-08-01; 730 days before it.
    assert fake.data_calls()[-1][1]["startPeriod"] == "2024-08-01"
    fake.revised = True
    changed = client.update_csv(path, FLOW, KEY, lookback_days=30)
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-07-02"
    assert sorted(changed["time_period"]) == ["2026-08", "2026-11"]
    stored = pd.read_csv(path, dtype=str)
    assert len(stored) == 49
    revised = stored[stored["key"].eq("M.IT.UNEM_R.Y.9.Y15-24.2026M10G1")]
    assert revised["obs_value"].tolist() == ["20.3"]


def test_update_csv_tidy_and_errors(client: Istat, tmp_path: Path) -> None:
    """Tidy extracts; shape mismatches; empty answers; bad look-backs."""
    path = tmp_path / "tidy.csv"
    assert len(client.update_csv(path, FLOW, KEY, tidy=True)) == 48
    assert client.update_csv(path, FLOW, KEY, tidy=True).empty
    with pytest.raises(ValueError, match="no 'obs_value' column; is it a long extract"):
        client.update_csv(path, FLOW, KEY)
    with pytest.raises(ValueError, match="not wide=True"):
        client.update_csv(path, FLOW, KEY, wide=True)
    with pytest.raises(TypeError, match="whole number of days"):
        client.update_csv(path, FLOW, KEY, tidy=True, lookback_days=cast("int", 1.5))
    with pytest.raises(ValueError, match="zero or more"):
        client.update_csv(path, FLOW, KEY, tidy=True, lookback_days=-1)
    empty = tmp_path / "empty.csv"
    assert client.update_csv(empty, FLOW, "X.X.X.X.X.X.X").empty
    assert not empty.exists()
    assert client.update_csv(path, FLOW, "X.X.X.X.X.X.X", tidy=True).empty


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """A stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,IT,1,PC\n", "utf-8")
    assert core._lookback_start(path, 10, tidy=True) is None


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: Istat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(core, "Istat", lambda: client)
    return core._Cli


def test_cli_browsing(cli: Any) -> None:
    """Dataflows, dimensions, codes, keys and availability."""
    assert "Coltivazioni" in fire.Fire(cli, command=["dataflows"])
    assert "151_884" in fire.Fire(
        cli, command=["dataflows", "--search", "disoccupazione"]
    )
    assert "CL_ITTER107" in fire.Fire(cli, command=["dimensions", FLOW])
    assert "seasonally adjusted" in fire.Fire(
        cli, command=["codes", FLOW, "adjustment"]
    )
    assert "Y50-74" in fire.Fire(
        cli, command=["codes", FLOW, "age", "--search", "74", "--key", "M.IT....."]
    )
    key = fire.Fire(cli, command=["build-key", FLOW, "--dims", "sex=1+2;age=Y15-74"])
    assert key == "....1+2.Y15-74."
    text = fire.Fire(cli, command=["availability", FLOW])
    assert "last updated  2026-12-02T09:04:36.729000+00:00" in text
    assert "observations  289100" in text
    assert "periods       2004-01-01 to 2026-10-31" in text
    assert "AGE           8 codes" in text
    assert fire.Fire(cli, command=["last-updated", FLOW]) == (
        "2026-12-02T09:04:36.729000+00:00"
    )


def test_cli_availability_text_without_values() -> None:
    """Missing fields print as dashes; long code lists are cut."""
    avail = core.Availability(
        flow="A,B", updated=None, observations=None, series=None, start=None,
        end=None, codes={"X": tuple(f"C{i}" for i in range(15))},
    )  # fmt: skip
    text = core._availability_text(avail)
    assert "last updated  -" in text
    assert "periods       - to -" in text
    assert text.endswith("C11 ...")


def test_cli_last_updated_unknown(cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A dataflow without LAST_UPDATE prints 'unknown'."""
    text = _load("dataflow_151_874.xml").replace('id="LAST_UPDATE"', 'id="OTHER"')
    monkeypatch.setattr(Istat, "_request", lambda *a, **k: text)
    monkeypatch.setattr(core, "Istat", Istat)
    assert fire.Fire(core._Cli, command=["last-updated", FLOW]) == "unknown"


def test_cli_data(cli: Any, tmp_path: Path, fake: FakeIstat) -> None:
    """Data in each shape, printed or written."""
    text = fire.Fire(cli, command=["data", FLOW, KEY, "--start", "2026-09"])
    assert "obs_value" in text
    assert "note_ds" not in text  # only the main columns are printed
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-09"
    assert "edition" in fire.Fire(cli, command=["data", FLOW, KEY, "--tidy"])
    wide = fire.Fire(cli, command=["data", FLOW, KEY, "--wide"])
    assert "M.IT.UNEM_R.Y.9.Y15-74.2026M12G2" in wide
    fire.Fire(
        cli,
        command=["data", FLOW, "--dims", "freq=M;ref_area=IT;data_type=UNEM_R;adjustment=Y;sex=9",
                 "--last-n", "1", "--labels"],
    )  # fmt: skip
    assert fake.data_calls()[-1][:2] == (
        f"data/{REF}/{KEY}",
        {"lastNObservations": "1"},
    )
    status = fire.Fire(cli, command=["data", FLOW, KEY, "--out", "u.csv"])
    assert status.endswith(f"-> {Path('outputs') / 'u.csv'}")
    assert len(pd.read_csv(tmp_path / "outputs" / "u.csv")) == 48
    assert fire.Fire(cli, command=["data", FLOW, "X.X.X.X.X.X.X"]) == "No observations."


def test_cli_update_csv(cli: Any, fake: FakeIstat) -> None:
    """update-csv creates, then reports nothing new."""
    command = ["update-csv", "u.csv", FLOW, KEY, "--start", "2026-08", "--tidy"]
    assert fire.Fire(cli, command=command) == (
        f"Wrote 48 new/revised rows -> {Path('outputs') / 'u.csv'}"
    )
    again = ["update-csv", "u.csv", FLOW, KEY, "--lookback-days", "31", "--tidy"]
    assert fire.Fire(cli, command=again).startswith("Wrote 0 new/revised rows")
    assert fake.data_calls()[-1][1] == {"startPeriod": "2026-07-01"}


def test_cli_writes_dataflows(cli: Any, tmp_path: Path) -> None:
    """--out writes the listing."""
    fire.Fire(cli, command=["dataflows", "--out", "flows.csv"])
    assert len(pd.read_csv(tmp_path / "outputs" / "flows.csv")) == 6


def test_dims_parsing() -> None:
    """The --dims argument."""
    assert core._dims(None) is None
    assert core._dims("SEX=1+2; age = Y15-74;;") == {"SEX": "1+2", "age": "Y15-74"}
    with pytest.raises(ValueError, match="DIMENSION=CODE pairs"):
        core._dims("SEX")


def test_main_turns_errors_into_exit_code(
    cli: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """An expected error prints one line and exits 1."""
    with pytest.raises(SystemExit) as excinfo:
        core.main(["data", FLOW, KEY, "--start", "June"])
    assert excinfo.value.code == 1
    assert "Error: start='June' is not a period" in capsys.readouterr().err


def test_main_runs_and_logs_to_file(cli: Any, tmp_path: Path) -> None:
    """The log file collects the fetch summary; main returns None."""
    command = ["data", FLOW, KEY, "--log-file", "run.log", "--log-level", "info"]
    core.main(command)
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert f"{FLOW}/{KEY}: fetched 48 rows" in log


def test_console_script_returns_none(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The console-script target prints once and returns None (exit 0)."""
    monkeypatch.setattr(sys, "argv", ["istat", "build-key", FLOW, "--dims", "sex=9"])
    entry.cli()
    assert capsys.readouterr().out.strip() == "....9.."


def test_utf8_pipes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirected streams are switched to UTF-8; a console is left alone."""

    class Stream:
        """A stand-in for a text stream."""

        def __init__(self, *, tty: bool) -> None:
            self.tty = tty
            self.encoding = "cp1252"

        def isatty(self) -> bool:
            return self.tty

        def reconfigure(self, encoding: str) -> None:
            self.encoding = encoding

    piped, console = Stream(tty=False), Stream(tty=True)
    monkeypatch.setattr("istat.__main__.io.TextIOWrapper", Stream)
    monkeypatch.setattr(sys, "__stdout__", piped)
    monkeypatch.setattr(sys, "__stderr__", console)
    entry._utf8_pipes()
    assert piped.encoding == "utf-8"
    assert console.encoding == "cp1252"


def test_main_columns() -> None:
    """The printed columns of the long shape."""
    frame = pd.DataFrame(
        columns=["key", "sex", "time_period", "date", "obs_value", "unit_meas"]
    )
    assert core._main_columns(frame) == ["key", "time_period", "obs_value", "unit_meas"]


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """The version in pyproject.toml, CITATION.cff, the README and the package agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    readme = (root / "README.md").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation
    assert f"(v{version})" in readme
    assert istat.__version__ == version


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live)
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_unemployment_rate() -> None:
    """Live: last update, then the last two months of one series (2 requests)."""
    client = Istat()
    stamp = client.last_updated(FLOW)
    assert stamp is not None
    assert stamp.tzinfo is not None
    frame = client.data(FLOW, "M.IT.UNEM_R.Y.9.Y15-74.", last_n=2, tidy=True)
    assert not frame.empty
    assert set(frame["sex"]) == {"9"}
    assert frame["value"].between(0, 100).all()

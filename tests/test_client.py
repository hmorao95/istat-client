"""This module tests :mod:`istat.client`: browsing, data, the HTTP layer and writers."""

from __future__ import annotations  # For postponed evaluation of annotations

import builtins  # For hiding polars from imports
import datetime as dt  # For a date bound
import json  # For reading the JSON output
from typing import TYPE_CHECKING, Any, cast  # For checker-only imports, Any and casts

import numpy as np  # For a NumPy date
import pandas as pd  # For checking frames
import polars as pl  # For checking the polars output
import pytest  # For fixtures and raises checks
import requests  # For the transport errors the fakes raise

from istat import (
    AGENCY,  # For the agency in expected paths
    BASE_URL,  # For the base URL in expected requests
    RATE_LIMIT,  # For the default rate limit
    BotChallengeError,  # For the bot challenge checks
    Istat,  # For building clients
    IstatError,  # For the error checks
    RateLimitError,  # For the rate-limit error checks
)
from istat import client as client_module  # For the module's private helpers
from tests.fakes import (
    DIMS,  # For the expected dimension ids
    FLOW,  # For the test dataflow
    KEY,  # For the test series key
    LAST2,  # For a second series key
    REF,  # For the expected dataflow reference
    FakeIstat,  # For the fake service
    FakeResponse,  # For fake streamed answers
    FakeSession,  # For the fake session
    PeriodIstat,  # For a service that honours the period bounds
    ReleaseIstat,  # For a service whose releases add an edition
    first_dimensions,  # For dataflows with fewer dimensions
    load,  # For reading fixtures
    period_client,  # For a client on that service
    recorded_client,  # For the addresses that are really sent
    session_client,  # For clients on a fake session
    structure,  # For structures with other codes
)

if TYPE_CHECKING:
    from collections.abc import Iterator  # For the body chunks of a fake answer
    from pathlib import Path  # For the tmp_path type hints

MONTHLY = "M.IT.UNEM_R.Y.9.NA."


def test_dataflows_search_in_both_languages(client: Istat, fake: FakeIstat) -> None:
    """This function checks that the list is fetched once and searched in English and Italian."""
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
    """This function checks that one availableconstraint request brings the structure, then it is kept."""
    dims = client.dimensions(FLOW)
    assert dims["dimension"].tolist() == DIMS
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
    """This function checks the codes with data, searched, and within a partial key."""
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
    """This function checks that codes are checked against the codes with data, with a case hint."""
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


def test_code_without_data_is_refused() -> None:
    """This function checks that listed codes without data are not counted, and refused by name."""
    client, sent = recorded_client(structure(no_data=["Y15-24", "Y50-74"]))
    counts = client.dimensions(FLOW).set_index("dimension")["codes"]
    assert counts["AGE"] == len(client.codes(FLOW, "age")) == 6
    assert counts["SEX"] == 3
    assert client.build_key(FLOW, {"age": "Y15-74", "sex": ["1", "2"]})
    for ages, message in {
        "Y15-24+Y15-74": r"^'Y15-24' is not a code with data in 151_874's AGE\. "
        r"Istat lists 'Y15-24' without data\. See codes\('151_874', 'AGE'\)\.",
        "Y1+Y50-74+Y15-24+y15-74": r"^'Y1', 'Y50-74', 'Y15-24', 'y15-74' are not codes "
        r".* lists 'Y50-74', 'Y15-24' without data\. Did you mean 'Y15-74'\?",
        "+".join(f"Z{i}" for i in range(12)): "'Z8', 'Z9' and 2 more are not codes",
    }.items():
        requests_so_far = len(sent.paths)
        with pytest.raises(ValueError, match=message):
            client.data(FLOW, {"age": ages, "sex": "9"})
        # The remembered structure is read again, once for all the codes.
        assert len(sent.paths) == requests_so_far + 1
    assert not any(path.startswith("/data/") for path in sent.paths)


def test_code_that_has_data_since(client: Istat, fake: FakeIstat) -> None:
    """This function checks that a code refused before is accepted once a release gives it data."""
    fake.structure = structure(no_data=["Y15-24"])
    with pytest.raises(ValueError, match="'Y15-24' is not a code with data"):
        client.build_key(FLOW, {"age": "Y15-24"})
    assert len(fake.calls) == 1  # just read: not read again
    fake.structure = structure()
    assert client.build_key(FLOW, {"age": "Y15-24"}) == ".....Y15-24."
    assert client.build_key(FLOW, {"age": "Y15-24"}) == ".....Y15-24."
    assert len(fake.calls) == 2


def test_dimension_the_constraint_does_not_name() -> None:
    """This function checks that without a word from the constraint, the code list counts."""
    client, _ = recorded_client(structure(no_data=["1", "2", "9"]))
    assert "SEX" not in client.availability(FLOW).codes
    assert client.dimensions(FLOW).set_index("dimension").loc["SEX", "codes"] == 3
    assert client.build_key(FLOW, {"sex": "1"}) == "....1.."


def test_mapping_may_name_an_edition_released_since(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that a remembered structure is read again before a code is refused."""
    service = ReleaseIstat({"2026M10G1": "2026-08"})
    client = period_client(monkeypatch, service)
    with pytest.raises(ValueError, match=r"'2026M12G2' is not a code with data"):
        client.data(FLOW, {"edition": "2026M12G2"})
    assert len(service.calls) == 1  # the structure was new: nothing to read again
    service.editions["2026M12G2"] = "2026-10"
    assert len(client.data(FLOW, {"edition": "2026M12G2"})) == 82
    assert len(service.calls) == 3
    client.data(FLOW, {"edition": "2026M12G2"})
    assert len(service.calls) == 4
    with pytest.raises(ValueError, match="Did you mean '2026M12G2'"):
        client.build_key(FLOW, {"edition": "2026m12g2"})
    assert len(service.calls) == 4  # the other spelling is known: no request
    with pytest.raises(ValueError, match="A key given as text is not checked"):
        client.build_key(FLOW, {"edition": "2027M1G7"})
    assert len(service.calls) == 5


@pytest.mark.parametrize("count", range(1, 8))
def test_open_mapping_keeps_the_dataflow_in_the_address(count: int) -> None:
    """This function checks the address that is sent, for dataflows of one to seven dimensions."""
    client, sent = recorded_client(first_dimensions(count))
    dots = "." * (count - 1)
    everything: list[Any] = [{}, {"freq": None}, {"FREQ": ""}, dots]
    for key in everything:
        client.data(FLOW, key)
    client.data(FLOW, {"freq": "M"})
    codes = ("M", "IT", "UNEM_R", "Y+N", "9", "Y15-74", "2026M12G2")
    client.data(FLOW, {DIMS[count - 1]: codes[count - 1]})
    assert sent.paths[0].startswith(f"/availableconstraint/{REF}/all/all/all?")
    assert sent.paths[1:] == [
        *[f"/data/{REF}/all"] * len(everything),
        f"/data/{REF}/M{dots}",
        f"/data/{REF}/{dots}{codes[count - 1]}",
    ]


def test_availability(client: Istat, fake: FakeIstat) -> None:
    """This function checks that availability comes from the constraint and the update time from the dataflow."""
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
    """This function checks that a message without a constraint is an error."""
    text = load("structure_151_874.xml")
    start = text.index("<structure:Constraints>")
    end = text.index("</structure:Constraints>") + len("</structure:Constraints>")
    monkeypatch.setattr(Istat, "_request", lambda *a, **k: text[:start] + text[end:])
    with pytest.raises(IstatError, match="no availability for IT1,151_874"):
        Istat().availability(FLOW)
    counts = Istat().dimensions(FLOW).set_index("dimension")["codes"]
    assert counts["AGE"] == 8  # without a constraint, the code list counts


def test_last_updated(client: Istat, fake: FakeIstat) -> None:
    """This function checks that the update time comes from the dataflow's LAST_UPDATE annotation, in one small request."""
    assert client.last_updated(FLOW) == pd.Timestamp("2026-12-02T09:04:36.729Z")
    assert fake.calls[-1] == (f"dataflow/IT1/{FLOW}/latest", {}, None)


def test_data_long_frame(client: Istat, fake: FakeIstat) -> None:
    """This function checks that data come as SDMX-CSV 1.0 by content negotiation, typed and sorted."""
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
    """This function checks that labels=True adds each dimension's English label from the structure."""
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


def test_labels_of_an_edition_released_since(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that a client kept open across a release reads the labels again, once."""
    service = ReleaseIstat({"2026M10G1": "2026-08"})
    client = period_client(monkeypatch, service)
    client.data(FLOW, MONTHLY, labels=True)
    assert len(service.calls) == 2
    service.editions["2026M12G2"] = "2026-10"
    for requests_so_far in (4, 5, 6):  # data and structure, then data alone
        frame = client.data(FLOW, MONTHLY, labels=True)
        assert frame.groupby("edition")["edition_label"].first().to_dict() == {
            "2026M10G1": "01-Oct-2026",
            "2026M12G2": "02-Dec-2026",
        }
        assert frame["edition_label"].notna().all()
        assert len(service.calls) == requests_so_far


@pytest.mark.parametrize("tidy", [True, False])
def test_shapes_without_labels_do_not_look_them_up(
    client: Istat, fake: FakeIstat, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that labels=True costs no request in the tidy and wide shapes."""
    plain = client.data(FLOW, KEY, tidy=tidy, wide=not tidy)
    asked = client.data(FLOW, KEY, tidy=tidy, wide=not tidy, labels=True)
    pd.testing.assert_frame_equal(asked, plain)
    if tidy:
        client.update_csv(tmp_path / "a.csv", FLOW, KEY, tidy=True, labels=True)
    assert fake.calls == fake.data_calls()


@pytest.mark.parametrize("key", [MONTHLY, {"sex": "9"}])
def test_code_that_never_has_a_label(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    key: str | dict[str, str],
) -> None:
    """This function checks that such a code costs one request at most, and is named in the log."""
    service = ReleaseIstat({"2026M10G1": "2026-08"})
    service.age = "NA"
    client = period_client(monkeypatch, service)
    with caplog.at_level("WARNING", logger="istat"):
        frame = client.data(FLOW, key, labels=True)
    assert frame["age_label"].isna().all()
    assert "no label for AGE NA" in caplog.text
    assert service.structure_calls() == 1  # read for this very answer
    client.data(FLOW, key, labels=True)
    assert service.structure_calls() == 1
    other = period_client(monkeypatch, service)
    other.dimensions(FLOW)
    for _ in range(3):
        other.data(FLOW, key, labels=True)
    assert service.structure_calls() == 1 + 2  # remembered, so read again once


def test_data_bounds_counts_and_mapping(client: Istat, fake: FakeIstat) -> None:
    """This function checks that period bounds, counts and a mapping key go into the query."""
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


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        ("2026", "2026"),
        ("2026-s1", "2026-S1"),
        ("2026-Q3", "2026-Q3"),
        ("2026-10", "2026-10"),
        ("2026-M10", "2026-M10"),
        ("2026-W44", "2026-W44"),
        ("2026-11-01", "2026-11-01"),
        ("20261101", "2026-11-01"),
        ("2026/11/1", "2026-11-01"),
        ("2026-11-01T00:00:00Z", "2026-11-01"),
        ("2026-11-01 09:30", "2026-11-01"),
        ("13/11/2026", "2026-11-13"),
        ("11-13-2026", "2026-11-13"),
        ("5/5/2026", "2026-05-05"),
        (dt.date(2026, 11, 1), "2026-11-01"),
        (pd.Timestamp("2026-11-01 09:30", tz="Europe/Rome"), "2026-11-01"),
        (np.datetime64("2026-11-01", "ns"), "2026-11-01"),
    ],
)
def test_bounds_with_one_reading(
    client: Istat, fake: FakeIstat, given: Any, sent: str
) -> None:
    """This function checks that Istat's labels go out as given and other days in ISO form."""
    client.data(FLOW, KEY, start=given)
    assert fake.data_calls()[-1][1] == {"startPeriod": sent}


@pytest.mark.parametrize("day", ["01/11/2026", "11-01-2026", "1.11.2026"])
def test_day_with_two_readings_is_refused(
    client: Istat, fake: FakeIstat, day: str
) -> None:
    """This function checks that the message names both days and nothing is sent."""
    with pytest.raises(
        ValueError, match=r"^end='.*' can mean 2026-01-11 or 2026-11-01"
    ):
        client.data(FLOW, KEY, end=day)
    assert not fake.calls


@pytest.mark.parametrize(
    "text", ["31/11/2026", "2026/13/01", "2026111", "01/11/26", "2026-11-01 Rome", "2026-02-30", pd.NaT]
)  # fmt: skip
def test_bound_that_is_no_period(client: Istat, text: Any) -> None:
    """This function checks that anything else is refused with the forms to use."""
    with pytest.raises(ValueError, match="is not a period; use 2024"):
        client.data(FLOW, KEY, start=text)


def test_data_argument_errors(client: Istat) -> None:
    """This function checks that bad bounds, counts and shapes are refused before any request."""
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
    """This function checks that a key that matches nothing gives an empty frame in every shape."""
    assert client.data(FLOW, "X.X.X.X.X.X.X").empty
    tidy = client.data(FLOW, "X.X.X.X.X.X.X", tidy=True)
    assert tidy.empty
    assert "value" in tidy.columns
    assert client.data(FLOW, "X.X.X.X.X.X.X", wide=True).columns.tolist() == ["date"]


def test_wide_and_tidy(client: Istat) -> None:
    """This function checks the wide shape (one column per series) and the tidy shape with Istat's unit attribute."""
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


def test_polars_output(client: Istat) -> None:
    """This function checks that as_polars returns a polars frame."""
    frame = client.data(FLOW, KEY, tidy=True, as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.height == 48


def test_polars_missing_gives_hint(
    client: Istat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that without polars, the error names the extra."""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ImportError, match=r"istat-client\[polars\]"):
        client.data(FLOW, KEY, as_polars=True)


def test_request_streams_decodes_and_never_caches() -> None:
    """This function checks that answers are streamed, decoded as UTF-8 (BOM dropped) and never kept."""
    body = "﻿DATAFLOW,X\nIT1:A(1.0),Città\n"
    first, second = FakeResponse(200, body), FakeResponse(200, body)
    session = FakeSession(first, second)
    client = session_client(session)
    params = [("startPeriod", "2026")]
    assert client._request("data/X/all", params, accept="text/csv") == body[1:]
    call = session.calls[0]
    assert call["url"] == f"{BASE_URL}/data/X/all"
    assert call["params"] == params
    assert call["headers"] == {"User-Agent": client.user_agent, "Accept": "text/csv"}
    assert call["stream"] is True
    assert call["timeout"] == (30.0, 300.0)
    assert first.closed
    assert "Città" in client._request("dataflow/IT1/all/latest")
    assert session.calls[1]["headers"] == {"User-Agent": client.user_agent}
    assert len(session.calls) == 2


def test_structure_kept_when_connection_stalls_after_it() -> None:
    """This function checks that a complete message survives a stalled or dropped connection after it."""
    xml = load("dataflow_151_874.xml")
    stalled = FakeResponse(200, xml, fail=requests.ConnectionError("Read timed out"))
    session = FakeSession(stalled)
    assert session_client(session)._request("dataflow/IT1/151_874/latest") == xml
    assert stalled.closed


def test_reading_stops_at_the_closing_tag() -> None:
    """This function checks that only a structure message stops at its closing tag; a CSV is read to the end."""
    xml = load("dataflow_151_874.xml").encode("utf-8")
    resp = FakeResponse(200, fail=AssertionError("read past the closing tag"))
    resp.content = xml + b"\r\n"
    assert (
        client_module._read(
            cast("requests.Response", resp), client_module._STRUCTURE_END
        )
        == resp.content
    )
    with pytest.raises(AssertionError, match="read past"):
        client_module._read(cast("requests.Response", resp), None)


def test_structure_is_whole_wherever_a_chunk_ends() -> None:
    """This function checks every split of a structure answer: its inner tags do not end it."""
    body = load("structure_151_874.xml").encode("utf-8")

    class Halves(FakeResponse):
        """This class sends the body in two chunks that meet at ``cut``."""

        cut = 0

        def iter_content(self, chunk_size: int) -> Iterator[bytes]:
            """This method yields the two chunks."""
            yield body[: self.cut]
            yield body[self.cut :]

    resp = Halves(200)
    short = []
    for cut in range(1, len(body)):
        resp.cut = cut
        read = client_module._read(
            cast("requests.Response", resp), client_module._STRUCTURE_END
        )
        if read.rstrip() != body.rstrip():
            short.append(cut)
    assert not short


def test_incomplete_body_raises() -> None:
    """This function checks that a connection lost before the message is complete is an error."""
    cut = FakeResponse(
        200,
        load("dataflow_151_874.xml")[:500],
        fail=requests.exceptions.ChunkedEncodingError("cut"),
    )
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        session_client(FakeSession(cut), max_retries=0)._request("dataflow/IT1/X")
    csv = FakeResponse(200, "DATAFLOW,X\n", fail=requests.ConnectionError("reset"))
    with pytest.raises(requests.ConnectionError):
        client_module._read(cast("requests.Response", csv), None)


def test_no_records_is_empty() -> None:
    """This function checks that a 404 NoRecordsFound is empty with missing_ok, an error without."""
    nothing = load("no_records.txt")
    session = FakeSession(FakeResponse(404, nothing), FakeResponse(404, nothing))
    client = session_client(session)
    assert not client._request("data/X/Y", missing_ok=True)
    with pytest.raises(IstatError, match=r"HTTP 404\) for data/X/Y: NoRecordsFound$"):
        client._request("data/X/Y")


def test_http_errors_are_short() -> None:
    """This function checks that error answers become one short line, with advice where it helps."""
    session = FakeSession(
        FakeResponse(404, "Could not find Dataflow and/or DSD"),
        FakeResponse(422, load("not_enough_keys.txt")),
        FakeResponse(429, "Too Many Requests"),
        FakeResponse(403, "Forbidden"),
        FakeResponse(500, ""),
    )
    client = session_client(session, max_retries=0)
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
    """This function checks that a bot challenge is raised at once, never retried or passed."""
    session = FakeSession(response)
    with pytest.raises(BotChallengeError, match="does not try to pass it"):
        session_client(session, max_retries=0)._request("data/X/Y")
    assert len(session.calls) == 1


def test_a_plain_error_is_not_a_challenge() -> None:
    """This function checks that the service's own text errors are normal errors."""
    for status, text in ((422, load("not_enough_keys.txt")), (403, "Forbidden")):
        resp = FakeResponse(status, text)
        assert not client_module._is_challenge(
            cast("requests.Response", resp), resp.content
        )


def test_server_errors_are_retried_but_429_and_500_are_not(sleeps: list[float]) -> None:
    """This function checks that a 503 is retried (each attempt throttled); a 429 or 500 is raised at once."""
    session = FakeSession(FakeResponse(503, "busy"), FakeResponse(200, "ok"))
    assert session_client(session)._request("data/X/Y", accept="x") == "ok"
    assert len(session.calls) == 2
    for status in (429, 500):
        limited = FakeSession(FakeResponse(status, "no"), FakeResponse(200, "ok"))
        with pytest.raises(IstatError, match=f"HTTP {status}"):
            session_client(limited, max_retries=2)._request("data/X/Y")
        assert len(limited.calls) == 1


def test_rate_limit_default_and_ceiling() -> None:
    """This function checks the rate limit: four a minute by default; slower is kept, faster raises."""
    assert RATE_LIMIT.per_minute == 4
    assert RATE_LIMIT.interval == pytest.approx(15.0)
    assert "sdmx-web-services" in RATE_LIMIT.source
    assert Istat()._throttle.interval == pytest.approx(15.0)
    assert Istat(requests_per_second=1 / 30)._throttle.interval == pytest.approx(30.0)
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        Istat(requests_per_second=1 / 12)


@pytest.mark.parametrize("rate", [None, 0])
def test_rate_limit_cannot_be_disabled(rate: float | None) -> None:
    """This function checks that ``None`` and ``0`` mean the limit's rate, not "no throttle"."""
    assert Istat(requests_per_second=rate)._throttle.interval == pytest.approx(15.0)


def test_every_request_waits_on_shared_throttle(sleeps: list[float]) -> None:
    """This function checks that every request, structure or data, waits; clients share one budget."""
    first = FakeSession(FakeResponse(200, "a"))
    second = FakeSession(FakeResponse(200, "b"), FakeResponse(200, "c"))
    assert session_client(first)._request("data/X/all", accept="x") == "a"
    assert not sleeps  # the first request never waits
    other = session_client(second)
    assert other._request("data/X/all", accept="x") == "b"
    assert other._request("data/Y/all", accept="x") == "c"
    assert len(sleeps) == 2
    assert all(s == pytest.approx(15.0, abs=1.0) for s in sleeps)


def test_default_session() -> None:
    """This function checks that the default client sends the package User-Agent and names itself."""
    client = Istat()
    assert "istat-client/" in client.user_agent
    assert repr(client) == "Istat(timeout=300.0)"
    assert repr(Istat(timeout=60.0, max_retries=3)) == "Istat(timeout=60.0)"


def test_default_session_sends_the_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that requests through the client's own session carry its User-Agent."""
    client = Istat()
    session = FakeSession(FakeResponse(200, "ok"))
    monkeypatch.setattr(client.session, "get", session.get)
    assert client._request("data/X/Y", accept="x") == "ok"
    assert session.calls[0]["headers"]["User-Agent"] == client.user_agent
    assert "istat-client/" in client.user_agent


def test_a_callers_session_keeps_its_user_agent() -> None:
    """This function checks that a session with a User-Agent of its own keeps it (force_user_agent off)."""
    session = FakeSession(FakeResponse(200, "ok"))
    session.headers["User-Agent"] = "my-app/1.0"
    client = session_client(session)
    assert client.session is cast("requests.Session", session)
    assert client._request("data/X/Y", accept="x") == "ok"
    assert session.calls[0]["headers"] == {"Accept": "x"}


def test_a_session_can_be_replaced() -> None:
    """This function checks that assigning a session sends through it from then on."""
    client = Istat()
    session = FakeSession(FakeResponse(200, "ok"))
    client.session = cast("requests.Session", session)
    assert client._request("data/X/Y", accept="x") == "ok"
    assert len(session.calls) == 1


def test_timeouts_and_retries_settings() -> None:
    """This function checks the 30 s connect timeout next to the read timeout, and that max_retries applies."""
    session = FakeSession(FakeResponse(200, "ok"))
    client = session_client(session, timeout=60.0, max_retries=3)
    assert client.connect_timeout == pytest.approx(30.0)
    assert client._policy.max_retries == 3
    assert client._policy.statuses == frozenset({502, 503, 504})
    client._request("data/X/Y", accept="x")
    assert session.calls[0]["timeout"] == (30.0, 60.0)


@pytest.mark.parametrize(
    ("end", "last"),
    [
        ("2024", "2024-12"),
        ("2024-S1", "2024-06"),
        ("2024-Q2", "2024-06"),
        ("2024-06", "2024-06"),
        ("2024-M06", "2024-06"),
        ("2024-W26", "2024-06"),
        ("2024-06-30", "2024-06"),
        (dt.date(2024, 6, 30), "2024-06"),
        ("9999-12-31", "2026-10"),
    ],
)
def test_end_is_the_last_period(
    monkeypatch: pytest.MonkeyPatch, end: str | dt.date, last: str
) -> None:
    """This function checks that periods Istat sends after ``end`` are dropped, in every shape."""
    client = period_client(monkeypatch, PeriodIstat({"2026M12G2": "2026-10"}))
    long = client.data(FLOW, MONTHLY, end=end)
    assert long["time_period"].iloc[0] == "2020-01"
    assert long["time_period"].iloc[-1] == last
    day = pd.Timestamp(f"{last}-01")
    assert client.data(FLOW, MONTHLY, end=end, tidy=True)["date"].max() == day
    assert client.data(FLOW, MONTHLY, end=end, wide=True)["date"].max() == day


@pytest.mark.parametrize("end", ["9999", "9999-12-31", "9999-Q4", dt.date.max])
def test_the_year_9999_is_no_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, end: str | dt.date
) -> None:
    """This function checks that such an end works with a start, and on every update."""
    service = PeriodIstat({"2026M12G2": "2026-10"})
    client = period_client(monkeypatch, service)
    assert len(client.data(FLOW, MONTHLY, start="2026", end=end)) == 10
    assert service.calls[-1][1] == {"startPeriod": "2026"}
    last = client.data(FLOW, MONTHLY, end=end, last_n=2)
    assert last["time_period"].tolist() == ["2026-09", "2026-10"]
    path = tmp_path / "a.csv"
    assert len(client.update_csv(path, FLOW, MONTHLY, end=end)) == 82
    assert client.update_csv(path, FLOW, MONTHLY, end=end).empty
    service.editions["2026M12G2"] = "2026-11"
    assert len(client.update_csv(path, FLOW, MONTHLY, end=end)) == 1


def test_end_in_exports_and_updates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that exports, new_observations and update_csv stop at ``end`` too."""
    client = period_client(monkeypatch, PeriodIstat({"2026M12G2": "2026-10"}))
    path = client.to_csv(tmp_path / "a.csv", FLOW, MONTHLY, end="2024")
    assert pd.read_csv(path)["time_period"].max() == "2024-12"
    new = client.new_observations(pd.DataFrame(), FLOW, MONTHLY, end="2024-Q2")
    assert new["time_period"].max() == "2024-06"
    stored = tmp_path / "b.csv"
    client.update_csv(stored, FLOW, MONTHLY, end="2024-06")
    assert client.update_csv(stored, FLOW, MONTHLY, end="2024-06").empty
    assert pd.read_csv(stored)["time_period"].max() == "2024-06"


def test_end_with_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that last_n counts back from ``end``, per series, and first_n from the start."""
    service = PeriodIstat({"2024M8G1": "2024-06", "2026M12G2": "2026-10"})
    client = period_client(monkeypatch, service)
    last = client.data(FLOW, MONTHLY, end="2024-07", last_n=2)
    assert last["time_period"].tolist() == ["2024-05", "2024-06", "2024-06", "2024-07"]
    assert "lastNObservations" not in service.calls[-1][1]
    both = client.data(FLOW, MONTHLY + "2026M12G2", end="2024", first_n=1, last_n=1)
    assert both["time_period"].tolist() == ["2020-01", "2024-12"]
    first = client.data(FLOW, MONTHLY + "2026M12G2", end="2024", first_n=2)
    assert first["time_period"].tolist() == ["2020-01", "2020-02"]
    assert service.calls[-1][1]["firstNObservations"] == "2"
    client.data(FLOW, MONTHLY, last_n=2)
    assert service.calls[-1][1] == {"lastNObservations": "2"}


def test_end_keeps_rows_without_a_date(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a row with an unknown period label is kept, with a warning."""
    service = PeriodIstat({"2026M12G2": "2026-10"})
    service.extra = "IT1:151_874(1.0),M,IT,UNEM_R,Y,9,NA,2026M12G2,2024-X9,1.5,,,\n"
    client = period_client(monkeypatch, service)
    with caplog.at_level("WARNING", logger="istat"):
        frame = client.data(FLOW, MONTHLY, end="2024", last_n=1)
    assert frame["time_period"].tolist() == ["2024-12", "2024-X9"]
    assert "Kept 1 rows" in caplog.text
    assert "2024-X9" in caplog.text


def test_writers(client: Istat, tmp_path: Path) -> None:
    """This function checks the CSV, Excel, Parquet and JSON writers."""
    assert client.to_csv(tmp_path / "a.csv", FLOW, KEY).exists()
    assert client.to_excel(tmp_path / "a.xlsx", FLOW, KEY, tidy=True).exists()
    assert client.to_parquet(tmp_path / "a.parquet", FLOW, KEY, wide=True).exists()
    path = client.to_json(tmp_path / "a.json", FLOW, KEY, as_polars=True)
    records = json.loads(path.read_text("utf-8"))
    assert records[0]["ref_area"] == "IT"

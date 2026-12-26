"""This module tests :mod:`istat.incremental` and the client's incremental updates."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For the days the look-back starts on
from typing import TYPE_CHECKING, cast  # For checker-only imports and casts

import pandas as pd  # For reading the stored CSV
import pytest  # For raises and approx checks
from wrapkit.incremental import SchemaChangeError  # For the refused column change

from istat import IstatError, incremental  # For the error and the helpers under test
from tests.fakes import (
    FLOW,  # For the test dataflow
    KEY,  # For the test series key
    LAST2,  # For a second series key
    FakeIstat,  # For the fake service type
    PeriodIstat,  # For a service that honours the period bounds
    ReleaseIstat,  # For a service whose releases add an edition
    period_client,  # For a client on that service
)

if TYPE_CHECKING:
    from pathlib import Path  # For the tmp_path type hints

    from istat import Istat  # For the client type hints


def test_new_observations(client: Istat, fake: FakeIstat, tmp_path: Path) -> None:
    """This function checks that only new and revised rows come back."""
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
    """This function checks that update_csv creates the file, then re-fetches a look-back window and upserts."""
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
    """This function checks tidy extracts, shape mismatches, empty answers and bad look-backs."""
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


def test_update_csv_refuses_other_columns(client: Istat, tmp_path: Path) -> None:
    """This function checks that switching labels on raises SchemaChangeError and leaves the file alone."""
    path = tmp_path / "unemployment.csv"
    client.update_csv(path, FLOW, KEY)
    written = path.read_bytes()
    assert b"\r\n" not in written
    with pytest.raises(SchemaChangeError, match="lack"):
        client.update_csv(path, FLOW, KEY, labels=True)
    assert path.read_bytes() == written


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize("key", ["M.IT.UNEM_R.Y.9.NA.", None])
def test_update_csv_fetches_new_series_whole(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str | None, *, tidy: bool
) -> None:
    """This function checks that a new edition is stored from its first period, with one more request."""
    service = PeriodIstat({"2026M10G1": "2026-08", "2026M10G29": "2026-09"})
    client = period_client(monkeypatch, service)
    path = tmp_path / "unemployment.csv"
    client.update_csv(path, FLOW, key, tidy=tidy)
    assert client.update_csv(path, FLOW, key, tidy=tidy).empty
    assert len(service.calls) == 2  # nothing new: one request a run
    service.editions["2026M12G2"] = "2026-10"
    changed = client.update_csv(path, FLOW, key, tidy=tidy)
    assert len(changed) == 82  # 2020-01 to 2026-10
    window, whole = service.calls[2:]
    assert window[1] == {"startPeriod": "2024-08-01"}
    assert whole[1] == {}
    assert whole[0].endswith("......2026M12G2" if key is None else ".NA.2026M12G2")
    stored = pd.read_csv(path, dtype=str)
    assert stored.groupby("edition")["date"].min().eq("2020-01-01").all()
    assert client.update_csv(path, FLOW, key, tidy=tidy).empty
    assert len(service.calls) == 5


def test_update_csv_new_series_keep_the_other_filters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that ``end`` holds for the full history and an explicit start replaces it."""
    service = PeriodIstat({"2026M10G1": "2026-08"})
    client = period_client(monkeypatch, service)
    path = tmp_path / "unemployment.csv"
    key = "M.IT.UNEM_R.Y.9.NA."
    client.update_csv(path, FLOW, key, end="2024")
    service.editions["2026M10G29"] = "2026-09"
    changed = client.update_csv(path, FLOW, key, end="2024")
    assert changed["time_period"].tolist()[:: len(changed) - 1] == [
        "2020-01",
        "2024-12",
    ]
    service.editions["2026M12G2"] = "2026-10"
    calls = len(service.calls)
    changed = client.update_csv(path, FLOW, key, start="2023", end="2024")
    assert len(changed) == 24
    assert len(service.calls) == calls + 1


def test_update_csv_labels_an_edition_released_since(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that one client kept open across a release stores the new labels."""
    service = ReleaseIstat({"2026M10G1": "2026-08"})
    client = period_client(monkeypatch, service)
    path = tmp_path / "unemployment.csv"
    key = "M.IT.UNEM_R.Y.9.Y15-74."
    client.update_csv(path, FLOW, key, labels=True)
    written = path.read_bytes()
    service.editions["2026M12G2"] = "2026-10"
    service.broken = True
    with pytest.raises(IstatError, match="HTTP 500"):
        client.update_csv(path, FLOW, key, labels=True)
    assert path.read_bytes() == written
    service.broken = False
    calls = len(service.calls)
    assert len(client.update_csv(path, FLOW, key, labels=True)) == 82
    assert len(service.calls) == calls + 3  # window, structure, full history
    labels = {"2026M10G1": "01-Oct-2026", "2026M12G2": "02-Dec-2026"}
    stored = pd.read_csv(path, dtype=str)
    assert stored["edition_label"].eq(stored["edition"].map(labels)).all()
    assert client.update_csv(path, FLOW, key, labels=True).empty
    assert len(service.calls) == calls + 4
    fresh = tmp_path / "fresh.csv"
    period_client(monkeypatch, service).update_csv(fresh, FLOW, key, labels=True)
    assert fresh.read_bytes() == path.read_bytes()


def test_with_history() -> None:
    """This function checks which rows of the second answer are taken."""
    window = pd.DataFrame({"key": ["a", "b"], "date": [3, 3], "v": [1, 2]})
    whole = pd.DataFrame({"key": ["a", "b", "b"], "date": [1, 1, 3], "v": [7, 8, 9]})
    merged = incremental._with_history(window, whole, {"a"})
    assert merged.to_numpy().tolist() == [["a", 3, 1], ["b", 1, 8], ["b", 3, 9]]
    assert incremental._with_history(window, whole.iloc[:0], {"a"}) is window


@pytest.mark.parametrize("tidy", [True, False])
@pytest.mark.parametrize(
    ("last", "days", "start"),
    [
        ("2025-01-01", 730, "2023-01-01"),  # 2024 was a leap year
        ("2025-10-01", 730, "2023-10-01"),
        ("2023-01-01", 730, "2021-01-01"),
        ("2024-02-29", 365, "2023-02-28"),
        ("2025-01-31", 31, "2024-12-31"),
        ("2025-01-01", 0, "2025-01-01"),
    ],
)
def test_lookback_counts_calendar_years(
    tmp_path: Path, last: str, days: int, start: str, *, tidy: bool
) -> None:
    """This function checks that every 365 days of the look-back go back one calendar year."""
    path = tmp_path / "x.csv"
    header = "date,ref_area,value,unit" if tidy else "date,key,obs_value,unit_meas"
    path.write_text(f"{header}\n2010-01-01,IT,1,\n{last},IT,1,\n", "utf-8")
    found = incremental._lookback_start(path, days, tidy=tidy)
    assert found == dt.date.fromisoformat(start)


def test_lookback_of_projections_counts_from_today(tmp_path: Path) -> None:
    """This function checks that dates to come do not push the look-back into the future."""
    path = tmp_path / "x.csv"
    path.write_text(
        "date,ref_area,value,unit\n2020-01-01,IT,1,\n2080-01-01,IT,1,\n", "utf-8"
    )
    before = dt.datetime.now(tz=dt.UTC).astimezone().date()
    found = incremental._lookback_start(path, 10, tidy=True)
    after = dt.datetime.now(tz=dt.UTC).astimezone().date()
    assert found in {day - dt.timedelta(days=10) for day in (before, after)}


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """This function checks that a stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,IT,1,PC\n", "utf-8")
    assert incremental._lookback_start(path, 10, tidy=True) is None

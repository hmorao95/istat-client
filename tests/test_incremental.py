"""This module tests :mod:`istat.incremental` and the client's incremental updates."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING, cast  # For checker-only imports and casts

import pandas as pd  # For reading the stored CSV
import pytest  # For raises and approx checks
from wrapkit.incremental import SchemaChangeError  # For the refused column change

from istat import incremental  # For the helpers under test
from tests.fakes import FLOW, KEY, LAST2, FakeIstat  # For the fakes and test keys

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


def test_lookback_start_without_dates(tmp_path: Path) -> None:
    """This function checks that a stored file without dates gives no start."""
    path = tmp_path / "x.csv"
    path.write_text("date,ref_area,value,unit\n,IT,1,PC\n", "utf-8")
    assert incremental._lookback_start(path, 10, tidy=True) is None

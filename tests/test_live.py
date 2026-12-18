"""This module holds a live smoke test against the real Istat API (opt in with ``-m live``)."""

from __future__ import annotations  # For postponed evaluation of annotations

import pytest  # For the live marker

from istat import Istat  # For the live client
from tests.fakes import FLOW  # For the dataflow to fetch


@pytest.mark.live
def test_live_unemployment_rate() -> None:
    """This function checks the live service: last update, then the last two months of one series (2 requests)."""
    client = Istat()
    stamp = client.last_updated(FLOW)
    assert stamp is not None
    assert stamp.tzinfo is not None
    frame = client.data(FLOW, "M.IT.UNEM_R.Y.9.Y15-74.", last_n=2, tidy=True)
    assert not frame.empty
    assert set(frame["sex"]) == {"9"}
    assert frame["value"].between(0, 100).all()

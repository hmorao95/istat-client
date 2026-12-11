"""Live smoke test against the real Istat API (opt in with ``-m live``)."""

from __future__ import annotations

import pytest

from istat import Istat
from tests.fakes import FLOW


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

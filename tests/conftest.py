"""Shared pytest fixtures."""

from __future__ import annotations

import pytest

from istat import Istat
from tests.fakes import FakeIstat

# wrapkit's fixtures: fresh throttles and recorded sleeps.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def sleeps(wrapkit_fresh_throttles: None, wrapkit_sleeps: list[float]) -> list[float]:
    """
    Record wrapkit's sleeps instead of sleeping, on a fresh request budget.

    Every client shares one throttle state per key, so the state is cleared
    for each test; the throttle then spaces requests by recorded sleeps, and
    the suite runs no slower. Tests marked ``live`` really sleep, so they keep
    to Istat's limit.

    Args:
        wrapkit_fresh_throttles (None): Clears the shared throttle state.
        wrapkit_sleeps (list[float]): wrapkit's recorded sleeps.

    Returns:
        list[float]: The sleeps requested, in seconds.
    """
    return wrapkit_sleeps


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

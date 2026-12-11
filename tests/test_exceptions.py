"""Tests for :mod:`istat.exceptions`."""

from __future__ import annotations

from wrapkit import http

from istat import BotChallengeError, IstatError, RateLimitError, exceptions


def test_exception_hierarchy() -> None:
    """Service errors are RuntimeErrors; RateLimitError is wrapkit's."""
    assert issubclass(IstatError, RuntimeError)
    assert issubclass(BotChallengeError, IstatError)
    assert RateLimitError is http.RateLimitError
    assert exceptions.IstatError is IstatError

"""This module tests :mod:`istat.exceptions`."""

from __future__ import annotations  # For postponed evaluation of annotations

from wrapkit import http  # For wrapkit's RateLimitError

from istat import (
    BotChallengeError,  # For the bot challenge error
    IstatError,  # For the base error
    RateLimitError,  # For the re-exported rate-limit error
    exceptions,  # For the exceptions module's names
)


def test_exception_hierarchy() -> None:
    """This function checks that service errors are RuntimeErrors; RateLimitError is wrapkit's."""
    assert issubclass(IstatError, RuntimeError)
    assert issubclass(BotChallengeError, IstatError)
    assert RateLimitError is http.RateLimitError
    assert exceptions.IstatError is IstatError

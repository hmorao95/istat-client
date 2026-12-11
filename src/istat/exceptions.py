"""
Exceptions raised by :mod:`istat`.

:class:`IstatError` covers every error answer from the service;
:class:`BotChallengeError` is the bot challenge or block page the client never
tries to pass. :class:`RateLimitError` (from :mod:`wrapkit.http`) is raised
when a client is asked to go faster than :data:`istat.RATE_LIMIT`.
"""

from __future__ import annotations

from wrapkit.http import RateLimitError

__all__ = ["BotChallengeError", "IstatError", "RateLimitError"]


class IstatError(RuntimeError):
    """The Istat service answered with an error."""


class BotChallengeError(IstatError):
    """
    The service answered with a bot challenge or a block page, not data.

    The client never tries to pass one: the request was refused, and
    repeating it from the same address will likely be refused too.
    """

"""
This module is the public package interface for :mod:`istat`.

This package wraps the SDMX web service of Istat, the Italian National
Institute of Statistics (IstatData, ``esploradati.istat.it``): prices,
labour, national accounts, population, agriculture, industry and Istat's
other dataflows, each dataflow's series addressed by a dot-separated key.
The client is in :mod:`istat.client`, the exceptions in
:mod:`istat.exceptions`, the pure helpers in :mod:`istat.parsing`,
:mod:`istat.frames` and :mod:`istat.incremental`, and the command line in
:mod:`istat.cli`; the names most callers need are re-exported here, so
``from istat import Istat`` is enough.

Exports:
    Istat: The client for dataflows, dimensions, codes, availability and data.
    Availability: What a dataflow holds and when it was last updated.
    KeySpec: What a series key argument accepts (a key string or a mapping
        of dimension values).
    build_key: Build a key from dimension values in key order.
    parse_period: Turn a period label into the first day of the period.
    BASE_URL: Root of the Istat SDMX REST web service.
    AGENCY: The agency of every IstatData dataflow (``IT1``).
    RATE_LIMIT: The request limit every client keeps to (4 a minute, under
        Istat's 5).
    IstatError: Raised when the service answers with an error.
    BotChallengeError: Raised when the service answers with a bot challenge
        or a block page.
    RateLimitError: Raised when a client is asked to go faster than
        ``RATE_LIMIT``.
    main: Entry point for the ``python-fire`` command-line interface.
    __version__: The package version.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from istat.cli import main  # For the public API: the console-script entry point
from istat.client import BASE_URL, RATE_LIMIT, Istat  # For the public client names
from istat.exceptions import (
    BotChallengeError,  # For the public API
    IstatError,  # For the public API
    RateLimitError,  # For the public API
)
from istat.parsing import (
    AGENCY,  # For the public API
    Availability,  # For the public API
    KeySpec,  # For the public API
    build_key,  # For the public API
    parse_period,  # For the public API
)

__version__ = "0.2.0"

__all__ = [
    "AGENCY",
    "BASE_URL",
    "RATE_LIMIT",
    "Availability",
    "BotChallengeError",
    "Istat",
    "IstatError",
    "KeySpec",
    "RateLimitError",
    "__version__",
    "build_key",
    "main",
    "parse_period",
]

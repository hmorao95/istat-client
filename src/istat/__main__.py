"""
Console script and ``python -m istat`` entry point.

Both run :func:`cli`, which sets up the output streams and hands over to
:func:`istat.core.main`, the Fire-generated command-line interface.
"""

from __future__ import annotations

import io
import sys

from istat.core import main


def _utf8_pipes() -> None:
    """
    Write UTF-8 to stdout and stderr when they are pipes or files.

    On Windows, Python writes to a pipe or a file in the ANSI code page
    (cp1252), so Italian text (accented letters) piped to another program or
    redirected to a file arrives garbled or fails to encode. An interactive
    console is left alone: Python already writes Unicode to it. The original
    streams are changed, as colorama (imported with colorlog) wraps
    ``sys.stdout`` on Windows and writes through to them.
    """
    for stream in (sys.__stdout__, sys.__stderr__):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")


def cli() -> None:
    """
    Run the ``istat`` console script (and ``python -m istat``).

    The console-script wrapper passes the entry point's return value to
    ``sys.exit``, which would print a non-None value to stderr and exit with
    status 1; this returns None, so a successful command exits 0. Piped
    output is UTF-8.
    """
    _utf8_pipes()
    main()


if __name__ == "__main__":
    cli()

"""
``python -m istat`` entry point.

Runs :func:`istat.cli.cli`, the same target as the ``istat`` console script.
"""

from istat.cli import cli

if __name__ == "__main__":
    cli()

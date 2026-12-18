"""This module tests :mod:`istat` itself: the version and the public names."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For finding the repository root

import istat  # For the package under test


def test_version_matches_citation() -> None:
    """This function checks that the version in pyproject.toml, CITATION.cff, the README and the package agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    readme = (root / "README.md").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation
    assert f"(v{version})" in readme
    assert istat.__version__ == version


def test_public_names() -> None:
    """This function checks that every exported name is importable from the package."""
    assert sorted(istat.__all__) == [
        "AGENCY", "Availability", "BASE_URL", "BotChallengeError", "Istat",
        "IstatError", "KeySpec", "RATE_LIMIT", "RateLimitError", "__version__",
        "build_key", "main", "parse_period",
    ]  # fmt: skip
    for name in istat.__all__:
        assert hasattr(istat, name)

"""This module tests :mod:`istat.parsing`: references, keys and structure messages."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For the expected timestamps
import pytest  # For raises checks

from istat import (
    IstatError,  # For the error checks
    build_key,  # For the key builder under test
    parse_period,  # For the period parser under test
    parsing,  # For the private parsers under test
)
from tests.fakes import DIMS, FLOW, REF, load  # For the test dataflow and fixtures


def test_parse_period_is_wrapkits() -> None:
    """This function checks that period labels come from wrapkit.sdmx."""
    assert parse_period("2026-10") == pd.Timestamp("2026-10-01")
    assert parse_period("2025-Q3") == pd.Timestamp("2025-07-01")
    with pytest.raises(ValueError, match="Cannot parse period"):
        parse_period("ottobre")


def test_flow_references() -> None:
    """This function checks that a bare id belongs to IT1; a version is kept when pinned."""
    assert parsing._flow(FLOW) == ("IT1", FLOW, None)
    assert parsing._flow_ref(parsing._flow(FLOW)) == REF
    assert parsing._flow_ref(parsing._flow("IT1,151_874,1.0")) == "IT1,151_874,1.0"
    assert parsing._flow_ref(parsing._flow("IT1,151_874,latest")) == REF
    with pytest.raises(ValueError, match="151_874 or IT1,151_874"):
        parsing._flow("not a flow!")


def test_build_key_and_key_text() -> None:
    """This function checks keys built from mappings and key strings being checked."""
    assert build_key(DIMS, {"sex": ["1", "2"], "AGE": "Y15-74"}) == "....1+2.Y15-74."
    assert parsing._key(" M.IT.. ") == "M.IT.."
    assert parsing._key("") == "all"
    assert {parsing._key("." * dots) for dots in range(1, 8)} == {"all"}
    with pytest.raises(ValueError, match="not a series key"):
        parsing._key("M.IT/X")


def test_last_update_edge_cases() -> None:
    """This function checks that no annotation, another dataflow and bad timestamps give None."""
    root = parsing._xml(load("dataflow_151_874.xml"))
    assert parsing._last_update(root, "999_1") is None
    bare = load("dataflow_151_874.xml").replace('id="LAST_UPDATE"', 'id="OTHER"')
    assert parsing._last_update(parsing._xml(bare), FLOW) is None
    assert parsing._utc("not a time") is None
    assert parsing._utc("") is None
    assert parsing._utc("2026-12-02T09:04:36") == pd.Timestamp(
        "2026-12-02 09:04:36", tz="UTC"
    )
    assert parsing._utc("2026-12-02T10:04:36+01:00") == pd.Timestamp(
        "2026-12-02 09:04:36", tz="UTC"
    )
    with pytest.raises(IstatError, match="Unexpected answer from Istat"):
        parsing._xml("<html")


def test_names_by_language() -> None:
    """This function checks that a name in a missing language is empty."""
    root = parsing._xml(load("dataflow_151_874.xml"))
    flow = next(root.iter(f"{{{parsing._NS['str']}}}Dataflow"))
    assert parsing._name_in(flow, "it") == "Tasso di disoccupazione  - dati mensili"
    assert not parsing._name_in(flow, "de")


def test_narrow_key() -> None:
    """This function checks that a key is narrowed only where the new series use fewer codes."""
    fetched = pd.DataFrame(
        {
            "key": ["M.1.a", "M.2.a", "M.1.b", "M.2.b"],
            "freq": "M",
            "sex": ["1", "2", "1", "2"],
            "edition": ["a", "a", "b", "b"],
            "time_period": "2026-10",
        }
    )
    new = fetched.iloc[2:]
    assert parsing._narrow_key("M.1+2.", new, fetched) == "M.1+2.b"
    assert parsing._narrow_key("all", new, fetched) == "..b"
    assert parsing._narrow_key("all", fetched, fetched) == ".."
    assert parsing._narrow_key("M.", new, fetched) == "M."
    long = fetched.assign(edition=["a", "a", "b" * 200, "c" * 200])
    assert parsing._narrow_key("M..", long.iloc[2:], long) == "M.."

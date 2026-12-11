"""Tests for :mod:`istat.frames`: labels and the tidy shape."""

from __future__ import annotations

import pandas as pd
from wrapkit import sdmx

from istat import frames, parsing
from tests.fakes import DIMS, FLOW, load


def test_with_labels_without_code_list() -> None:
    """A dimension without a code list gets an empty label column."""
    spec = parsing._parse_structure(load("structure_151_874.xml"), parsing._flow(FLOW))
    frame = pd.DataFrame({"key": ["A"], "extra": ["x"], "time_period": ["2026"]})
    out = frames._with_labels(frame, ["extra"], spec)
    assert out.columns.tolist() == ["key", "extra", "extra_label", "time_period"]
    assert out["extra_label"].isna().all()


def test_header_only_answer_is_empty() -> None:
    """Istat's csvfilewithlabels answer (a header, no rows) parses as empty."""
    frame, dims = sdmx.typed_frame(
        load("csvfilewithlabels_header_only.csv"), paired=True
    )
    assert frame.empty
    assert dims == [d.lower() for d in DIMS]


def test_tidy_unit_from_unit_meas() -> None:
    """UNIT_MEAS and UNIT_MULT fold into the tidy unit."""
    text = load("data_last2.csv").replace(",,,,,,,,,,,,\n", ",,,,,,,,,,,PC,3\n")
    frame, _ = sdmx.typed_frame(text)
    assert frames._to_tidy(frame)["unit"].tolist() == ["PC thousands", "PC thousands"]

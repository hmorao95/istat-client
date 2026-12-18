"""This module tests :mod:`istat.frames`: labels and the tidy shape."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For building frames
from wrapkit import sdmx  # For parsing the fixture answers

from istat import frames, parsing  # For the helpers under test
from tests.fakes import DIMS, FLOW, load  # For the dataflow, dims and fixtures


def test_with_labels_without_code_list() -> None:
    """This function checks that a dimension without a code list gets an empty label column."""
    spec = parsing._parse_structure(load("structure_151_874.xml"), parsing._flow(FLOW))
    frame = pd.DataFrame({"key": ["A"], "extra": ["x"], "time_period": ["2026"]})
    out = frames._with_labels(frame, ["extra"], spec)
    assert out.columns.tolist() == ["key", "extra", "extra_label", "time_period"]
    assert out["extra_label"].isna().all()


def test_header_only_answer_is_empty() -> None:
    """This function checks that Istat's csvfilewithlabels answer (a header, no rows) parses as empty."""
    frame, dims = sdmx.typed_frame(
        load("csvfilewithlabels_header_only.csv"), paired=True
    )
    assert frame.empty
    assert dims == [d.lower() for d in DIMS]


def test_tidy_unit_from_unit_meas() -> None:
    """This function checks that UNIT_MEAS and UNIT_MULT fold into the tidy unit."""
    text = load("data_last2.csv").replace(",,,,,,,,,,,,\n", ",,,,,,,,,,,PC,3\n")
    frame, _ = sdmx.typed_frame(text)
    assert frames._to_tidy(frame)["unit"].tolist() == ["PC thousands", "PC thousands"]

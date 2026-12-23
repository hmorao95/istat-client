"""
This module reshapes the typed long frame: dimension labels and the tidy shape.

Pure helpers, no HTTP. Istat's ``format=csvfilewithlabels`` answers with a
header and no rows, so labels are joined from the structure's code lists; the
tidy shape uses Istat's unit attribute ``UNIT_MEAS``. Istat's ``endPeriod``
sends later periods too, so an answer is cut at its end bound here.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

from wrapkit import sdmx  # For the shared SDMX column names and structures
from wrapkit.log import package_logger  # For the package logger

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Sequence  # For the dimension list type hint

    import pandas as pd  # For the frame type hints

# The package logger (the same one the client logs to).
_log = package_logger("istat")

# The columns of the long frame used here.
_KEY = sdmx.KEY
_PERIOD = sdmx.PERIOD
_DATE = sdmx.DATE
_VALUE = sdmx.VALUE
_LABEL = sdmx.LABEL

# Istat's unit attribute (UNIT_MEAS, not SDMX's UNIT_MEASURE).
_UNIT = "unit_meas"

# The tidy shape's compared columns.
_TIDY_VALUES = ("value", "unit")

# The last year a date can hold: as an end bound it means "no end".
_LAST_YEAR = 9999


def _until(
    frame: pd.DataFrame,
    end: str,
    *,
    first_n: int | None = None,
    last_n: int | None = None,
) -> pd.DataFrame:
    """
    This function drops the periods that start after the period ``end`` names.

    With ``last_n``, only each series' latest ``last_n`` remaining
    observations are kept, plus its earliest ``first_n`` if that is given
    too. Rows without a date (a period label nobody recognised) are kept,
    whatever the bound or the counts, and a warning tells how many.

    Args:
        frame (pd.DataFrame): The typed long frame, sorted by key, then date.
        end (str): A period label, such as ``2024``, ``2024-Q2`` or
            ``2024-06-30``.
        first_n (int | None): Observations to keep per series from the first;
            ignored without ``last_n``, when the service has counted them.
        last_n (int | None): Observations to keep per series from the latest.

    Returns:
        pd.DataFrame: The remaining rows.
    """
    dates = frame[_DATE]
    undated = dates.isna()
    if undated.any():
        labels = sorted(frame.loc[undated, _PERIOD].astype(str).unique())
        _log.warning(
            "Kept %d rows whose period could not be compared with end=%s: %s",
            undated.sum(), end, ", ".join(labels[:5]),
        )  # fmt: skip
    keep = ~undated
    if sdmx.parse_period(end).year < _LAST_YEAR:
        keep &= dates < sdmx.period_after(end)
    if last_n is not None:
        series = frame.loc[keep, _KEY]
        groups = series.groupby(series)
        picked = groups.cumcount(ascending=False) < last_n
        if first_n is not None:
            picked |= groups.cumcount() < first_n
        keep &= picked.reindex(frame.index, fill_value=False)
    return frame[keep | undated].reset_index(drop=True)


def _with_labels(
    frame: pd.DataFrame, dims: Sequence[str], spec: sdmx.Structure
) -> pd.DataFrame:
    """
    This function adds each dimension's labels after its code column.

    Istat's ``format=csvfilewithlabels`` answers with a header and no rows,
    so the labels come from the structure's code lists instead.

    Args:
        frame (pd.DataFrame): The typed long frame.
        dims (Sequence[str]): Its dimension columns.
        spec (sdmx.Structure): The dataflow's structure.

    Returns:
        pd.DataFrame: A copy with ``<dimension>_label`` columns.
    """
    out = frame.copy()
    by_id = {d.id.lower(): d for d in spec.dimensions}
    for dim in dims:
        component = by_id.get(dim)
        listing = (
            spec.codelists.get(component.codelist, {})
            if component is not None and component.codelist
            else {}
        )
        out.insert(
            list(out.columns).index(dim) + 1, f"{dim}{_LABEL}", out[dim].map(listing)
        )
    return out


def _to_tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """
    This function reshapes a long frame to the tidy shape, with Istat's unit attribute.

    Args:
        frame (pd.DataFrame): The typed long frame.

    Returns:
        pd.DataFrame: ``date``, the key's dimensions, ``value`` and ``unit``.
    """
    return sdmx.to_tidy(frame, unit=_UNIT)

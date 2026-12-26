"""
This module provides incremental CSV updates: the look-back window and the upsert.

Pure helpers, no HTTP: they read a stored extract, find where a look-back
re-fetch starts and which series the extract holds, check the extract's shape
and merge fetched rows into it.
The update itself is wrapkit's :func:`wrapkit.incremental.update_frame`.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import numbers  # For accepting numpy integers as day counts
from typing import TYPE_CHECKING, Any  # For checker-only imports and untyped kwargs

import pandas as pd  # For reading the stored CSV and its dates
from wrapkit import sdmx  # For the dimension columns of a frame
from wrapkit.incremental import update_frame  # For the shared CSV update
from wrapkit.log import package_logger  # For the package logger

from istat.frames import (
    _DATE,  # For the date column
    _KEY,  # For the series key column
    _LABEL,  # For the label column suffix
    _PERIOD,  # For the period column
    _TIDY_VALUES,  # For the tidy value columns
    _VALUE,  # For the observation value column
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt  # For the look-back start date type
    from collections.abc import Mapping, Sequence  # For the argument type hints
    from pathlib import Path  # For the extract path type hints

# The package logger (the same one the client logs to).
_log = package_logger("istat")

# Days re-fetched before the earliest last stored date on an update; every 365
# count as one calendar year (see _lookback_start).
_LOOKBACK_DAYS = 730


def _lookback_start(path: Path, days: int, *, tidy: bool) -> dt.date | None:
    """
    This function returns where a look-back re-fetch of a stored extract starts.

    Each series' last stored date is found (by ``key`` in the long shape, by
    the dimensions in the tidy one); the earliest of them, less ``days``, is
    the start, so a series that lags the others is re-read too. Dates to come
    (projections) count as today. Every 365 days go back one calendar year:
    Istat leaves out a period that starts before the day asked for, so 730
    days before 2025-01-01 (2 January 2023, as 2024 was a leap year) would
    leave out the year 2023.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        days (int): The look-back in days.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        dt.date | None: The start, or ``None`` when no dates are stored.

    Raises:
        TypeError: If ``days`` is not a whole number.
        ValueError: If ``days`` is negative.
    """
    if isinstance(days, bool) or not isinstance(days, numbers.Integral):
        msg = f"lookback_days must be a whole number of days, got {days!r}."
        raise TypeError(msg)
    if days < 0:
        msg = f"lookback_days must be zero or more, got {days!r}."
        raise ValueError(msg)
    stored = _checked(pd.read_csv(path, dtype=str), path, tidy=tidy)
    series = (
        [c for c in stored.columns if c not in {_DATE, *_TIDY_VALUES}]
        if tidy
        else [_KEY]
    )
    dates = pd.to_datetime(stored[_DATE], format="ISO8601")
    last = dates.groupby([stored[c].fillna("") for c in series]).max().dropna()
    if last.empty:
        return None
    latest = min(last.min(), pd.Timestamp.now().normalize())
    years, rest = divmod(int(days), 365)
    return (latest - pd.DateOffset(years=years, days=rest)).date()


def _stored_series(path: Path, dims: Sequence[str], *, tidy: bool) -> set[str]:
    """
    This function returns the keys of the series a stored extract holds.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        dims (Sequence[str]): The dataflow's dimension columns, in key order.
        tidy (bool): Whether the extract is in the tidy shape, which has no
            ``key`` column: the keys are joined from the dimensions.

    Returns:
        set[str]: Series keys, as in the long shape's ``key`` column.
    """
    # Only an empty cell is missing: "NA" can be a code.
    stored = pd.read_csv(path, dtype=str, keep_default_na=False)
    if tidy:
        parts = stored.reindex(columns=list(dims), fill_value="")
        return set(parts.agg(".".join, axis=1))
    return set(stored[_KEY])


def _with_history(
    window: pd.DataFrame, whole: pd.DataFrame, known: set[str]
) -> pd.DataFrame:
    """
    This function replaces the look-back rows of new series with their full history.

    Args:
        window (pd.DataFrame): The long rows of the look-back window.
        whole (pd.DataFrame): The long rows fetched without a start; it may
            also hold stored series, which are ignored.
        known (set[str]): The keys of the stored series.

    Returns:
        pd.DataFrame: The window's rows and the new series' full history,
        sorted by key, then date.
    """
    if whole.empty:
        return window
    added = whole[~whole[_KEY].isin(known)]
    rest = window[~window[_KEY].isin(added[_KEY])]
    if rest.empty:
        return added.reset_index(drop=True)
    return pd.concat([rest, added]).sort_values(
        [_KEY, _DATE], kind="stable", ignore_index=True
    )


def _apply_update(path: Path, fresh: pd.DataFrame, *, tidy: bool) -> pd.DataFrame:
    """
    This function creates or upserts a CSV extract with wrapkit's ``update_frame``.

    Rows are keyed and sorted by the series key and date (in the tidy shape,
    the dimensions and date) and revised when a value column changed; the
    file is written with the same bytes on every run. A stored file in the
    other shape is refused with this package's message; one with other
    columns otherwise (labels switched on or off, other attributes) raises
    ``wrapkit.incremental.SchemaChangeError``.

    Args:
        path (Path): The CSV to create or update.
        fresh (pd.DataFrame): The fetched observations.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        pd.DataFrame: The rows added or revised (all of ``fresh`` when the
        file is created).
    """
    stored = path.exists() and path.stat().st_size > 0
    if fresh.empty:
        _log.info(
            "%s is already up to date" if stored else "Nothing to write to %s", path
        )
        return fresh
    if stored:
        _checked(pd.read_csv(path, nrows=0, dtype=str), path, tidy=tidy)
    keys, values = _key_value(fresh, tidy=tidy)
    result = update_frame(
        path, fresh, keys, value_cols=values, number_cols=_numeric(values)
    )
    if result.created:
        _log.info("Created %s with %d rows", path, result.rows)
    elif not result.written:
        _log.info("%s is already up to date", path)
    else:
        _log.info(
            "Upserted %d new/revised rows into %s (%d rows total)",
            len(result.changes), path, result.rows,
        )  # fmt: skip
    return result.changes


def _no_wide(kwargs: Mapping[str, Any]) -> None:
    """
    This function refuses the wide shape for incremental updates.

    Args:
        kwargs (Mapping[str, Any]): The :meth:`Istat.data` arguments.

    Raises:
        ValueError: If ``wide`` is set.
    """
    if kwargs.get("wide"):
        msg = "Incremental updates keep the long or tidy shape, not wide=True."
        raise ValueError(msg)


def _key_value(fresh: pd.DataFrame, *, tidy: bool) -> tuple[list[str], list[str]]:
    """
    This function returns the key and compared columns of an extract.

    Args:
        fresh (pd.DataFrame): A freshly fetched frame.
        tidy (bool): Whether it is in the tidy shape.

    Returns:
        tuple[list[str], list[str]]: Key columns and value columns.
    """
    if tidy:
        dims = [c for c in fresh.columns if c not in {_DATE, *_TIDY_VALUES}]
        return [*dims, _DATE], list(_TIDY_VALUES)
    dims = sdmx.dimension_columns(fresh)
    fixed = {_KEY, _PERIOD, _DATE, *dims, *(f"{d}{_LABEL}" for d in dims)}
    return [_KEY, _DATE], [c for c in fresh.columns if c not in fixed]


def _numeric(values: Sequence[str]) -> list[str]:
    """
    This function returns the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: ``obs_value`` or ``value``; attributes stay text.
    """
    return [c for c in values if c in {_VALUE, "value"}]


def _checked(prior: pd.DataFrame, path: str | Path, *, tidy: bool) -> pd.DataFrame:
    """
    This function checks that a stored extract has the shape being updated.

    Args:
        prior (pd.DataFrame): The stored rows.
        path (str | Path): Their file (or a description of them).
        tidy (bool): Whether the update is in the tidy shape.

    Returns:
        pd.DataFrame: ``prior`` unchanged.

    Raises:
        ValueError: If the file is in the other shape.
    """
    column = "value" if tidy else _VALUE
    if column not in prior.columns:
        shape = "tidy" if tidy else "long"
        msg = f"{path} has no {column!r} column; is it a {shape} extract?"
        raise ValueError(msg)
    return prior

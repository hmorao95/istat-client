"""
This module parses dataflow references, series keys and structure messages.

Pure helpers, no HTTP: they parse and check the dataflow references and keys
a caller writes, read Istat's structure messages (the dataflow list with its
English and Italian names, the ``availableconstraint`` structure and the
dataflow's ``LAST_UPDATE`` annotation) and check dimension names and codes
against a structure. The SDMX parsing itself comes from :mod:`wrapkit.sdmx`.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import contextlib  # For days that do not exist
import datetime as dt  # For day bounds
import numbers  # For accepting numpy integers as counts
import re  # For days written in other ways than ISO's
from collections.abc import Mapping, Sequence  # For key and code-list types
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For the dataflow list's frame type
from wrapkit import sdmx  # For the shared SDMX parsers

from istat.exceptions import IstatError  # For the error raised on bad input

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import xml.etree.ElementTree as ET  # For the XML element type hints
    from collections.abc import Iterable  # For the type hint of the codes looked up

__all__ = ["AGENCY", "Availability", "KeySpec", "build_key", "parse_period"]

#: The agency that maintains every IstatData dataflow.
AGENCY = "IT1"

#: What a series key argument accepts: a key string (``M.IT.UNEM_R.Y.1+2..``;
#: empty parts are wildcards, ``+`` joins alternatives), a mapping of
#: dimension ids to a code, a list of codes or ``None`` (wildcard), or
#: ``None`` for every series of the dataflow.
KeySpec = str | Mapping[str, str | Sequence[str] | None] | None

#: The availability of a dataflow (re-exported from :mod:`wrapkit.sdmx`).
Availability = sdmx.Availability

#: Turn an SDMX period label into the first day of the period.
parse_period = sdmx.parse_period

#: Build a series key from dimension values, in key order.
build_key = sdmx.build_key

# The service, as error messages name it.
_SOURCE = "Istat"

# A reference a user writes, for error messages.
_FLOW_EXAMPLE = "151_874 or IT1,151_874"
_KEY_EXAMPLE = "M.IT.UNEM_R.Y.9.Y15-74."

# The longest key built from a list of codes: IIS, which serves IstatData,
# refuses a path segment over 260 characters by default.
_MAX_KEY = 250

# A day with the year first, with or without a time of day, and one with the
# year last.
_YEAR_FIRST = re.compile(
    r"^(\d{4})(?:(\d{2})(\d{2})|[-/.](\d{1,2})[-/.](\d{1,2}))"
    r"(?:[T ]\d{2}:\d{2}[\d:.]*(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_YEAR_LAST = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$")

# Codes named in one message.
_NAMED = 10

# SDMX-ML 2.1 namespaces, for the parts wrapkit does not read.
_NS = {
    "str": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure",
    "com": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common",
}
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
def _flow(flow: str) -> sdmx.FlowRef:
    """
    This function parses and checks a dataflow reference; a bare id belongs to ``IT1``.

    Args:
        flow (str): ``151_874``, ``IT1,151_874`` or ``IT1,151_874,1.0``.

    Returns:
        sdmx.FlowRef: The parts, with the agency.
    """
    return sdmx.parse_flow(flow, default_agency=AGENCY, example=_FLOW_EXAMPLE)


def _flow_ref(ref: sdmx.FlowRef) -> str:
    """
    This function returns the dataflow reference a data or availability query takes.

    Args:
        ref (sdmx.FlowRef): The dataflow.

    Returns:
        str: ``AGENCY,ID`` (the latest version) or ``AGENCY,ID,VERSION``.
    """
    head = f"{ref.agency or AGENCY},{ref.id}"
    return f"{head},{ref.version}" if ref.version else head


def _key(key: str) -> str:
    """
    This function normalises and checks a key string.

    Args:
        key (str): Codes joined by dots; ``all`` (or nothing) for every
            series.

    Returns:
        str: The key without blanks (``all`` for an empty one, or one of
        dots only).
    """
    text = sdmx.key_text(key, example=_KEY_EXAMPLE)
    # Dots alone leave every dimension open. In an address ".." would take the
    # dataflow out of the path; wrapkit before 0.11.5 leaves them as they are.
    return text if text.strip(".") else "all"


def _narrow_key(key: str, new: pd.DataFrame, fetched: pd.DataFrame) -> str:
    """
    This function narrows a key to the codes of the series that are new.

    A dimension in which the new series use every code fetched keeps the
    caller's part; the others get the new series' codes. So a new edition
    turns ``M.IT.UNEM_R.Y.9.Y15-74.`` into
    ``M.IT.UNEM_R.Y.9.Y15-74.2026M12G2``. The result may match stored series
    as well.

    Args:
        key (str): The key that was fetched; ``all`` for every series.
        new (pd.DataFrame): The long rows of the new series.
        fetched (pd.DataFrame): All the long rows fetched.

    Returns:
        str: The narrower key, or ``key`` itself when the codes would make it
        too long for the service.
    """
    dims = sdmx.dimension_columns(fetched)
    parts = key.split(".") if key != "all" else [""] * len(dims)
    if len(parts) != len(dims):
        return key
    for i, dim in enumerate(dims):
        codes = new[dim].dropna().unique()
        if len(codes) < fetched[dim].dropna().nunique():
            parts[i] = "+".join(codes)
    narrow = ".".join(parts)
    return narrow if len(narrow) <= _MAX_KEY else key


# --------------------------------------------------------------------------- #
# Period bounds
# --------------------------------------------------------------------------- #
def _bound(value: str | dt.date | None, name: str) -> str | None:
    """
    This function checks a ``start``/``end`` argument and returns it as Istat takes it.

    Istat's period labels go out as they are (see
    :func:`wrapkit.sdmx.period_bound`). A day may be written in any way that
    has one reading: ``20261101``, ``2026/11/01``, ``13/11/2026`` or a
    timestamp, whose time of day is left out.

    Args:
        value (str | dt.date | None): A period label or a day.
        name (str): The argument name, for the error message.

    Returns:
        str | None: The label, a day in ISO form, or ``None``.

    Raises:
        ValueError: If the text can mean two days, such as ``01/11/2026``, or
            is no period at all.
    """
    if isinstance(value, dt.date) and pd.isna(value):
        value = "NaT"  # pandas' missing date is a date to Python
    text = "" if isinstance(value, dt.date) else str(value).strip().upper()
    readings: list[tuple[str, str, str]] = []
    if m := _YEAR_FIRST.match(text):
        readings = [(m[1], m[2] or m[4], m[3] or m[5])]
    elif m := _YEAR_LAST.match(text):
        readings = [(m[3], m[2], m[1]), (m[3], m[1], m[2])]
    days: set[dt.date] = set()
    for year, month, day in readings:
        with contextlib.suppress(ValueError):  # no such day
            days.add(dt.date(int(year), int(month), int(day)))
    if len(days) > 1:
        both = " or ".join(day.isoformat() for day in sorted(days))
        msg = f"{name}={value!r} can mean {both}; write the one you mean."
        raise ValueError(msg)
    return sdmx.period_bound(days.pop() if days else value, name)


# --------------------------------------------------------------------------- #
# Structure messages
# --------------------------------------------------------------------------- #
def _xml(text: str) -> ET.Element:
    """
    This function parses an SDMX-ML message (see :func:`wrapkit.sdmx.parse_xml`).

    Args:
        text (str): The XML document.

    Returns:
        ET.Element: The root element.
    """
    return sdmx.parse_xml(text, source=_SOURCE, error=IstatError)


def _name_in(element: ET.Element, lang: str) -> str:
    """
    This function returns an element's name in one language, or ``""``.

    Args:
        element (ET.Element): A dataflow, concept or code.
        lang (str): ``en`` or ``it``.

    Returns:
        str: The name.
    """
    for name in element.findall("com:Name", _NS):
        if name.get(_XML_LANG) == lang and name.text:
            return name.text.strip()
    return ""


def _parse_dataflows(text: str) -> pd.DataFrame:
    """
    This function reads the dataflow list, with the English and Italian names.

    Args:
        text (str): A ``dataflow/IT1/all`` structure message (stubs suffice).

    Returns:
        pd.DataFrame: Columns ``[agency, flow, version, name, name_it]``,
        sorted by agency and flow.
    """
    frame = sdmx.parse_dataflows_xml(text, source=_SOURCE, error=IstatError)
    italian = {
        (d.get("agencyID", ""), d.get("id", "")): _name_in(d, "it")
        for d in _xml(text).iter(f"{{{_NS['str']}}}Dataflow")
    }
    frame["name_it"] = [
        italian.get((a, f), "") for a, f in zip(frame["agency"], frame["flow"], strict=True)
    ]  # fmt: skip
    return frame[["agency", "flow", "version", "name", "name_it"]]


def _last_update(root: ET.Element, flow_id: str) -> pd.Timestamp | None:
    """
    This function reads a dataflow's ``LAST_UPDATE`` annotation.

    Istat's content constraints carry no ``validFrom``; the dataflow itself
    says when its data last changed.

    Args:
        root (ET.Element): A structure message holding the dataflow.
        flow_id (str): The dataflow id.

    Returns:
        pd.Timestamp | None: The time (UTC), or ``None`` when not given.
    """
    for flow in root.iter(f"{{{_NS['str']}}}Dataflow"):
        if flow.get("id") != flow_id:
            continue
        for note in flow.findall("com:Annotations/com:Annotation", _NS):
            if note.get("id") == "LAST_UPDATE":
                return _utc(note.findtext("com:AnnotationTitle", "", _NS))
    return None


def _utc(text: str) -> pd.Timestamp | None:
    """
    This function parses a timestamp as UTC.

    Args:
        text (str): Such as ``2026-12-02T09:04:36.729Z``.

    Returns:
        pd.Timestamp | None: The time, or ``None`` when it is not one.
    """
    try:
        stamp = pd.Timestamp(text.strip())
    except ValueError:
        return None
    if pd.isna(stamp):
        return None
    return stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")


def _parse_structure(text: str, ref: sdmx.FlowRef) -> sdmx.Structure:
    """
    This function reads an ``availableconstraint`` answer with its references.

    The answer holds the dataflow, its data structure, the concepts, the
    dimensions' code lists cut to the codes with data and the "actual"
    content constraint. Istat's constraint has no ``validFrom``, so the
    update time comes from the dataflow's ``LAST_UPDATE`` annotation.

    Args:
        text (str): The structure message.
        ref (sdmx.FlowRef): The dataflow asked for.

    Returns:
        sdmx.Structure: The parsed structure.
    """
    spec = sdmx.parse_structure_xml(text, ref, source=_SOURCE, error=IstatError)
    if spec.availability is not None:
        updated = _last_update(_xml(text), ref.id)
        spec = spec._replace(availability=spec.availability._replace(updated=updated))
    return spec


# --------------------------------------------------------------------------- #
# Dimensions, codes and counts
# --------------------------------------------------------------------------- #
def _find_dimension(spec: sdmx.Structure, name: str) -> sdmx.Component:
    """
    This function finds a dimension by id, ignoring case.

    Args:
        spec (sdmx.Structure): The structure.
        name (str): The id.

    Returns:
        sdmx.Component: The dimension.

    Raises:
        ValueError: If there is none.
    """
    wanted = name.strip().upper()
    found = {d.id.upper(): d for d in spec.dimensions}.get(wanted)
    if found is None:
        dims = ", ".join(d.id for d in spec.dimensions)
        msg = f"{spec.flow.id} has no dimension {name!r}; its dimensions are {dims}."
        raise ValueError(msg)
    return found


def _codes_with_data(spec: sdmx.Structure, dim: sdmx.Component) -> dict[str, str]:
    """
    This function returns a dimension's codes with data, and their names.

    The code list Istat sends also holds the parents of the codes with data;
    the constraint names only the codes with data themselves.

    Args:
        spec (sdmx.Structure): The structure.
        dim (sdmx.Component): One of its dimensions.

    Returns:
        dict[str, str]: Code to name, in the list's order; the whole list
        when the constraint does not name the dimension.
    """
    listing = spec.codelists.get(dim.codelist, {}) if dim.codelist else {}
    named = spec.availability.codes.get(dim.id) if spec.availability else None
    if named is None:
        return dict(listing)
    with_data = set(named)
    return {code: name for code, name in listing.items() if code in with_data}


def _unlisted(
    spec: sdmx.Structure,
    codes: Mapping[str, Iterable[str]],
    *,
    with_data: bool = False,
) -> set[tuple[str, str]]:
    """
    This function returns the codes that a structure does not list.

    A release can add codes, such as an edition, so these are the codes that
    a structure read before it lacks. A code that differs from a listed one
    only in its case is no such code.

    Args:
        spec (sdmx.Structure): The structure.
        codes (Mapping[str, Iterable[str]]): Dimension id, in lower case, to
            codes. A dimension without a code list is passed over.
        with_data (bool): Return the codes listed without data as well.

    Returns:
        set[tuple[str, str]]: Dimension id and code of each.
    """
    found: set[tuple[str, str]] = set()
    for dim in spec.dimensions:
        listing = spec.codelists.get(dim.codelist) if dim.codelist else None
        if listing:
            if with_data:
                listing = _codes_with_data(spec, dim)
            known = {"", *(code.lower() for code in listing)}
            asked = codes.get(dim.id.lower(), ())
            found |= {(dim.id, code) for code in asked if code.lower() not in known}
    return found


def _quoted(codes: Sequence[str]) -> str:
    """
    This function lists codes for a message.

    Args:
        codes (Sequence[str]): The codes.

    Returns:
        str: The first of them in quotes, and how many more there are.
    """
    names = ", ".join(map(repr, codes[:_NAMED]))
    more = len(codes) - _NAMED
    return f"{names} and {more} more" if more > 0 else names


def _check_codes(spec: sdmx.Structure, key: str) -> None:
    """
    This function checks every code of a key against its dimension's codes with data.

    Istat also lists codes without data (a parent in a hierarchy). They are
    refused like unknown ones: the answer would lack their series without a
    word.

    Args:
        spec (sdmx.Structure): The structure.
        key (str): The key, one part per dimension.

    Raises:
        ValueError: If codes have no data in their dimension. The message
            names all of a dimension's, says which of them Istat lists all
            the same and has a hint when only the case differs.
    """
    for dim, part in zip(spec.dimensions, key.split("."), strict=True):
        listing = spec.codelists.get(dim.codelist) if dim.codelist else None
        if not listing:
            continue
        with_data = _codes_with_data(spec, dim)
        asked = dict.fromkeys(filter(None, part.split("+")))
        wrong = [code for code in asked if code not in with_data]
        if not wrong:
            continue
        lower = {code.lower() for code in wrong}
        close = [code for code in with_data if code.lower() in lower]
        empty = [code for code in wrong if code in listing]
        what = "is not a code" if len(wrong) == 1 else "are not codes"
        msg = f"{_quoted(wrong)} {what} with data in {spec.flow.id}'s {dim.id}."
        if empty:
            msg += f" Istat lists {_quoted(empty)} without data."
        if close:
            msg += f" Did you mean {_quoted(close)}?"
        msg += (
            f" See codes({spec.flow.id!r}, {dim.id!r}). "
            "A key given as text is not checked."
        )
        raise ValueError(msg)


def _count(value: int | None, name: str) -> str | None:
    """
    This function checks an observation count.

    Args:
        value (int | None): The count.
        name (str): The argument name.

    Returns:
        str | None: The count as text, or ``None``.

    Raises:
        ValueError: If the count is not a positive whole number.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, numbers.Integral) or value < 1:
        msg = f"{name} must be a positive whole number, got {value!r}."
        raise ValueError(msg)
    return str(int(value))

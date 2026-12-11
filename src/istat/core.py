"""
Client and helpers for the Istat SDMX web service (IstatData).

Istat, the Italian National Institute of Statistics, publishes its
statistics (prices, labour, national accounts, population, agriculture,
industry and some 5,000 other dataflows) through IstatData
(``https://esploradati.istat.it``). Its web service,
``https://esploradati.istat.it/SDMXWS/rest``, speaks SDMX 2.1 REST: data are
grouped in dataflows of the agency ``IT1`` (``151_874`` is the monthly
unemployment rate), each series is addressed by a dot-separated key with one
code per dimension of the dataflow's data structure
(``M.IT.UNEM_R.Y.9.Y15-74.2026M12G2``), and structure queries describe the
dimensions and their code lists. No key is needed.

This module hides that behind a small, typed client. :class:`Istat`:

  * lists and searches the dataflows by their English or Italian name
    (:meth:`~Istat.dataflows`), a dataflow's dimensions
    (:meth:`~Istat.dimensions`) and the codes of a dimension that have data
    (:meth:`~Istat.codes`), optionally within a partial key,
  * builds series keys from a mapping of dimension values
    (:meth:`~Istat.build_key`), checking every code,
  * fetches data into a typed long DataFrame, one row per series and
    observation (:meth:`~Istat.data`), or a wide one (``wide=True``), or the
    tidy long shape shared with the other wrappers (``tidy=True``),
  * tells when a dataflow was last updated (:meth:`~Istat.last_updated`) and
    what it holds (:meth:`~Istat.availability`),
  * writes CSV/Excel/Parquet/JSON and keeps a CSV current by re-fetching a
    look-back window and upserting (:meth:`~Istat.update_csv`),
  * keeps well inside Istat's limit of 5 queries a minute per address (an
    address that sends more is blocked for one or two days) and stores
    nothing on disk unless you export it.

The SDMX parsing (structure messages, availability, SDMX-CSV, the wide and
tidy reshapes) comes from :mod:`wrapkit.sdmx`.

Data source (no API key needed):
    https://esploradati.istat.it/databrowser/

Example:
    >>> from istat import Istat
    >>> istat = Istat()
    >>> istat.dataflows(search="disoccupazione")
    >>> istat.data("151_874", "M.IT.UNEM_R.Y.9.Y15-74.", start="2025")
    >>> istat.last_updated("151_874")

Command line:
    istat dataflows --search "unemployment rate"
    istat data 151_874 M.IT.UNEM_R.Y.9.Y15-74. --last-n 3 --tidy
"""

from __future__ import annotations

import numbers  # Accepts numpy integers where ints are.
from collections.abc import Mapping, Sequence  # Keys and code lists.
from pathlib import Path  # Cross-platform paths for the outputs.
from typing import TYPE_CHECKING, Any, Literal, overload

import pandas as pd  # The tabular data type returned throughout.
import requests  # HTTP client for the Istat web service.

# Shared plumbing of the wrappers (logging, retries, frames, CLI, SDMX).
from wrapkit import sdmx
from wrapkit.cli import as_text, resolve_out, run, set_parse_fns
from wrapkit.frames import as_polars as _to_polars
from wrapkit.http import (
    RateLimit,
    RateLimitError,
    RetryPolicy,
    Throttle,
    get_with_retries,
    user_agent,
)
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import configure_logging, loggable, package_logger

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt
    import xml.etree.ElementTree as ET

    import polars as pl
    from wrapkit.io import FrameFormat

# Only the public surface is exported; helpers and the CLI facade stay private.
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
    "build_key",
    "main",
    "parse_period",
]

# Package name, also the logger name.
_PACKAGE = "istat"

# Distribution name, for the polars install hint.
_DIST = "istat-client"

#: Root of the Istat SDMX REST web service (IstatData).
BASE_URL = "https://esploradati.istat.it/SDMXWS/rest"

#: The agency that maintains every IstatData dataflow.
AGENCY = "IT1"

# Where Istat states its limit.
_LIMITS_PAGE = "https://www.istat.it/en/classifications-and-tools/sdmx-web-services"

#: The request limit this client keeps to. Istat allows 5 queries a minute
#: per address and blocks an address that sends more for one to two days;
#: the client sends at most 4 a minute (one every 15 s) for a margin, and
#: counts every request, structure queries and retries included. Every
#: client in the process shares it.
RATE_LIMIT = RateLimit(
    per_minute=4,
    source=(
        f"{_LIMITS_PAGE}: 5 queries a minute per IP, beyond which access is "
        "blocked for 1-2 days (read 2026-12-11); 4 a minute kept for a margin"
    ),
)

# Throttle key: every client in the process shares one request budget.
_THROTTLE_KEY = "esploradati.istat.it"

# Browser-like User-Agent naming this project.
_USER_AGENT = user_agent(
    "istat-client", "0.1", "https://github.com/hmorao95/istat-client"
)

# SDMX-CSV 1.0, asked for by content negotiation: Istat answers
# format=csvfilewithlabels with a header and no rows (seen 2026-12-11).
_CSV = "application/vnd.sdmx.data+csv;version=1.0.0"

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

# Days re-fetched before the earliest last stored date on an update.
_LOOKBACK_DAYS = 730

# The body of a 404 that means "the query matched nothing".
_NO_RECORDS = "NoRecordsFound"

# The service, as error messages name it.
_SOURCE = "Istat"

# A reference a user writes, for error messages.
_FLOW_EXAMPLE = "151_874 or IT1,151_874"
_KEY_EXAMPLE = "M.IT.UNEM_R.Y.9.Y15-74."

# Columns the CLI prints for the long shape, when present.
_MAIN_COLUMNS = (_KEY, _PERIOD, _VALUE, "obs_status", _UNIT, "unit_mult")

# SDMX-ML 2.1 namespaces, for the parts wrapkit does not read.
_NS = {
    "str": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure",
    "com": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common",
}
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

# The end of a structure message: ``</message:Structure>``.
_STRUCTURE_END = b":Structure>"

# Bytes read at a time from an answer.
_CHUNK = 1 << 16

# Statuses a bot challenge or an address block may come with.
_BLOCK_STATUSES = frozenset({403, 429, 503})

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_istat_cli_handler"


class IstatError(RuntimeError):
    """The Istat service answered with an error."""


class BotChallengeError(IstatError):
    """
    The service answered with a bot challenge or a block page, not data.

    The client never tries to pass one: the request was refused, and
    repeating it from the same address will likely be refused too.
    """


# --------------------------------------------------------------------------- #
# Dataflows and keys
# --------------------------------------------------------------------------- #
def _flow(flow: str) -> sdmx.FlowRef:
    """
    Parse and check a dataflow reference; a bare id belongs to ``IT1``.

    Args:
        flow (str): ``151_874``, ``IT1,151_874`` or ``IT1,151_874,1.0``.

    Returns:
        sdmx.FlowRef: The parts, with the agency.
    """
    return sdmx.parse_flow(flow, default_agency=AGENCY, example=_FLOW_EXAMPLE)


def _flow_ref(ref: sdmx.FlowRef) -> str:
    """
    Return the dataflow reference a data or availability query takes.

    Args:
        ref (sdmx.FlowRef): The dataflow.

    Returns:
        str: ``AGENCY,ID`` (the latest version) or ``AGENCY,ID,VERSION``.
    """
    head = f"{ref.agency or AGENCY},{ref.id}"
    return f"{head},{ref.version}" if ref.version else head


def _key(key: str) -> str:
    """
    Normalise and check a key string.

    Args:
        key (str): Codes joined by dots; ``all`` (or nothing) for every
            series.

    Returns:
        str: The key without blanks (``all`` for an empty one).
    """
    return sdmx.key_text(key, example=_KEY_EXAMPLE)


# --------------------------------------------------------------------------- #
# Structure messages
# --------------------------------------------------------------------------- #
def _xml(text: str) -> ET.Element:
    """
    Parse an SDMX-ML message (see :func:`wrapkit.sdmx.parse_xml`).

    Args:
        text (str): The XML document.

    Returns:
        ET.Element: The root element.
    """
    return sdmx.parse_xml(text, source=_SOURCE, error=IstatError)


def _name_in(element: ET.Element, lang: str) -> str:
    """
    Return an element's name in one language, or ``""``.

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
    Read the dataflow list, with the English and Italian names.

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
    Read a dataflow's ``LAST_UPDATE`` annotation.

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
    Parse a timestamp as UTC.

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
    Read an ``availableconstraint`` answer with its references.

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
# Answers
# --------------------------------------------------------------------------- #
def _read(resp: requests.Response, end: bytes | None) -> bytes:
    """
    Read a streamed answer's body.

    Istat sometimes sends a whole structure message and then leaves the
    connection open without ending the chunked body, so reading to the end
    would wait for the timeout and fail. With ``end``, reading stops at the
    message's closing tag, so whatever the connection does after it does not
    matter. A connection that fails before the body is complete raises the
    ``requests`` error (``ConnectionError``, ``ChunkedEncodingError``).

    Args:
        resp (requests.Response): A streamed answer.
        end (bytes | None): The closing tag of a complete body, or ``None``
            to read to the end.

    Returns:
        bytes: The body.
    """
    body = bytearray()
    try:
        for chunk in resp.iter_content(_CHUNK):
            body += chunk
            if end is not None and bytes(body[-64:]).rstrip().endswith(end):
                break
    finally:
        resp.close()
    return bytes(body)


def _is_challenge(resp: requests.Response, body: bytes) -> bool:
    """
    Tell whether an answer is a bot challenge or a block page.

    Args:
        resp (requests.Response): The answer.
        body (bytes): Its body.

    Returns:
        bool: True for a Cloudflare-style challenge header, or an HTML page
        that mentions a captcha or challenge on a 403, 429 or 503.
    """
    if resp.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    if resp.status_code not in _BLOCK_STATUSES:
        return False
    head = body[:4000].decode("utf-8", errors="replace").lower()
    return "<html" in head and any(w in head for w in ("captcha", "challenge"))


def _error_text(resp: requests.Response, body: bytes) -> str:
    """
    Extract a short error message from an Istat error answer.

    The service answers errors in plain text (``NoRecordsFound``, ``Not
    enough key values in query, expecting 7 got 3``).

    Args:
        resp (requests.Response): The failed answer.
        body (bytes): Its body.

    Returns:
        str: The message.
    """
    text = body.decode("utf-8-sig", errors="replace").strip()
    return text[:300] or resp.reason or "no details"


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class Istat:
    """
    Client for the Istat SDMX web service (IstatData).

    One instance lists dataflows, describes their dimensions and codes, builds
    series keys and pulls data into typed DataFrames. Network access and
    retries are handled internally; every call goes to the service and no
    answer is stored on disk. No API key is needed.

    Istat allows 5 queries a minute per address and blocks an address that
    sends more for one to two days. The client counts every request,
    structure queries included, and sends at most one every 15 seconds.

    Args:
        timeout (float): Seconds to wait for the service to start or continue
            an answer. Istat is slow: the dataflow list takes about a minute.
        requests_per_second (float | None): Rate of network requests.
            ``None`` or ``0`` means :data:`RATE_LIMIT`, one every 15 s; a
            slower rate is allowed, a faster one raises
            :class:`RateLimitError`. Every client in the process shares one
            budget.
        max_retries (int): Retries after a 502, 503 or 504 answer or a
            dropped connection, with exponential back-off (each retry also
            waits its turn under the limit). A 429 is never retried.
        session (requests.Session | None): Optional pre-configured session.
    """

    def __init__(
        self,
        timeout: float = 300.0,
        requests_per_second: float | None = None,
        max_retries: int = 1,
        session: requests.Session | None = None,
    ) -> None:
        """
        Initialise the client; performs no network access.

        Args:
            timeout (float): Seconds to wait for an answer to start or go on.
            requests_per_second (float | None): Rate of network requests;
                ``None`` or ``0`` for :data:`RATE_LIMIT`. A faster rate raises
                :class:`RateLimitError` (from the throttle).
            max_retries (int): Retries for 502/503/504 and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        self.timeout = timeout
        # A 429 or a block is not healed by retrying; a 500 from a heavy query
        # is not either, and each retry spends one of the 5 queries a minute.
        self._policy = RetryPolicy(
            max_retries=max_retries, statuses=frozenset({502, 503, 504})
        )
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = _USER_AGENT
        self.session = session
        self._throttle = Throttle(
            requests_per_second, _log, limit=RATE_LIMIT, key=_THROTTLE_KEY
        )
        # Per-client, in-memory memos of the dataflow list and structure
        # messages (reference metadata); nothing is written to disk.
        self._flows: pd.DataFrame | None = None
        self._structures: dict[tuple[str, str], sdmx.Structure] = {}

    def __repr__(self) -> str:
        """
        Describe the client.

        Returns:
            str: ``Istat(timeout=...)``.
        """
        return f"Istat(timeout={self.timeout!r})"

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _request(
        self,
        path: str,
        params: Sequence[tuple[str, str]] = (),
        *,
        accept: str | None = None,
        missing_ok: bool = False,
    ) -> str:
        """
        Perform one GET below :data:`BASE_URL` and return the body as text.

        Waits its turn under :data:`RATE_LIMIT`, calls the service (retrying
        502/503/504 answers and dropped connections), reads the body (see
        :func:`_read`) and turns an HTTP error into a short message. Nothing
        is stored on disk.

        Args:
            path (str): Path below the base URL, e.g. ``"dataflow/IT1/all"``.
            params (Sequence[tuple[str, str]]): Query parameters.
            accept (str | None): The ``Accept`` header: a data format, or
                ``None`` for a structure message (SDMX-ML).
            missing_ok (bool): Answer ``""`` when the service says no data
                matched (a 404 ``NoRecordsFound``), instead of raising.

        Returns:
            str: The body.

        Raises:
            BotChallengeError: If the answer is a bot challenge or block page.
            IstatError: If the service answers with an HTTP error.
        """
        url = f"{BASE_URL}/{path}"
        _log.debug("GET %s %s", path, loggable(params, ()))
        resp = get_with_retries(
            self.session,
            url,
            policy=self._policy,
            throttle=self._throttle,
            logger=_log,
            label=path,
            params=list(params),
            headers={"Accept": accept} if accept else None,
            timeout=(30.0, self.timeout),
            stream=True,
        )
        ok = resp.status_code < 400  # ruff: ignore[magic-value-comparison] - HTTP error statuses
        body = _read(resp, _STRUCTURE_END if ok and accept is None else None)
        if _is_challenge(resp, body):
            msg = (
                f"Istat answered {path} with a bot challenge or block page "
                f"(HTTP {resp.status_code}). This client does not try to pass "
                "it. Istat blocks an address that sends more than 5 queries a "
                "minute for one to two days; try later, or download the data "
                "from https://esploradati.istat.it/databrowser/."
            )
            raise BotChallengeError(msg)
        if not ok:
            detail = _error_text(resp, body)
            not_found = resp.status_code == 404  # ruff: ignore[magic-value-comparison] - HTTP 404
            if missing_ok and not_found and detail.startswith(_NO_RECORDS):
                _log.debug("No records for %s", path)
                return ""
            msg = f"Istat API error (HTTP {resp.status_code}) for {path}: {detail}"
            if resp.status_code in {403, 429}:
                msg += (
                    ". Istat allows 5 queries a minute per address and blocks "
                    "an address that sends more for one to two days; wait "
                    "before trying again."
                )
            raise IstatError(msg)
        return body.decode("utf-8-sig", errors="replace")

    # ------------------------------------------------------------------ #
    # Browsing
    # ------------------------------------------------------------------ #
    def dataflows(self, search: str | None = None) -> pd.DataFrame:
        """
        List the dataflows of IstatData.

        The list (about 5,000 dataflows, a 2.3 MB answer that takes about a
        minute) is fetched once per client.

        Args:
            search (str | None): Keep the dataflows whose id, English name or
                Italian name contains this text, ignoring case.

        Returns:
            pd.DataFrame: Columns ``[agency, flow, version, name, name_it]``.
        """
        if self._flows is None:
            text = self._request(
                f"dataflow/{AGENCY}/all/latest", [("detail", "allstubs")]
            )
            self._flows = _parse_dataflows(text)
        flows = self._flows
        if search:
            needle = search.strip().lower()
            haystack = flows["flow"] + " " + flows["name"] + " " + flows["name_it"]
            flows = flows[
                haystack.str.lower().str.contains(needle, regex=False).to_numpy()
            ]
        return flows.reset_index(drop=True)

    def _structure(self, flow: str | sdmx.FlowRef, key: str = "all") -> sdmx.Structure:
        """
        Fetch (once per client) a dataflow's structure, cut to what has data.

        One ``availableconstraint`` request brings the data structure, the
        concept names, the dimensions' code lists (only the codes with data,
        within ``key``) and the "actual" content constraint. Istat's full
        structure (``references=all``) is far larger: over 10 MB for the
        unemployment rate, mostly the municipality code list.

        Args:
            flow (str | sdmx.FlowRef): The dataflow.
            key (str): A partial key the codes must match, ``all`` for none.

        Returns:
            sdmx.Structure: The parsed structure.
        """
        ref = flow if isinstance(flow, sdmx.FlowRef) else _flow(flow)
        memo = (_flow_ref(ref), key)
        if memo not in self._structures:
            text = self._request(
                f"availableconstraint/{_flow_ref(ref)}/{key}/all/all",
                [("mode", "available"), ("references", "all")],
            )
            self._structures[memo] = _parse_structure(text, ref)
        return self._structures[memo]

    def dimensions(self, flow: str) -> pd.DataFrame:
        """
        Describe a dataflow's key: its dimensions in order.

        Args:
            flow (str): The dataflow, ``151_874`` or ``IT1,151_874``.

        Returns:
            pd.DataFrame: Columns ``[position, dimension, name, codelist,
            codes]``: the dimension id, its concept name, its code list and
            the number of its codes that have data in this dataflow.
        """
        spec = self._structure(flow)
        return pd.DataFrame(
            [
                {
                    "position": d.position,
                    "dimension": d.id,
                    "name": sdmx.concept_name(spec, d),
                    "codelist": d.codelist[1] if d.codelist else None,
                    "codes": len(spec.codelists.get(d.codelist, {})) if d.codelist else 0,
                }
                for d in spec.dimensions
            ],
            columns=["position", "dimension", "name", "codelist", "codes"],
        )  # fmt: skip

    def codes(
        self,
        flow: str,
        dimension: str,
        search: str | None = None,
        key: str | None = None,
    ) -> pd.DataFrame:
        """
        List the codes of a dimension that have data.

        Istat's code lists are shared and can be huge (every Italian
        municipality); the service cuts them to the codes with data in this
        dataflow, or within a partial ``key``.

        Args:
            flow (str): The dataflow.
            dimension (str): A dimension id, ignoring case.
            search (str | None): Keep the codes whose code or name contains
                this text, ignoring case.
            key (str | None): A partial key (``M.IT...``): list the codes
                that have data together with these codes. One more request
                per key.

        An unknown dimension raises ``ValueError``.

        Returns:
            pd.DataFrame: Columns ``[code, name]``.
        """
        spec = self._structure(flow, _key(key) if key else "all")
        found = _find_dimension(spec, dimension)
        listing = spec.codelists.get(found.codelist, {}) if found.codelist else {}
        frame = pd.DataFrame(list(listing.items()), columns=["code", "name"])
        avail = spec.availability.codes.get(found.id) if spec.availability else None
        if avail is not None:
            frame = frame[frame["code"].isin(avail).to_numpy()]
        if search:
            needle = search.strip().lower()
            text = frame["code"].str.lower() + " " + frame["name"].str.lower()
            frame = frame[text.str.contains(needle, regex=False).to_numpy()]
        return frame.reset_index(drop=True)

    def build_key(self, flow: str, values: Mapping[str, Any] | None = None) -> str:
        """
        Build a series key for a dataflow from dimension values.

        Reads the dimension order from the dataflow's structure (one request,
        then remembered) and checks every code against the codes with data;
        see :func:`build_key`.

        Args:
            flow (str): The dataflow.
            values (Mapping[str, Any] | None): Dimension id (any case) to a
                code, ``+``-joined codes, a list of codes or ``None``; missing
                dimensions are wildcards.

        Returns:
            str: The key, such as ``M.IT.UNEM_R.Y.1+2..``.
        """
        spec = self._structure(flow)
        key = build_key([d.id for d in spec.dimensions], values or {})
        _check_codes(spec, key)
        return key

    # ------------------------------------------------------------------ #
    # Availability
    # ------------------------------------------------------------------ #
    def availability(self, flow: str, key: str | None = None) -> sdmx.Availability:
        """
        Ask what a dataflow (or a partial key of it) holds.

        This is the structure request (remembered per client): the codes
        with data per dimension, the first and last period, the observation
        count and, from the dataflow, the last update time.

        Args:
            flow (str): The dataflow.
            key (str | None): A partial key to narrow the answer.

        Returns:
            sdmx.Availability: Update time (UTC), observation count, first and
            last period, and the codes with data per dimension.

        Raises:
            IstatError: If Istat sends no availability for the dataflow.
        """
        ref = _flow(flow)
        spec = self._structure(ref, _key(key) if key else "all")
        if spec.availability is None:
            msg = f"Istat sent no availability for {ref.text()}."
            raise IstatError(msg)
        return spec.availability

    def last_updated(self, flow: str) -> pd.Timestamp | None:
        """
        Return when a dataflow's data last changed.

        One small request (the dataflow alone, a few kilobytes), never
        remembered: compare it with the time of your last download and skip
        the download when nothing changed.

        Args:
            flow (str): The dataflow.

        Returns:
            pd.Timestamp | None: The update time (UTC), or ``None`` when Istat
            gives none.
        """
        ref = _flow(flow)
        text = self._request(
            f"dataflow/{ref.agency}/{ref.id}/{ref.version or 'latest'}"
        )
        return _last_update(_xml(text), ref.id)

    # ------------------------------------------------------------------ #
    # Data
    # ------------------------------------------------------------------ #
    def _target(self, flow: str, key: KeySpec) -> tuple[sdmx.FlowRef, str]:
        """
        Resolve a dataflow and a key argument.

        The structure is fetched only for a mapping of dimension values.

        Args:
            flow (str): The dataflow.
            key (KeySpec): A key string, a mapping or ``None``.

        Returns:
            tuple[sdmx.FlowRef, str]: The dataflow and the key.
        """
        ref = _flow(flow)
        if isinstance(key, Mapping):
            return ref, self.build_key(flow, key)
        return ref, _key(key) if key is not None else "all"

    def _fetch_long(
        self,
        flow: str,
        key: KeySpec = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        first_n: int | None = None,
        last_n: int | None = None,
        labels: bool = False,
    ) -> pd.DataFrame:
        """
        Run one data query and return the typed long frame.

        Args:
            flow (str): The dataflow.
            key (KeySpec): The series key.
            start (str | dt.date | None): Inclusive first period.
            end (str | dt.date | None): Inclusive last period.
            first_n (int | None): At most this many observations per series,
                from the first.
            last_n (int | None): At most this many observations per series,
                from the latest.
            labels (bool): Add each dimension's labels (from the structure).

        Returns:
            pd.DataFrame: The rows.

        Raises:
            ValueError: For a bad bound, a start after the end or a bad count.
        """
        lo = sdmx.period_bound(start, "start")
        hi = sdmx.period_bound(end, "end")
        # The end covers its whole period: 2024-07 to 2024 is a valid range.
        if lo and hi and parse_period(lo) >= sdmx.period_after(hi):
            msg = f"start={start!r} is after end={end!r}."
            raise ValueError(msg)
        firsts, lasts = _count(first_n, "first_n"), _count(last_n, "last_n")
        ref, text_key = self._target(flow, key)
        params = [
            (name, value)
            for name, value in (
                ("startPeriod", lo),
                ("endPeriod", hi),
                ("firstNObservations", firsts),
                ("lastNObservations", lasts),
            )
            if value is not None
        ]
        body = self._request(
            f"data/{_flow_ref(ref)}/{text_key}", params, accept=_CSV, missing_ok=True
        )
        frame, dims = sdmx.typed_frame(body, source=_SOURCE, error=IstatError)
        if labels and not frame.empty:
            frame = _with_labels(frame, dims, self._structure(ref))
        _log.info("%s/%s: fetched %d rows", ref.id, text_key, len(frame))
        return frame

    @overload
    def data(
        self,
        flow: str,
        key: KeySpec = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        first_n: int | None = ...,
        last_n: int | None = ...,
        labels: bool = ...,
        wide: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def data(
        self,
        flow: str,
        key: KeySpec = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        first_n: int | None = ...,
        last_n: int | None = ...,
        labels: bool = ...,
        wide: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def data(
        self,
        flow: str,
        key: KeySpec = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        first_n: int | None = None,
        last_n: int | None = None,
        labels: bool = False,
        wide: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch data of a dataflow into a DataFrame.

        The default (long) frame has one row per series and observation:
        ``key`` (the dimension codes joined by dots,
        ``M.IT.UNEM_R.Y.9.Y15-74.2026M12G2``), each dimension's code
        (``freq``, ``ref_area``, ...), the raw ``time_period`` label,
        ``date`` (the first day of the period), ``obs_value`` (float) and
        each attribute (``obs_status``, ``unit_meas``, ``unit_mult``,
        ``note_*``, ...), all as text under Istat's ids in lower case. Rows
        are sorted by key, then date.

        ``wide=True`` pivots to ``date`` plus one column per series key;
        ``tidy=True`` returns the long shape shared with the other wrappers:
        ``date``, the key's dimensions, ``value`` and ``unit``
        (``UNIT_MEAS`` with ``UNIT_MULT`` folded in).

        A query that matches nothing returns an empty frame. Both period
        bounds are inclusive; a coarser label covers its whole period
        (``end="2024"`` includes 2024-Q4 and 2024-12).

        Each call is one request, counted against Istat's 5 a minute;
        ``labels=True`` or a mapping key adds one structure request the first
        time a client sees the dataflow.

        Args:
            flow (str): The dataflow: ``151_874`` (agency ``IT1``),
                ``IT1,151_874`` or ``IT1,151_874,1.0`` (a pinned version).
            key (KeySpec): A key string (``M.IT.UNEM_R.Y.1+2.Y15-74.``; empty
                parts are wildcards, ``+`` joins alternatives), a mapping of
                dimension values (``{"sex": ["1", "2"], "age": "Y15-74"}``,
                checked against the codes with data) or ``None`` for every
                series of the dataflow.
            start (str | dt.date | None): Inclusive first period.
            end (str | dt.date | None): Inclusive last period.
            first_n (int | None): At most this many observations per series,
                counting from the first.
            last_n (int | None): At most this many observations per series,
                counting back from the latest.
            labels (bool): Add a ``<dimension>_label`` column (English) after
                each dimension; costs the structure request.
            wide (bool): Return one column per series.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame (needs the ``polars``
                extra).

        A bad argument raises ``ValueError``; an error answer from the service
        raises :class:`IstatError`.

        Returns:
            pd.DataFrame | pl.DataFrame: The observations.

        Raises:
            ValueError: If both ``wide`` and ``tidy`` are asked for.
        """
        if wide and tidy:
            msg = "Pick one of wide=True and tidy=True."
            raise ValueError(msg)
        frame = self._fetch_long(
            flow, key, start, end, first_n=first_n, last_n=last_n, labels=labels
        )
        if tidy:
            frame = _to_tidy(frame)
        elif wide:
            frame = sdmx.to_wide(frame)
        return _to_polars(frame, _DIST) if as_polars else frame

    def _fetch(
        self, flow: str, key: KeySpec, kwargs: Mapping[str, Any]
    ) -> pd.DataFrame:
        """
        Run :meth:`data` for a pandas result, ignoring ``as_polars``.

        Args:
            flow (str): The dataflow.
            key (KeySpec): The key.
            kwargs (Mapping[str, Any]): Further :meth:`data` arguments.

        Returns:
            pd.DataFrame: The rows.
        """
        options = {k: v for k, v in kwargs.items() if k != "as_polars"}
        return self.data(flow, key, **options, as_polars=False)

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #
    def _write(
        self,
        path: str | Path,
        fmt: FrameFormat,
        flow: str,
        key: KeySpec,
        kwargs: Mapping[str, Any],
    ) -> Path:
        """
        Fetch with :meth:`data` and write the result.

        Args:
            path (str | Path): Destination.
            fmt (FrameFormat): Output format.
            flow (str): The dataflow.
            key (KeySpec): The key.
            kwargs (Mapping[str, Any]): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        frame = self._fetch(flow, key, kwargs)
        written = write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), written)
        return written

    def to_csv(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`data` and write a CSV.

        Args:
            path (str | Path): Destination ``.csv`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "csv", flow, key, kwargs)

    def to_excel(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`data` and write an Excel workbook (sheet ``data``).

        Args:
            path (str | Path): Destination ``.xlsx`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "excel", flow, key, kwargs)

    def to_parquet(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`data` and write a Parquet file.

        Args:
            path (str | Path): Destination ``.parquet`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "parquet", flow, key, kwargs)

    def to_json(
        self, path: str | Path, flow: str, key: KeySpec = None, **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`data` and write JSON records (ISO dates).

        Args:
            path (str | Path): Destination ``.json`` path.
            flow (str): The dataflow.
            key (KeySpec): The key.
            **kwargs (Any): Further :meth:`data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "json", flow, key, kwargs)

    # ------------------------------------------------------------------ #
    # Incremental update
    # ------------------------------------------------------------------ #
    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        flow: str,
        key: KeySpec = None,
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Fetch only the observations missing from an already-extracted set.

        The file-free building block behind :meth:`update_csv`: it fetches with
        :meth:`data` and returns the rows whose key (series key and date; in
        the tidy shape the dimensions and date) is not in ``existing``, plus,
        with ``include_revisions``, rows whose values have since changed. Pass
        ``start`` to limit the fetch.

        Args:
            existing (pd.DataFrame | str | Path): The prior extract (long or
                tidy), or a path to its CSV (a missing file counts as empty).
            flow (str): The dataflow.
            key (KeySpec): The key.
            include_revisions (bool): Also return revised rows.
            **kwargs (Any): Further :meth:`data` arguments (``start``,
                ``tidy``, ...); not ``wide``.

        Returns:
            pd.DataFrame: The new (and revised) rows.
        """
        tidy = bool(kwargs.get("tidy"))
        _no_wide(kwargs)
        fresh = self._fetch(flow, key, kwargs)
        if fresh.empty:
            return fresh
        keys, values = _key_value(fresh, tidy=tidy)
        prior = read_existing(existing, fresh, _numeric(values))
        if len(prior.columns):  # an empty DataFrame() means nothing stored yet
            source = (
                "The existing extract"
                if isinstance(existing, pd.DataFrame)
                else existing
            )
            _checked(prior, source, tidy=tidy)
        new = select_new(
            fresh, prior, keys, values, include_revisions=include_revisions
        )
        _log.info("%s: %d new/revised rows versus the existing extract", flow, len(new))
        return new

    def update_csv(
        self,
        path: str | Path,
        flow: str,
        key: KeySpec = None,
        *,
        lookback_days: int = _LOOKBACK_DAYS,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Incrementally update a CSV with new and revised observations.

        On the first run the full extract is written. Later runs re-fetch a
        look-back window: from ``lookback_days`` (730 by default) before the
        earliest of the series' last stored dates. The rows are upserted on
        the key (series key and date; in the tidy shape the dimensions and
        date): new rows are appended, changed values overwrite stale ones,
        and stored history is kept. An unchanged file is left untouched. An
        explicit ``start`` replaces the look-back. Use the same key and
        filters on every run.

        Each run is one request. To save it when nothing changed, check
        :meth:`last_updated` first.

        Args:
            path (str | Path): CSV to create or update in place.
            flow (str): The dataflow.
            key (KeySpec): The key.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates.
            **kwargs (Any): Further :meth:`data` arguments (``start``,
                ``end``, ``tidy``, ``labels``, ...); not ``wide``.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        tidy = bool(kwargs.get("tidy"))
        _no_wide(kwargs)
        options = {k: v for k, v in kwargs.items() if k not in {"tidy", "as_polars"}}
        stored = path.exists() and path.stat().st_size > 0
        if stored and options.get("start") is None:
            options["start"] = _lookback_start(path, lookback_days, tidy=tidy)
        long = self.data(flow, key, **options)
        fresh = _to_tidy(long) if tidy else long
        if not stored:
            if fresh.empty:
                _log.info("Nothing to write to %s", path)
                return fresh
            write_frame(fresh, path, "csv")
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh
        return _apply_update(path, fresh, tidy=tidy)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _find_dimension(spec: sdmx.Structure, name: str) -> sdmx.Component:
    """
    Find a dimension by id, ignoring case.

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


def _check_codes(spec: sdmx.Structure, key: str) -> None:
    """
    Check every code of a key against its dimension's codes with data.

    Args:
        spec (sdmx.Structure): The structure.
        key (str): The key, one part per dimension.

    Raises:
        ValueError: If a code has no data in its dimension (with a hint when
            only its case differs).
    """
    for dim, part in zip(spec.dimensions, key.split("."), strict=True):
        listing = spec.codelists.get(dim.codelist) if dim.codelist else None
        if not listing:
            continue
        for code in filter(None, part.split("+")):
            if code in listing:
                continue
            close = [c for c in listing if c.lower() == code.lower()]
            hint = f" Did you mean {close[0]!r}?" if close else ""
            msg = (
                f"{code!r} is not a code with data in {spec.flow.id}'s "
                f"{dim.id}.{hint} See codes({spec.flow.id!r}, {dim.id!r})."
            )
            raise ValueError(msg)


def _with_labels(
    frame: pd.DataFrame, dims: Sequence[str], spec: sdmx.Structure
) -> pd.DataFrame:
    """
    Add each dimension's labels after its code column.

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
    Reshape a long frame to the tidy shape, with Istat's unit attribute.

    Args:
        frame (pd.DataFrame): The typed long frame.

    Returns:
        pd.DataFrame: ``date``, the key's dimensions, ``value`` and ``unit``.
    """
    return sdmx.to_tidy(frame, unit=_UNIT)


def _lookback_start(path: Path, days: int, *, tidy: bool) -> dt.date | None:
    """
    Return where a look-back re-fetch of a stored extract starts.

    Each series' last stored date is found (by ``key`` in the long shape, by
    the dimensions in the tidy one); the earliest of them, less ``days``, is
    the start, so a series that lags the others is re-read too.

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
    return (last.min() - pd.Timedelta(days=days)).date()


def _apply_update(path: Path, fresh: pd.DataFrame, *, tidy: bool) -> pd.DataFrame:
    """
    Merge fetched rows into a stored CSV extract.

    Args:
        path (Path): The stored CSV (it exists and is not empty).
        fresh (pd.DataFrame): The re-fetched observations.
        tidy (bool): Whether the extract is in the tidy shape.

    Returns:
        pd.DataFrame: The rows added or revised.
    """
    if fresh.empty:
        _log.info("%s is already up to date", path)
        return fresh
    keys, values = _key_value(fresh, tidy=tidy)
    prior = _checked(read_existing(path, fresh, _numeric(values)), path, tidy=tidy)
    delta = select_new(fresh, prior, keys, values)
    if delta.empty:
        _log.info("%s is already up to date", path)
        return delta
    combined = upsert(prior, fresh, keys)
    write_frame(combined, path, "csv")
    _log.info(
        "Upserted %d new/revised rows into %s (%d rows total)",
        len(delta), path, len(combined),
    )  # fmt: skip
    return delta


def _count(value: int | None, name: str) -> str | None:
    """
    Check an observation count.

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


def _no_wide(kwargs: Mapping[str, Any]) -> None:
    """
    Refuse the wide shape for incremental updates.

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
    Return the key and compared columns of an extract.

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
    Return the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: ``obs_value`` or ``value``; attributes stay text.
    """
    return [c for c in values if c in {_VALUE, "value"}]


def _checked(prior: pd.DataFrame, path: str | Path, *, tidy: bool) -> pd.DataFrame:
    """
    Check that a stored extract has the shape being updated.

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


def _main_columns(frame: pd.DataFrame) -> list[str]:
    """
    Pick the columns the CLI prints for a long frame.

    Args:
        frame (pd.DataFrame): A long frame.

    Returns:
        list[str]: Key, period, value, status, unit and multiplier, when
        present.
    """
    return [c for c in _MAIN_COLUMNS if c in frame.columns]


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy", "wide", "labels")

# CLI arguments kept as typed: python-fire would read ``2024-06`` as a
# subtraction, ``001`` as 1, ``151_874`` as the int 151874 and ``1,2`` as a
# tuple.
_RAW_TEXT_ARGS = (
    "flow",
    "key",
    "dims",
    "dimension",
    "search",
    "start",
    "end",
    "path",
    "out",
)


def _dims(value: str | None) -> dict[str, str] | None:
    """
    Parse the CLI's ``--dims`` argument.

    Args:
        value (str | None): ``SEX=1+2;AGE=Y15-74``.

    Returns:
        dict[str, str] | None: Dimension id to its key part, or ``None``.

    Raises:
        ValueError: If a pair has no ``=``.
    """
    if value is None:
        return None
    pairs: dict[str, str] = {}
    for part in str(value).split(";"):
        if not part.strip():
            continue
        name, sep, codes = part.partition("=")
        if not sep:
            msg = f"--dims takes DIMENSION=CODE pairs separated by ';', got {part!r}."
            raise ValueError(msg)
        pairs[name.strip()] = codes.strip()
    return pairs


def _availability_text(avail: sdmx.Availability) -> str:
    """
    Render an availability for the CLI.

    Args:
        avail (sdmx.Availability): The availability.

    Returns:
        str: One line per field, then one per dimension.
    """

    def day(stamp: pd.Timestamp | None) -> str:
        """
        Format a period bound.

        Args:
            stamp (pd.Timestamp | None): The bound.

        Returns:
            str: The ISO day, or ``-``.
        """
        return stamp.date().isoformat() if stamp is not None else "-"

    lines = [
        f"flow          {avail.flow}",
        f"last updated  {avail.updated.isoformat() if avail.updated is not None else '-'}",
        f"observations  {avail.observations if avail.observations is not None else '-'}",
        f"periods       {day(avail.start)} to {day(avail.end)}",
    ]
    lines.extend(
        f"{dim:<13} {len(codes)} codes: {' '.join(codes[:12])}{' ...' if len(codes) > 12 else ''}"  # ruff: ignore[magic-value-comparison] - codes shown per line
        for dim, codes in avail.codes.items()
    )
    return "\n".join(lines)


class _Cli:
    """
    Command-line facade over :class:`Istat`, exposed through python-fire.

    Each method becomes a subcommand. Tables are returned as text; with
    ``--out`` the result is written instead (the suffix picks CSV, Excel,
    Parquet or JSON) and a bare filename goes into ``outputs/``. A series is
    chosen by a key string or by ``--dims "SEX=1+2;AGE=Y15-74"``.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        Set up CLI logging and a default :class:`Istat` client.

        Tests replace ``Istat`` with a client fed by a fake service.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._istat = Istat()

    @staticmethod
    def _show(frame: pd.DataFrame, out: str | None, *, long: bool = False) -> str:
        """
        Render a frame as text, or write it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.
            long (bool): A long frame: print only its main columns.

        Returns:
            str: The table, or a status line naming the file written.
        """
        if out:
            written = write_frame(frame, resolve_out(out))
            _log.info("Wrote %d rows to %s", len(frame), written)
            return f"Wrote {len(frame):,} rows -> {written}"
        if frame.empty:
            return "No observations."
        if long:
            frame = frame[_main_columns(frame)]
        return frame.to_string(index=False)

    def dataflows(self, search: str | None = None, out: str | None = None) -> str:
        """
        List Istat's dataflows.

        Args:
            search (str | None): Text to look for in the id or the English or
                Italian name.
            out (str | None): Write here instead of printing.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        return self._show(self._istat.dataflows(as_text(search)), out)

    def dimensions(self, flow: str) -> str:
        """
        Describe a dataflow's key dimensions.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The table rendered as text.
        """
        return self._istat.dimensions(flow).to_string(index=False)

    def codes(
        self,
        flow: str,
        dimension: str,
        search: str | None = None,
        key: str | None = None,
        out: str | None = None,
    ) -> str:
        """
        List the codes of a dimension that have data.

        Args:
            flow (str): The dataflow.
            dimension (str): The dimension id.
            search (str | None): Text to look for in the code or name.
            key (str | None): A partial key the codes must go with.
            out (str | None): Write here instead of printing.

        Returns:
            str: The listing, or a status line when ``out`` is used.
        """
        return self._show(self._istat.codes(flow, dimension, search, key), out)

    def build_key(self, flow: str, dims: str | None = None) -> str:
        """
        Build a series key from dimension values.

        Args:
            flow (str): The dataflow.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.

        Returns:
            str: The key.
        """
        return self._istat.build_key(flow, _dims(dims))

    def availability(self, flow: str, key: str | None = None) -> str:
        """
        Show what a dataflow holds and when it was last updated.

        Args:
            flow (str): The dataflow.
            key (str | None): A partial key to narrow the answer.

        Returns:
            str: Update time, observation count, periods and codes with data.
        """
        return _availability_text(self._istat.availability(flow, key))

    def last_updated(self, flow: str) -> str:
        """
        Show when a dataflow's data last changed.

        Args:
            flow (str): The dataflow.

        Returns:
            str: The UTC timestamp, or ``unknown``.
        """
        stamp = self._istat.last_updated(flow)
        return stamp.isoformat() if stamp is not None else "unknown"

    def data(
        self,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        first_n: int | None = None,
        last_n: int | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
        wide: bool = False,
        labels: bool = False,
    ) -> str:
        """
        Fetch data and print them or write them to ``out``.

        Args:
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            first_n (int | None): Observations per series from the first.
            last_n (int | None): Observations per series from the latest.
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.
            wide (bool): Return one column per series.
            labels (bool): Add the dimensions' labels (one more request).

        Returns:
            str: The rendered table (main columns of the long shape), or a
            status line when ``out`` is used.
        """
        frame = self._istat.data(
            flow, _dims(dims) if dims else key, as_text(start), as_text(end),
            first_n=first_n, last_n=last_n, labels=labels, wide=wide, tidy=tidy,
        )  # fmt: skip
        return self._show(frame, out, long=not (tidy or wide))

    def update_csv(
        self,
        path: str,
        flow: str,
        key: str | None = None,
        start: str | None = None,
        end: str | None = None,
        dims: str | None = None,
        lookback_days: int = _LOOKBACK_DAYS,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Incrementally update a CSV and report the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            flow (str): The dataflow.
            key (str | None): The key string; or use ``--dims``.
            start (str | None): Inclusive first period.
            end (str | None): Inclusive last period.
            dims (str | None): ``DIMENSION=CODE`` pairs separated by ``;``.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates.
            tidy (bool): Keep the CSV in the tidy long shape.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        changed = self._istat.update_csv(
            path, flow, _dims(dims) if dims else key, start=as_text(start),
            end=as_text(end), lookback_days=lookback_days, tidy=tidy,
        )  # fmt: skip
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Fire stores parse functions on the methods themselves; registering them here
# means fire.Fire(_Cli, ...) behaves the same in tests as through main().
set_parse_fns(_Cli, dict.fromkeys(_RAW_TEXT_ARGS, str))


def main(argv: list[str] | None = None) -> None:
    """
    Run the Fire-generated command-line interface.

    An expected error (bad key, period or argument type, unknown dimension,
    missing output folder, HTTP failure, bot challenge) prints a concise
    ``Error: ...`` message on stderr and exits with code 1 (a
    :class:`SystemExit`); the traceback goes to the log. The command's value
    is printed by Fire and not returned, so a console script exits 0.

    Args:
        argv (list[str] | None): Arguments without the program name;
            ``sys.argv[1:]`` when ``None``.
    """
    run(
        _Cli,
        name="istat",
        logger=_log,
        expected=(
            ValueError,
            TypeError,
            RuntimeError,
            OSError,
            requests.RequestException,
        ),
        argv=argv,
        bool_flags=_BOOL_FLAGS,
    )

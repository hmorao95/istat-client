"""
This module provides the client and helpers for the Istat SDMX web service (IstatData).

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

from __future__ import annotations  # For postponed evaluation of annotations

from collections.abc import Mapping  # For key and code-list arguments
from pathlib import Path  # For cross-platform output paths
from typing import (
    TYPE_CHECKING,  # For imports needed only by the type checker
    Any,  # For untyped key values
    Literal,  # For the as_polars overloads
    overload,  # For the pandas and polars return types of data()
    override,  # For the BaseClient hooks this client overrides
)

import pandas as pd  # For the data frames returned throughout

# Shared plumbing of the wrappers (HTTP client, logging, frames, SDMX).
from wrapkit import sdmx  # For SDMX parsing and structures
from wrapkit.client import BaseClient  # For the shared HTTP client base
from wrapkit.frames import as_polars as _to_polars  # For the polars output
from wrapkit.http import RateLimit, RetryPolicy  # For the request limit and retry rules
from wrapkit.incremental import (
    read_existing,  # For reading the stored extract
    select_new,  # For picking the new and revised rows
)
from wrapkit.io import write_frame  # For the file writers
from wrapkit.log import package_logger  # For the package logger

from istat.exceptions import BotChallengeError, IstatError  # For the errors it raises
from istat.frames import (
    _to_tidy,  # For the tidy shape
    _until,  # For cutting an answer at the end bound
    _with_labels,  # For the label columns
)
from istat.incremental import (
    _LOOKBACK_DAYS,  # For update_csv's default look-back
    _apply_update,  # For merging fetched rows into the CSV
    _checked,  # For checking a stored extract's shape
    _key_value,  # For the key and compared columns
    _lookback_start,  # For where a look-back re-fetch starts
    _no_wide,  # For refusing the wide shape in updates
    _numeric,  # For the value columns read as numbers
    _stored_series,  # For the series an update already holds
    _with_history,  # For adding the full history of new series
)
from istat.parsing import (
    _NAMED,  # For how many codes a log message names
    _SOURCE,  # For the source name in parse errors
    AGENCY,  # For the agency in the dataflow list path
    _bound,  # For checking the start and end bounds
    _check_codes,  # For checking key codes against the codes with data
    _codes_with_data,  # For listing and counting the codes with data
    _count,  # For checking first_n and last_n
    _find_dimension,  # For finding a dimension by id
    _flow,  # For parsing dataflow references
    _flow_ref,  # For the reference string in query paths
    _key,  # For normalising key strings
    _last_update,  # For reading the LAST_UPDATE annotation
    _narrow_key,  # For asking for the new series alone
    _parse_dataflows,  # For reading the dataflow list
    _parse_structure,  # For reading structure messages
    _unlisted,  # For the codes a remembered structure lacks
    _xml,  # For parsing SDMX-ML messages
    build_key,  # For building keys from dimension values
    parse_period,  # For comparing the start and end bounds
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt  # For the date bound type hints
    from collections.abc import Sequence  # For the query parameter type hints

    import polars as pl  # For the polars return type hints
    import requests  # For the response and session type hints
    from wrapkit.io import FrameFormat  # For the writer format type hint

    from istat.parsing import (
        KeySpec,  # For the key argument type hints
    )

__all__ = ["BASE_URL", "RATE_LIMIT", "Istat"]

# Package name, also the logger name.
_PACKAGE = "istat"

# Distribution name, for the polars install hint.
_DIST = "istat-client"

#: Root of the Istat SDMX REST web service (IstatData).
BASE_URL = "https://esploradati.istat.it/SDMXWS/rest"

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

# A 429 or a block is not healed by retrying; a 500 from a heavy query is not
# either, and each retry spends one of the 5 queries a minute.
_RETRY_POLICY = RetryPolicy(statuses=frozenset({502, 503, 504}))

# Seconds allowed to connect; ``timeout`` bounds the wait for the answer.
_CONNECT_TIMEOUT = 30.0

# SDMX-CSV 1.0, asked for by content negotiation: Istat answers
# format=csvfilewithlabels with a header and no rows (seen 2026-12-11).
_CSV = "application/vnd.sdmx.data+csv;version=1.0.0"

# The body of a 404 that means "the query matched nothing".
_NO_RECORDS = "NoRecordsFound"

# The end of a structure message. The prefix matters: the dataflow inside the
# message has a ``<structure:Structure>`` element of its own.
_STRUCTURE_END = b"</message:Structure>"

# Bytes read at a time from an answer.
_CHUNK = 1 << 16

# Statuses a bot challenge or an address block may come with.
_BLOCK_STATUSES = frozenset({403, 429, 503})

# The last year a date can hold: as an end bound it means "no end".
_LAST_YEAR = 9999

# The first HTTP status that is an error.
_FIRST_ERROR = 400

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)


# --------------------------------------------------------------------------- #
# Answers
# --------------------------------------------------------------------------- #
def _read(resp: requests.Response, end: bytes | None) -> bytes:
    """
    This function reads a streamed answer's body.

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
    This function tells whether an answer is a bot challenge or a block page.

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
    This function extracts a short error message from an Istat error answer.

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


class _NoRecordsError(Exception):
    """This class marks a 404 ``NoRecordsFound``: the query matched nothing (internal)."""


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class Istat(BaseClient):
    """
    This class is the client for the Istat SDMX web service (IstatData).

    One instance lists dataflows, describes their dimensions and codes, builds
    series keys and pulls data into typed DataFrames. Network access and
    retries are handled internally; every call goes to the service and no
    answer is stored on disk. No API key is needed.

    Istat allows 5 queries a minute per address and blocks an address that
    sends more for one to two days. The client counts every request,
    structure queries included, and sends at most one every 15 seconds.

    The session, User-Agent, timeouts, throttle and retries come from
    :class:`wrapkit.client.BaseClient`.

    Args:
        timeout (float): Seconds to wait for the service to start or continue
            an answer. Istat is slow: the dataflow list takes about a minute.
            Connecting is allowed 30 seconds.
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

    distribution = _DIST
    project_url = "https://github.com/hmorao95/istat-client"
    default_base_url = BASE_URL
    default_timeout = 300.0
    default_connect_timeout = _CONNECT_TIMEOUT
    rate_limit = RATE_LIMIT
    throttle_key = _THROTTLE_KEY
    retry_policy = _RETRY_POLICY
    logger = _log
    error_class = IstatError

    def __init__(
        self,
        timeout: float = 300.0,
        requests_per_second: float | None = None,
        max_retries: int = 1,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method initialises the client; performs no network access.

        Args:
            timeout (float): Seconds to wait for an answer to start or go on.
            requests_per_second (float | None): Rate of network requests;
                ``None`` or ``0`` for :data:`RATE_LIMIT`. A faster rate raises
                :class:`RateLimitError` (from the throttle).
            max_retries (int): Retries for 502/503/504 and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        super().__init__(
            timeout=timeout,
            requests_per_second=requests_per_second,
            max_retries=max_retries,
            session=session,
        )
        # Per-client, in-memory memos of the dataflow list and structure
        # messages (reference metadata); nothing is written to disk.
        self._flows: pd.DataFrame | None = None
        self._structures: dict[tuple[str, str], sdmx.Structure] = {}
        # Per dataflow, the codes that had no label when last looked up.
        self._unlabelled: dict[str, set[tuple[str, str]]] = {}

    @override
    def _repr_fields(self) -> dict[str, object]:
        """
        This method returns what ``repr`` shows: the timeout.

        Returns:
            dict[str, object]: ``timeout``, so ``repr`` reads
            ``Istat(timeout=...)``.
        """
        return {"timeout": self.timeout}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method turns a bot challenge or an error answer into a short error.

        Runs on the answer :meth:`_request` gets (after any retries). The
        body of a successful answer is left for :meth:`_request` to read; an
        error answer is read here (see :func:`_read`), which closes it.

        Args:
            resp (requests.Response): A streamed answer.
            label (str): The request's path.

        Raises:
            BotChallengeError: If the answer is a bot challenge or block page.
            IstatError: If the service answers with an HTTP error.
            _NoRecordsError: For a 404 ``NoRecordsFound``, which
                :meth:`_request` turns into an empty answer or an
                :class:`IstatError`.
        """
        ok = resp.status_code < _FIRST_ERROR
        body = b"" if ok else _read(resp, None)
        if _is_challenge(resp, body):
            resp.close()
            msg = (
                f"Istat answered {label} with a bot challenge or block page "
                f"(HTTP {resp.status_code}). This client does not try to pass "
                "it. Istat blocks an address that sends more than 5 queries a "
                "minute for one to two days; try later, or download the data "
                "from https://esploradati.istat.it/databrowser/."
            )
            raise BotChallengeError(msg)
        if ok:
            return
        detail = _error_text(resp, body)
        msg = f"Istat API error (HTTP {resp.status_code}) for {label}: {detail}"
        not_found = resp.status_code == 404  # ruff: ignore[magic-value-comparison] - HTTP 404
        if not_found and detail.startswith(_NO_RECORDS):
            raise _NoRecordsError(msg)
        if resp.status_code in {403, 429}:
            msg += (
                ". Istat allows 5 queries a minute per address and blocks "
                "an address that sends more for one to two days; wait "
                "before trying again."
            )
        raise IstatError(msg)

    def _request(
        self,
        path: str,
        params: Sequence[tuple[str, str]] = (),
        *,
        accept: str | None = None,
        missing_ok: bool = False,
    ) -> str:
        """
        This method performs one GET below :data:`BASE_URL` and returns the body as text.

        Waits its turn under :data:`RATE_LIMIT`, calls the service (retrying
        502/503/504 answers and dropped connections), turns an HTTP error into
        a short message (:meth:`_check`) and reads the body (see
        :func:`_read`). Nothing is stored on disk.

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
            IstatError: If the service says no data matched and
                ``missing_ok`` is false; other errors come from
                :meth:`_check`.
        """
        try:
            resp = self._send(
                "GET",
                path,
                params=list(params),
                headers={"Accept": accept} if accept else None,
                label=path,
                stream=True,
            )
        except _NoRecordsError as exc:
            if missing_ok:
                _log.debug("No records for %s", path)
                return ""
            raise IstatError(str(exc)) from None
        body = _read(resp, _STRUCTURE_END if accept is None else None)
        return body.decode("utf-8-sig", errors="replace")

    # ------------------------------------------------------------------ #
    # Browsing
    # ------------------------------------------------------------------ #
    def dataflows(self, search: str | None = None) -> pd.DataFrame:
        """
        This method lists the dataflows of IstatData.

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

    def _structure(
        self, flow: str | sdmx.FlowRef, key: str = "all", *, again: bool = False
    ) -> sdmx.Structure:
        """
        This method fetches (once per client) a dataflow's structure, cut to what has data.

        One ``availableconstraint`` request brings the data structure, the
        concept names, the dimensions' code lists (only the codes with data,
        within ``key``) and the "actual" content constraint. Istat's full
        structure (``references=all``) is far larger: over 10 MB for the
        unemployment rate, mostly the municipality code list.

        Args:
            flow (str | sdmx.FlowRef): The dataflow.
            key (str): A partial key the codes must match, ``all`` for none.
            again (bool): Fetch it even if it is remembered, for codes that
                a release has added since.

        Returns:
            sdmx.Structure: The parsed structure.
        """
        ref = flow if isinstance(flow, sdmx.FlowRef) else _flow(flow)
        memo = (_flow_ref(ref), key)
        if again or memo not in self._structures:
            text = self._request(
                f"availableconstraint/{_flow_ref(ref)}/{key}/all/all",
                [("mode", "available"), ("references", "all")],
            )
            self._structures[memo] = _parse_structure(text, ref)
        return self._structures[memo]

    def dimensions(self, flow: str) -> pd.DataFrame:
        """
        This method describes a dataflow's key: its dimensions in order.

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
                    "codes": len(_codes_with_data(spec, d)),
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
        This method lists the codes of a dimension that have data.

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
        listing = _codes_with_data(spec, found)
        frame = pd.DataFrame(list(listing.items()), columns=["code", "name"])
        if search:
            needle = search.strip().lower()
            text = frame["code"].str.lower() + " " + frame["name"].str.lower()
            frame = frame[text.str.contains(needle, regex=False).to_numpy()]
        return frame.reset_index(drop=True)

    def build_key(self, flow: str, values: Mapping[str, Any] | None = None) -> str:
        """
        This method builds a series key for a dataflow from dimension values.

        Reads the dimension order from the dataflow's structure (one request,
        then remembered) and checks every code against the codes with data;
        see :func:`build_key`. A code without data, which can be one that
        Istat lists (the parent of other codes), is refused with a
        ``ValueError``. A structure remembered from an earlier call is read
        again before that, once for all the codes: a release may have added
        data for them.

        Args:
            flow (str): The dataflow.
            values (Mapping[str, Any] | None): Dimension id (any case) to a
                code, ``+``-joined codes, a list of codes or ``None``; missing
                dimensions are wildcards.

        Returns:
            str: The key, such as ``M.IT.UNEM_R.Y.1+2..``.
        """
        ref = _flow(flow)
        remembered = self._structures.get((_flow_ref(ref), "all"))
        spec = self._structure(ref)
        dims = [d.id for d in spec.dimensions]
        key = build_key(dims, values or {})
        parts = (part.split("+") for part in key.split("."))
        asked = dict(zip((d.lower() for d in dims), parts, strict=True))
        if spec is remembered and _unlisted(spec, asked, with_data=True):
            spec = self._structure(ref, again=True)
        _check_codes(spec, key)
        return key

    # ------------------------------------------------------------------ #
    # Availability
    # ------------------------------------------------------------------ #
    def availability(self, flow: str, key: str | None = None) -> sdmx.Availability:
        """
        This method asks what a dataflow (or a partial key of it) holds.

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
        This method returns when a dataflow's data last changed.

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
        This method resolves a dataflow and a key argument.

        The structure is fetched only for a mapping of dimension values.

        Args:
            flow (str): The dataflow.
            key (KeySpec): A key string, a mapping or ``None``.

        Returns:
            tuple[sdmx.FlowRef, str]: The dataflow and the key.
        """
        ref = _flow(flow)
        if isinstance(key, Mapping):
            key = self.build_key(flow, key)
        return ref, _key(key) if key is not None else "all"

    def _labels(
        self,
        ref: sdmx.FlowRef,
        frame: pd.DataFrame,
        dims: Sequence[str],
        remembered: sdmx.Structure | None,
    ) -> sdmx.Structure:
        """
        This method returns the structure that holds the labels for an answer's codes.

        A structure remembered from an earlier call lacks what a release has
        added since, such as the new edition. It is read again when the
        answer holds codes it does not list: once, however many they are, and
        not again for the same codes. Codes that have no label in a structure
        just read are named in a warning.

        Args:
            ref (sdmx.FlowRef): The dataflow.
            frame (pd.DataFrame): The typed long frame.
            dims (Sequence[str]): Its dimension columns.
            remembered (sdmx.Structure | None): The structure held before
                this query, if any.

        Returns:
            sdmx.Structure: The structure.
        """
        codes = {dim: frame[dim].dropna().unique() for dim in dims}
        spec = self._structure(ref)
        without = _unlisted(spec, codes)
        known = self._unlabelled.setdefault(_flow_ref(ref), set())
        if spec is remembered and without - known:
            spec = self._structure(ref, again=True)
            without = _unlisted(spec, codes)
        known |= without
        if without:
            names = [f"{dim} {code}" for dim, code in sorted(without)]
            _log.warning(
                "%s: Istat gives no label for %s; %d codes have an empty label",
                ref.id, ", ".join(names[:_NAMED]), len(names),
            )  # fmt: skip
        return spec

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
        This method runs one data query and returns the typed long frame.

        Istat's ``endPeriod`` lets later periods through (a month, or a whole
        year for a year bound), so the answer is cut at ``end`` here. The
        service would count ``last_n`` back from those later periods, so with
        an ``end`` it is not sent and the latest observations are picked
        after the cut.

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
        lo = _bound(start, "start")
        hi = _bound(end, "end")
        if hi and parse_period(hi).year == _LAST_YEAR:
            hi = None
        # The end covers its whole period: 2024-07 to 2024 is a valid range.
        if lo and hi and parse_period(lo) >= sdmx.period_after(hi):
            msg = f"start={start!r} is after end={end!r}."
            raise ValueError(msg)
        firsts, lasts = _count(first_n, "first_n"), _count(last_n, "last_n")
        remembered = self._structures.get((_flow_ref(_flow(flow)), "all"))
        ref, text_key = self._target(flow, key)
        count_here = hi is not None and last_n is not None
        params = [
            (name, value)
            for name, value in (
                ("startPeriod", lo),
                ("endPeriod", hi),
                ("firstNObservations", None if count_here else firsts),
                ("lastNObservations", None if count_here else lasts),
            )
            if value is not None
        ]
        body = self._request(
            f"data/{_flow_ref(ref)}/{text_key}", params, accept=_CSV, missing_ok=True
        )
        frame, dims = sdmx.typed_frame(body, source=_SOURCE, error=IstatError)
        if hi is not None and not frame.empty:
            frame = _until(frame, hi, first_n=first_n, last_n=last_n)
        if labels and not frame.empty:
            spec = self._labels(ref, frame, dims, remembered)
            frame = _with_labels(frame, dims, spec)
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
        This method fetches data of a dataflow into a DataFrame.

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
        (``end="2024"`` includes 2024-Q4 and 2024-12). Istat sends periods
        after the end bound; they are left out here. A row whose period label
        is not recognised has no ``date`` and is kept, with a logged warning.

        Each call is one request, counted against Istat's 5 a minute;
        ``labels=True`` or a mapping key adds one structure request the first
        time a client sees the dataflow, and one more when a release has
        since added a code, such as an edition.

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
                counting back from the latest (up to ``end``, if given).
            labels (bool): Add a ``<dimension>_label`` column (English) after
                each dimension; costs the structure request. The wide and
                tidy shapes hold no labels.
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
        # The tidy and wide shapes hold no labels: do not look them up.
        labels = labels and not (tidy or wide)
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
        This method runs :meth:`data` for a pandas result, ignoring ``as_polars``.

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
        This method fetches with :meth:`data` and writes the result.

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
        This method fetches with :meth:`data` and writes a CSV.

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
        This method fetches with :meth:`data` and writes an Excel workbook (sheet ``data``).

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
        This method fetches with :meth:`data` and writes a Parquet file.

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
        This method fetches with :meth:`data` and writes JSON records (ISO dates).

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
        This method fetches only the observations missing from an already-extracted set.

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
        This method incrementally updates a CSV with new and revised observations.

        On the first run the full extract is written. Later runs re-fetch a
        look-back window: from ``lookback_days`` (730 by default) before the
        earliest of the series' last stored dates, or before today when that
        date is still to come (projections). The rows are upserted on
        the key (series key and date; in the tidy shape the dimensions and
        date): new rows are appended, changed values overwrite stale ones,
        and stored history is kept. A series that is not in the file yet,
        such as the new edition of a dataflow with an ``EDITION`` dimension,
        is fetched again from its first period, so it is stored whole. An
        unchanged file is left untouched. An
        explicit ``start`` replaces the look-back. Use the same key and
        filters on every run. The update is wrapkit's ``update_frame``: the
        file is sorted by the key and has the same bytes on every run, and a
        stored file with other columns (labels switched on or off) raises
        ``wrapkit.incremental.SchemaChangeError``.

        Each run is one request, plus one when the look-back finds new
        series, plus the structure (see :meth:`data`). To save it when
        nothing changed, check :meth:`last_updated` first.

        Args:
            path (str | Path): CSV to create or update in place.
            flow (str): The dataflow.
            key (KeySpec): The key.
            lookback_days (int): Days re-fetched before the earliest of the
                series' last stored dates; every 365 are one calendar year.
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
        if tidy:
            options.pop("labels", None)  # the tidy shape holds none
        stored = path.exists() and path.stat().st_size > 0
        lookback = stored and options.get("start") is None
        if lookback:
            options["start"] = _lookback_start(path, lookback_days, tidy=tidy)
        long = self.data(flow, key, **options)
        if lookback and options["start"] is not None and not long.empty:
            known = _stored_series(path, sdmx.dimension_columns(long), tidy=tidy)
            new = long[~long[sdmx.KEY].isin(known)]
            if not new.empty:
                _log.info(
                    "%s: fetching the full history of %d new series",
                    flow, new[sdmx.KEY].nunique(),
                )  # fmt: skip
                narrow = _narrow_key(self._target(flow, key)[1], new, long)
                del options["start"]
                whole = self.data(flow, narrow, **options)
                long = _with_history(long, whole, known)
        fresh = _to_tidy(long) if tidy else long
        return _apply_update(path, fresh, tidy=tidy)

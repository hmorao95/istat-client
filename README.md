# istat-client
*This project is independent and not affiliated with or endorsed by the Italian National Institute of Statistics (Istat).*
*It was built to make research data extraction from the Italian National Institute of Statistics (Istat) less burdensome and more reproducible: every request is rate-limited, logged and recorded with its provenance.*

[![PyPI](https://img.shields.io/pypi/v/istat-client.svg)](https://pypi.org/project/istat-client/)
[![Downloads](https://static.pepy.tech/badge/istat-client/month)](https://pepy.tech/projects/istat-client)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/istat-client)](https://github.com/hmorao95/istat-client/releases)
[![CI](https://github.com/hmorao95/istat-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/istat-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/istat-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/istat-client/actions/workflows/docs.yml)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](https://keepachangelog.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://opensource.org/license/mit)

A small, typed Python wrapper for the SDMX web service of
[Istat](https://www.istat.it/), the Italian National Institute of Statistics
([IstatData](https://esploradati.istat.it/databrowser/)).

Istat publishes its statistics through a keyless SDMX 2.1 REST API
(`https://esploradati.istat.it/SDMXWS/rest`): prices, labour, national
accounts, population, agriculture, industry and some 5,000 other dataflows,
all of the agency `IT1`. Each series has a key, one code per dimension joined
by dots: in the monthly unemployment rate (`151_874`),
`M.IT.UNEM_R.Y.9.Y15-74.2026M12G2` is the seasonally adjusted rate for people
aged 15-74, as published in the edition of 2 December 2026. This wrapper
handles the service's habits for you:

- Lists the dataflows and **searches them in English or Italian**
  (`"unemployment"` or `"disoccupazione"`), a dataflow's dimensions in key
  order and the codes of a dimension that have data, optionally within a
  partial key. Istat's shared code lists are huge (every Italian
  municipality); the client asks only for the codes with data.
- **Builds keys** from a mapping of dimension values
  (`{"sex": ["1", "2"], "age": "Y15-74"}`) and checks every code. A raw key
  string works too, unchecked.
- Returns data as a **typed long frame**, one row per series and observation,
  with every attribute; `labels=True` adds each dimension's English label.
  Period labels (`2026`, `2026-Q3`, `2026-10`) become dates at the period
  start.
- Also offers a **wide frame** (one column per series) and the **tidy long
  shape** shared by these wrappers (`date`, the key's dimensions, `value`,
  `unit`), plus polars output.
- Tells **when a dataflow last changed** (`last_updated`, one small request)
  and what it holds (`availability`).
- Exports to CSV/Excel/Parquet/JSON and keeps a CSV current by re-fetching a
  two-year look-back window.
- Keeps well inside Istat's limit of **5 queries a minute** (an address that
  sends more is blocked for one to two days) and stops with a clear error on
  a bot challenge. Nothing is cached: every call goes to the service, and
  nothing is written to disk unless you export it.

No API key is needed.

## Quickstart

Install it from PyPI (Python 3.12 or newer).

```bash
uv add istat-client        # or: pip install istat-client
uv add "istat-client[polars]"        # polars output; or: pip install "istat-client[polars]"
```

The import name is `istat` and the command is `istat`.
In a uv project, run it with `uv run` (with pip, drop that prefix):

```bash
# Find a dataflow (the list takes about a minute to arrive)
uv run istat dataflows --search disoccupazione

# The last three months of the unemployment rate, 15-74, every edition, tidy
uv run istat data 151_874 M.IT.UNEM_R.Y.9.Y15-74. --last-n 3 --tidy --out unemployment.csv
```

A bare output filename is written into an `outputs/` folder in the current
directory. Pass a path with a directory to write elsewhere.

## Usage from Python

```python
from istat import Istat

istat = Istat()
FLOW = "151_874"  # Unemployment rate - monthly data (agency IT1)

# What is there
istat.dataflows(search="disoccupazione")  # agency, flow, version, name, name_it
istat.dimensions(FLOW)  # FREQ, REF_AREA, DATA_TYPE, ADJUSTMENT, SEX, AGE, EDITION
istat.codes(FLOW, "age")  # the codes with data: Y15-24, Y15-34, ...
istat.codes(FLOW, "edition", key="M.IT.UNEM_R.Y.9.Y15-74.")  # within a partial key

# Keys: a string, or dimension values (missing dimensions are wildcards)
istat.build_key(FLOW, {"adjustment": "Y", "sex": ["1", "2"], "age": "Y15-74"})
# '...Y.1+2.Y15-74.'

# Data: the long frame, one row per series and observation
rate = istat.data(FLOW, "M.IT.UNEM_R.Y.9.Y15-74.", start="2026-01")

# The last two observations of the latest edition, with labels
last = istat.data(FLOW, "M.IT.UNEM_R.Y.9.Y15-74.2026M12G2", last_n=2, labels=True)

# Several series side by side, or the tidy shape
wide = istat.data(FLOW, "M.IT.UNEM_R.Y.1+2.Y15-74.2026M12G2", start="2025", wide=True)
tidy = istat.data(FLOW, "M.IT.UNEM_R.Y.9..2026M12G2", last_n=12, tidy=True)

# Skip the download when nothing changed
stamp = istat.last_updated(
    FLOW
)  # Timestamp('2026-12-02 09:04:36.729000+0000', tz='UTC')
istat.availability(FLOW)  # observations, periods, codes with data

# Export and incremental update
istat.to_parquet("unemployment.parquet", FLOW, "M.IT.UNEM_R.Y.9.Y15-74.")
istat.update_csv("unemployment.csv", FLOW, "M.IT.UNEM_R.Y.9.Y15-74.", tidy=True)
```

A dataflow is named by its id (`151_874`), which belongs to the agency `IT1`, or
as `IT1,151_874`, or `IT1,151_874,1.0` to pin a version. A key string goes out
as a single request; a key given as a mapping, `labels=True` (which only the
long shape shows), `dimensions`, `codes`, `build_key` and `availability` need
the dataflow's structure, fetched once per client (one request, which can take a
minute). A client kept open across a release fetches it again when a mapping has
a code without data in it, or an answer to be labelled a code that it does not
list, such as the new edition: one more request for the call, however many codes
there are.

In a key string an empty part is a wildcard and `+` joins alternatives:
`M.IT.UNEM_R.Y.1+2.Y15-74.`; `all` (or no key) asks for every series. Codes
are matched exactly. The codes of a mapping are checked against the codes with
data: any other raises `ValueError`, with a hint when only the case differs. This
includes the codes that Istat lists without data, such as the parent of other
codes in a classification, since the answer would lack them without a word.
`codes()` and `dimensions()` leave them out.

Many Istat dataflows have an `EDITION` dimension: each release is kept as its
own series (`2026M12G2` is the release of 2 December 2026). Fix the edition
in the key for one vintage, or leave it empty for every release.

## Data

### Period labels and dates

`date` is the first day of the period. `time_period` keeps Istat's label.

| Frequency | Label | `date` |
|---|---|---|
| annual | `2025` | 2025-01-01 |
| half-yearly | `2026-S1` | 2026-01-01 |
| quarterly | `2025-Q3` | 2025-07-01 |
| monthly | `2026-10` | 2026-10-01 |
| daily | `2026-11-03` | 2026-11-03 |

`start` and `end` take the same labels (or a `datetime.date`); both are
inclusive, and a coarser label covers its whole period: `end="2025"` includes
2025-Q4 and 2025-12. A day may be written in any way that has one reading
(`20261101`, `2026/11/01`, `13/11/2026`, a timestamp); `01/11/2026` has two and
raises `ValueError`. An `end` in the year 9999 means no end.
`parse_period(label)` converts one of the labels above on its own.

Istat's service answers with periods after the end bound (a month too many, or
a whole year for a year bound), so the client cuts every answer at `end`. A row
whose period label it does not recognise has no `date`; it is kept, and a
warning is logged. With `end`, `last_n` is counted here, after the cut, so the
service sends every observation up to `end`: add a `start` to keep a large
answer small.

### Units

Istat's unit attribute is `UNIT_MEAS` (not SDMX's usual `UNIT_MEASURE`), with
`UNIT_MULT` as a power of ten. The tidy `unit` folds the two codes together
(`PC thousands`). Many dataflows leave both empty, so `unit` is often
`<NA>`; the dataflow's name and the dimensions tell the unit then.

## Output shapes

### Long output (the default)

One row per series and observation, sorted by key, then date. The columns
use Istat's ids in lower case:

| Column | Holds |
|---|---|
| `key` | the dimension codes joined by dots, `M.IT.UNEM_R.Y.9.Y15-74.2026M12G2` |
| `freq`, `ref_area`, ... | each dimension's code, as text (with `labels=True`, followed by `<dimension>_label`) |
| `time_period` | the period label as published |
| `date` | the period start (`datetime64[ns]`) |
| `obs_value` | float |
| `obs_status`, `note_*`, `base_per`, `unit_meas`, `unit_mult`, ... | each attribute's code, as text |

### Wide output

`wide=True` gives `date` plus one float column per series key.

### Tidy output

`tidy=True` returns the long shape shared by these wrappers:

| Column | Holds |
|---|---|
| `date` | the period start (`datetime64[ns]`) |
| the key's dimensions | `freq`, `ref_area`, `sex`, ... (string codes) |
| `value` | float |
| `unit` | `UNIT_MEAS` with `UNIT_MULT` folded in, or `<NA>` |

Rows are sorted by the dimensions, then date.

### Polars

With the extra installed (`istat-client[polars]`), `as_polars=True` on `data`
returns a `polars.DataFrame` in any shape.

### Incremental updates

`update_csv(path, flow, key, ...)` keeps a CSV of the long or tidy shape.

- The first run writes the full extract (from `start`, if given).
- Later runs re-fetch a look-back window. It starts `lookback_days` (730 by
  default) before the earliest of the series' last stored dates, so a series
  that lags the others is re-read too; every 365 days are one calendar year. In
  a file whose dates run into the future (projections) it counts back from today.
  Pass `start` to choose the window yourself.
- A series the file does not hold yet, such as the new `EDITION` that comes
  with a release, is fetched again from its first period (one more request for
  all the new series together), so it is stored with its full history. With an
  explicit `start`, new series begin at that `start`.
- Rows are upserted on the series key and date (in the tidy shape, the
  dimensions and date). A file with nothing to change is left untouched.
- The update is wrapkit's `update_frame`: the file is sorted by the key and
  the same data gives the same bytes on every run. Use the same shape and
  `labels` setting on every run: a file with other columns raises
  `wrapkit.incremental.SchemaChangeError` instead of mixing rows.

Each run is one request, or two when there are new series, plus the structure
for a mapping key or `labels=True` (once per client). To save it, check
`last_updated()` first and run the update only when the dataflow changed since
your last run:

```python
last_run = pd.Timestamp("2026-12-01", tz="UTC")  # kept by your script
if istat.last_updated(FLOW) > last_run:
    istat.update_csv("unemployment.csv", FLOW, "M.IT.UNEM_R.Y.9.Y15-74.", tidy=True)
```

It returns only the new or revised rows. Use the same key and filters on
every run. `new_observations(existing, flow, key, ...)` returns that delta
for a DataFrame or CSV path without writing anything.

## Request limits

Istat allows **5 queries a minute per IP address**; once the limit is
exceeded, access is **blocked for one to two days**
([SDMX web services](https://www.istat.it/en/classifications-and-tools/sdmx-web-services),
read 11 December 2026). This client keeps well inside that limit, defined as
`istat.RATE_LIMIT`:

- It sends at most **4 requests a minute, one every 15 seconds**, and counts
  **every request** to `esploradati.istat.it`: the dataflow list, structures,
  `last_updated`, data and every retry. The first request never waits.
- All clients in one Python process share this budget (one throttle per
  host). Separate processes do not coordinate, and neither does your browser
  use of IstatData, which counts against the same limit.
- To slow down, pass a lower rate: `Istat(requests_per_second=1/30)` sends
  one request every 30 seconds. `None` (the default) or `0` means the limit's
  rate; the throttle cannot be turned off. Asking for more raises
  `istat.RateLimitError` when the client is built.
- A 502, 503 or 504 answer or a dropped connection is retried once
  (`max_retries`), the retry waiting its turn. A 429, 403 or 500 is never
  retried: it raises `istat.IstatError` at once.
- If the service ever answers with a **bot challenge** or a block page, the
  client never tries to pass it: it raises `istat.BotChallengeError`. Wait,
  or use the [data browser](https://esploradati.istat.it/databrowser/) by
  hand.
- The service is slow: the dataflow list (2.3 MB) takes about a minute and a
  structure up to a minute or two. The default `timeout` is 300 seconds.

**No cache, by design.** The client keeps no copy of answers on disk (the
owner's rule for these wrappers); the dataflow list and structures are
remembered in memory for the life of a client only. Use `last_updated()` to
skip unchanged dataflows and `update_csv()` to keep your own copy current.

## Errors

- A key that matches nothing (HTTP 404 `NoRecordsFound`) returns an empty
  frame.
- A key with the wrong number of dimensions comes back as HTTP 422 with
  "Not enough key values in query, expecting 7 got 3". It raises
  `istat.IstatError` with the service's one-line reason.

## Command line

Every method of the CLI is a subcommand; run `uv run istat --help`.

```bash
uv run istat dataflows --search "prezzi al consumo"
uv run istat dimensions 151_874
uv run istat codes 151_874 age
uv run istat codes 151_874 edition --key M.IT.UNEM_R.Y.9.Y15-74.
uv run istat build-key 151_874 --dims "adjustment=Y;sex=1+2;age=Y15-74"
uv run istat last-updated 151_874
uv run istat availability 151_874

uv run istat data 151_874 M.IT.UNEM_R.Y.9.Y15-74.2026M12G2 --start 2025 --end 2025-06
uv run istat data 151_874 M.IT.UNEM_R.Y.1+2.Y15-74.2026M12G2 --wide --out unemployment.xlsx
uv run istat data 151_874 M.IT.UNEM_R.Y.9.Y15-74.2026M12G2 --last-n 1 --labels

uv run istat update-csv unemployment.csv 151_874 M.IT.UNEM_R.Y.9.Y15-74. --start 2020 --tidy
```

`--dims` takes `DIMENSION=CODE` pairs separated by `;`, each dimension once;
`+` joins several codes (`sex=1+2`). Printed long frames
show the key, period, value, status, unit and multiplier; `--out` writes
every column and picks the format from the suffix (`.csv`, `.xlsx`,
`.parquet`, `.json`). Piped or redirected output is UTF-8. A failed command
prints a one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `istat` logger and stays silent until you attach a
handler. Requests and throttle sleeps go out at `DEBUG`; retries at
`WARNING`; one summary line per fetch, export or incremental update at
`INFO`.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("istat").setLevel(logging.INFO)
```

On the command line, two flags work with any command (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
uv run istat data 151_874 M.IT.UNEM_R.Y.9.Y15-74. --last-n 2 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run istat update-csv unemployment.csv 151_874 M.IT.UNEM_R.Y.9.Y15-74. --log-file istat.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

## Development

```bash
uv sync
uv run pytest               # network-mocked tests + coverage
uv run pytest -m live       # one smoke test against the real API (2 requests)
```

Full quality gate (mirrors CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests   # docstring coverage >= 95%
uv run mypy
uv run ty check
uv run pytest
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

istat-client requires Python 3.12 or newer. In a clone, `uv sync` uses Python 3.12,
set in `.python-version` (uv downloads it if needed).

## Citation

If you use this wrapper, please cite it (see `CITATION.cff` in the source distribution):

> Morão, H. (2026). *istat-client* (v0.4.0) [Software].
> https://github.com/hmorao95/istat-client

Please also credit the data as Istat asks (below).

## Data and terms

The MIT License (`LICENSE` in the source distribution) covers this code only, not the data.

Data: [Istat](https://www.istat.it/), Istituto Nazionale di Statistica,
[IstatData](https://esploradati.istat.it/databrowser/). Istat's
[legal notes](https://www.istat.it/note-legali/) (read 11 December 2026)
state that, unless otherwise indicated, all content it publishes is licensed
under [Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/)
(CC BY 4.0):

- You may share and adapt the data for any purpose, even commercially.
- Give appropriate credit, link to the licence and say whether you changed
  the data. A credit line such as: "Source: Istat, IstatData,
  https://esploradati.istat.it/ (CC BY 4.0), accessed on 11 December 2026".
- Images, logos (Istat's included), trademarks and other third-party content
  are not covered and need their owners' consent.
- Istat accepts no liability for errors or omissions, or for damage from
  using the information.

Istat's English open-data page still names CC BY 3.0; the legal notes, in
both languages, name 4.0, which this README follows.

The test fixtures are small Istat answers, trimmed, plus one adapted file;
see `tests/fixtures/NOTICE.md` in the source repository. This project is not
affiliated with or endorsed by Istat.

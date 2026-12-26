# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.4.0] - 2026-12-26

### Fixed

All of these faults are in every release so far.

- A client kept open while Istat publishes a release (a notebook, a scheduler)
  left the label of the new edition empty with `labels=True`, in `data`, the
  exports and `update_csv`, because it kept the list of codes it had read
  before. When an answer holds codes without a label, it now reads the list
  again: one more request for the call, however many codes they are, and none
  for the same codes later. A mapping key that names the new edition was refused
  by a client that had read the list before the release; now the list is read
  again before codes are refused, so a call with a misspelt code can cost a
  request too. Codes without a label in the list just read are named in a
  warning. **Files to repair: those with `labels=True` in which a row has a code
  but the label next to it is empty (`edition` filled, `edition_label` empty).
  An update fills these cells in its look-back window at most, and only if
  something else changed there. Delete the file and create it again, or fill the
  cells with the lines below, which cost one request. Codes and values are
  right. A script that makes a new client on each run is not affected.**

  ```python
  import pandas as pd
  from istat import Istat

  path, flow = "unemployment.csv", "151_874"
  istat = Istat()
  table = pd.read_csv(path, dtype=str, keep_default_na=False)
  for column in table.filter(regex="_label$"):
      dimension = column.removesuffix("_label")
      names = istat.codes(flow, dimension).set_index("code")["name"]
      empty = table[column] == ""
      table.loc[empty, column] = table.loc[empty, dimension].map(names)
  table.to_csv(path, index=False, lineterminator="\n")
  ```

- On the command line, a dimension given twice in `--dims` kept only the last
  code without a word: `"SEX=1;SEX=2"` asked for 2 alone. It is an error now, and
  the message shows the form for several codes, `SEX=1+2`. **Files made with
  such a command hold only the last code in that dimension's column: run
  the command again with the codes joined. `update-csv` then adds the missing
  series with their full history (from `--start` on, if given).**
- `dimensions()` counted codes without data as codes with data, and a mapping
  key could name one. Istat's list also holds the parents of the codes with
  data: for the dataflow `149_577_DF_DCSC_OROS_1_1`, 27 codes of economic
  activity where 26 have data. For `78`, the parent of `782`, Istat has no
  records, and for the two together it sends those of `782` alone, so the table
  came back empty or shorter without a word. Such a code now raises `ValueError`,
  as other codes without data do, and the message names all of them in the
  dimension. **A call or an update whose mapping holds such a code stops until
  the code is taken out. Stored files need no repair.**
- The look-back of `update_csv` goes back by calendar years: every 365 days are
  one. When it crossed a 29 February it started one day late, and Istat leaves
  out a period that starts before the day asked for. For annual data that end in
  2025 the request started on 2 January 2023, so a revision of 2023 was missed;
  for quarterly and monthly data it was the oldest quarter or month of the two
  years. In a file whose dates run into the future (projections) the look-back
  counts from today, no longer from the last of those dates, which left the years
  before unread. **Files to repair: the next `update_csv` reads the period again.
  A file that has gone on to the next year since needs one run with an earlier
  `start`, such as `start="2023"`, and one of projections a run with the first
  year projected as `start`.**
- An `end` in the year 9999 (`"9999-12-31"`, `"9999"`) works together with a
  `start`, and so on every run of `update_csv`: the second run failed with an
  `OverflowError`. It means no end, and none is sent to Istat.
- A mapping key that leaves every dimension open (`{}`,
  `{"ref_area": None}`, `--dims "ref_area="`) asks for the whole dataflow, as no
  key does. For a dataflow with exactly three dimensions, such as `22_293`
  (demographic indicators), the request went to an address without the
  dataflow, and the call stopped with Istat's error `Invalid structure: data`.
  With wrapkit 0.11.0 to 0.11.4 the same happened to the key string `".."`. No
  file was written or changed by such a call.
- A complete structure message was refused as "not XML" when a chunk of the
  answer ended right after one of two tags inside it. This could stop
  `dimensions`, `codes`, `build_key`, `availability`, `last_updated`, mapping
  keys and `labels=True`.

### Changed

- `start` and `end` take a day in every spelling with one reading, not only
  `2026-11-13`: `20261113`, `2026/11/13`, `2026-11-13T00:00:00` and
  `13/11/2026` too. A day with two readings, such as `01/11/2026`, is refused as
  before, and the message names both.
- `labels=True` with `tidy=True` or `wide=True` no longer asks for the list of
  codes: these shapes hold no labels, so the request was spent for nothing.
- The lock file moves to wrapkit 0.11.8; the requirement is unchanged.

## [0.3.0] - 2026-12-24

### Fixed

- `end` is now really the last period returned. Istat's service sends later
  periods too: for the monthly unemployment rate, `end="2024"` returned data to
  2025-12, and `end="2024-06"`, `"2024-Q2"` or `2024-06-30` returned 2024-07,
  without a warning. The client now drops every period that starts after the one
  `end` names, in `data`, the exports, `new_observations`, `update_csv` and the
  command line. With `end`, `last_n` counts back from `end` (it counted from the
  later periods Istat added). A row whose period label is not recognised is
  kept, and a warning is logged. **Extracts made with `end` may hold rows after
  it, and `update_csv` never deletes stored rows: remove them, or delete the
  file and create it again.**
- `update_csv` stores new series with their full history. In a dataflow with an
  `EDITION` dimension, and a key that leaves the edition open, each release adds
  a series; the look-back fetched only its last years (about 730 days before the
  earliest last stored date), and later runs never filled the gap. The client
  now asks once more, without a start, for the series that are not in the file
  yet; a run without new series is still one request. With an explicit `start`,
  new series still begin there. **Series that were stored short stay short: to
  repair a file, run `update_csv` once with `start` set to the first period you
  want (`start="2004"` for the unemployment rate), or delete the file and create
  it again.**

### Changed

- `update_csv` runs on wrapkit's shared update, `wrapkit.incremental.update_frame`,
  instead of chaining `read_existing`, `select_new`, `upsert` and
  `write_frame` itself. What it adds, keeps and returns is unchanged (the
  look-back window, the key, the compared columns and the shape check with its
  message), but:
  - the first run sorts the rows by the key, as later runs already did (it
    used to keep the fetch order);
  - a stored file with other columns than the fresh rows (labels switched on
    or off, other attributes) raises `wrapkit.incremental.SchemaChangeError`
    instead of being merged into a mixed file.
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`).
- Require wrapkit 0.10 (`wrapkit>=0.10,<0.11`). Every answer the client
  receives is now recorded with its time and hashes, and the client can record
  and replay snapshots; files written through `wrapkit.io.write_frame` are now
  the same bytes on every run and OS (CSV with `\n` line endings).

## [0.2.0] - 2026-12-18

### Changed

- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `Istat` is built on wrapkit's `BaseClient`, which now provides the session
  handling, the User-Agent, the timeouts (30 seconds to connect, then
  `timeout` for the answer), the retries of 502/503/504 answers and dropped
  connections, and the throttle at `RATE_LIMIT`. The constructor, methods,
  return values, exceptions and their messages, log lines, `repr` and the
  CLI are unchanged. Small differences:
  - the client gains `user_agent`, `connect_timeout` and `retries`
    attributes, and `session` is a property: assigning a session makes the
    client send through it, as before;
  - the User-Agent carries the installed distribution's version
    (`istat-client/0.1.0`; it said `0.1`) and is sent with each request
    rather than set on the session's headers, so a caller's session that
    has no User-Agent of its own, or only `requests`' default one, now sends
    the client's (a session with its own User-Agent keeps it);
  - a transport error (`requests.ConnectionError`, ...) raised while
    sending is re-raised as the same type without the original chained to
    it; one raised while reading the body is unchanged.
- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.
- Code moved to the standard wrapper layout: `core.py` is split into
  `cli.py` (the Fire CLI, `main()` and `cli()`, moved from `__main__.py`),
  `client.py` (`Istat`, `BASE_URL`, `RATE_LIMIT`), `exceptions.py`
  (`IstatError`, `BotChallengeError`), `parsing.py` (dataflow references,
  keys, structure messages, `AGENCY`, `KeySpec`), `frames.py` (labels, tidy
  shape) and `incremental.py` (look-back and upsert); the tests are split
  likewise. The console script now targets `istat.cli:cli`. Public imports
  from `istat` are unchanged.
- Pre-commit hooks are pinned to commit SHAs (ruff and codespell at the
  versions in `uv.lock`) and now also run validate-pyproject, uv-lock, zizmor,
  actionlint and check-github-workflows.
- An `.editorconfig` and a pull request template were added.

### Security

- Every action in the CI and Docs workflows is pinned to a commit SHA, the
  workflows no longer keep the GitHub token in the checkout
  (`persist-credentials: false`) and run with read-only contents permission
  (the Pages deploy job alone may write to Pages and request an OIDC token),
  and Dependabot waits seven days after a release before proposing it
  (`cooldown`).

## [0.1.0] - 2026-12-11

### Added

- `Istat` client for the Istat SDMX web service (IstatData,
  `esploradati.istat.it/SDMXWS/rest`, agency `IT1`, no key): `dataflows`
  (searched in English and Italian), `dimensions` and `codes` (the codes with
  data, optionally within a partial key), `build_key` (codes checked),
  `data`, `availability` and `last_updated`, the
  `to_csv`/`to_excel`/`to_parquet`/`to_json` writers, `new_observations` and
  `update_csv`.
- Structures come from one `availableconstraint` request (code lists cut to
  the codes with data), not the full `references=all` structure, which runs
  to over 10 MB for a single dataflow.
- Data as SDMX-CSV 1.0 by content negotiation (Istat answers
  `format=csvfilewithlabels` with a header and no rows); `labels=True` adds
  the dimensions' labels from the structure.
- The typed long frame, a wide frame and the tidy shape (`unit` from
  `UNIT_MEAS` with `UNIT_MULT` folded in); polars output (`as_polars=True`,
  `polars` extra). SDMX parsing from `wrapkit.sdmx`.
- `RATE_LIMIT`: 4 requests a minute (one every 15 s), under Istat's 5 a
  minute per address, counted over every request and shared by every client
  in the process; a faster `requests_per_second` raises `RateLimitError`.
  502/503/504 answers are retried once; a 429 or 500 is not.
- `BotChallengeError` for a bot challenge or block page, which the client
  never tries to pass; `IstatError` for other error answers. "No records"
  answers are empty frames.
- A structure message is read up to its closing tag, so a connection the
  service leaves open after it does not stall the client.
- Incremental CSV updates (long or tidy) that re-fetch a look-back window
  (`lookback_days`, 730 by default) and upsert.
- python-fire CLI (`istat`) with `dataflows`, `dimensions`, `codes`,
  `build-key`, `availability`, `last-updated`, `data` and `update-csv`;
  UTF-8 output when piped on Windows.
- No response cache: nothing is stored on disk unless exported.
- Network-mocked test suite on trimmed Istat answers, one opt-in live test,
  Sphinx docs.

[Unreleased]: https://github.com/hmorao95/istat-client/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/hmorao95/istat-client/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hmorao95/istat-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/istat-client/compare/b06b927140a7...v0.2.0
[0.1.0]: https://github.com/hmorao95/istat-client/tree/b06b927140a7

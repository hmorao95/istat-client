# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`istat-client` is a small, typed Python wrapper for the SDMX web service of
Istat, the Italian National Institute of Statistics (IstatData,
`https://esploradati.istat.it/SDMXWS/rest`). The import package is `istat`
and the command is `istat`. It follows the design of
[`pyoecd-client`](https://github.com/hmorao95/pyoecd-client) (another SDMX
wrapper): one client class (`Istat`), typed pandas DataFrames with an opt-in
tidy shape and polars output, CSV/Excel/Parquet/JSON export, incremental CSV
updates and a python-fire CLI. There is no response cache.

Layout:

- `src/istat/`: the package.
  - `__init__.py`: re-exports the public API and holds `__version__`.
  - `__main__.py`: `python -m istat`, which runs `istat.cli.cli`.
  - `cli.py`: the Fire CLI (`_Cli`, `main()`) and the console-script target
    `cli()`, which also makes piped output UTF-8.
  - `client.py`: the `Istat` client, `BASE_URL`, `RATE_LIMIT`; the only
    module that makes HTTP requests.
  - `exceptions.py`: `IstatError`, `BotChallengeError` (and wrapkit's
    `RateLimitError`, re-exported).
  - `parsing.py`: dataflow references, keys, structure messages, `AGENCY`,
    `KeySpec`, code checks (no HTTP).
  - `frames.py`: dimension labels, the cut at the end bound and the tidy
    shape (no HTTP).
  - `incremental.py`: the look-back window and the upsert for `update_csv`
    (no HTTP).
- `tests/`: network-mocked pytest suite, plus one test marked `live`.
  `tests/fixtures/` holds small Istat answers, trimmed, and one adapted file
  (see its `NOTICE.md`; Istat's CC BY 4.0 allows redistribution with credit).
- `docs/`: Sphinx site (the Docs workflow builds it; Pages deploys only once
  the repo is public).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
a PyPI dependency (`wrapkit>=0.11,<0.12`): the package logger and CLI log
handlers; the HTTP client base class (`wrapkit.client.BaseClient`: the
session, User-Agent, timeouts, retries and throttle); the tidy frame and
polars conversion; the incremental helpers; the file writer, the Fire
helpers and the `main()` runner; and **all SDMX parsing** (`wrapkit.sdmx`:
flow references, keys, periods, structure and availability, SDMX-CSV,
`to_tidy`/`to_wide`). Fix shared bugs there, release it to PyPI, then bump
the requirement here. Do not copy SDMX parsing into this package.

What stays here: the endpoints and request building, Istat's quirks (the
`availableconstraint` structure request, `LAST_UPDATE` from the dataflow,
SDMX-CSV by `Accept` header, labels joined from the structure, reading a
structure message up to its closing tag, the Italian dataflow names, the
`UNIT_MEAS` unit), the error handling (bot challenge, 403/429 advice, 422),
the look-back update and the CLI.

## Setup

```bash
uv sync
uv run istat --help
```

No API key is needed, and the test suite needs no network.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # also checks pyproject == CITATION == README == __version__
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
uv lock --check
```

`uv run pytest` also enforces test coverage >= 95% (`fail_under` in
`[tool.coverage.report]`). CI runs the checks and the docs build on
Python 3.12.

`uv run pytest -m live` runs one smoke test against the real API (two
requests, 15 s apart); CI does not.

The pre-commit hooks run most of these checks too. Run them with
`uvx pre-commit run --all-files`, or `uvx pre-commit install` once to run them
on every commit. Every hook is pinned to a commit SHA; ruff and codespell match
the versions in `uv.lock`. Besides ruff, codespell, mypy, ty and the file
checks, they run validate-pyproject, uv-lock (the lockfile is current), zizmor
and actionlint (workflow security and correctness) and check-github-workflows
(the workflow schema).

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.

`.python-version` pins the local environment to Python 3.12, the supported
floor. CI runs the checks there by setting `UV_PYTHON` for the job. Keep that
variable.

## The API, as found

Checked live on 11 December 2026 with fourteen small, sequential requests
(at least 15 s apart), plus the live smoke test.

### Limits and terms

- **5 queries a minute per IP**; beyond that "an access block lasting between
  1 and 2 days is activated" (Istat's
  [SDMX web services page](https://www.istat.it/en/classifications-and-tools/sdmx-web-services),
  read 2026-12-11). A block costs the user days, so the client stays well
  under it.
- `RATE_LIMIT = RateLimit(per_minute=4)` (one request every 15 s) with
  throttle key `esploradati.istat.it`. Every request counts, structure
  queries and retries included. Keep every request behind the throttle, and
  keep live exploration to a handful of requests, at least 15 s apart.
- What a block looks like was not seen (and must not be provoked). The
  client gives 403/429 answers a message about the limit and raises
  `BotChallengeError` for an HTML page that mentions a captcha or challenge
  on 403/429/503, or a `cf-mitigated: challenge` header. Never add code that
  tries to pass one.
- Terms: Istat's legal notes (`https://www.istat.it/note-legali/`) put all
  published content under CC BY 4.0 unless stated otherwise; credit Istat,
  link the licence, say what changed. The English open-data page still says
  CC BY 3.0. Logos and third-party content are excluded.
- The older host `sdmx.istat.it/SDMXWS` is the "old web service"; Istat told
  users to move to `esploradati.istat.it/SDMXWS` by the end of 2022. Use the
  new one only.

### Endpoints

- **Server:** NSI Web Service v9.11 (an XML comment in structure messages)
  on IIS. Answers carry `Cache-Control: no-store,no-cache`, no CDN.
- **Dataflow list:** `dataflow/IT1/all/latest?detail=allstubs` is 2.3 MB,
  5,081 dataflows, about a minute. Each stub has id, agency `IT1`, version
  `1.0` and names in `en` and `it`, but no `Structure` reference and no
  annotations. Memoized per client. Many ids come in pairs: `151_874` and
  `151_874_DF_DCCV_TAXDISOCCUMENS1_1` (same name).
- **Full structure:** `dataflow/IT1/151_874/latest?references=all` passed
  10 MB in three minutes and timed out (whole code lists: `CL_ITTER107`
  holds every municipality, plus categorisations). Do not use it.
- **Structure used:** `availableconstraint/IT1,151_874,1.0/all/all/all?mode=available&references=all`
  (77 kB) brings the dataflow (with its annotations), the DSD, partial
  concept schemes, the dimensions' code lists cut to the codes with data
  (`isPartial="true"`; the attributes' code lists are not included) and an
  "actual" `ContentConstraint` (`id="CC"`, agency `SDMX`) with an
  `obs_count` annotation, the codes per dimension and the time range. The
  constraint has **no `validFrom`**. A partial key in place of the first
  `all` narrows the codes. The code lists also hold the parents of the codes
  with data (seen on 25 December 2026: `149_577_DF_DCSC_OROS_1_1` lists 27
  codes of `CL_ATECO_2007`, its constraint 26; the other is 78, the parent of
  782). A query for 78 is a 404 `NoRecordsFound`, and one for `78+782` brings
  the rows of 782 alone (asked on 26 December 2026), so a mapping with such a
  code is refused. Count, list and check codes with `_codes_with_data`.
- **Last update:** the dataflow's `LAST_UPDATE` annotation
  (`2026-12-02T09:04:36.729Z`). `last_updated()` asks for
  `dataflow/IT1/{id}/latest` alone (checked by the live smoke test).
- **Stalled connection:** once, the availableconstraint answer arrived whole
  (headers and the complete XML) but the connection stayed open without the
  chunked terminator, so curl timed out; another attempt received nothing.
  The client streams answers and stops reading a structure message at its
  closing tag (`_read`), `</message:Structure>`: the dataflow inside has a
  `<structure:Structure>` element, and an answer can be split anywhere.
- **Dimensions** (unemployment rate): `FREQ`, `REF_AREA`, `DATA_TYPE`,
  `ADJUSTMENT`, `SEX`, `AGE`, `EDITION` (a code per release, `2026M12G2`),
  then `TIME_PERIOD`. Attributes: `OBS_STATUS`, `NOTE_*`, `BASE_PER`,
  `UNIT_MEAS` (not `UNIT_MEASURE`) and `UNIT_MULT`, all empty in that
  dataflow.
- **Data:** `data/IT1,{id}[,{version}]/{key}`; keys need exactly one part per
  dimension.
  - **`format=csvfilewithlabels` is broken:** HTTP 200 with the SDMX-CSV 2.0
    header (every component followed by a label column, period and value
    included) and **no rows**, for keys that do have data.
  - `Accept: application/vnd.sdmx.data+csv;version=1.0.0` works: SDMX-CSV
    1.0, `DATAFLOW` (`IT1:151_874(1.0)`), then the component ids, no labels.
    The client uses it and joins labels from the structure on request.
  - `format=jsondata` works (SDMX-JSON 2.0); unused.
  - **`endPeriod` lets later periods through** (seen on 23 December 2026, one
    monthly dataflow): `2024` answers to 2025-12; `2024-06`, `2024-Q2` and
    `2024-06-30` answer to 2024-07. `startPeriod` was exact, and a period that
    starts before it is left out: `2021-11-15` began at 2022-Q1 (quarterly
    dataflow, 25 December 2026), so the look-back goes back by calendar years
    (`_lookback_start`). The client cuts
    the answer (`_until`) and, with an end, counts `last_n` itself.
  - `startPeriod` (`2026-08`) and `lastNObservations` work. Rows come
    unsorted (latest first with `lastNObservations`); the client sorts by
    key, then date.
  - Monthly periods are `2026-10`.

### Errors (plain text bodies)

- **404 `NoRecordsFound`:** nothing matches the key. The client returns an
  empty frame.
- **400 `Invalid structure: data`:** the path is `data/`, without a dataflow
  (asked on 26 December 2026). `requests` makes it of `data/IT1,{id}/..`, so a
  key of dots alone goes out as `all` (`_key`).
- **422 `Not enough key values in query, expecting 7 got 3`:** wrong number
  of key parts (the OECD's NSI says 403 for this; Istat says 422).
- **429 / 403:** not seen; either could mean the limit. Never retried
  (`RetryPolicy.statuses` is 502/503/504 only, and a 500 from a heavy query
  is not retried either).

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff
  `EM`). Service errors are `IstatError` (a `RuntimeError`).
- **HTTP**: `Istat` subclasses wrapkit's `BaseClient`, which owns the
  session, the User-Agent, the timeouts (30 s to connect,
  `default_connect_timeout`; `timeout` for the answer), the retries
  (`retry_policy`: 502/503/504 and dropped connections) and the throttle
  (`rate_limit`, `throttle_key`), all declared as class attributes. Every
  request goes through the single `Istat._request` choke point, which sends
  it with `BaseClient._send` (streamed), turns a 404 `NoRecordsFound` into
  `""` when `missing_ok`, and reads and decodes the body. The `_check` hook
  raises for bot challenges and error answers with Istat's messages. Tests
  mock `_request` (or put a fake session underneath); never hit the network
  in the default test run.
- **XML**: parsed with the standard library through `wrapkit.sdmx.parse_xml`,
  whose docstring explains why that is safe.
- **No caching**: never store API answers on disk; do not add a response
  cache. The only memos are in-memory, per client: the dataflow list and the
  structures. A structure is read again when a mapping or an answer holds codes
  that it lacks (`build_key`, `_labels`): once for a call, however many codes,
  and never in a call that has just read it.
- **CLI entry point**: the console script targets `istat.cli:cli`,
  which returns None (a non-None value would be printed again by `sys.exit`
  and exit 1).
- **Imports**: this package never imports fire directly; wrapkit's CLI helpers
  import it lazily.

## Writing for human readers

Code comments, docstrings, the docs, changelog entries, commit messages and PR
descriptions are read later by someone who was not in the session that wrote
them. Write for that person.

- Base what you write on the final code and on facts you have checked. Start
  with the behaviour a user sees, or the problem being fixed, then explain the
  implementation. Use the real names of functions, files and parameters.
- Leave out discarded alternatives, intermediate edits, which tools or local
  commands were run, branch or draft status and the history of the session,
  unless the reader needs them.
- A PR description says what changed and why. Don't list the checks CI already
  runs; add what a reviewer cannot see in CI, such as a run against the live
  API or a decision about the data terms.
- Keep existing comments that are still useful; change them only when your
  change makes them wrong.
- Before finishing, reread each text you changed as someone without the
  session's context.

## Code review

- Be thorough. Report bugs, regressions, missing or weak tests, unclear code,
  needless complexity and departures from this guide.
- Number the findings, order them from most to least severe, give the file and
  line of each and mark each one blocking or non-blocking.
- Review the change: don't report unrelated problems that were already there.
  The rules in this guide that only concern an agent's workflow don't apply to
  human authors.

## Tests

- Tests are split by module (`tests/test_<module>.py`), with the live test in
  `tests/test_live.py`.
- Feed the fake service in `tests/fakes.py` (`FakeIstat.request`, which
  routes paths to fixtures and treats unknown data paths as "no records"; it
  ignores `startPeriod`, so assert on the parameters sent) by monkeypatching
  `Istat._request` (the `client` fixture in `tests/conftest.py`), or pass a `FakeSession` of
  streamed `FakeResponse`s.
- `tests/conftest.py` records wrapkit's sleeps and clears the shared throttle
  state with `wrapkit.testing`'s fixtures (`wrapkit_sleeps`,
  `wrapkit_fresh_throttles`), so the 15 s spacing costs nothing in tests.
- New fixtures: keep them small, credit Istat and list them in
  `tests/fixtures/NOTICE.md`, saying whether they were trimmed or adapted.
- CLI tests drive fire directly: `fire.Fire(istat.cli._Cli, command=[...])`, with
  `istat.cli.Istat` patched to the fake-backed client.
- Add tests for every new behavior; keep coverage healthy.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, Istat's CC BY 4.0
terms and credit line are stated, and nothing that Istat's terms forbid
redistributing is committed or shipped in the package.

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer):
  1. Move the `[Unreleased]` changelog items under a new version.
  2. Bump the version in `pyproject.toml`, `src/istat/__init__.py`,
     `CITATION.cff`, the README citation and `uv.lock` (`uv lock`).
  3. Commit, push and wait for CI.
  4. Run `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- Publishing a GitHub release runs `.github/workflows/publish.yml` (Trusted
  Publishing, environment `pypi`), which checks that the tag,
  `pyproject.toml`, `CITATION.cff` and `__version__` agree and uploads the
  build to PyPI as `istat-client`.
- Every workflow pins its actions to commit SHAs. Dependabot keeps them
  current, proposing a release once it is seven days old (`cooldown` in
  `.github/dependabot.yml`).

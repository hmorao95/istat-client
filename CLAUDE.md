# CLAUDE.md

This project's agent instructions live in [AGENTS.md](AGENTS.md). Read and follow
them.

@AGENTS.md

Key reminders for this repo:

- Run the full quality gate before committing (see AGENTS.md).
- Branch, open a PR, squash-merge when CI is green.
- Commit as the repository owner.
- Istat allows 5 queries a minute per address and blocks an address that
  sends more for one to two days; the client sends at most 4 a minute and
  counts every request. Keep live exploration to a handful of requests, at
  least 15 s apart; the test suite never touches the network.
- Never ask for `references=all` on a dataflow (over 10 MB); the client uses
  `availableconstraint`.
- Never try to get past a bot challenge; the client raises
  `BotChallengeError`.
- Releases bump the version in `pyproject.toml`, `src/istat/__init__.py`,
  `CITATION.cff`, the README citation and `uv.lock` together; publishing a
  GitHub release uploads to PyPI (`publish.yml`).
- Citation and data terms: keep `CITATION.cff`, the README citation and the README
  "Data and terms" section up to date; commit or ship nothing that Istat's terms forbid redistributing.

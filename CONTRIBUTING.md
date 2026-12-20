# Contributing

## Branches and merging
- `main`: released versions only. Changed only by ONE pull request per release, from `int-<version>`.
- `int-<version>` (e.g. `int-0.6.0`): integration branch of the next release; `__version__` in `fllink/__init__.py`
  must match. Every push runs the full CI.
- Work branches: `feat/<topic>`, `fix/<topic>`, `ci/<topic>`, `docs/<topic>`, `refactor/<topic>`. When done, run the
  fast checks locally (`pytest`, `ruff check .`, `codespell`, `python .github/scripts/check_conventions.py
  origin/int-<version> HEAD`) and merge straight into `int-<version>`, no pull request. Prefer a fast-forward
  (rebase the work branch first); delete the work branch afterwards.

## Commit subjects
[Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/): `<type>(<scope>): <summary>`

- English, imperative, lowercase start, at most 72 characters, no period at the end, no version prefix
- Types: `feat` `fix` `docs` `ci` `build` `test` `refactor` `perf` `chore` `revert`
- Scopes (optional): `tap` `connector` `export` `mixer` `style` `notes` `mcp` `cli` `sdk` `knowledge` `fl-script` `platforms` `mac` `windows` `release`
- Breaking change: `feat(sdk)!: ...`
- Body: what and why, wrapped at about 72 characters. Trailer: `Co-Authored-By` only.

Examples:

```
feat(tap): open the window when a job starts
fix(connector): keep long jobs alive on Windows
chore(release): 0.6.0
```

## The release pull request
- One per version: `int-<version>` into `main`, title `chore(release): <version>`.
- Body: the template (Summary, Changes, Tests, Live test), listing the changes of the version.

## Public repository: no non-public links
Commits, pull requests, docs and code contain no links or paths that only the author can open: AI chat sessions or
project threads, tool-generated footers, local user folders (`C:\Users\<name>`, `/Users/<name>/`, `~/git/<repo>`).
Use repository-relative paths and public URLs.

CI checks all of this (`.github/scripts/check_conventions.py`); run it locally with
`python .github/scripts/check_conventions.py origin/int-0.6.0 HEAD`.

# AGENTS.md

This file provides guidance to Agentic Code when working with code in this repository.

## What this is

A Home Assistant custom integration (`custom_components/idf_mobilite`,
HACS-installable) for Île-de-France Mobilités real-time departures and traffic
messages, through the PRIM API (SIRI Lite `stop-monitoring` and
`general-message`, Navitia `line_reports` as fallback) and the IDFM open data
reference datasets (`arrets-lignes`, `referentiel-des-lignes`). Requires
Python 3.14.2+ and Home Assistant 2026.12.2+. Declared quality scale is
**platinum** (`manifest.json`).

The Lovelace cards live in a separate repository,
[FiveElements/ha-idf-mobilite-cards](https://github.com/FiveElements/ha-idf-mobilite-cards).
They read the attributes of the `next_departure` sensor: the shape of
`departures`, `messages` and `lines` is a **contract** with that repository.
Changing or removing a key there is a breaking change for the cards; adding one
is not.

## Commands

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-test.txt

.venv/bin/pytest tests -q                              # full suite (Linux/macOS only)
.venv/bin/pytest tests/test_init.py -q                 # one file
.venv/bin/ruff check custom_components tests fuzz scripts
.venv/bin/ruff format --check custom_components tests fuzz scripts
.venv/bin/mypy custom_components/idf_mobilite
pip install -r requirements-docs.txt && mkdocs serve   # http://127.0.0.1:8000
```

CI uses **Python 3.14** and pins `pytest-homeassistant` (Home Assistant's own
test package, versioned like Home Assistant) in `requirements-test.txt`; it must
match the oldest row of `.github/workflows/ci.yml` and `hacs.json`'s
`homeassistant` floor. Do not install `pytest-homeassistant-custom-component`
alongside it (it ends at 2026.10 and its fixtures overlap). `pyproject.toml`
disables the respx pytest plugin: Home Assistant aliases `httpx` on import and
refuses once `httpx` is already loaded.

Lint, docs and fuzz install with `--require-hashes` from
`requirements-{lint,docs,fuzz}.txt`, compiled from their `.in` by
`scripts/lock.sh` (in Docker). The test job is deliberately **not**
hash-locked: such a lock must carry Home Assistant's exact pins.

`fuzz/fuzz_parser.py` is an Atheris harness for `parser.py`, run for a minute
by the CI `Fuzz` job: the parsers never raise on arbitrary JSON or on
structured SIRI/Navitia answers with fuzzed leaves, and what they return keeps
the documented keys and types. It loads `parser.py` by path, so it needs no
Home Assistant.

`.github/workflows/validate.yml` runs `hassfest` and HACS validation (also
weekly). Pushes to `main` publish the MkDocs site (`docs.yml`); pull requests
build it with `mkdocs build --strict`. `scorecard.yml` keeps
`permissions: read-all` at the top because `publish_results` refuses any
top-level write scope; every other workflow is `contents: read` at the top and
grants write scopes per job. Actions are pinned by commit SHA with the version
in a trailing comment; Dependabot updates them (7-day cooldown) and its PRs
squash-merge themselves once every check and commit status is green
(`dependabot-automerge.yml`), except major updates, which
`dependabot-metadata.yml` labels `major-update` for a human. A merge made with
`GITHUB_TOKEN` triggers no push workflow, so the merger dispatches CI,
Validate, CodeQL and Docs on `main` (`workflow_dispatch` is GitHub's
exception). `cancel-in-progress` applies off `main` only: `release.yml`
waits for every required check of the tagged commit, Build included.

`main` is protected: changes go through a pull request and need the checks
`Ruff`, `Tests`, `Fuzz`, `hassfest`, `HACS`, `Analyze (python)`,
`Analyze (actions)` and `Build`. Admins bypass it. `Tests` aggregates the
matrix; require it, never a `Tests (HA ...)` row.

### Windows

Home Assistant imports `fcntl`, so the suite cannot run natively. Docker
Desktop (or WSL) is the local stand-in for CI; do not claim a change is tested
until this (or Ubuntu CI) has run:

```bash
MSYS_NO_PATHCONV=1 docker run --rm \
  -v "$PWD:/src" -v ha-idf-mobilite-pip:/root/.cache/pip -w /src \
  python:3.14-bookworm bash -lc '
    pip install -q pytest-homeassistant==2026.12.2 pytest-cov==7.1.0 mypy==1.18.2 ruff==0.17.6
    pytest tests -q --cov=custom_components.idf_mobilite --cov-fail-under=95
    mypy custom_components/idf_mobilite
  '
```

### Releasing

`git tag vX.Y.Z && git push origin vX.Y.Z` on a commit of `main`. The release
workflow waits for the required checks of that commit (and refuses a tag off
`main` or a red commit), then stamps the tag, the only version, into the
`manifest.json` inside `idf_mobilite.zip`, which HACS installs
(`zip_release`). The repository's `manifest.json` and `pyproject.toml` stay at
`0.0.0` on purpose; do not bump them.

## Architecture

| Module | Role |
| ------ | ---- |
| `api.py` | `PrimClient` and `OpenDataClient`. No Home Assistant import; takes the injected aiohttp session; raises `PrimAuthError` (401/403), `PrimRateLimitError` (429), `PrimNotFoundError` (404), `PrimError` (anything else, transport, non-JSON). |
| `parser.py` | SIRI Lite and Navitia parsing. No Home Assistant import. Every field is read through `_text` / `_dicts` / `_get`; a malformed visit or message is skipped. |
| `coordinator.py` | One per entry. Polls every quay of every stop (4 at a time), fetches line reference data (missing lines at once, all lines daily), traffic messages per line on their own interval. Builds a `StopData` per stop subentry. |
| `entity.py` | Base entity; one `SERVICE` device per stop subentry. |
| `sensor.py` / `binary_sensor.py` | `next_departure` (the cards' entity), `minutes_until_next`, `traffic_messages`, `disruption`. |
| `config_flow.py` | Key (validated by a real `stop-monitoring` call), reauth, reconfigure, options, stop subentry flow (search, select, configure, reconfigure). A stop entered by id gets its lines from one `stop-monitoring` call. A stop sharing a quay with another is a duplicate. Reauth/reconfigure refuse another entry's key and reload once: the update listener reloads on a changed key, the flow only when the key is unchanged or the entry is not loaded. |
| `diagnostics.py` | Entry, stops and data, key redacted. |

`entry.runtime_data` is the `IdfMobiliteCoordinator`.

## Invariants worth knowing

- **The API key travels in the `apikey` header only**, never in a URL, a log
  line or an exception message; error messages carry the resource and the
  exception type, not `str(err)` of transport errors. Redirects are not
  followed, so the key cannot leave for another host.
- **One failing quay never blanks a board.** Each quay keeps its last good
  answer; when it fails, its departures still ahead stay on the board for
  `STALE_DEPARTURES_MAX_AGE` (30 min) after that answer, `errors` names the
  quay, and the transition is logged once. `UpdateFailed` (entities
  unavailable) only when no quay has anything to show: first refresh, or every
  answer too old. `last_update` is the oldest answer shown. Only
  `stop-monitoring` in 401/403 raises `ConfigEntryAuthFailed`.
- **A 429 pauses polling** for `RATE_LIMIT_PAUSE` (2 min), whichever PRIM
  resource answered it; the board is rebuilt from the quays' last answers.
- **Messages are secondary.** Each line has its own last attempt and error: a
  failure (auth included, SIRI or Navitia) keeps that line's last messages,
  adds `<line>: <error>` to `errors` and never fails the update or starts a
  reauth. The cache is refiltered on `valid_until` every cycle. A 404 on
  `general-message` falls back to Navitia, because PRIM has answered 404 there
  for valid lines. Followed lines: the filter, else the stop's lines plus those
  seen in its departures.
- **Only line-level disruptions are messages.** Navitia `/line_reports` also
  returns every disruption of the stops a line serves; the parser keeps those
  the line links (`line_reports[].line.links`) or whose `impacted_objects`
  are the line or one of its routes. A SIRI message naming only stops is
  skipped. Equipment outages (lift, escalator) are never `perturbation`.
- **Line reference data**: a line absent from `referentiel-des-lignes` is asked
  again only at the daily refresh; an open data failure is retried after
  15 min.
- **Open data queries are built from user input** (`search_stops`): quotes and
  backslashes are dropped so the ODSQL literal cannot be closed, and line ids
  are kept only if alphanumeric.
- **Large attributes are unrecorded** (`_unrecorded_attributes`): the board
  changes every minute.
- **No real place tied to a person** in code, tests, docs or commits: tests use
  synthetic stops (`Gare Démo`, quay `900001`), docs use large public
  interchanges.

## Quality scale

`custom_components/idf_mobilite/quality_scale.yaml` is the checklist. Silver is
held by `--cov-fail-under=95`; Platinum by `mypy --strict`. Change the code
*or* the comment, not the status alone.

## Conventions

- Ruff with `D` (pydocstyle, pep257): every module, class and function needs a
  docstring; line length 88; target `py314`. Tests are exempt from
  `D100/D103/D104`.
- Config flow schemas use `probatio` (not `voluptuous`); the key field is a
  `probatio.Secret`.
- Comments explain *why*, usually naming the failure mode the code prevents.
- New user-facing strings go in both `translations/en.json` and
  `translations/fr.json`. Config-flow fields need `data_description`.
- `README.md` and `docs/` are the user documentation, in French; keep their
  claims honest and update them alongside behaviour changes.
- Tests use `FakeServers` (`tests/conftest.py`): the real clients run against
  in-memory PRIM and open data through an injected session. Override a resource
  with `servers.set(name, (status, body) | handler | exception)`.

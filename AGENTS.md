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
by the CI `Fuzz` job: the parsers never raise on arbitrary JSON, and what they
return keeps the documented keys. It loads `parser.py` by path, so it needs no
Home Assistant.

`.github/workflows/validate.yml` runs `hassfest` and HACS validation (also
weekly). Pushes to `main` publish the MkDocs site (`docs.yml`); pull requests
build it with `mkdocs build --strict`. `scorecard.yml` keeps
`permissions: read-all` at the top because `publish_results` refuses any
top-level write scope; every other workflow is `contents: read` at the top and
grants write scopes per job. Actions are pinned by commit SHA with the version
in a trailing comment; Dependabot updates them and its PRs squash-merge
themselves once every check is green (`dependabot-automerge.yml`).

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
| `coordinator.py` | One per entry. Polls every quay of every stop (4 at a time), fetches line reference data (missing lines at once, all lines daily), traffic messages on their own interval. Builds a `StopData` per stop subentry. |
| `entity.py` | Base entity; one `SERVICE` device per stop subentry. |
| `sensor.py` / `binary_sensor.py` | `next_departure` (the cards' entity), `minutes_until_next`, `traffic_messages`, `disruption`. |
| `config_flow.py` | Key (validated by a real `stop-monitoring` call), reauth, reconfigure, options, stop subentry flow (search, select, configure, reconfigure). |
| `diagnostics.py` | Entry, stops and data, key redacted. |

`entry.runtime_data` is the `IdfMobiliteCoordinator`.

## Invariants worth knowing

- **The API key travels in the `apikey` header only**, never in a URL, a log
  line or an exception message; error messages carry the resource and the
  exception type, not `str(err)` of transport errors. Redirects are not
  followed, so the key cannot leave for another host.
- **One failing quay never blanks a board.** `UpdateFailed` is raised only
  when every quay of every stop failed; otherwise a stop whose quays all failed
  keeps the previous departures that are still ahead, and `errors` says why.
- **Messages are secondary.** A failure keeps the last messages of that line;
  only an auth error escalates (reauth). A 404 on `general-message` falls back
  to Navitia, because PRIM has answered 404 there for valid lines.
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

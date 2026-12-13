# AGENTS.md

This file provides guidance to Agentic Code when working with code in this repository.

## What this is

A Home Assistant custom integration (`custom_components/idf_mobilite`,
HACS-installable) for Île-de-France Mobilités real-time departures and traffic
messages, through the PRIM API (SIRI Lite `stop-monitoring`, the network-wide
`disruptions_bulk` feed, Navitia `line_reports` as fallback) and the IDFM open data
reference datasets (`arrets-lignes`, `referentiel-des-lignes`). Requires
Python 3.14.2+ and Home Assistant 2026.12.2+. Declared quality scale is
**platinum** (`manifest.json`).

The Lovelace cards live in a separate repository,
[FiveElements/ha-idf-mobilite-cards](https://github.com/FiveElements/ha-idf-mobilite-cards).
They read the attributes of the `next_departure` sensor: the shape of
`departures`, `messages` and `lines` is a **contract** with that repository,
versioned by the `contract_version` attribute and described by the JSON Schema
`docs/contract/next_departure.v1.json` (checked by `tests/test_contract.py`).
Changing or removing a key there is a breaking change for the cards; adding one
is not (add it to the schema too).

Since cards v0.3.0 the contract also covers entities the cards find by
`translation_key`, outside the schema: on the "PRIM API" device of the same
config entry, `quota_<api>`, `requests_today` (attributes `by_api`,
`by_reason`) and `requests_saved_today` (`baseline`, `saved_percent`). The
network traffic card discovers every `next_departure` sensor through the
registry. Renaming one of these keys or attributes breaks the cards too.

## Commands

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-test.txt

.venv/bin/pytest tests -q                              # full suite (Linux/macOS only)
# CI: --cov --cov-branch --cov-fail-under=95 (branch coverage counts)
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

`fuzz/fuzz_parser.py` is an Atheris harness for `parser.py` (and `board.py`,
`walk.py`, `events.py`), run for a minute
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
    pip install -q pytest-homeassistant==2026.12.2 pytest-cov==7.1.0 mypy==1.18.2 ruff==0.17.6 jsonschema==4.26.0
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
| `api.py` | `PrimClient`, `QuotaTracker` and `OpenDataClient`. No Home Assistant import; takes the injected aiohttp session; raises `PrimAuthError` (401/403), `PrimRateLimitError` (429, with `api`, `retry_after`, `daily`), `PrimNotFoundError` (404), `PrimError` (anything else, transport, non-JSON). Every PRIM request goes through `QuotaTracker.slot(api, path)`: a token bucket and a concurrency cap per API, blocks per API. |
| `parser.py` | SIRI Lite, Navitia and `disruptions_bulk` parsing. No Home Assistant import. Every field is read through `_text` / `_dicts` / `_get`; a malformed visit or message is skipped. |
| `board.py` | Pure board helpers (gone, running, next departure, `next_status`, `traffic_status`). No Home Assistant import; shared by the coordinator, the sensors and the fuzz harness. |
| `walk.py` | Walking, pure (no Home Assistant import, never logs): haversine × detour, walk time, `leave_at` per departure, next reachable departure. |
| `events.py` | `EventDetector`, pure: compares each evaluation with the previous one (disruptions, cancellations, delays, `leave_soon` / `time_to_leave`). A departure is keyed `journey_ref|aimed[:16]` (a loop bus passes twice), else `line|destination|aimed`; a keyless one is matched within 3 min on line, destination and quay, and fires nothing on its first sighting. The first evaluation is a reference, except a `time_to_leave` due right now. `owed_leaves` serves the sync off (a warned departure still gets its `time_to_leave`, from the cache). `dump` / `restore` (7 days at most, never raises) for the events store. |
| `feed.py` | `DisruptionFeed`, one per Home Assistant instance (`hass.data[DATA_FEED]`): single-flight download of `disruptions_bulk` at the shortest message interval, decoded in the executor. |
| `collector.py` | Smart collection, pure (no Home Assistant import, loadable by path): `decide_interest` gives each stop a level (hot, warm, cold, suspended, manual) from its `StopSignals`; `Collector` keeps one `QuayState` per quay, plans each wake-up (due quays, at most `MAX_FETCH_PER_WAKE` = 4, urgent explicit requests first), the interval per quay (mode profile, adaptive stretch, ±10 % random jitter, `MAX_PLANNED_AGE` ceiling), the quota degradation (5 steps), daily `Counters`, and `dump`/`load` of the boards (never raises). |
| `habits.py` | `HabitModel`, pure: 7×96 quarter-hour buckets, one record per bucket and day, half-life 28 days, eligible after 3 distinct days; stores indexes, weights and day ordinals only. |
| `demand.py` | `DemandTracker`, one per entry (`runtime_data.demand`): demand entities, presence zones (unknown while no person is tracked), automations reading a stop (cached 10 min, reset on `automation_reloaded`), `watch`, habit learning and its Store (`idf_mobilite.<entry>.habits`), the `collector_migration_<entry>` repair for passive entries. |
| `repairs.py` | Fix flow of `collector_migration`: mode and presence zone, then `pref_disable_polling=False`. |
| `coordinator.py` | Two per entry. `DeparturesCoordinator` runs the collector plan (signals from `demand`, poll, `reschedule`, `update_interval` = next wake-up), restores boards younger than 30 min from `idf_mobilite.<entry>.collector` at start-up; `async_request_stops` polls the quays of the stops asked (every quay of the entry in passive mode), cooldown per quay 20 s, 60 s from quota degradation step 3 (`Collector.cooldown()`; the `refresh` action keeps a fixed 20 s); keeps the event detectors and their Store `idf_mobilite.<entry>.events` (saved 30 s after a change and at unload, restored per stop at the first evaluation, skipped while the messages never loaded); recomputes the board every minute from the cache without a request; fetches line reference data (missing lines at once, all lines daily). `MessagesCoordinator` reads the feed, and falls back to Navitia per line only when `fallback_needed`. Builds a `StopData` per stop subentry. |
| `sync.py` | `SyncController`, one per entry (`runtime_data.sync`): the situational sync, `off` / `on` / `timed`. Mode, end and duration live in `Store` `idf_mobilite.<entry_id>.sync`, saved at once and loaded **before** the first refresh; no store gives `on` (existing entries); a store present but unreadable (corrupt, newer version, unknown mode, end without a time zone or beyond 24 h) gives `off` with a warning; an end already passed gives `off`. `async_set` saves first, then changes the state (a failed write changes nothing). A point-in-time timer ends `timed`. Applies the mode to the departures coordinator and collector (`sync_off` suspends every stop, `sync_until` keeps them hot), the messages coordinator and `feed.set_active`; on resume, marks the active quays and refreshes the messages. Driven by `select.py` (mode), `number.py` (duration), `button.py` (start for the duration), the `sync_until` sensor and the actions `activate` / `deactivate`. |
| `issues.py` | `QuotaIssues`: repair issue `quota_low` per API, from the quota tracker, also raised by a spent daily quota (logged once); `quota_exhausted` was merged into it (it asked nothing of the user). |
| `entity.py` | Base entity; one `SERVICE` device per stop subentry (`model_id` `stop`, `model` the commune), and the "PRIM API" device (`model_id` `api`, translation `prim_api_named` with the entry title when there are several entries, so that a single entry keeps its entity ids). Action and blueprint device selectors filter on `model_id: stop`. |
| `event.py` / `switch.py` | The `events` entity of a stop (also fired on the bus as `idf_mobilite_event`) and its `polling` switch (configuration). |
| `services.py` | Actions `get_departures` (cache only), `refresh` (20 s cooldown, quota pause, `sync_disabled`, `stop_polling_off` when every stop aimed at is switched off), `watch` (switched-off stops dropped before waking the sync; off or shorter timed sync extended to the end of the watch, never shortened; `stop_polling_off`), `reset_learning` (admin), `activate` (stops are watched, 30 min without an end) and `deactivate`. |
| `sensor.py` / `binary_sensor.py` / `select.py` / `number.py` / `button.py` | `next_departure` (the cards' entity), `minutes_until_next`, `next_delay`, `next_status`, `traffic_status`, `traffic_messages`, `last_update` (diagnostic), `disruption`; `quota_*` per API (Navitia and bulk disabled by default); on the PRIM API device, `sync_mode` (select), `sync_duration` (number), `sync_activate` (button), `sync_until` (sensor). `sync_mode` / `sync_until` are also `next_departure` attributes (contract v1 additions), as are `system_polling` (`not pref_disable_polling`) and a `traffic_status` that is `null` (top level and `lines[]`) while the stop was never polled. Per stop also the walk sensors, `collection_level`, `poll_interval` (disabled); on the API device `requests_today`, `requests_saved_today`, and `exhausted` on each `quota_*`. |
| `config_flow.py` | Key (validated by a real `stop-monitoring` call), reauth, reconfigure, options (intervals, adaptive polling), stop subentry flow (search, select, configure, reconfigure). A stop entered by id gets its lines from one `stop-monitoring` call, except with the sync off: then it is kept as entered, and the stop reconfiguration skips the quay coordinates and line labels (no request; only the search by name goes to the open data). A stop sharing a quay with another is a duplicate. Quay coordinates of the open data are saved as `quay_coords`. Reauth/reconfigure refuse another entry's key and reload once: the update listener reloads on a changed key, the flow only when the key is unchanged or the entry is not loaded. |
| `diagnostics.py` | Entry, stops, data, polling, feed and quota; key, coordinates and presence zones redacted, demand entities counted. |

`entry.runtime_data` is an `IdfMobiliteRuntime` (`departures`, `messages`,
`quota`, `feed`, `demand`, `sync`). Entry version 1.2: the migration from 1.1 adds
`collection_mode` balanced, `learning` on and an empty `default_presence_zone`,
so a migrated entry polls exactly as before.

## Invariants worth knowing

- **Sync off = zero requests** (synchro off = zéro requête): with the sync
  `off`, nothing goes to PRIM (stop-monitoring, disruptions_bulk, Navitia) or
  the open data (line reference, quay coordinates), timers, `update_entity`,
  `watch` without a sync, switch toggles, restart and reload included; `refresh`
  raises `sync_disabled`. Events are frozen while off and, after a resume,
  wait for departures and messages fetched since; the one exception is the
  `time_to_leave` owed to a departure already warned, computed from the
  cache. Only the open data search by name of the stop flow (an explicit
  user action) still sends a request. `tests/test_sync.py` checks it with the
  request counters of `FakeServers`; keep it that way.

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
- **A 429 blocks only its API.** `Retry-After` is honoured (1-60 s for a
  per-second limit); a spent daily quota backs off 15 min, 30 min, 1 h, 2 h,
  and is lifted by the first non-429 answer. Only the whitelisted
  `x-ratelimit-*` / `ratelimit-reset` headers are read, never stored whole.
  Requests are spaced by a token bucket per API: **never a burst** (a restart
  once sent per-line Navitia calls at once and got 429s).
- **Polling obeys the system options.** With `pref_disable_polling` nothing is
  polled on a timer; `homeassistant.update_entity` polls every quay of the
  entry (stop entities) or the messages (`traffic_messages`, `disruption`).
  The minute tick only recomputes from the cache.
- **Smart collection never costs more than lot 1 by surprise.** A stop with no
  signal configured polls as before (balanced, responsive). Never more than 4
  polls per wake-up; the first plan after a start polls at most 4 quays and
  staggers the rest over 30 s; an overdue quay is never pushed later. Passive
  mode (`pref_disable_polling`) is level `manual`: nothing on a timer,
  `update_entity` polls every quay of the entry. The cards make no call: no
  dashboard-view signal (websocket) exists, on purpose.
- **Habits and presence stay local.** Diagnostics carry booleans and a habit
  summary, never a person, a zone count or the histogram; nothing is logged
  about who is where.
- **Messages are secondary.** `general-message` is no longer polled: one
  `disruptions_bulk` download serves every entry, stop and key. A feed failure
  (auth included) keeps the last messages, adds `disruptions_bulk: <error>` to
  `errors` and never fails the update or starts a reauth; a refused key is
  skipped for 24 h. Navitia per line, rate-limited, only after 30 min without
  a fresh feed. The cache is refiltered on `valid_until` every cycle.
  Followed lines: the filter, else the stop's lines plus those seen in its
  departures.
- **Only line-level and own-stop disruptions are messages.** Navitia
  `/line_reports` also returns every disruption of the stops a line serves;
  the parser keeps those the line links (`line_reports[].line.links`) or whose
  `impacted_objects` are the line or one of its routes. From the bulk feed, a
  disruption is kept for a followed line, the network of a followed line, or
  a monitored stop. Equipment outages (lift, escalator) are never
  `perturbation`.
- **Line reference data**: a line absent from `referentiel-des-lignes` is asked
  again only at the daily refresh; an open data failure is retried after
  15 min. The line data and the quay coordinates found in `arrets-lignes` (for
  quays without `quay_coords`) persist in the `idf_mobilite.<entry_id>.reference`
  store, read before the first refresh: with the sync off (no request) the
  lines keep their names and colours and the walk its distance after a
  reload or a restart. Found coordinates go to that store, never to the
  subentry (a subentry change reloads the entry); they never reach a log or
  the diagnostics (counts only).
- **Open data queries are built from user input** (`search_stops`): quotes and
  backslashes are dropped so the ODSQL literal cannot be closed, and line ids
  are kept only if alphanumeric.
- **Quay coordinates are personal-ish data**: `quay_coords` is redacted
  (`latitude`, `longitude`) in diagnostics and never logged.
- **Coordinates never leave**: quay and origin coordinates are never logged,
  published in an attribute or event, nor put in diagnostics (`quay_coords` and
  `distance_m` are redacted). Only a distance rounded to 10 m and minutes are
  published. No Navitia `journeys` call: walking is computed locally.
- **Events never replay**: what each stop announced is stored and restored,
  so a restart neither repeats an announcement nor loses one that started
  meanwhile; a fresh detector takes its first evaluation as a reference; a
  stop whose polling switch is off fires nothing.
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

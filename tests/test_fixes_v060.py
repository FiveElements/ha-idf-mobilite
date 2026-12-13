"""Tests of the v0.6.0 audit fixes: alerts, sync, actions, contract, privacy."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
import shutil
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from jsonschema import Draft202012Validator
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)
import yaml

from custom_components.idf_mobilite.const import (
    BUS_EVENT,
    CONF_COLLECTION,
    CONF_DEFAULT_PRESENCE_ZONE,
    CONF_DEMAND_ENTITIES,
    CONF_LINES,
    CONF_MAX_DEPARTURES,
    CONF_PRESENCE_ZONE,
    DOMAIN,
    SUBENTRY_STOP,
)
from custom_components.idf_mobilite.coordinator import reference_store_key
from custom_components.idf_mobilite.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.idf_mobilite.feed import DATA_FEED
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    API_KEY,
    BULK_ID_LINE,
    LINE_BUS,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    bulk_period,
    line_disruption,
    set_home,
    stop_monitoring,
    stop_subentry,
    visit,
)

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads(
    (ROOT / "docs" / "contract" / "next_departure.v1.json").read_text(encoding="utf-8")
)
NEXT = "sensor.gare_demo_next_departure"
TRAFFIC = "sensor.gare_demo_traffic_status"
MESSAGES = "sensor.gare_demo_traffic_messages"
DISRUPTION = "binary_sensor.gare_demo_disruption"
OTHER_KEY = "other-key"


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float = 60
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await set_home(hass)
    if entry.entry_id not in {e.entry_id for e in hass.config_entries.async_entries()}:
        entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _restart(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Unload and set up again: what a restart keeps is in the stores."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def _sync_off_store(hass_storage: dict[str, Any], entry_id: str) -> None:
    hass_storage[f"{DOMAIN}.{entry_id}.sync"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry_id}.sync",
        "data": {"mode": "off", "until": None, "duration": 90},
    }


def _stop_device(hass: HomeAssistant, entry: MockConfigEntry) -> dr.DeviceEntry:
    [subentry_id] = [
        sid
        for sid, sub in entry.subentries.items()
        if sub.subentry_type == SUBENTRY_STOP
    ][:1]
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, subentry_id), entry.entry_id
    )
    assert device is not None
    return device


def _validate(attrs: dict[str, Any]) -> None:
    Draft202012Validator(
        SCHEMA, format_checker=Draft202012Validator.FORMAT_CHECKER
    ).validate(json.loads(json.dumps(attrs)))


# A. Departure alerts and events


async def test_owed_time_to_leave_fires_after_the_sync_stops(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    """Warned at 08:07, sync off at 08:08: the 08:10 alert still goes, free."""
    freezer.move_to("2026-12-14T08:00:00+00:00")
    board = stop_monitoring(visit(LINE_TRAM, "Terminus Nord", 20))
    servers.departures[QUAY_A] = lambda: board
    servers.departures[QUAY_B] = stop_monitoring
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(walk={"warn_before": 3})],
    )
    await _setup(hass, entry)
    bus = async_capture_events(hass, BUS_EVENT)
    while not bus:
        await _advance(hass, freezer)
    assert [e.data["event_type"] for e in bus] == ["leave_soon"]
    await entry.runtime_data.sync.async_set("off")
    await hass.async_block_till_done(wait_background_tasks=True)
    servers.calls.clear()
    for _ in range(4):
        await _advance(hass, freezer)
    assert [e.data["event_type"] for e in bus] == ["leave_soon", "time_to_leave"]
    assert bus[-1].data["warned"] is True
    assert servers.calls == []


async def test_restart_with_the_sync_off_announces_what_started(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Restarted overnight, sync off: the 7:15 sync announces the disruption."""
    freezer.move_to("2026-12-14T06:00:00+00:00")
    await _setup(hass, entry)
    for _ in range(2):
        await _advance(hass, freezer)
    await entry.runtime_data.sync.async_set("off")
    await hass.async_block_till_done(wait_background_tasks=True)
    servers.feed = line_disruption()
    await _restart(hass, entry)
    assert entry.runtime_data.sync.mode == "off"
    bus = async_capture_events(hass, BUS_EVENT)
    await entry.runtime_data.sync.async_set("on")
    for _ in range(3):
        await _advance(hass, freezer)
    started = [e for e in bus if e.data["event_type"] == "disruption_started"]
    assert [e.data["message_id"] for e in started] == [BULK_ID_LINE]
    # Announced: a restart, with the sync on, does not announce it again,
    # nor end it while the messages are not read yet.
    bus.clear()
    await _restart(hass, entry)
    for _ in range(3):
        await _advance(hass, freezer)
    assert [
        e.data["event_type"]
        for e in bus
        if e.data["event_type"].startswith("disruption")
    ] == []


async def test_polling_switch_off_forgets_the_saved_events(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    await _setup(hass, entry)
    for _ in range(2):
        await _advance(hass, freezer)
    [subentry_id] = entry.subentries
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}.events"]["data"]["stops"]
    assert subentry_id in stored
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.gare_demo_polling"},
        blocking=True,
    )
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}.events"]["data"]["stops"]
    assert subentry_id not in stored


async def test_removing_the_entry_removes_the_events_store(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    await hass.config_entries.async_unload(loaded.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{loaded.entry_id}.events" in hass_storage
    await hass.config_entries.async_remove(loaded.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{loaded.entry_id}.events" not in hass_storage


# B. Sync, stores, actions


async def test_add_stop_with_the_sync_off_sends_only_the_search(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    _sync_off_store(hass_storage, entry.entry_id)
    await _setup(hass, entry)
    assert servers.calls == []

    async def start() -> dict[str, Any]:
        return await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_STOP), context={"source": SOURCE_USER}
        )

    # By id: nothing at all, the stop is saved as entered.
    result = await start()
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "STIF:StopArea:SP:900010:"}
    )
    assert result["step_id"] == "configure"
    assert servers.calls == []
    # By name: the open data search the user typed, and nothing else.
    result = await start()
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "Gare Démo"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"stop": "Gare Démo RER|Paris"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "RER", CONF_LINES: [], CONF_MAX_DEPARTURES: 5}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [call.url.path.split("/")[-2] for call in servers.calls] == ["arrets-lignes"]


async def test_reconfigure_stop_with_the_sync_off_sends_nothing(
    hass: HomeAssistant, servers: FakeServers, hass_storage: dict[str, Any]
) -> None:
    # A stop entered by id: no coordinates, lines unknown to the cache.
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(quay_coords={}, stop_lines=["C09999"])],
    )
    _sync_off_store(hass_storage, entry.entry_id)
    await _setup(hass, entry)
    [subentry_id] = entry.subentries
    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Démo", CONF_MAX_DEPARTURES: 4}
    )
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done(wait_background_tasks=True)
    assert servers.calls == []


async def test_failed_save_keeps_the_sync_as_it_was(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    sync = loaded.runtime_data.sync
    until = dt_util.utcnow() + timedelta(hours=1)
    with (
        patch.object(sync._store, "async_save", side_effect=HomeAssistantError),
        pytest.raises(HomeAssistantError),
    ):
        await sync.async_set("timed", until, extend=False)
    assert (sync.mode, sync.until) == ("on", None)
    assert sync.diagnostics()["timer_pending"] is False
    assert loaded.runtime_data.departures.sync_mode == "on"
    # And the other way: timed stays timed, with its timer.
    await sync.async_set("timed", until, extend=False)
    with (
        patch.object(sync._store, "async_save", side_effect=HomeAssistantError),
        pytest.raises(HomeAssistantError),
    ):
        await sync.async_set("off")
    assert (sync.mode, sync.until) == ("timed", until)
    assert sync.diagnostics()["timer_pending"] is True


async def test_sync_rejects_what_it_cannot_do(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    sync = loaded.runtime_data.sync
    with pytest.raises(ValueError):
        await sync.async_set("sideways")
    with pytest.raises(ValueError):
        await sync.async_set("timed")
    with pytest.raises(ValueError):
        await sync.async_set("timed", dt_util.utcnow() - timedelta(minutes=1))


async def test_malformed_reference_store_is_dropped(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry, hass_storage: Any
) -> None:
    hass_storage[reference_store_key(entry.entry_id)] = {
        "version": 1,
        "minor_version": 1,
        "key": reference_store_key(entry.entry_id),
        "data": {
            "saved_at": dt_util.utcnow().isoformat(),
            "lines_fetched": dt_util.utcnow().isoformat(),
            "lines": {
                LINE_TRAM: {"shortname_line": "T9", "colourweb_hexa": ["CF009E"]},
                LINE_BUS: {
                    "shortname_line": "999",
                    "transportmode": "bus",
                    "colourweb_hexa": None,
                    "unknown": {"deep": 1},
                },
                "bad": "x",
            },
        },
    }
    _sync_off_store(hass_storage, entry.entry_id)
    await _setup(hass, entry)
    line_info = entry.runtime_data.departures.line_info
    assert set(line_info) == {LINE_BUS}
    assert line_info[LINE_BUS] == {"shortname_line": "999", "transportmode": "bus"}


async def test_events_wait_for_messages_asked_after_the_resumption(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    runtime = loaded.runtime_data
    await runtime.sync.async_set("off")
    seen: list[Any] = []
    resume = runtime.messages.async_resume

    async def spy() -> None:
        seen.append(runtime.departures._events_resume_at)
        await resume()

    with patch.object(runtime.messages, "async_resume", spy):
        await runtime.sync.async_set("on")
    assert seen
    assert seen[0] is not None


async def test_watch_extends_a_shorter_timed_sync(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    sync = loaded.runtime_data.sync
    await sync.async_set(
        "timed", dt_util.utcnow() + timedelta(minutes=10), extend=False
    )
    await hass.services.async_call(
        DOMAIN,
        "watch",
        {"device_id": _stop_device(hass, loaded).id, "minutes": 60},
        blocking=True,
    )
    assert sync.mode == "timed"
    assert sync.until is not None
    assert sync.until - dt_util.utcnow() > timedelta(minutes=59)
    # Never shortened.
    await hass.services.async_call(
        DOMAIN,
        "watch",
        {"device_id": _stop_device(hass, loaded).id, "minutes": 5},
        blocking=True,
    )
    assert sync.until - dt_util.utcnow() > timedelta(minutes=59)


async def test_watch_a_stop_switched_off_never_wakes_the_key(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    _sync_off_store(hass_storage, entry.entry_id)
    await _setup(hass, entry)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.gare_demo_polling"}, blocking=True
    )
    device = _stop_device(hass, entry).id
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "watch", {"device_id": device, "minutes": 30}, blocking=True
        )
    assert err.value.translation_key == "stop_polling_off"
    assert entry.runtime_data.sync.mode == "off"
    assert servers.calls == []
    # Cancelling a watch is not refused.
    await hass.services.async_call(
        DOMAIN, "watch", {"device_id": device, "minutes": 0}, blocking=True
    )


async def test_refresh_a_stop_switched_off_says_so(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.gare_demo_polling"}, blocking=True
    )
    for data in (
        {"device_id": _stop_device(hass, loaded).id},
        {"config_entry_id": loaded.entry_id},
    ):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(DOMAIN, "refresh", data, blocking=True)
        assert err.value.translation_key == "stop_polling_off"


async def test_key_revoked_while_off_asks_for_reauth_at_the_first_poll(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    _sync_off_store(hass_storage, entry.entry_id)
    await _setup(hass, entry)
    assert servers.calls == []
    servers.api_key = "new-key"
    await entry.runtime_data.sync.async_set("on")
    await _advance(hass, freezer, 15)
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_quota_issue_follows_its_figures(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Raised again when the count left or its end changes."""
    issue_id = f"quota_low_stop_monitoring_{loaded.entry_id}"
    registry = ir.async_get(hass)
    for remaining in ("5000", "4000"):
        servers.quota_headers["stop-monitoring"] = {
            "x-ratelimit-remaining-day": remaining
        }
        freezer.tick(timedelta(seconds=61))
        await loaded.runtime_data.departures.async_refresh()
        await hass.async_block_till_done()
        issue = registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.translation_placeholders["remaining"] == remaining


async def test_devices_have_a_model_id_for_the_selectors(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    devices = dr.async_get(hass)
    stop = _stop_device(hass, loaded)
    assert (stop.model, stop.model_id) == ("Paris", "stop")
    api = devices.async_get_device_by_identifier(
        (DOMAIN, loaded.entry_id), loaded.entry_id
    )
    assert api is not None
    assert api.model_id == "api"
    services = yaml.safe_load(
        (ROOT / "custom_components" / "idf_mobilite" / "services.yaml").read_text(
            encoding="utf-8"
        )
    )
    for service in ("get_departures", "refresh", "watch", "reset_learning"):
        device = services[service]["fields"]["device_id"]["selector"]["device"]
        assert device["filter"] == [{"integration": DOMAIN, "model_id": "stop"}]
    # activate and deactivate take the API device too.
    for service in ("activate", "deactivate"):
        device = services[service]["fields"]["device_id"]["selector"]["device"]
        assert device["filter"] == [{"integration": DOMAIN}]


async def test_api_devices_of_two_keys_are_told_apart(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    servers.other_keys.add(OTHER_KEY)
    first = MockConfigEntry(
        domain=DOMAIN,
        title="Clé maison",
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry()],
    )
    await _setup(hass, first)
    # One key: the names (and entity ids) of every earlier version.
    assert hass.states.get("select.prim_api_sync") is not None
    second = MockConfigEntry(
        domain=DOMAIN,
        title="Clé travail",
        data={CONF_API_KEY: OTHER_KEY},
        subentries_data=[
            {
                **stop_subentry(monitoring_refs=["STIF:StopPoint:Q:900003:"]),
                "title": "Gare Démo RER",
                "unique_id": "STIF:StopPoint:Q:900003:",
            }
        ],
    )
    await _setup(hass, second)
    registry = er.async_get(hass)
    ids = {
        entry.entity_id
        for entry in registry.entities.values()
        if entry.config_entry_id == second.entry_id
    }
    assert "select.prim_api_cle_travail_sync" in ids
    assert not any(entity_id.endswith("_2") for entity_id in ids)
    # The first key's entities keep their ids.
    assert hass.states.get("select.prim_api_sync") is not None
    api = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, second.entry_id), second.entry_id
    )
    assert api is not None
    assert api.name == "PRIM API (Clé travail)"


async def test_diagnostics_count_demand_entities_and_hide_zones(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        options={CONF_DEFAULT_PRESENCE_ZONE: "zone.ecole_demo"},
        subentries_data=[
            stop_subentry(
                **{
                    CONF_COLLECTION: {
                        CONF_DEMAND_ENTITIES: [
                            "input_boolean.trajet_demo",
                            "schedule.semaine_demo",
                        ],
                        CONF_PRESENCE_ZONE: "zone.bureau_demo",
                    }
                }
            )
        ],
    )
    await _setup(hass, entry)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag, default=str)
    for secret in ("trajet_demo", "semaine_demo", "bureau_demo", "ecole_demo"):
        assert secret not in text
    [subentry] = diag["entry"]["subentries"]
    assert subentry["data"][CONF_COLLECTION][CONF_DEMAND_ENTITIES] == 2
    assert subentry["data"][CONF_COLLECTION][CONF_PRESENCE_ZONE] == "**REDACTED**"


# C. Contract with the cards (additions only)


async def test_system_polling_is_published(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    for disabled in (False, True):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_API_KEY: API_KEY},
            subentries_data=[stop_subentry()],
            pref_disable_polling=disabled,
        )
        await _setup(hass, entry)
        attrs = dict(hass.states.get(NEXT).attributes)
        _validate(attrs)
        assert attrs["system_polling"] is not disabled
        assert attrs["polling"] is not disabled
        response = await hass.services.async_call(
            DOMAIN,
            "get_departures",
            {"device_id": _stop_device(hass, entry).id},
            blocking=True,
            return_response=True,
        )
        assert response["stops"][0]["system_polling"] is not disabled
        assert await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()


async def test_stop_never_polled_has_no_traffic_status(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    _sync_off_store(hass_storage, entry.entry_id)
    await _setup(hass, entry)
    attrs = dict(hass.states.get(NEXT).attributes)
    _validate(attrs)
    assert attrs["last_update"] is None
    assert attrs["traffic_status"] is None
    assert attrs["lines"]
    assert all(line["traffic_status"] is None for line in attrs["lines"])
    assert hass.states.get(TRAFFIC).state == "unknown"
    assert hass.states.get(DISRUPTION).state == "off"


async def test_expired_messages_go_at_the_minute_with_the_sync_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-12-14T08:00:00+00:00")
    servers.feed = line_disruption(periods=[bulk_period(-60, 3)])
    await _setup(hass, entry)
    assert hass.states.get(MESSAGES).state == "1"
    await entry.runtime_data.sync.async_set("off")
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(4):
        await _advance(hass, freezer)
    assert hass.states.get(MESSAGES).state == "0"
    assert hass.states.get(NEXT).attributes["messages"] == []


# D. Tests and CI


async def test_no_request_follows_a_redirect(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    """The key must never leave for another host: redirects are refused."""
    result = await hass.config_entries.subentries.async_init(
        (loaded.entry_id, SUBENTRY_STOP), context={"source": SOURCE_USER}
    )
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "STIF:StopArea:SP:900010:"}
    )
    hosts = {call.url.host for call in servers.calls}
    assert hosts == {"prim.iledefrance-mobilites.fr", "data.iledefrance-mobilites.fr"}
    assert servers.calls
    assert all(call.options.get("allow_redirects") is False for call in servers.calls)


async def test_navitia_fallback_dedupes_and_drops_expired(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-12-14T08:00:00+00:00")
    servers.set("disruptions_bulk", (500, {}))

    def disruption(identifier: str, end: str) -> dict[str, Any]:
        return {
            "id": identifier,
            "status": "active",
            "severity": {"name": "Bloquante", "effect": "NO_SERVICE"},
            "application_periods": [{"begin": "20261214T070000", "end": end}],
            "messages": [{"text": "Ligne interrompue", "channel": {"types": ["web"]}}],
        }

    def reports(call: Any) -> tuple[int, Any]:
        # The same disruption on both lines, and one expired in 2 min.
        disruptions = [disruption("shared", "20261214T120000")]
        if LINE_TRAM in call.url.path:
            disruptions.append(disruption("soon", "20261214T093300"))
        return 200, {"disruptions": disruptions}

    servers.set("line_reports", reports)
    feed_age = timedelta(minutes=31)
    await _setup(hass, entry)
    freezer.tick(feed_age)
    await entry.runtime_data.messages.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert servers.calls_to("line_reports")
    ids = [m["id"] for m in hass.states.get(MESSAGES).attributes["messages"]]
    assert sorted(ids) == ["shared", "soon"]
    # Paris is UTC+1 in December: 09:33 Paris is 08:33 UTC.
    for _ in range(3):
        await _advance(hass, freezer)
    ids = [m["id"] for m in hass.states.get(MESSAGES).attributes["messages"]]
    assert ids == ["shared"]


async def test_unknown_quay_rests_an_hour(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-12-14T08:00:00+00:00")

    def not_found(call: Any) -> tuple[int, Any]:
        if call.params["MonitoringRef"] == QUAY_B:
            return 404, {}
        return 200, stop_monitoring(visit(LINE_TRAM, "Terminus Nord", 5))

    servers.set("stop-monitoring", not_found)
    await _setup(hass, entry)
    coordinator = entry.runtime_data.departures
    due = coordinator.next_due(QUAY_B)
    assert due is not None
    assert abs(due - (dt_util.utcnow() + timedelta(hours=1))) < timedelta(minutes=2)
    assert any(QUAY_B in e for e in hass.states.get(NEXT).attributes["errors"])


async def test_removed_quay_leaves_the_cache(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    coordinator = loaded.runtime_data.departures
    coordinator._quay("STIF:StopPoint:Q:999999:")
    await coordinator.async_refresh()
    assert "STIF:StopPoint:Q:999999:" not in coordinator._quays


async def test_feed_slows_down_on_a_spent_quota(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, entry)
    feed = hass.data[DATA_FEED]
    normal = feed.interval(dt_util.utcnow())
    servers.quota_headers["disruptions_bulk"] = {
        "x-ratelimit-limit-day": "1000",
        "x-ratelimit-remaining-day": "10",
    }
    freezer.tick(normal + timedelta(seconds=1))
    await entry.runtime_data.messages.async_refresh()
    assert feed.interval(dt_util.utcnow()) == normal * 4


# D7. The blueprints against the real integration


async def _blueprint(
    hass: HomeAssistant, tmp_path: Path, path: str, inputs: dict[str, Any]
) -> None:
    hass.config.config_dir = str(tmp_path)
    shutil.copytree(
        ROOT / "blueprints" / "automation", tmp_path / "blueprints" / "automation"
    )
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "id": "test",
                "use_blueprint": {"path": path, "input": inputs},
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_depart_blueprint_with_the_real_events(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """The alert fires once, at the leaving minute, from the integration."""
    freezer.move_to("2026-12-14T08:00:00+00:00")
    board = stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 20),
        visit(LINE_BUS, "Porte Démo", 40),
    )
    servers.departures[QUAY_A] = lambda: board
    servers.departures[QUAY_B] = stop_monitoring
    await _setup(hass, entry)
    sent = async_mock_service(hass, "notify", "send_message")
    await _blueprint(
        hass,
        tmp_path,
        "idf_mobilite/alerte_depart.yaml",
        {
            "stop": _stop_device(hass, entry).id,
            "line": "c09001",
            "notify_targets": ["notify.demo"],
        },
    )
    for _ in range(12):
        await _advance(hass, freezer)
    [call] = sent
    assert call.data["title"] == "Partir pour le T9"
    assert call.data["message"].endswith("partez maintenant.")
    assert "Terminus Nord" in call.data["message"]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_sync_blueprint_with_the_real_action(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await hass.config.async_set_time_zone("UTC")
    # A Monday, during the window.
    freezer.move_to("2026-12-14T08:30:00+00:00")
    _sync_off_store(hass_storage, entry.entry_id)
    await _setup(hass, entry)
    await _blueprint(
        hass,
        tmp_path,
        "idf_mobilite/synchro_trajet.yaml",
        {"entry": entry.entry_id, "after": "07:15:00", "before": "09:00:00"},
    )
    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "all"}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    sync = entry.runtime_data.sync
    assert sync.mode == "timed"
    assert sync.until == dt_util.parse_datetime("2026-12-14T09:00:00+00:00")
    # Run after the end (a restart at 8:59 handled at 9:00): no error, off.
    await sync.async_set("off")
    freezer.move_to("2026-12-14T09:00:30+00:00")
    await hass.services.async_call(
        "automation",
        "trigger",
        {"entity_id": "all", "skip_condition": True},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sync.mode == "off"
    assert "sync_until_past" not in caplog.text
    assert "Error executing script" not in caplog.text

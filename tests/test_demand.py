"""Tests of the signals of smart collection, in Home Assistant."""

from __future__ import annotations

from datetime import timedelta
import json
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.idf_mobilite.const import (
    CONF_COLLECTION,
    CONF_COLLECTION_MODE,
    CONF_DEFAULT_PRESENCE_ZONE,
    CONF_DEMAND_ENTITIES,
    CONF_LEARNING,
    CONF_PRESENCE_ZONE,
    DOMAIN,
)
from custom_components.idf_mobilite.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.idf_mobilite.repairs import async_create_fix_flow
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import API_KEY, QUAY_A, QUAY_B, FakeServers, set_home, stop_subentry

LEVEL = "sensor.gare_demo_collection_level"
NEXT = "sensor.gare_demo_next_departure"
OTHER = "STIF:StopPoint:Q:900010:"
TOGGLE = "input_boolean.trajet_demo"
ZONE = "zone.travail_demo"


def _entry(
    *,
    collection: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    other: bool = False,
    **kwargs: Any,
) -> MockConfigEntry:
    subentries = [
        stop_subentry(**({CONF_COLLECTION: collection} if collection else {}))
    ]
    if other:
        extra = stop_subentry(stop_name="Gare Démo RER", monitoring_refs=[OTHER])
        extra["title"] = "Gare Démo RER"
        extra["unique_id"] = OTHER
        subentries.append(extra)
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        options=options or {},
        subentries_data=subentries,
        version=1,
        minor_version=2,
        **kwargs,
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await set_home(hass)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _calls(servers: FakeServers, ref: str) -> int:
    return sum(
        1
        for call in servers.calls_to("stop-monitoring")
        if call.params["MonitoringRef"] == ref
    )


def _level(hass: HomeAssistant) -> tuple[str, str]:
    state = hass.states.get(LEVEL)
    assert state is not None
    return state.state, state.attributes["reason"]


def _device(
    hass: HomeAssistant, entry: MockConfigEntry, title: str = "Gare Démo"
) -> str:
    for subentry_id, subentry in entry.subentries.items():
        if subentry.title == title:
            device = dr.async_get(hass).async_get_device_by_identifier(
                (DOMAIN, subentry_id), entry.entry_id
            )
            assert device is not None
            return device.id
    raise AssertionError(title)


async def test_demand_entity_makes_stop_hot(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    assert await async_setup_component(
        hass, "input_boolean", {"input_boolean": {"trajet_demo": {}}}
    )
    entry = _entry(collection={CONF_DEMAND_ENTITIES: [TOGGLE]})
    await _setup(hass, entry)
    # A signal is configured and none is active: cold.
    assert _level(hass) == ("cold", "none")
    assert hass.states.get(NEXT).attributes["interest"] == "cold"
    await hass.services.async_call(
        "input_boolean", "turn_on", {"entity_id": TOGGLE}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _level(hass) == ("hot", "window")
    polls = _calls(servers, QUAY_A)
    await _advance(hass, freezer, 70)
    assert _calls(servers, QUAY_A) == polls + 1
    # Learnt: the window opened at this quarter-hour.
    assert entry.runtime_data.demand.habits
    await hass.services.async_call(
        "input_boolean", "turn_off", {"entity_id": TOGGLE}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _level(hass) == ("cold", "none")


async def test_demand_entity_unavailable_is_inactive(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    hass.states.async_set("binary_sensor.demo", "unavailable")
    hass.states.async_set("timer.demo", "active")
    entry = _entry(collection={CONF_DEMAND_ENTITIES: ["binary_sensor.demo"]})
    await _setup(hass, entry)
    assert _level(hass) == ("cold", "none")
    hass.states.async_set("binary_sensor.demo", "on")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _level(hass) == ("hot", "window")


async def test_timer_is_active_when_running(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    hass.states.async_set("timer.demo", "active")
    entry = _entry(collection={CONF_DEMAND_ENTITIES: ["timer.demo"]})
    await _setup(hass, entry)
    assert _level(hass) == ("hot", "window")


async def test_presence_zone_warm_then_cold(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    hass.states.async_set("person.demo", "Travail Démo")
    hass.states.async_set(ZONE, "1")
    entry = _entry(collection={CONF_PRESENCE_ZONE: ZONE})
    await _setup(hass, entry)
    assert _level(hass) == ("warm", "presence")
    hass.states.async_set(ZONE, "0")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _level(hass) == ("cold", "none")
    # Leaving the zone is learnt.
    assert entry.runtime_data.demand.habits


async def test_economy_sleeps_when_nobody_is_around(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    hass.states.async_set("person.demo", "away")
    hass.states.async_set(ZONE, "0")
    entry = _entry(
        collection={CONF_PRESENCE_ZONE: ZONE},
        options={CONF_COLLECTION_MODE: "economy"},
    )
    await _setup(hass, entry)
    assert _level(hass) == ("suspended", "idle")
    attrs = hass.states.get(NEXT).attributes
    assert attrs["polling"] is False
    assert attrs["next_poll"] is None
    assert attrs["poll_interval"] is None


async def test_zone_without_tracked_person_is_unknown(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    hass.states.async_set(ZONE, "0")
    hass.states.async_set("person.demo", "unknown")
    entry = _entry(collection={CONF_PRESENCE_ZONE: ZONE})
    await _setup(hass, entry)
    # Nobody is tracked: presence says nothing, the stop polls as before.
    assert _level(hass) == ("hot", "default")
    hass.states.async_set(ZONE, "not a count")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _level(hass) == ("hot", "default")


async def test_default_presence_zone(hass: HomeAssistant, servers: FakeServers) -> None:
    hass.states.async_set("person.demo", "home")
    hass.states.async_set(ZONE, "2")
    entry = _entry(options={CONF_DEFAULT_PRESENCE_ZONE: ZONE})
    await _setup(hass, entry)
    assert _level(hass) == ("warm", "presence")


async def test_watch_action(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set("person.demo", "away")
    hass.states.async_set(ZONE, "0")
    entry = _entry(collection={CONF_PRESENCE_ZONE: ZONE})
    await _setup(hass, entry)
    assert _level(hass) == ("cold", "none")
    await _advance(hass, freezer, 90)
    polls = _calls(servers, QUAY_A)
    device_id = _device(hass, entry)
    await hass.services.async_call(
        DOMAIN, "watch", {"device_id": device_id, "minutes": 20}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _level(hass) == ("hot", "watch")
    # The last poll is older than the hot interval: polled at once.
    assert _calls(servers, QUAY_A) == polls + 1
    await hass.services.async_call(
        DOMAIN, "watch", {"device_id": device_id, "minutes": 0}, blocking=True
    )
    # The new plan waits for the debouncer of the refresh just made.
    await _advance(hass, freezer, 15)
    assert _level(hass) == ("cold", "none")
    await hass.services.async_call(
        DOMAIN, "watch", {"device_id": [device_id], "minutes": 1}, blocking=True
    )
    await _advance(hass, freezer, 12)
    assert _level(hass) == ("hot", "watch")
    await _advance(hass, freezer, 60)
    assert _level(hass) == ("cold", "none")
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "watch", {"device_id": "nope"}, blocking=True
        )
    assert err.value.translation_key == "device_not_found"


async def test_update_entity_targets_one_stop(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    entry = _entry(other=True)
    await _setup(hass, entry)
    freezer.tick(timedelta(seconds=25))
    before = (_calls(servers, QUAY_A), _calls(servers, QUAY_B), _calls(servers, OTHER))
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": NEXT}, blocking=True
    )
    await hass.async_block_till_done()
    after = (_calls(servers, QUAY_A), _calls(servers, QUAY_B), _calls(servers, OTHER))
    assert after == (before[0] + 1, before[1] + 1, before[2])
    assert _level(hass) == ("hot", "explicit")
    # Within the cooldown: no request.
    freezer.tick(timedelta(seconds=5))
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": NEXT}, blocking=True
    )
    await hass.async_block_till_done()
    assert _calls(servers, QUAY_A) == after[0]


async def test_passive_mode_update_entity_polls_everything(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    entry = _entry(other=True, pref_disable_polling=True)
    await _setup(hass, entry)
    assert _level(hass) == ("manual", "manual")
    assert hass.states.get(NEXT).attributes["poll_interval"] is None
    count = len(servers.calls_to("stop-monitoring"))
    await _advance(hass, freezer, 3600)
    # Not a single request on its own.
    assert len(servers.calls_to("stop-monitoring")) == count
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": NEXT}, blocking=True
    )
    await hass.async_block_till_done()
    assert len(servers.calls_to("stop-monitoring")) == count + 3
    days = entry.runtime_data.departures.collector.passive_days
    assert sum(counts[0] for counts in days.values()) == 1


async def test_refresh_with_device(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    entry = _entry(other=True)
    await _setup(hass, entry)
    freezer.tick(timedelta(seconds=25))
    other = _calls(servers, OTHER)
    polls = _calls(servers, QUAY_A)
    await hass.services.async_call(
        DOMAIN,
        "refresh",
        {"device_id": _device(hass, entry), "include_messages": True},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert _calls(servers, QUAY_A) == polls + 1
    assert _calls(servers, OTHER) == other


async def test_automation_reference_sets_warm_floor(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "Départ démo",
                    "triggers": [{"trigger": "state", "entity_id": NEXT}],
                    "actions": [],
                }
            ]
        },
    )
    entry = _entry(options={CONF_COLLECTION_MODE: "economy"})
    await _setup(hass, entry)
    # Economy without signal is cold; an automation reads the stop: warm.
    assert _level(hass) == ("warm", "automation")
    await hass.services.async_call(
        "automation", "turn_off", {"entity_id": "automation.depart_demo"}, blocking=True
    )
    hass.bus.async_fire("automation_reloaded")
    await hass.async_block_till_done()
    await entry.runtime_data.departures.async_refresh()
    await hass.async_block_till_done()
    assert _level(hass) == ("cold", "default")


async def test_habits_store_and_reset_learning(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    entry = _entry(other=True)
    await _setup(hass, entry)
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": NEXT}, blocking=True
    )
    demand = entry.runtime_data.demand
    assert len(demand.habits) == 1
    await _advance(hass, freezer, 301)
    key = f"{DOMAIN}.{entry.entry_id}.habits"
    stored = hass_storage[key]["data"]["stops"]
    assert set(stored) == set(demand.habits)
    await hass.services.async_call(
        DOMAIN, "reset_learning", {"device_id": _device(hass, entry)}, blocking=True
    )
    assert demand.habits == {}
    assert key not in hass_storage
    await hass.services.async_call(
        DOMAIN,
        "watch",
        {"device_id": _device(hass, entry, "Gare Démo RER")},
        blocking=True,
    )
    assert len(demand.habits) == 1
    await hass.services.async_call(DOMAIN, "reset_learning", {}, blocking=True)
    assert demand.habits == {}


async def test_learning_off_deletes_store(
    hass: HomeAssistant, servers: FakeServers, hass_storage: dict[str, Any]
) -> None:
    entry = _entry(options={CONF_LEARNING: False})
    key = f"{DOMAIN}.{entry.entry_id}.habits"
    hass_storage[key] = {
        "version": 1,
        "key": key,
        "data": {"stops": {"x": {"buckets": [[1, 1.0, 1, 739000]]}}},
    }
    await _setup(hass, entry)
    assert key not in hass_storage
    assert entry.runtime_data.demand.habits == {}


async def test_habits_loaded_from_store(
    hass: HomeAssistant, servers: FakeServers, hass_storage: dict[str, Any]
) -> None:
    entry = _entry()
    [subentry_id] = entry.subentries
    key = f"{DOMAIN}.{entry.entry_id}.habits"
    hass_storage[key] = {
        "version": 1,
        "key": key,
        "data": {
            "stops": {
                subentry_id: {"started": 700000, "buckets": [[1, 1.0, 1, 739000]]},
                "gone": {"buckets": []},
                "broken": "x",
            }
        },
    }
    await _setup(hass, entry)
    assert set(entry.runtime_data.demand.habits) == {subentry_id}


async def test_restart_restores_boards(
    hass: HomeAssistant, servers: FakeServers, hass_storage: dict[str, Any]
) -> None:
    entry = _entry()
    await _setup(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{entry.entry_id}.collector" in hass_storage
    servers.calls.clear()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # The boards come back at once; no request at the start.
    assert servers.calls_to("stop-monitoring") == []
    attrs = hass.states.get(NEXT).attributes
    assert attrs["freshness"] == "restored"
    assert len(attrs["departures"]) == 4
    assert hass.states.get(LEVEL).attributes["freshness"] == "restored"


async def test_restored_board_older_than_30min_dropped(
    hass: HomeAssistant, servers: FakeServers, hass_storage: dict[str, Any]
) -> None:
    entry = _entry()
    key = f"{DOMAIN}.{entry.entry_id}.collector"
    old = (dt_util.utcnow() - timedelta(minutes=31)).isoformat()
    hass_storage[key] = {
        "version": 1,
        "key": key,
        "data": {
            "quays": {
                QUAY_A: {
                    "fetched": old,
                    "departures": [{"line_id": "C09001", "expected": old}],
                }
            }
        },
    }
    await _setup(hass, entry)
    # Too old to show: polled at the start, as without a store.
    assert _calls(servers, QUAY_A) == 1
    assert hass.states.get(NEXT).attributes["freshness"] == "fresh"


async def test_entry_migration_1_1_to_1_2_keeps_behaviour(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        options={"scan_interval": 90},
        subentries_data=[stop_subentry()],
        version=1,
        minor_version=1,
    )
    hass.states.async_set("person.demo", "home")
    await _setup(hass, entry)
    assert entry.minor_version == 2
    assert entry.options == {
        "scan_interval": 90,
        CONF_COLLECTION_MODE: "balanced",
        CONF_LEARNING: True,
        CONF_DEFAULT_PRESENCE_ZONE: "",
    }
    # No zone, no demand entity: polled as before.
    assert _level(hass) == ("hot", "default")


async def test_future_entry_version_refused(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: API_KEY}, version=2, minor_version=1
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)


async def test_collection_sensors(hass: HomeAssistant, servers: FakeServers) -> None:
    entry = _entry()
    await _setup(hass, entry)
    state = hass.states.get(LEVEL)
    assert state.state == "hot"
    assert state.attributes["interval"] == 60
    assert state.attributes["freshness"] == "fresh"
    assert state.attributes["next_poll"] is not None
    registry = er.async_get(hass)
    [subentry_id] = entry.subentries
    interval = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{subentry_id}_poll_interval"
    )
    assert interval is not None
    assert (
        registry.async_get(interval).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    )
    today = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_requests_today"
    )
    saved = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_requests_saved_today"
    )
    assert today is not None
    assert saved is not None
    state = hass.states.get(today)
    assert int(state.state) >= 2
    assert state.attributes["by_api"]["stop_monitoring"] == 2
    assert state.attributes["by_reason"] == {"default": 2}
    assert hass.states.get(saved).attributes["saved_percent"] == 0.0
    # It can go down during a sync: a measurement, never a total.
    assert hass.states.get(saved).attributes["state_class"] == "measurement"
    assert hass.states.get(today).attributes["state_class"] == "total_increasing"


async def test_collection_mode_option(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = _entry(options={CONF_COLLECTION_MODE: "responsive", "scan_interval": 60})
    await _setup(hass, entry)
    collector = entry.runtime_data.departures.collector
    assert collector.mode == "responsive"
    assert collector.profile.hot == timedelta(seconds=30)


async def test_migration_issue_and_fix_flow(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    entry = _entry(pref_disable_polling=True)
    await _setup(hass, entry)
    collector = entry.runtime_data.departures.collector
    today = dt_util.now().date()
    for day in (1, 2):
        for _ in range(15):
            collector.note_passive_request(today - timedelta(days=day), 2)
    issues = ir.async_get(hass)
    issue_id = f"collector_migration_{entry.entry_id}"
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    freezer.tick(timedelta(seconds=25))
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": NEXT}, blocking=True
    )
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable
    # 62 polls over 3 days.
    assert issue.translation_placeholders == {"observed": "21"}

    hass.states.async_set("person.demo", "home")
    flow = await async_create_fix_flow(hass, issue_id, issue.data)
    flow.hass = hass
    result = await flow.async_step_init()
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["sync", "smart"]
    result = await flow.async_step_smart()
    assert result["type"] is FlowResultType.FORM
    result = await flow.async_step_smart(
        {CONF_COLLECTION_MODE: "economy", CONF_DEFAULT_PRESENCE_ZONE: "zone.home"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.pref_disable_polling is False
    assert entry.options[CONF_COLLECTION_MODE] == "economy"
    assert entry.options[CONF_DEFAULT_PRESENCE_ZONE] == "zone.home"
    # Out of passive mode: the issue goes.
    assert issues.async_get_issue(DOMAIN, issue_id) is None

    gone = await async_create_fix_flow(hass, issue_id, {"entry_id": "nope"})
    gone.hass = hass
    result = await gone.async_step_init()
    assert result["type"] is FlowResultType.ABORT


async def test_diagnostics_collector_privacy(
    hass: HomeAssistant, servers: FakeServers, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    hass.states.async_set("person.demo", "home")
    hass.states.async_set(ZONE, "3")
    entry = _entry(collection={CONF_PRESENCE_ZONE: ZONE, CONF_DEMAND_ENTITIES: []})
    await _setup(hass, entry)
    demand = entry.runtime_data.demand
    [subentry_id] = entry.subentries
    demand.note_explicit({subentry_id}, dt_util.utcnow())
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag)
    assert API_KEY not in text
    assert "person." not in text
    collector = diag["collector"]
    signals = collector["signals"]["stops"][subentry_id]
    # Whether someone is home, and when the stop was asked for: a routine.
    assert signals["present"] == "**REDACTED**"
    assert signals["explicit_at"] == "**REDACTED**"
    assert "presence" not in signals
    assert collector["signals"]["habits"][subentry_id] == {
        "buckets": 1,
        "weight": 1.0,
        "mature": False,
    }
    # Never the histogram.
    assert "[" + "[" not in json.dumps(collector["signals"]["habits"])
    assert collector["stops"][subentry_id]["interest"] == "warm"
    assert "person." not in caplog.text
    assert ZONE not in caplog.text

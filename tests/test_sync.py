"""Tests of the situational sync: off means no request at all."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.idf_mobilite.const import DOMAIN
from custom_components.idf_mobilite.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.idf_mobilite.repairs import async_create_fix_flow
from homeassistant.const import CONF_API_KEY
from homeassistant.core import Event, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    API_KEY,
    QUAY_B,
    FakeServers,
    line_disruption,
    set_home,
    stop_subentry,
)

NEXT = "sensor.gare_demo_next_departure"
TRAFFIC = "sensor.gare_demo_traffic_messages"
SWITCH = "switch.gare_demo_polling"
OTHER_KEY = "other-key"


def _entity(hass: HomeAssistant, entry: MockConfigEntry, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        {
            "sync_mode": "select",
            "sync_duration": "number",
            "sync_activate": "button",
        }.get(key, "sensor"),
        DOMAIN,
        f"{entry.entry_id}_{key}",
    )
    assert entity_id is not None
    return entity_id


def _store(hass_storage: dict[str, Any], entry_id: str, data: Any) -> None:
    hass_storage[f"{DOMAIN}.{entry_id}.sync"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry_id}.sync",
        "data": data,
    }


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await set_home(hass)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _select(hass: HomeAssistant, entry: MockConfigEntry, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _entity(hass, entry, "sync_mode"), "option": option},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def _update(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": entity_id}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_off_sends_no_request_at_all(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    await _setup(hass, entry)
    assert hass.states.get(_entity(hass, entry, "sync_mode")).state == "on"
    await _select(hass, entry, "off")
    assert hass.states.get(_entity(hass, entry, "sync_mode")).state == "off"
    servers.calls.clear()

    # An hour of timers, update_entity on a stop and on a traffic entity,
    # the switch turned off and on again: nothing.
    for _ in range(60):
        await _advance(hass, freezer, 60)
    await _update(hass, NEXT)
    await _update(hass, TRAFFIC)
    for service in ("turn_off", "turn_on"):
        await hass.services.async_call(
            "switch", service, {"entity_id": SWITCH}, blocking=True
        )
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    assert err.value.translation_key == "sync_disabled"
    # A reload, then a restart (unload and set up again): still nothing.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(5):
        await _advance(hass, freezer, 60)
    assert servers.calls == []

    attrs = hass.states.get(NEXT).attributes
    assert attrs["sync_mode"] == "off"
    assert attrs["sync_until"] is None
    assert attrs["polling"] is False
    assert attrs["interest"] == "suspended"
    assert attrs["interest_reason"] == "sync_off"
    # The board drained from the cache; the entities stay available.
    assert attrs["departures"] == []
    assert hass.states.get(NEXT).state != "unavailable"


async def test_off_from_the_store_costs_nothing_at_setup(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    _store(hass_storage, entry.entry_id, {"mode": "off", "until": None})
    await _setup(hass, entry)
    # Not one request: PRIM, the traffic feed, open data.
    assert servers.calls == []
    assert entry.runtime_data.sync.mode == "off"
    assert hass.states.get(_entity(hass, entry, "sync_until")).state == "unknown"
    assert hass.states.get(NEXT).attributes["sync_mode"] == "off"


async def test_no_store_gives_on(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """No store at all: an entry that never chose polls as before."""
    _store(hass_storage, entry.entry_id, None)
    await _setup(hass, entry)
    sync = entry.runtime_data.sync
    assert sync.mode == "on"
    assert sync.duration == 90
    assert servers.calls_to("stop-monitoring")


@pytest.mark.parametrize(
    "data",
    ["garbage", {"mode": "sideways", "until": 3, "duration": "x"}],
)
async def test_unreadable_store_gives_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    data: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A store present but unreadable may have said off: off, no request."""
    _store(hass_storage, entry.entry_id, data)
    await _setup(hass, entry)
    sync = entry.runtime_data.sync
    assert sync.mode == "off"
    assert sync.duration == 90
    assert servers.calls == []
    assert "Sync state unreadable" in caplog.text
    # Never what the store held.
    assert "sideways" not in caplog.text
    assert "garbage" not in caplog.text


async def test_store_of_a_newer_version_gives_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    hass_storage[f"{DOMAIN}.{entry.entry_id}.sync"] = {
        "version": 99,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}.sync",
        "data": {"mode": "on"},
    }
    await _setup(hass, entry)
    assert entry.runtime_data.sync.mode == "off"
    assert servers.calls == []


async def test_corrupt_store_file_gives_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
) -> None:
    """The file is there but Home Assistant could not read it (moved aside)."""
    with patch("custom_components.idf_mobilite.sync.os.path.exists", return_value=True):
        await _setup(hass, entry)
    assert entry.runtime_data.sync.mode == "off"
    assert servers.calls == []


@pytest.mark.parametrize(
    "until", [3, "tea time", "2026-12-14T09:00:00", "9999-12-31T23:59:00+00:00"]
)
async def test_unusable_stored_end_gives_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    until: Any,
) -> None:
    _store(hass_storage, entry.entry_id, {"mode": "timed", "until": until})
    await _setup(hass, entry)
    assert entry.runtime_data.sync.mode == "off"
    assert servers.calls == []


async def test_stored_end_too_far_gives_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """An end no activation can reach (a store edited by hand): off."""
    _store(
        hass_storage,
        entry.entry_id,
        {"mode": "timed", "until": "9999-12-31T23:59:00+00:00"},
    )
    await _setup(hass, entry)
    assert entry.runtime_data.sync.mode == "off"
    assert entry.runtime_data.sync.until is None
    assert servers.calls == []


async def test_timed_end_past_at_setup_gives_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    ended = (dt_util.utcnow() - timedelta(minutes=5)).isoformat()
    _store(hass_storage, entry.entry_id, {"mode": "timed", "until": ended})
    await _setup(hass, entry)
    assert entry.runtime_data.sync.mode == "off"
    assert servers.calls == []


async def test_timed_sync_is_hot_then_ends_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, entry)
    await _select(hass, entry, "off")
    await _advance(hass, freezer, 360)
    servers.calls.clear()
    await hass.services.async_call(DOMAIN, "activate", {"duration": 30}, blocking=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    sync = entry.runtime_data.sync
    assert sync.mode == "timed"
    assert sync.until is not None
    # Turned on: the quays are polled at once, and the messages read.
    assert len(servers.calls_to("stop-monitoring")) == 2
    assert servers.calls_to("disruptions_bulk")
    attrs = hass.states.get(NEXT).attributes
    assert attrs["sync_mode"] == "timed"
    assert dt_util.parse_datetime(attrs["sync_until"]) == sync.until
    assert attrs["interest"] == "hot"
    assert attrs["interest_reason"] == "sync"
    end = hass.states.get(_entity(hass, entry, "sync_until"))
    assert abs(dt_util.parse_datetime(end.state) - sync.until) < timedelta(seconds=1)
    # The sync survives a reload with its end.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    sync = entry.runtime_data.sync
    assert sync.mode == "timed"

    await _advance(hass, freezer, 31 * 60)
    assert sync.mode == "off"
    assert hass.states.get(_entity(hass, entry, "sync_mode")).state == "off"
    assert hass.states.get(_entity(hass, entry, "sync_until")).state == "unknown"
    servers.calls.clear()
    for _ in range(10):
        await _advance(hass, freezer, 60)
    assert servers.calls == []


async def test_activate_rules(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, entry)
    sync = entry.runtime_data.sync

    async def activate(**data: Any) -> None:
        await hass.services.async_call(DOMAIN, "activate", data, blocking=True)
        await hass.async_block_till_done(wait_background_tasks=True)

    # "on" is never turned into a timed sync by an extension.
    await activate(duration=60)
    assert sync.mode == "on"
    await activate(duration=60, extend=False)
    assert sync.mode == "timed"
    sixty = sync.until
    # Never shortened, unless replaced.
    await activate(duration=30, config_entry_id=entry.entry_id)
    assert sync.until == sixty
    await activate(duration=90)
    assert sync.until is not None and sixty is not None and sync.until > sixty
    await activate(duration=10, extend=False)
    assert sync.until is not None and sync.until - dt_util.utcnow() <= timedelta(
        minutes=10
    )
    # Until a time of day, or a date and time. Two hours later must stay on
    # the same local day: frozen far from midnight.
    freezer.move_to("2026-12-14 10:00:00+00:00")
    later = dt_util.as_local(dt_util.utcnow() + timedelta(hours=2))
    await activate(until=later.strftime("%H:%M:%S"), extend=False)
    assert sync.until is not None
    assert abs(sync.until - dt_util.as_utc(later)) < timedelta(seconds=1)
    await activate(until=later.isoformat(), extend=False)
    for until, key in (
        ((dt_util.utcnow() - timedelta(minutes=1)).isoformat(), "sync_until_past"),
        ((dt_util.utcnow() + timedelta(days=2)).isoformat(), "sync_until_too_far"),
        ("tea time", "sync_until_invalid"),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await activate(until=until)
        assert err.value.translation_key == key
    # Permanent, then off.
    await activate()
    assert sync.mode == "on"
    assert sync.until is None
    await hass.services.async_call(DOMAIN, "deactivate", {}, blocking=True)
    assert sync.mode == "off"
    # A duration and an end at once: refused by the schema.
    with pytest.raises(Exception, match="end"):
        await activate(duration=10, until="23:59")


async def test_button_and_duration(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    await _setup(hass, entry)
    await _select(hass, entry, "off")
    sync = entry.runtime_data.sync
    number = _entity(hass, entry, "sync_duration")
    assert hass.states.get(number).state == "90"
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number, "value": 45}, blocking=True
    )
    assert sync.duration == 45
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity(hass, entry, "sync_activate")},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sync.mode == "timed"
    assert sync.until is not None
    assert (
        timedelta(minutes=44) < sync.until - dt_util.utcnow() <= timedelta(minutes=45)
    )
    # The select's "timed" starts a period of the duration; "on" for good.
    await _select(hass, entry, "on")
    assert (sync.mode, sync.until) == ("on", None)
    await _select(hass, entry, "timed")
    assert sync.mode == "timed"
    # The duration survives a reload, with the mode.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.sync.duration == 45
    assert entry.runtime_data.sync.mode == "timed"


async def test_watch_turns_the_sync_on(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, entry)
    await _select(hass, entry, "off")
    await _advance(hass, freezer, 120)
    [subentry_id] = entry.subentries
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, subentry_id), entry.entry_id
    )
    assert device is not None
    servers.calls.clear()
    await hass.services.async_call(
        DOMAIN, "watch", {"device_id": device.id, "minutes": 20}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    sync = entry.runtime_data.sync
    assert sync.mode == "timed"
    assert sync.until is not None
    assert sync.until - dt_util.utcnow() <= timedelta(minutes=20)
    assert len(servers.calls_to("stop-monitoring")) == 2
    # activate with a stop: its entry is turned on and the stop watched.
    await hass.services.async_call(DOMAIN, "deactivate", {"device_id": device.id})
    await hass.async_block_till_done()
    assert sync.mode == "off"
    await hass.services.async_call(
        DOMAIN, "activate", {"device_id": device.id, "duration": 15}, blocking=True
    )
    assert sync.mode == "timed"
    signals = entry.runtime_data.demand.signals(
        entry.runtime_data.departures.stops(), dt_util.utcnow()
    )
    # Watched at least until the end of the sync (the earlier watch of
    # 20 min still runs).
    watch_until = signals[subentry_id].watch_until
    assert watch_until is not None
    assert watch_until >= sync.until
    # The API device names its entry too.
    api = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )
    assert api is not None
    await hass.services.async_call(
        DOMAIN, "deactivate", {"device_id": api.id}, blocking=True
    )
    assert sync.mode == "off"


@pytest.mark.parametrize("passive", [False, True])
async def test_sync_with_polling_disabled(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
    passive: bool,
) -> None:
    """Off asks nothing either way; on polls on request when passive."""
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry()],
        pref_disable_polling=passive,
    )
    await _setup(hass, entry)
    await _select(hass, entry, "off")
    servers.calls.clear()
    await _update(hass, NEXT)
    await _advance(hass, freezer, 120)
    assert servers.calls == []
    await _select(hass, entry, "timed")
    polled = len(servers.calls_to("stop-monitoring"))
    assert polled == 2
    level = hass.states.get(NEXT).attributes["interest"]
    assert level == ("manual" if passive else "hot")


async def test_mode_change_shows_on_the_board_at_once(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    """Switching on and timed re-renders the board now, not at the tick."""
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry()],
        pref_disable_polling=True,
    )
    await _setup(hass, entry)
    assert hass.states.get(NEXT).attributes["sync_mode"] == "on"
    await _select(hass, entry, "timed")
    attrs = hass.states.get(NEXT).attributes
    assert attrs["sync_mode"] == "timed"
    assert attrs["sync_until"] is not None
    await _select(hass, entry, "on")
    attrs = hass.states.get(NEXT).attributes
    assert attrs["sync_mode"] == "on"
    assert attrs["sync_until"] is None


async def test_feed_never_downloaded_with_a_key_asleep(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    servers.other_keys.add(OTHER_KEY)
    asleep = MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: API_KEY}, subentries_data=[stop_subentry()]
    )
    awake = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: OTHER_KEY},
        subentries_data=[
            stop_subentry(monitoring_refs=[QUAY_B], stop_name="Gare Démo B")
            | {"title": "Gare Démo B", "unique_id": QUAY_B}
        ],
    )
    await _setup(hass, asleep)
    await _setup(hass, awake)
    await asleep.runtime_data.sync.async_set("off")
    servers.calls.clear()
    for _ in range(3):
        await _advance(hass, freezer, 6 * 60)
    feed_calls = servers.calls_to("disruptions_bulk")
    assert feed_calls
    prim = [c for c in servers.calls if c.url.host == "prim.iledefrance-mobilites.fr"]
    assert {call.headers["apikey"] for call in prim} == {OTHER_KEY}


async def test_resume_fires_what_started_meanwhile(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, entry)
    # A first evaluation after the setup: the reference.
    await _advance(hass, freezer, 60)
    await _select(hass, entry, "off")
    fired: list[Event] = []
    hass.bus.async_listen("idf_mobilite_event", fired.append)
    # A disruption starts while the sync is off: nothing fires, nothing asked.
    servers.feed = line_disruption()
    for _ in range(15):
        await _advance(hass, freezer, 60)
    # Only a time_to_leave owed after a leave_soon may fire meanwhile.
    assert {e.data["event_type"] for e in fired} <= {"time_to_leave"}
    fired.clear()
    await _select(hass, entry, "on")
    await _advance(hass, freezer, 60)
    disruptions = [
        e.data["event_type"]
        for e in fired
        if e.data["event_type"].startswith("disruption")
    ]
    assert disruptions == ["disruption_started"]


async def test_switch_turned_on_while_off_polls_nothing(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, entry)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    await _select(hass, entry, "off")
    servers.calls.clear()
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    await _advance(hass, freezer, 120)
    assert servers.calls == []
    # Back on: the stop switched on is polled.
    await _select(hass, entry, "on")
    assert len(servers.calls_to("stop-monitoring")) == 2


async def test_sync_in_diagnostics(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    await _setup(hass, entry)
    await _select(hass, entry, "timed")
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["sync"]["mode"] == "timed"
    assert diag["sync"]["duration"] == 90
    assert diag["sync"]["timer_pending"] is True
    assert diag["traffic_feed"]["active_entries"] == 1


async def test_repair_to_sync_starts_asleep(
    hass: HomeAssistant, servers: FakeServers, hass_storage: dict[str, Any]
) -> None:
    """The store says off before the reload: the reload asks nothing."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry()],
        pref_disable_polling=True,
    )
    await _setup(hass, entry)
    servers.calls.clear()
    flow = await async_create_fix_flow(
        hass, f"collector_migration_{entry.entry_id}", {"entry_id": entry.entry_id}
    )
    flow.hass = hass
    result = await flow.async_step_sync()
    assert result["type"] is FlowResultType.FORM
    result = await flow.async_step_sync({})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.pref_disable_polling is False
    assert entry.runtime_data.sync.mode == "off"
    assert servers.calls == []
    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}.sync"]["data"]
    assert stored["mode"] == "off"

    # Not loaded: the store alone, keeping the duration.
    assert await hass.config_entries.async_unload(entry.entry_id)
    _store(hass_storage, entry.entry_id, {"mode": "on", "duration": 30})
    flow = await async_create_fix_flow(
        hass, f"collector_migration_{entry.entry_id}", {"entry_id": entry.entry_id}
    )
    flow.hass = hass
    await flow.async_step_sync({})
    await hass.async_block_till_done()
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}.sync"]["data"] == {
        "mode": "off",
        "until": None,
        "duration": 30,
    }
    gone = await async_create_fix_flow(hass, "x", {"entry_id": "nope"})
    gone.hass = hass
    assert (await gone.async_step_sync())["type"] is FlowResultType.ABORT
    assert (await gone.async_step_smart())["type"] is FlowResultType.ABORT

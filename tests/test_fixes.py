"""Tests of the v0.5.0 audit fixes: requests, actions, privacy."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
)

from custom_components.idf_mobilite.const import (
    CONF_COLLECTION,
    CONF_DEFAULT_PRESENCE_ZONE,
    DOMAIN,
    SUBENTRY_STOP,
)
from custom_components.idf_mobilite.coordinator import line_attributes
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    API_KEY,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    set_home,
    stop_monitoring,
    stop_subentry,
    visit,
)

NEXT = "sensor.gare_demo_next_departure"
SWITCH = "switch.gare_demo_polling"
OTHER = "STIF:StopPoint:Q:900003:"


def _calls(servers: FakeServers, ref: str | None = None) -> int:
    return sum(
        1
        for call in servers.calls_to("stop-monitoring")
        if ref is None or call.params["MonitoringRef"] == ref
    )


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


def _two_stops(**kwargs: Any) -> MockConfigEntry:
    other = stop_subentry(stop_name="Gare Démo RER", monitoring_refs=[OTHER])
    other["title"] = "Gare Démo RER"
    other["unique_id"] = OTHER
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(), other],
        **kwargs,
    )


def _device(hass: HomeAssistant, entry: MockConfigEntry, subentry_id: str) -> str:
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, subentry_id), entry.entry_id
    )
    assert device is not None
    return device.id


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("CF009E", "#CF009E"),
        ("#cf009e", "#cf009e"),
        (" 82C8E6 ", "#82C8E6"),
        ("ABC", "#6E6E6E"),
        ("##12345", "#6E6E6E"),
        ("GG0000", "#6E6E6E"),
        (None, "#6E6E6E"),
    ],
)
def test_colours_always_six_hex_digits(raw: Any, expected: str) -> None:
    attrs = line_attributes({"colourweb_hexa": raw, "textcolourweb_hexa": raw}, "x")
    assert attrs["color"] == expected
    assert attrs["text_color"] == (expected if expected != "#6E6E6E" else "#FFFFFF")


async def test_update_entity_never_polls_a_stop_switched_off(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    entry = _two_stops()
    await _setup(hass, entry)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    await _advance(hass, freezer, 30)
    before = _calls(servers, QUAY_A)
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": NEXT}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    [stop_id, _other] = entry.subentries
    # Watching it says why nothing happens, rather than nothing.
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "watch",
            {"device_id": _device(hass, entry, stop_id), "minutes": 30},
            blocking=True,
        )
    assert err.value.translation_key == "stop_polling_off"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _calls(servers, QUAY_A) == before
    assert hass.states.get(NEXT).attributes["polling"] is False


async def test_switch_turned_on_polls_its_stop_only(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    entry = _two_stops()
    await _setup(hass, entry)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    await _advance(hass, freezer, 30)
    other, quay_a = _calls(servers, OTHER), _calls(servers, QUAY_A)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _calls(servers, QUAY_A) == quay_a + 1
    assert _calls(servers, OTHER) == other


async def test_passive_reload_with_recent_boards_polls_nothing(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry()],
        pref_disable_polling=True,
    )
    await _setup(hass, entry)
    assert _calls(servers) == 2
    await _advance(hass, freezer, 10 * 60)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # The boards of 10 min ago are back, with no request.
    assert _calls(servers) == 2
    assert hass.states.get(NEXT).attributes["departures"]


async def test_passive_request_refreshes_stale_messages(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry()],
        pref_disable_polling=True,
    )
    await _setup(hass, entry)
    feed = len(servers.calls_to("disruptions_bulk"))

    async def update() -> None:
        await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": NEXT}, blocking=True
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    await _advance(hass, freezer, 60)
    await update()
    # Within the message interval: not asked again.
    assert len(servers.calls_to("disruptions_bulk")) == feed
    await _advance(hass, freezer, 6 * 60)
    await update()
    assert len(servers.calls_to("disruptions_bulk")) == feed + 1
    # Past 30 min without a refresh, the board says the messages are stale.
    await _advance(hass, freezer, 31 * 60)
    assert "disruptions_bulk: stale" in hass.states.get(NEXT).attributes["errors"]


async def test_counters_roll_at_midnight_without_a_poll(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry()],
        pref_disable_polling=True,
    )
    await _setup(hass, entry)
    counters = entry.runtime_data.departures.collector.counters
    assert counters.total() > 0
    tomorrow = dt_util.start_of_local_day() + timedelta(days=1, minutes=1)
    freezer.move_to(tomorrow)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert counters.day == tomorrow.date()
    assert counters.total() == 0
    # The reference grows in passive mode too.
    assert counters.baseline > 0


async def test_refresh_reports_failures(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: API_KEY}, subentries_data=[stop_subentry()]
    )
    await _setup(hass, entry)
    [stop_id] = entry.subentries
    servers.set("stop-monitoring", (500, {}))
    await _advance(hass, freezer, 30)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "refresh",
            {"device_id": _device(hass, entry, stop_id)},
            blocking=True,
        )
    assert err.value.translation_key == "refresh_failed"
    # The clock alone: a timer poll would start the 20 s cooldown again.
    freezer.tick(timedelta(seconds=25))
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    assert err.value.translation_key == "refresh_failed"
    servers.overrides.clear()
    freezer.tick(timedelta(seconds=25))
    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)


async def test_refresh_targets_are_exclusive(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: API_KEY}, subentries_data=[stop_subentry()]
    )
    await _setup(hass, entry)
    [stop_id] = entry.subentries
    with pytest.raises(Exception, match="target"):
        await hass.services.async_call(
            DOMAIN,
            "refresh",
            {
                "config_entry_id": entry.entry_id,
                "device_id": _device(hass, entry, stop_id),
            },
            blocking=True,
        )


async def test_actions_without_a_loaded_entry(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    assert await async_setup_component(hass, DOMAIN, {})
    for service in ("refresh", "reset_learning", "activate", "deactivate"):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(DOMAIN, service, {}, blocking=True)
        assert err.value.translation_key == "entry_not_loaded"


async def test_reset_learning_is_for_admins(
    hass: HomeAssistant, servers: FakeServers, hass_read_only_user: MockUser
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: API_KEY}, subentries_data=[stop_subentry()]
    )
    await _setup(hass, entry)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "reset_learning",
            {},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    await hass.services.async_call(DOMAIN, "reset_learning", {}, blocking=True)


async def test_removed_entry_drops_its_issue_and_habits(
    hass: HomeAssistant, servers: FakeServers, hass_storage: dict[str, Any]
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: API_KEY}, subentries_data=[stop_subentry()]
    )
    await _setup(hass, entry)
    [stop_id] = entry.subentries
    entry.runtime_data.demand.note_explicit({stop_id}, dt_util.utcnow())
    issue_id = f"collector_migration_{entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="collector_migration",
        translation_placeholders={"observed": "1"},
        data={"entry_id": entry.entry_id},
    )
    # Unloading writes the habits at once: no delayed save left behind.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    habits = f"{DOMAIN}.{entry.entry_id}.habits"
    assert stop_id in hass_storage[habits]["data"]["stops"]
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert habits not in hass_storage


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_new_stop_of_a_migrated_entry_follows_no_zone(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        options={CONF_DEFAULT_PRESENCE_ZONE: ""},
        subentries_data=[stop_subentry()],
    )
    await _setup(hass, entry)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_STOP), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "Gare Démo"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"stop": "Gare Démo RER|Paris"}
    )
    assert result["step_id"] == "configure"
    collection = result["data_schema"].schema[CONF_COLLECTION]
    [zone] = [key for key in collection.schema.schema if key == "presence_zone"]
    # Not zone.home: a stop of an entry from before 1.2 polls as before.
    assert zone.description["suggested_value"] is None


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_stop_flow_uses_the_quota_of_the_entry(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: API_KEY}, subentries_data=[stop_subentry()]
    )
    await _setup(hass, entry)
    quota = entry.runtime_data.quota
    quota.block("stop_monitoring", quota.now() + timedelta(minutes=5), daily=False)
    servers.calls.clear()
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_STOP), context={"source": SOURCE_USER}
    )
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "STIF:StopPoint:Q:900007:"}
    )
    # Blocked: the probe is refused here, PRIM never sees it.
    assert servers.calls_to("stop-monitoring") == []


async def test_departure_past_the_display_cut_still_alerts(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    servers.departures[QUAY_A] = lambda: stop_monitoring(
        *(visit(LINE_TRAM, f"Terminus {n}", n) for n in range(1, 8)),
        visit(LINE_TRAM, "Terminus Loin", 14),
    )
    servers.departures[QUAY_B] = stop_monitoring
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(max_departures=3)],
    )
    await _setup(hass, entry)
    data = entry.runtime_data.departures.data
    assert data is not None
    [stop] = data.values()
    assert len(stop.departures) == 3
    # Nothing shown can be reached (10 min of walk and margin); the eighth can.
    assert stop.reachable is not None
    assert stop.reachable["destination"] == "Terminus Loin"

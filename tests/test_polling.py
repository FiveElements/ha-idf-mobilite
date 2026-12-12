"""Tests of adaptive polling, the minute tick and user-driven refreshes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.idf_mobilite.collector import (
    FAR_INTERVAL,
    MID_INTERVAL,
    poll_delay,
)
from custom_components.idf_mobilite.const import CONF_ADAPTIVE_POLLING, DOMAIN
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    API_KEY,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    stop_monitoring,
    stop_subentry,
    visit,
)

NEXT = "sensor.gare_demo_next_departure"
MINUTES = "sensor.gare_demo_minutes_until_departure"
DELAY = "sensor.gare_demo_next_departure_delay"
STATUS = "sensor.gare_demo_next_departure_status"
LAST = "sensor.gare_demo_last_poll"
BASE = timedelta(seconds=60)
# Every interval gets +/- 10 % of jitter: quays polled together drift apart.
TICK = 67


def _about(value: timedelta, expected: timedelta) -> bool:
    return expected * 0.9 - timedelta(seconds=1) <= value <= expected * 1.1


@pytest.mark.parametrize(
    ("first_in", "delay"),
    [
        (None, FAR_INTERVAL),
        (timedelta(minutes=5), BASE),
        (timedelta(minutes=20), BASE),
        (timedelta(minutes=25), MID_INTERVAL),
        (timedelta(minutes=22), timedelta(minutes=2)),
        (timedelta(minutes=30), MID_INTERVAL),
        (timedelta(minutes=90), FAR_INTERVAL),
    ],
)
def test_poll_delay_table(first_in: timedelta | None, delay: timedelta) -> None:
    assert poll_delay(first_in, BASE) == delay


def test_poll_delay_never_below_base() -> None:
    assert poll_delay(timedelta(minutes=21), timedelta(minutes=3)) == timedelta(
        minutes=3
    )


def _calls(servers: FakeServers, ref: str) -> int:
    return sum(
        1
        for call in servers.calls_to("stop-monitoring")
        if call.params["MonitoringRef"] == ref
    )


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Let the timers run as the clock moves on."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    # The coordinators refresh in background tasks.
    await hass.async_block_till_done(wait_background_tasks=True)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _far_b(servers: FakeServers) -> None:
    servers.departures[QUAY_B] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Terminus Sud", 90)
    )


async def test_far_quay_not_polled_next_tick(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    _far_b(servers)
    await _setup(hass, entry)
    # Two polls at the base interval while nothing is known.
    await _advance(hass, freezer, TICK)
    await _advance(hass, freezer, TICK)
    assert (_calls(servers, QUAY_A), _calls(servers, QUAY_B)) == (3, 3)
    departures = entry.runtime_data.departures
    due = departures.next_due(QUAY_B)
    assert due is not None
    assert _about(due - dt_util.utcnow(), FAR_INTERVAL)
    await _advance(hass, freezer, TICK)
    await _advance(hass, freezer, TICK)
    assert (_calls(servers, QUAY_A), _calls(servers, QUAY_B)) == (5, 3)
    next_poll = hass.states.get(NEXT).attributes["next_poll"]
    assert dt_util.parse_datetime(next_poll) == departures.next_due(QUAY_A)
    assert hass.states.get(NEXT).attributes["polling"] is True


async def test_quay_back_to_base_before_departure(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    departure = dt_util.utcnow() + timedelta(minutes=33)
    servers.departures[QUAY_B] = lambda: stop_monitoring(
        visit(
            LINE_TRAM,
            "Terminus Sud",
            (departure - dt_util.utcnow()).total_seconds() / 60,
        )
    )
    await _setup(hass, entry)
    await _advance(hass, freezer, TICK)
    await _advance(hass, freezer, TICK)
    departures = entry.runtime_data.departures
    # 31 min ahead: 5 min, capped, then at most what is left beyond 20 min.
    assert _about(departures.next_due(QUAY_B) - dt_util.utcnow(), MID_INTERVAL)
    await _advance(hass, freezer, 5.5 * 60)
    assert departures.next_due(QUAY_B) - dt_util.utcnow() <= timedelta(minutes=6)
    await _advance(hass, freezer, 6 * 60)
    assert _about(departures.next_due(QUAY_B) - dt_util.utcnow(), BASE)


async def test_adaptive_polling_option_off(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    _far_b(servers)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        options={CONF_ADAPTIVE_POLLING: False},
        subentries_data=[stop_subentry()],
    )
    await _setup(hass, entry)
    for _ in range(4):
        await _advance(hass, freezer, TICK)
    assert _calls(servers, QUAY_B) == 5


async def test_update_entity_polls_every_quay(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    _far_b(servers)
    await _setup(hass, entry)
    for _ in range(3):
        await _advance(hass, freezer, 61)
    # Past the cooldown of an explicit request, whatever the jitter of the
    # last poll: no timer fires in between.
    freezer.tick(timedelta(seconds=25))
    count = _calls(servers, QUAY_B)
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": NEXT}, blocking=True
    )
    await hass.async_block_till_done()
    assert _calls(servers, QUAY_B) == count + 1


async def test_polling_disabled_by_the_user(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        pref_disable_polling=True,
        subentries_data=[stop_subentry()],
    )
    await _setup(hass, entry)
    count = len(servers.calls)
    await _advance(hass, freezer, 30 * 60)
    # Not a single request: automations drive the polls.
    assert len(servers.calls) == count
    attrs = hass.states.get(NEXT).attributes
    assert attrs["polling"] is False
    assert attrs["next_poll"] is None
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": MINUTES}, blocking=True
    )
    await hass.async_block_till_done()
    assert _calls(servers, QUAY_A) == 2
    assert _calls(servers, QUAY_B) == 2


async def test_minute_tick_without_request(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    servers.departures[QUAY_A] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Nord", 2), visit(LINE_TRAM, "Nord", 12, aimed_in=8)
    )
    servers.departures[QUAY_B] = stop_monitoring
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        pref_disable_polling=True,
        subentries_data=[stop_subentry()],
    )
    await _setup(hass, entry)
    count = len(servers.calls_to("stop-monitoring"))
    assert hass.states.get(MINUTES).state in ("1", "2")
    await _advance(hass, freezer, 3 * 60 + 1)
    assert len(servers.calls_to("stop-monitoring")) == count
    assert hass.states.get(MINUTES).state in ("8", "9")
    assert hass.states.get(DELAY).state == "4"
    assert hass.states.get(STATUS).state == "delayed"
    assert len(hass.states.get(NEXT).attributes["departures"]) == 1
    assert dt_util.parse_datetime(hass.states.get(NEXT).state) > dt_util.utcnow()


async def test_failing_quay_backs_off(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, entry)

    def a_fails(call: Any) -> tuple[int, Any]:
        if call.params["MonitoringRef"] == QUAY_A:
            return 500, {}
        return 200, servers.departures[QUAY_B]()

    servers.set("stop-monitoring", a_fails)
    departures = entry.runtime_data.departures
    await _advance(hass, freezer, TICK)
    wait = departures.next_due(QUAY_A) - dt_util.utcnow()
    assert timedelta(seconds=27) <= wait <= timedelta(seconds=33)
    await _advance(hass, freezer, 34)
    wait = departures.next_due(QUAY_A) - dt_util.utcnow()
    assert timedelta(seconds=54) <= wait <= timedelta(seconds=66)
    assert LAST in hass.states.async_entity_ids("sensor")
    assert hass.states.get(LAST).attributes["errors"] == [
        f"{QUAY_A}: stop-monitoring: HTTP 500"
    ]


async def test_stretch_slows_polling(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, entry)
    # 100 requests left for the day: polling has to spread them.
    servers.quota_headers["stop-monitoring"] = {"x-ratelimit-remaining-day": "100"}
    await _advance(hass, freezer, TICK)
    departures = entry.runtime_data.departures
    # Only hot stops (no signal configured): the last step of the ladder
    # stretches every interval, as before smart collection.
    assert departures.collector.degradation == 5
    assert _about(departures.next_due(QUAY_A) - dt_util.utcnow(), BASE * 10)

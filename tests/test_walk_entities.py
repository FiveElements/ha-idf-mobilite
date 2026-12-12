"""Tests of the walking entities: distance, time, when to leave."""

from __future__ import annotations

from datetime import timedelta
import json
import logging
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.idf_mobilite.const import (
    CONF_QUAY_COORDS,
    CONF_SCAN_INTERVAL,
    CONF_WALK,
    DOMAIN,
)
from custom_components.idf_mobilite.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.idf_mobilite.sensor import NextDepartureSensor
from homeassistant.const import CONF_API_KEY, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import (
    API_KEY,
    LINE_BUS,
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
DISTANCE = "sensor.gare_demo_walking_distance"
WALK_TIME = "sensor.gare_demo_walking_time"
REACHABLE = "sensor.gare_demo_next_reachable_departure"
LEAVE_AT = "sensor.gare_demo_leave_at"
LEAVE_IN = "sensor.gare_demo_leave_in"
TIME_TO_LEAVE = "binary_sensor.gare_demo_time_to_leave"
START = "2026-12-12T08:00:00+00:00"


async def _setup(
    hass: HomeAssistant,
    servers: FakeServers,
    *,
    options: dict[str, Any] | None = None,
    **data: Any,
) -> MockConfigEntry:
    await set_home(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        options=options or {},
        subentries_data=[stop_subentry(**data)],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_walk_values(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(START)
    await _setup(hass, servers)
    # Quay A is the nearest: 578 m, 7 min 43 s.
    assert hass.states.get(DISTANCE).state == "580"
    assert hass.states.get(DISTANCE).attributes["source"] == "estimate"
    assert hass.states.get(WALK_TIME).state == "8"
    assert hass.states.get(WALK_TIME).attributes["margin"] == 2
    # The tram in 3 min is too close; the one in 11 min (quay A) is reachable:
    # 08:11 - 7 min 43 s - 2 min = 08:01:17, rounded down.
    assert hass.states.get(REACHABLE).state == "2026-12-12T08:11:00+00:00"
    assert hass.states.get(REACHABLE).attributes["line"] == "T9"
    assert hass.states.get(LEAVE_AT).state == "2026-12-12T08:01:00+00:00"
    assert hass.states.get(LEAVE_AT).attributes["departure"] == (
        "2026-12-12T08:11:00+00:00"
    )
    assert hass.states.get(LEAVE_IN).state == "1"
    assert hass.states.get(TIME_TO_LEAVE).state == "on"
    assert hass.states.get(TIME_TO_LEAVE).attributes["leave_in"] == 1
    attrs = hass.states.get(NEXT).attributes
    assert attrs["walk"] == {
        "minutes": 8,
        "distance_m": 580,
        "margin": 2,
        "warn_before": 5,
        "source": "estimate",
    }
    assert all("leave_at" in dep for dep in attrs["departures"])
    # Each departure gets the walk of its own quay: B is further away.
    by_dest = {dep["destination"]: dep["leave_at"] for dep in attrs["departures"]}
    assert by_dest["Terminus Sud"] == "2026-12-12T07:51:00+00:00"
    assert "walk" in NextDepartureSensor._unrecorded_attributes
    assert attrs["errors"] == []


async def test_leave_in_counts_down_without_polling(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(START)
    board = stop_monitoring(visit(LINE_TRAM, "Terminus Nord", 30))
    servers.departures[QUAY_A] = lambda: board
    servers.departures[QUAY_B] = stop_monitoring
    await _setup(hass, servers, options={CONF_SCAN_INTERVAL: 900})
    assert hass.states.get(LEAVE_IN).state == "20"
    assert hass.states.get(TIME_TO_LEAVE).state == "off"
    calls = len(servers.calls)
    for expected in ("19", "18"):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get(LEAVE_IN).state == expected
    assert len(servers.calls_to("stop-monitoring")) == len(
        [c for c in servers.calls[:calls] if "stop-monitoring" in c.url.path]
    )


async def test_alert_lines_filter(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(START)
    board = stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 30), visit(LINE_BUS, "Porte Démo", 40)
    )
    servers.departures[QUAY_A] = lambda: board
    await _setup(hass, servers, **{CONF_WALK: {"alert_lines": [LINE_BUS]}})
    assert hass.states.get(REACHABLE).state == "2026-12-12T08:40:00+00:00"
    assert hass.states.get(REACHABLE).attributes["line"] == "999"


async def test_manual_walk_time(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(START)
    await _setup(hass, servers, **{CONF_WALK: {"mode": "manual", "walk_minutes": 4}})
    assert hass.states.get(WALK_TIME).state == "4"
    assert hass.states.get(DISTANCE).attributes["source"] == "manual"
    # Shown for information, from the coordinates.
    assert hass.states.get(DISTANCE).state == "580"
    # 08:06 bus - 4 - 2 = 08:00.
    assert hass.states.get(LEAVE_AT).state == "2026-12-12T08:00:00+00:00"
    assert hass.states.get(LEAVE_IN).state == "0"


async def test_manual_walk_needs_no_coordinates(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(START)
    await _setup(
        hass,
        servers,
        **{
            CONF_QUAY_COORDS: {},
            CONF_WALK: {"mode": "manual", "walk_minutes": 4, "origin": "zone.x"},
        },
    )
    assert hass.states.get(WALK_TIME).state == "4"
    assert hass.states.get(DISTANCE).state == STATE_UNKNOWN
    assert hass.states.get(NEXT).attributes["errors"] == []


async def test_origin_missing(hass: HomeAssistant, servers: FakeServers) -> None:
    await _setup(hass, servers, **{CONF_WALK: {"origin": "zone.absente"}})
    assert hass.states.get(WALK_TIME).state == STATE_UNKNOWN
    assert hass.states.get(LEAVE_AT).state == STATE_UNKNOWN
    assert hass.states.get(LEAVE_IN).state == STATE_UNKNOWN
    assert hass.states.get(TIME_TO_LEAVE).state == "off"
    errors = hass.states.get(NEXT).attributes["errors"]
    assert errors == ["walk: origin unavailable"]
    assert all(
        dep["leave_at"] is None
        for dep in hass.states.get(NEXT).attributes["departures"]
    )


async def test_origin_zone(hass: HomeAssistant, servers: FakeServers) -> None:
    hass.states.async_set("zone.travail", "0", {"latitude": 0.004, "longitude": 0.003})
    await _setup(hass, servers, **{CONF_WALK: {"origin": "zone.travail"}})
    # 111 m from quay A, 144 m on foot.
    assert hass.states.get(DISTANCE).state == "140"


async def test_walk_disabled(hass: HomeAssistant, servers: FakeServers) -> None:
    entry = await _setup(hass, servers, **{CONF_WALK: {"enabled": False}})
    keys = {
        e.translation_key
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    assert not keys & {"walk_distance", "walk_time", "leave_at", "time_to_leave"}
    attrs = hass.states.get(NEXT).attributes
    assert attrs["walk"] is None
    assert all(dep["leave_at"] is None for dep in attrs["departures"])


async def test_coords_backfilled_from_opendata(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(START)
    servers.set(
        "arrets-lignes",
        (
            200,
            {
                "results": [
                    {"stop_id": "IDFM:900001", "stop_lat": "", "stop_lon": ""},
                    {
                        "stop_id": "IDFM:900001",
                        "stop_lat": "0.004",
                        "stop_lon": "0.002",
                    },
                    {"stop_id": "IDFM:999999", "stop_lat": "0.1", "stop_lon": "0.1"},
                ]
            },
        ),
    )
    entry = await _setup(hass, servers, **{CONF_QUAY_COORDS: {}})
    [call] = servers.calls_to("arrets-lignes")
    assert call.params["where"] == 'stop_id in ("IDFM:900001","IDFM:900002")'
    assert hass.states.get(DISTANCE).state == "580"
    # Quay B is still unknown: asked again the next day only.
    departures = entry.runtime_data.departures
    freezer.tick(timedelta(hours=1))
    await departures.async_refresh()
    assert len(servers.calls_to("arrets-lignes")) == 1
    freezer.tick(timedelta(hours=24))
    await departures.async_refresh()
    assert len(servers.calls_to("arrets-lignes")) == 2


async def test_coords_backfill_failure_retries_later(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(START)
    servers.set("arrets-lignes", (500, None))
    entry = await _setup(hass, servers, **{CONF_QUAY_COORDS: {}})
    assert hass.states.get(NEXT).attributes["errors"] == [
        "walk: stop coordinates unknown"
    ]
    departures = entry.runtime_data.departures
    freezer.tick(timedelta(minutes=5))
    await departures.async_refresh()
    assert len(servers.calls_to("arrets-lignes")) == 1
    freezer.tick(timedelta(minutes=11))
    await departures.async_refresh()
    assert len(servers.calls_to("arrets-lignes")) == 2


async def test_walk_privacy(
    hass: HomeAssistant,
    servers: FakeServers,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(START)
    caplog.set_level(logging.DEBUG)
    entry = await _setup(
        hass,
        servers,
        **{
            CONF_QUAY_COORDS: {
                QUAY_A: {"latitude": 0.00417, "longitude": 0.00213},
                QUAY_B: [0.00519, 0.00731],
            }
        },
    )
    await hass.config.async_update(latitude=0.0001234, longitude=0.0021234)
    await entry.runtime_data.departures.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(DISTANCE).state not in (STATE_UNKNOWN, None)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag, default=str)
    for secret in ("0.00417", "0.00213", "0.00519", "0.00731", "0.0001234"):
        assert secret not in text
        assert secret not in caplog.text
        assert secret not in json.dumps(dict(hass.states.get(NEXT).attributes))
    assert diag["data"][next(iter(entry.subentries))]["walk"]["distance_m"] == (
        "**REDACTED**"
    )

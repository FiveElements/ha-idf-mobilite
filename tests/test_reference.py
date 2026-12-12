"""Tests of the reference cache: line data and quay positions kept on disk."""

from __future__ import annotations

from datetime import timedelta
import json
import logging
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.idf_mobilite.const import CONF_QUAY_COORDS, DOMAIN
from custom_components.idf_mobilite.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    API_KEY,
    LINE_BUS,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    set_home,
    stop_subentry,
)

NEXT = "sensor.gare_demo_next_departure"
START = "2026-12-12T08:00:00+00:00"
# Synthetic positions near (0, 0), with digits no other value shares.
LAT_A, LON_A = "0.00417", "0.00213"
LAT_B, LON_B = "0.00519", "0.00731"


def _key(entry: MockConfigEntry) -> str:
    return f"{DOMAIN}.{entry.entry_id}.reference"


def _opendata_quays(servers: FakeServers) -> None:
    """Locate both quays in arrets-lignes."""
    servers.set(
        "arrets-lignes",
        (
            200,
            {
                "results": [
                    {"stop_id": "IDFM:900001", "stop_lat": LAT_A, "stop_lon": LON_A},
                    {"stop_id": "IDFM:900002", "stop_lat": LAT_B, "stop_lon": LON_B},
                ]
            },
        ),
    )


def _entry(**data: Any) -> MockConfigEntry:
    """Return an entry whose stop has no quay positions of its own."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(**{CONF_QUAY_COORDS: {}, **data})],
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await set_home(hass)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _sync_off(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{entry.entry_id}_sync_mode"
    )
    assert entity_id is not None
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": "off"},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)


def _assert_from_cache(hass: HomeAssistant) -> None:
    attrs = hass.states.get(NEXT).attributes
    lines = {line["line_id"]: line for line in attrs["lines"]}
    assert lines[LINE_TRAM]["line_label"] == "T9"
    assert lines[LINE_TRAM]["line_name"] == "T9"
    assert lines[LINE_TRAM]["color"] == "#CF009E"
    assert lines[LINE_TRAM]["network"] == "Tramway"
    assert lines[LINE_TRAM]["operator"] == "Demo"
    assert lines[LINE_BUS]["color"] == "#82C8E6"
    assert attrs["walk"]["minutes"] is not None
    assert attrs["walk"]["distance_m"] is not None
    assert "walk: stop coordinates unknown" not in attrs["errors"]


async def test_sync_off_reload_and_restart_show_the_cache(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    """The v0.5.1 defect: sync off, reload, ids in grey and no walk."""
    freezer.move_to(START)
    assert await async_setup_component(hass, "homeassistant", {})
    _opendata_quays(servers)
    entry = _entry()
    await _setup(hass, entry)
    _assert_from_cache(hass)
    await _sync_off(hass, entry)
    servers.calls.clear()

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    _assert_from_cache(hass)
    # A restart, a day later: the cache is not too old to be shown.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    freezer.tick(timedelta(days=1, minutes=1))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    _assert_from_cache(hass)
    assert servers.calls == []


async def test_positions_saved_once_in_the_store_not_the_subentry(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    freezer.move_to(START)
    servers.set(
        "arrets-lignes",
        (
            200,
            {
                "results": [
                    {"stop_id": "IDFM:900001", "stop_lat": LAT_A, "stop_lon": LON_A}
                ]
            },
        ),
    )
    # Quay B has its position in the subentry: not copied to the store.
    entry = _entry(
        **{CONF_QUAY_COORDS: {QUAY_B: {"latitude": 0.0, "longitude": 0.008}}}
    )
    await _setup(hass, entry)
    stored = hass_storage[_key(entry)]["data"]
    assert stored["quay_coords"] == {
        QUAY_A: {"latitude": float(LAT_A), "longitude": float(LON_A)}
    }
    assert set(stored["lines"]) == {LINE_TRAM, LINE_BUS}
    assert stored["lines_fetched"] == START
    # The subentry is untouched: a change there would reload the entry.
    assert next(iter(entry.subentries.values())).data[CONF_QUAY_COORDS] == {
        QUAY_B: {"latitude": 0.0, "longitude": 0.008}
    }
    assert len(servers.calls_to("arrets-lignes")) == 1

    # A restart with the sync on: the quay located is not asked again, nor
    # the line data before its day is over.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=2))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(servers.calls_to("arrets-lignes")) == 1
    assert len(servers.calls_to("referentiel-des-lignes")) == 1
    assert hass.states.get(NEXT).attributes["walk"]["minutes"] is not None
    # The daily refresh still happens, and is written back.
    freezer.tick(timedelta(hours=23))
    await entry.runtime_data.departures.async_refresh()
    assert len(servers.calls_to("referentiel-des-lignes")) == 2
    assert hass_storage[_key(entry)]["data"]["lines_fetched"] != START


@pytest.mark.parametrize(
    "data",
    [
        None,
        "garbage",
        {"lines": [1], "absent": "x", "lines_fetched": 3, "quay_coords": []},
        {
            "lines": {LINE_TRAM: "T9", 5: {}},
            "absent": [LINE_BUS, 7],
            "lines_fetched": "not a date",
            "saved_at": "2026-12-12T08:00:00",
            "quay_coords": {QUAY_A: {"latitude": 999, "longitude": 0}},
        },
        # Ahead of the clock: the daily refresh is not put off.
        {"lines": {}, "lines_fetched": "2027-12-12T08:00:00+00:00"},
        # A stop removed since: its quay is forgotten.
        {"quay_coords": {"STIF:StopPoint:Q:999999:": [0.1, 0.1]}},
    ],
)
async def test_unusable_cache_is_asked_again(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
    data: Any,
) -> None:
    freezer.move_to(START)
    _opendata_quays(servers)
    entry = _entry()
    hass_storage[_key(entry)] = {
        "version": 1,
        "minor_version": 1,
        "key": _key(entry),
        "data": data,
    }
    await _setup(hass, entry)
    assert len(servers.calls_to("referentiel-des-lignes")) == 1
    assert len(servers.calls_to("arrets-lignes")) == 1
    _assert_from_cache(hass)


async def test_cache_never_shows_a_position(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    freezer.move_to(START)
    caplog.set_level(logging.DEBUG)
    _opendata_quays(servers)
    entry = _entry()
    await _setup(hass, entry)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["reference"] == {
        "saved_at": START,
        "lines_fetched": START,
        "lines": 2,
        "absent": [],
        "quays_located": 2,
    }
    text = json.dumps(diag, default=str)
    for secret in (LAT_A, LON_A, LAT_B, LON_B):
        assert secret not in text
        assert secret not in caplog.text


async def test_remove_entry_forgets_the_cache(
    hass: HomeAssistant,
    servers: FakeServers,
    hass_storage: dict[str, Any],
) -> None:
    _opendata_quays(servers)
    entry = _entry()
    await _setup(hass, entry)
    assert _key(entry) in hass_storage
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _key(entry) not in hass_storage

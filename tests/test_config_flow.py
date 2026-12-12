"""Tests of the config, options and stop subentry flows."""

from __future__ import annotations

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.idf_mobilite.const import (
    CONF_LINES,
    CONF_MAX_DEPARTURES,
    CONF_MESSAGE_INTERVAL,
    CONF_MONITORING_REFS,
    CONF_SCAN_INTERVAL,
    CONF_STOP_LINES,
    DOMAIN,
    SUBENTRY_STOP,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import API_KEY, LINE_BUS, LINE_TRAM, QUAY_A, FakeServers


async def test_user_flow(hass: HomeAssistant, servers: FakeServers) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: f"  {API_KEY} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_API_KEY: API_KEY}
    # The key is validated against a real stop, not a dedicated endpoint.
    assert servers.calls_to("stop-monitoring")


async def test_user_flow_errors(hass: HomeAssistant, servers: FakeServers) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    servers.set("stop-monitoring", aiohttp.ClientConnectionError())
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )
    assert result["errors"] == {"base": "cannot_connect"}

    servers.overrides.clear()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_already_configured(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await loaded.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "bad"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    servers.api_key = "new-key"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-key"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert loaded.data[CONF_API_KEY] == "new-key"


async def test_reconfigure(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await loaded.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "bad"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    servers.api_key = "rotated"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "rotated"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert loaded.data[CONF_API_KEY] == "rotated"
    # Stops survive a key change.
    assert len(loaded.subentries) == 1


async def test_options(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await hass.config_entries.options.async_init(loaded.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 120.0, CONF_MESSAGE_INTERVAL: 600.0}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert loaded.options == {CONF_SCAN_INTERVAL: 120, CONF_MESSAGE_INTERVAL: 600}
    assert loaded.runtime_data.update_interval.total_seconds() == 120


async def _start_stop_flow(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_STOP), context={"source": SOURCE_USER}
    )


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_stop_by_search(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await _start_stop_flow(hass, loaded)
    assert result["step_id"] == "user"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "Gare Démo"}
    )
    assert result["step_id"] == "select"
    options = result["data_schema"].schema["stop"].config["options"]
    labels = {o["value"]: o["label"] for o in options}
    assert "Gare Démo RER|Paris" in labels
    assert "RER" in labels["Gare Démo RER|Paris"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"stop": "Gare Démo RER|Paris"}
    )
    assert result["step_id"] == "configure"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "  ", CONF_LINES: [], CONF_MAX_DEPARTURES: 5.0},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Gare Démo RER"
    assert result["data"][CONF_MONITORING_REFS] == ["STIF:StopArea:SP:900010:"]
    assert result["data"][CONF_MAX_DEPARTURES] == 5
    await hass.async_block_till_done()
    assert len(loaded.subentries) == 2


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_stop_quays_and_duplicate(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "Gare"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"stop": "Gare Démo|Paris"}
    )
    schema = result["data_schema"].schema
    assert CONF_MONITORING_REFS in schema
    # Both quays are the existing stop: refused as a duplicate.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Démo", CONF_LINES: [LINE_TRAM], CONF_MAX_DEPARTURES: 4},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "Gare"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"stop": "Gare Démo|Paris"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            "name": "Démo quai A",
            CONF_MONITORING_REFS: ["IDFM:900001"],
            CONF_LINES: [LINE_BUS],
            CONF_MAX_DEPARTURES: 4,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MONITORING_REFS] == [QUAY_A]
    assert result["data"][CONF_LINES] == [LINE_BUS]
    assert result["data"][CONF_STOP_LINES] == sorted([LINE_BUS, LINE_TRAM])


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_stop_by_id(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "IDFM:abc"}
    )
    assert result["errors"] == {"query": "invalid_stop_id"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "STIF:StopArea:SP:45102"}
    )
    assert result["step_id"] == "configure"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Interconnexion", CONF_MAX_DEPARTURES: 8}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MONITORING_REFS] == ["STIF:StopArea:SP:45102:"]


async def test_add_stop_search_errors(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await _start_stop_flow(hass, loaded)
    servers.set("arrets-lignes", (200, {"results": []}))
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "nowhere"}
    )
    assert result["errors"] == {"query": "no_stop_found"}
    servers.set("arrets-lignes", (503, {}))
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "nowhere"}
    )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reconfigure_stop(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    [subentry_id] = loaded.subentries
    result = await loaded.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Démo tram", CONF_LINES: [LINE_TRAM], CONF_MAX_DEPARTURES: 3},
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    subentry = loaded.subentries[subentry_id]
    assert subentry.title == "Démo tram"
    assert subentry.data[CONF_LINES] == [LINE_TRAM]
    assert subentry.data[CONF_MAX_DEPARTURES] == 3
    state = hass.states.get("sensor.demo_tram_prochain_depart") or hass.states.get(
        "sensor.gare_demo_next_departure"
    )
    assert state is not None

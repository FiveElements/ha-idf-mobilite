"""Tests of the config, options and stop subentry flows."""

from __future__ import annotations

from typing import Any

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.idf_mobilite.config_flow import StopSubentryFlow
from custom_components.idf_mobilite.const import (
    CONF_ADAPTIVE_POLLING,
    CONF_DELAY_THRESHOLD,
    CONF_LINES,
    CONF_MAX_DEPARTURES,
    CONF_MESSAGE_INTERVAL,
    CONF_MONITORING_REFS,
    CONF_QUAY_COORDS,
    CONF_SCAN_INTERVAL,
    CONF_STOP_LINES,
    CONF_WALK,
    DOMAIN,
    SUBENTRY_STOP,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr

from .conftest import (
    API_KEY,
    LINE_BUS,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    stop_monitoring,
    stop_subentry,
    visit,
)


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
    servers.set("stop-monitoring", aiohttp.ClientConnectionError())
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-key"}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    servers.overrides.clear()
    servers.calls.clear()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "new-key"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert loaded.data[CONF_API_KEY] == "new-key"
    await hass.async_block_till_done()
    # One validation call, then one reload: the boards come back from the
    # store, no quay is polled again at once.
    assert len(servers.calls_to("stop-monitoring")) == 1


async def test_reauth_after_failed_setup_reloads(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.api_key = "rotated"
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    # The same key again (PRIM had a hiccup): the entry still reloads.
    servers.api_key = API_KEY
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_API_KEY: API_KEY}
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_key_of_another_entry_refused(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    other = MockConfigEntry(domain=DOMAIN, data={CONF_API_KEY: "other-key"})
    other.add_to_hass(hass)
    result = await loaded.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "other-key"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    result = await loaded.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: " other-key "}
    )
    assert result["reason"] == "already_configured"
    assert loaded.data[CONF_API_KEY] == API_KEY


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
    servers.set("stop-monitoring", (500, {}))
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "rotated"}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    servers.overrides.clear()
    servers.calls.clear()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "rotated"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert loaded.data[CONF_API_KEY] == "rotated"
    await hass.async_block_till_done()
    # Reloaded once, not twice: validation, the boards restored from the
    # store (a second reload would have polled them).
    assert len(servers.calls_to("stop-monitoring")) == 1
    assert loaded.state is ConfigEntryState.LOADED
    # Stops survive a key change.
    assert len(loaded.subentries) == 1


async def test_reconfigure_same_key_reloads_once(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await loaded.start_reconfigure_flow(hass)
    servers.calls.clear()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert len(servers.calls_to("stop-monitoring")) == 1
    assert loaded.state is ConfigEntryState.LOADED


async def test_options(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await hass.config_entries.options.async_init(loaded.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_SCAN_INTERVAL: 120.0,
            CONF_MESSAGE_INTERVAL: 600.0,
            CONF_ADAPTIVE_POLLING: False,
            CONF_DELAY_THRESHOLD: 7.0,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert loaded.options == {
        CONF_SCAN_INTERVAL: 120,
        CONF_MESSAGE_INTERVAL: 600,
        CONF_ADAPTIVE_POLLING: False,
        CONF_DELAY_THRESHOLD: 7,
        "collection_mode": "balanced",
        "learning": True,
        "default_presence_zone": "",
    }
    assert loaded.runtime_data.departures.delay_threshold == 7
    departures = loaded.runtime_data.departures
    # The scan interval is the hot interval of the collector.
    assert departures.collector.profile.hot.total_seconds() == 120
    assert departures.update_interval.total_seconds() <= 120
    assert departures.adaptive is False
    assert loaded.runtime_data.messages.update_interval.total_seconds() == 600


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
    # Kept for the walking time, from the search row.
    assert result["data"][CONF_QUAY_COORDS] == {
        "STIF:StopArea:SP:900010:": {"latitude": 0.25, "longitude": 0.5}
    }
    # Walking on by default.
    assert result["data"][CONF_WALK] == {
        "enabled": True,
        "origin": "zone.home",
        "mode": "estimate",
        "speed": 4.5,
        "detour": 1.3,
        "margin": 2,
        "warn_before": 5,
        "alert_lines": [],
    }
    await hass.async_block_till_done()
    assert len(loaded.subentries) == 2


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_stop_quays_and_duplicate(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    # Quay A alone is already monitored.
    loaded = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(monitoring_refs=[QUAY_A])],
    )
    loaded.add_to_hass(hass)
    assert await hass.config_entries.async_setup(loaded.entry_id)
    await hass.async_block_till_done()

    async def configure(user_input: dict[str, Any]) -> dict[str, Any]:
        result = await _start_stop_flow(hass, loaded)
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"query": "Gare"}
        )
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"stop": "Gare Démo|Paris"}
        )
        assert CONF_MONITORING_REFS in result["data_schema"].schema
        return await hass.config_entries.subentries.async_configure(
            result["flow_id"], user_input
        )

    # Both quays overlap the existing stop on quay A: a duplicate.
    result = await configure(
        {"name": "Démo", CONF_LINES: [LINE_TRAM], CONF_MAX_DEPARTURES: 4}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    result = await configure(
        {
            "name": "Démo quai B",
            CONF_MONITORING_REFS: ["IDFM:900002"],
            CONF_LINES: [LINE_BUS],
            CONF_MAX_DEPARTURES: 4,
        }
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MONITORING_REFS] == [QUAY_B]
    assert result["data"][CONF_LINES] == [LINE_BUS]
    assert result["data"][CONF_STOP_LINES] == sorted([LINE_BUS, LINE_TRAM])


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_stop_by_id(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await _start_stop_flow(hass, loaded)
    for wrong in ("IDFM:abc", "STIF:StopArea:SP:typo", "stif:Line::C01742:"):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"query": wrong}
        )
        assert result["errors"] == {"query": "invalid_stop_id"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "stif:stoparea:sp:45102"}
    )
    assert result["step_id"] == "configure"
    # Nothing departs there in the fake: no line to offer, no failure.
    assert CONF_LINES not in result["data_schema"].schema
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Interconnexion", CONF_MAX_DEPARTURES: 8}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MONITORING_REFS] == ["STIF:StopArea:SP:45102:"]
    assert result["data"][CONF_STOP_LINES] == []


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_stop_by_id_discovers_lines(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    loaded = MockConfigEntry(domain=DOMAIN, data={CONF_API_KEY: API_KEY})
    loaded.add_to_hass(hass)
    assert await hass.config_entries.async_setup(loaded.entry_id)
    await hass.async_block_till_done()
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "idfm:900001"}
    )
    assert result["step_id"] == "configure"
    options = result["data_schema"].schema[CONF_LINES].config["options"]
    assert {o["value"]: o["label"] for o in options} == {
        LINE_BUS: "999",
        LINE_TRAM: "T9",
    }
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Quai", CONF_MAX_DEPARTURES: 8}
    )
    assert result["data"][CONF_MONITORING_REFS] == [QUAY_A]
    assert result["data"][CONF_STOP_LINES] == sorted([LINE_BUS, LINE_TRAM])


async def test_add_stop_by_id_survives_failures(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    servers.set("stop-monitoring", (500, {}))
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "IDFM:900003"}
    )
    assert result["step_id"] == "configure"
    assert CONF_LINES not in result["data_schema"].schema

    # Lines found, names unavailable: the ids stand in.
    servers.overrides.clear()
    servers.set("referentiel-des-lignes", (503, {}))
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "IDFM:900001"}
    )
    options = result["data_schema"].schema[CONF_LINES].config["options"]
    assert {o["label"] for o in options} <= {LINE_BUS, LINE_TRAM, "T9", "999"}


async def test_configure_without_selection_aborts(hass: HomeAssistant) -> None:
    flow = StopSubentryFlow()
    flow.hass = hass
    result = await flow.async_step_configure()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_search_drops_stops_without_valid_id(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    servers.set(
        "arrets-lignes",
        (
            200,
            {
                "results": [
                    {"stop_id": "IDFM:abc", "stop_name": "Gare Bizarre"},
                    {"stop_name": "Gare Sans Id"},
                ]
            },
        ),
    )
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "Gare"}
    )
    assert result["errors"] == {"query": "no_stop_found"}


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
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
    servers.overrides.clear()
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "Gare Démo RER"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"stop": "Gare Démo RER|Paris"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "RER", CONF_MAX_DEPARTURES: 5}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_reconfigure_stop(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    [subentry_id] = loaded.subentries
    result = await loaded.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["step_id"] == "reconfigure"
    # Lines are offered by name, not by id.
    options = result["data_schema"].schema[CONF_LINES].config["options"]
    assert [(o["value"], o["label"]) for o in options] == [
        (LINE_BUS, "999"),
        (LINE_TRAM, "T9"),
    ]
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
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, subentry_id), loaded.entry_id
    )
    assert device is not None
    assert device.name == "Démo tram"
    # The entity id stays; the board follows the new filter.
    state = hass.states.get("sensor.gare_demo_next_departure")
    assert state is not None
    assert {d["line_id"] for d in state.attributes["departures"]} == {LINE_TRAM}
    assert len(state.attributes["departures"]) == 3


async def test_reconfigure_stop_labels_without_coordinator(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    # The entry failed setup: names come from open data.
    servers.set("stop-monitoring", (503, {}))
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    [subentry_id] = entry.subentries
    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    options = result["data_schema"].schema[CONF_LINES].config["options"]
    assert {o["label"] for o in options} == {"999", "T9"}


async def _configure_by_search(
    hass: HomeAssistant, entry: MockConfigEntry
) -> dict[str, Any]:
    result = await _start_stop_flow(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "Gare Démo RER"}
    )
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"stop": "Gare Démo RER|Paris"}
    )


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_stop_walk_settings(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    result = await _configure_by_search(hass, loaded)
    walk = result["data_schema"].schema[CONF_WALK]
    assert walk.options == {"collapsed": True}
    base = {"name": "RER", CONF_MAX_DEPARTURES: 5}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**base, CONF_WALK: {"mode": "manual"}}
    )
    assert result["errors"] == {"base": "walk_minutes_required"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**base, CONF_WALK: {"origin": "zone.absente"}}
    )
    assert result["errors"] == {"base": "origin_not_found"}
    hass.states.async_set("zone.travail", "0", {"latitude": 0.1, "longitude": 0.1})
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            **base,
            CONF_WALK: {
                "origin": "zone.travail",
                "mode": "manual",
                "walk_minutes": 4.0,
                "speed": 5.0,
                "margin": 1.0,
                "warn_before": 0.0,
                "alert_lines": ["C09003"],
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_WALK] == {
        "enabled": True,
        "origin": "zone.travail",
        "mode": "manual",
        "walk_minutes": 4,
        "speed": 5.0,
        "detour": 1.3,
        "margin": 1,
        "warn_before": 0,
        "alert_lines": ["C09003"],
    }
    await hass.async_block_till_done()


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_stop_by_id_gets_coordinates(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    servers.set(
        "arrets-lignes",
        (
            200,
            {
                "results": [
                    {"stop_id": "IDFM:900003", "pointgeo": {"lat": 0.1, "lon": 0.2}}
                ]
            },
        ),
    )
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "IDFM:900003"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Quai", CONF_MAX_DEPARTURES: 8}
    )
    assert result["data"][CONF_QUAY_COORDS] == {
        "STIF:StopPoint:Q:900003:": {"latitude": 0.1, "longitude": 0.2}
    }
    [call] = servers.calls_to("arrets-lignes")
    assert call.params["where"] == 'stop_id in ("IDFM:900003")'
    await hass.async_block_till_done()


# Adding a subentry schedules a delayed write of the config entries store.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_add_empty_stop_area_by_id_offers_its_quays(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    servers.departures["STIF:StopPoint:Q:900011:"] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 4)
    )
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "STIF:StopArea:SP:900010:"}
    )
    assert result["step_id"] == "configure"
    [zone_call] = servers.calls_to("/arrets/")
    assert zone_call.params["where"] == 'zdaid="900010"'
    polled = {c.params["MonitoringRef"] for c in servers.calls_to("stop-monitoring")}
    # The malicious quay id never reaches PRIM.
    assert polled >= {
        "STIF:StopArea:SP:900010:",
        "STIF:StopPoint:Q:900011:",
        "STIF:StopPoint:Q:900012:",
    }
    assert not any("Malicious" in ref or '"' in ref for ref in polled)
    options = result["data_schema"].schema[CONF_LINES].config["options"]
    assert [o["value"] for o in options] == [LINE_TRAM]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "", CONF_MAX_DEPARTURES: 8}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Only the quay with departures replaces the silent stop area.
    assert result["data"][CONF_MONITORING_REFS] == ["STIF:StopPoint:Q:900011:"]
    assert result["data"][CONF_QUAY_COORDS] == {
        "STIF:StopPoint:Q:900011:": {"latitude": 0.003, "longitude": 0.001}
    }
    assert result["title"] == "Gare Démo"
    await hass.async_block_till_done()


async def test_stop_area_quays_unavailable(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    servers.set("arrets", (503, {}))
    result = await _start_stop_flow(hass, loaded)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"query": "STIF:StopArea:SP:900010:"}
    )
    assert result["step_id"] == "configure"
    assert CONF_MONITORING_REFS not in result["data_schema"].schema


async def test_reconfigure_walk_and_backfill(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(**{CONF_QUAY_COORDS: {}})],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    servers.set(
        "arrets-lignes",
        (
            200,
            {
                "results": [
                    {"stop_id": "IDFM:900001", "stop_lat": "0.004", "stop_lon": "0.002"}
                ]
            },
        ),
    )
    [subentry_id] = entry.subentries
    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    alert = result["data_schema"].schema[CONF_WALK].schema.schema
    assert "alert_lines" in alert
    base = {"name": "Gare Démo", CONF_MAX_DEPARTURES: 10}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**base, CONF_WALK: {"mode": "manual"}}
    )
    assert result["errors"] == {"base": "walk_minutes_required"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {**base, CONF_WALK: {"mode": "estimate", "warn_before": 10.0}},
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    subentry = entry.subentries[subentry_id]
    assert subentry.data[CONF_WALK]["warn_before"] == 10
    assert subentry.data[CONF_QUAY_COORDS] == {
        QUAY_A: {"latitude": 0.004, "longitude": 0.002}
    }
    # The form shows the stored walk again.
    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM

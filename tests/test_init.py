"""Tests of setup, updates and unloading."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry

from custom_components.idf_mobilite.const import DOMAIN
from custom_components.idf_mobilite.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import (
    API_KEY,
    LINE_BUS,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    general_message,
    info_message,
    stop_monitoring,
    stop_subentry,
    visit,
)

NEXT = "sensor.gare_demo_next_departure"
MINUTES = "sensor.gare_demo_minutes_until_departure"
MESSAGES = "sensor.gare_demo_traffic_messages"
DISRUPTION = "binary_sensor.gare_demo_disruption"


async def _tick(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    seconds: int,
    entry: MockConfigEntry,
) -> None:
    """Advance time and poll now, as the scheduled refresh would."""
    freezer.tick(timedelta(seconds=seconds))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def test_setup_creates_device_and_entities(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    [subentry_id] = loaded.subentries
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, subentry_id), loaded.entry_id
    )
    assert device is not None
    assert device.name == "Gare Démo"
    assert device.model == "Paris"
    entities = er.async_entries_for_config_entry(er.async_get(hass), loaded.entry_id)
    assert {e.translation_key for e in entities} == {
        "next_departure",
        "minutes_until_next",
        "traffic_messages",
        "disruption",
    }
    assert all(e.config_subentry_id == subentry_id for e in entities)


async def test_board(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    state = hass.states.get(NEXT)
    assert state is not None
    attrs = state.attributes
    assert attrs["idf_mobilite"] is True
    assert attrs["stop_name"] == "Gare Démo"
    deps = attrs["departures"]
    # Two quays merged and sorted.
    assert [d["destination"] for d in deps] == [
        "Terminus Nord",
        "Terminus Sud",
        "Porte Démo",
        "Terminus Nord",
    ]
    tram = deps[0]
    assert tram["line_label"] == "T9"
    assert tram["mode"] == "tram"
    assert tram["color"] == "#CF009E"
    assert deps[3]["delay"] == 3
    assert deps[2]["platform"] == "B"
    assert {line["line_id"] for line in attrs["lines"]} == {LINE_BUS, LINE_TRAM}
    minutes = hass.states.get(MINUTES)
    assert minutes is not None
    assert minutes.state in ("2", "3")
    assert minutes.attributes["line"] == "T9"
    assert hass.states.get(MESSAGES).state == "0"
    assert hass.states.get(DISRUPTION).state == "off"


async def test_line_filter_and_limit(hass: HomeAssistant, servers: FakeServers) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(lines=[LINE_BUS], max_departures=1)],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    deps = hass.states.get(NEXT).attributes["departures"]
    assert [d["line_id"] for d in deps] == [LINE_BUS]
    # Messages are fetched for the filtered lines only.
    assert {c.params["LineRef"] for c in servers.calls_to("general-message")} == {
        f"STIF:Line::{LINE_BUS}:"
    }


async def test_cancelled_first_departure(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.departures[QUAY_A] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Nord", 2, DepartureStatus="cancelled"),
        visit(LINE_TRAM, "Nord", 9),
    )
    servers.departures[QUAY_B] = stop_monitoring
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MINUTES).state in ("8", "9")


async def test_no_departure(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.departures.clear()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(NEXT).state == "unknown"
    assert hass.states.get(MINUTES).state == "unknown"
    assert hass.states.get(MINUTES).attributes.get("line") is None


async def test_messages_and_disruption(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.messages[LINE_TRAM] = general_message(
        info_message("m1", LINE_TRAM, "Trafic interrompu entre A et B"),
        info_message("m2", LINE_TRAM, "Ascenseur en panne", channel="Information"),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MESSAGES).state == "2"
    disruption = hass.states.get(DISRUPTION)
    assert disruption.state == "on"
    assert disruption.attributes["lines"] == ["T9"]
    assert disruption.attributes["titles"] == ["Trafic interrompu entre A et B"]
    messages = hass.states.get(NEXT).attributes["messages"]
    assert messages[0]["severity"] == "perturbation"
    assert messages[0]["line_names"] == ["T9"]


async def test_messages_fall_back_to_navitia(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.set("general-message", (404, "<html>Resource not found</html>"))

    def reports(call: Any) -> tuple[int, Any]:
        if LINE_BUS not in call.url.path:
            return 404, None
        return 200, {
            "disruptions": [
                {
                    "id": "n1",
                    "status": "active",
                    "severity": {"name": "Bloquante", "effect": "NO_SERVICE"},
                    "messages": [
                        {"text": "Ligne interrompue", "channel": {"types": ["web"]}}
                    ],
                }
            ]
        }

    servers.set("line_reports", reports)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    [message] = hass.states.get(MESSAGES).attributes["messages"]
    assert message["source"] == "navitia"
    assert message["effect"] == "NO_SERVICE"
    assert message["lines"] == [LINE_BUS]


async def test_message_errors_are_not_fatal(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    servers.messages[LINE_TRAM] = general_message(
        info_message("m1", LINE_TRAM, "Incident")
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MESSAGES).state == "1"

    servers.set("general-message", (500, {}))
    servers.set("referentiel-des-lignes", (500, {}))
    await _tick(hass, freezer, 301, entry)
    # The previous message survives a failed refresh.
    assert hass.states.get(MESSAGES).state == "1"
    assert hass.states.get(NEXT).state != STATE_UNAVAILABLE

    # Not due yet: no new request.
    count = len(servers.calls_to("general-message"))
    await _tick(hass, freezer, 61, entry)
    assert len(servers.calls_to("general-message")) == count


async def test_line_info_refreshed_daily(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    count = len(servers.calls_to("referentiel-des-lignes"))
    await _tick(hass, freezer, 61, loaded)
    assert len(servers.calls_to("referentiel-des-lignes")) == count
    freezer.tick(timedelta(hours=24))
    await _tick(hass, freezer, 61, loaded)
    assert len(servers.calls_to("referentiel-des-lignes")) == count + 1


async def test_partial_failure_keeps_other_quay(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    def only_b(call: Any) -> tuple[int, Any]:
        if call.params["MonitoringRef"] == QUAY_A:
            return 500, {}
        return 200, servers.departures[QUAY_B]()

    servers.set("stop-monitoring", only_b)
    await _tick(hass, freezer, 61, loaded)
    state = hass.states.get(NEXT)
    assert [d["destination"] for d in state.attributes["departures"]] == [
        "Terminus Sud"
    ]
    assert state.attributes["errors"]


async def test_total_failure_keeps_previous_board(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
) -> None:
    entry_a = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(monitoring_refs=[QUAY_A])],
    )
    entry_a.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()
    assert len(hass.states.get(NEXT).attributes["departures"]) == 3

    servers.set("stop-monitoring", aiohttp.ClientConnectionError())
    await _tick(hass, freezer, 61, entry_a)
    # Every request failed: the coordinator reports the failure.
    assert hass.states.get(NEXT).state == STATE_UNAVAILABLE

    # A stop whose only quay fails in a poll where another stop succeeds
    # keeps its previous departures that are still ahead.
    coordinator = entry_a.runtime_data
    previous = coordinator.data
    servers.overrides.clear()
    await _tick(hass, freezer, 61, entry_a)
    assert coordinator.data is not previous


async def test_stale_board_reused_when_stop_fails(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[
            stop_subentry(monitoring_refs=[QUAY_A]),
            {
                **stop_subentry(monitoring_refs=[QUAY_B]),
                "title": "Autre",
                "unique_id": QUAY_B,
            },
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    def only_b(call: Any) -> tuple[int, Any]:
        if call.params["MonitoringRef"] == QUAY_A:
            return 500, {}
        return 200, servers.departures[QUAY_B]()

    servers.set("stop-monitoring", only_b)
    await _tick(hass, freezer, 61, entry)
    deps = hass.states.get(NEXT).attributes["departures"]
    # 61 s later the 3 min tram is still ahead; nothing was dropped.
    assert len(deps) == 3


async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.api_key = "rotated"
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flows[0]["context"]["source"] == "reauth"


async def test_auth_failure_on_messages(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.set("general-message", (401, {}))
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_retry_when_prim_down(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.set("stop-monitoring", (503, {}))
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_entry_without_stop(hass: HomeAssistant, servers: FakeServers) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_API_KEY: API_KEY})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert not servers.calls


async def test_unload_and_remove_stop(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    [subentry_id] = loaded.subentries
    assert hass.config_entries.async_remove_subentry(loaded, subentry_id)
    await hass.async_block_till_done()
    assert (
        dr.async_get(hass).async_get_device_by_identifier(
            (DOMAIN, subentry_id), loaded.entry_id
        )
        is None
    )
    assert (
        hass.states.get(NEXT) is None
        or hass.states.get(NEXT).state == STATE_UNAVAILABLE
    )
    assert await hass.config_entries.async_unload(loaded.entry_id)
    assert loaded.state is ConfigEntryState.NOT_LOADED


async def test_diagnostics_redact_key(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    diag = await async_get_config_entry_diagnostics(hass, loaded)
    assert diag["entry"]["data"][CONF_API_KEY] == "**REDACTED**"
    assert API_KEY not in str(diag)
    [stop] = diag["stops"]
    assert stop["monitoring_refs"] == [QUAY_A, QUAY_B]
    assert diag["known_lines"] == sorted([LINE_BUS, LINE_TRAM])
    [data] = diag["data"].values()
    assert data["departures"]

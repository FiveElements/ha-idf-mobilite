"""Tests of setup, updates and unloading."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.idf_mobilite.const import DOMAIN
from custom_components.idf_mobilite.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.idf_mobilite.sensor import NextDepartureSensor
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import (
    API_KEY,
    LINE_BUS,
    LINE_RER,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    bulk,
    bulk_disruption,
    bulk_line,
    bulk_period,
    line_disruption,
    stop_monitoring,
    stop_subentry,
    visit,
)

NEXT = "sensor.gare_demo_next_departure"
MINUTES = "sensor.gare_demo_minutes_until_departure"
MESSAGES = "sensor.gare_demo_traffic_messages"
DISRUPTION = "binary_sensor.gare_demo_disruption"
TRAFFIC = "sensor.gare_demo_traffic_status"


async def _tick(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    seconds: int,
    entry: MockConfigEntry,
) -> None:
    """Advance time and poll now, as the scheduled refresh would."""
    freezer.tick(timedelta(seconds=seconds))
    await entry.runtime_data.messages.async_refresh()
    await entry.runtime_data.departures.async_refresh()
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
    stop_entities = [e for e in entities if e.config_subentry_id == subentry_id]
    assert {e.translation_key for e in stop_entities} == {
        "next_departure",
        "minutes_until_next",
        "next_delay",
        "next_status",
        "traffic_status",
        "traffic_messages",
        "last_update",
        "disruption",
        "events",
        "polling",
        # Walking is on by default, for stops added before it existed too.
        "walk_distance",
        "walk_time",
        "next_reachable_departure",
        "leave_at",
        "leave_in",
        "time_to_leave",
        # Smart collection.
        "collection_level",
        "poll_interval",
    }
    # The quota sensors belong to the entry (the API key), not to a stop.
    assert {e.translation_key for e in entities if e.config_subentry_id is None} == {
        "quota_stop_monitoring",
        "quota_navitia",
        "quota_disruptions_bulk",
        "requests_today",
        "requests_saved_today",
        # Situational sync.
        "sync_mode",
        "sync_duration",
        "sync_activate",
        "sync_until",
    }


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
    # Messages are kept for the filtered lines only.
    assert [line["line_id"] for line in hass.states.get(NEXT).attributes["lines"]] == [
        LINE_BUS
    ]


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
    servers.feed = bulk(
        disruptions=[
            bulk_disruption(
                "d1",
                severity="BLOQUANTE",
                title="Trafic interrompu",
                message="<p>Trafic interrompu entre Gare Démo et Porte Démo.</p>",
            ),
            bulk_disruption(
                "d2",
                severity="INFORMATION",
                cause="INFORMATION",
                title="Ascenseur en panne",
                message="Ascenseur hors service à Gare Démo.",
            ),
        ],
        lines=[bulk_line(LINE_TRAM, ("line", f"line:IDFM:{LINE_TRAM}", ["d1", "d2"]))],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MESSAGES).state == "2"
    disruption = hass.states.get(DISRUPTION)
    assert disruption.state == "on"
    assert disruption.attributes["lines"] == ["T9"]
    assert disruption.attributes["titles"] == ["Trafic interrompu"]
    assert disruption.attributes["categories"] == ["interrupted"]
    messages = hass.states.get(NEXT).attributes["messages"]
    assert messages[0]["severity"] == "perturbation"
    assert messages[0]["effect"] == "NO_SERVICE"
    assert messages[0]["source"] == "bulk"
    assert messages[0]["line_names"] == ["T9"]
    assert messages[1]["category"] == "equipment"
    assert hass.states.get(TRAFFIC).state == "stop"
    assert hass.states.get(TRAFFIC).attributes["lines"] == {"999": "ok", "T9": "stop"}
    # One request for the whole network, none per line.
    assert len(servers.calls_to("disruptions_bulk")) == 1
    assert not servers.calls_to("general-message")
    assert not servers.calls_to("line_reports")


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
    await _tick(hass, freezer, 300, loaded)
    state = hass.states.get(NEXT)
    # Quay A keeps its departures still ahead (the 3 min tram has left);
    # quay B is fresh.
    assert [d["destination"] for d in state.attributes["departures"]] == [
        "Porte Démo",
        "Terminus Sud",
        "Terminus Nord",
    ]
    [error] = state.attributes["errors"]
    assert error.startswith(QUAY_A)
    assert "HTTP 500" in error


async def test_total_failure_keeps_previous_board(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
    caplog: Any,
) -> None:
    entry_a = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(monitoring_refs=[QUAY_A])],
    )
    entry_a.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry_a.entry_id)
    await hass.async_block_till_done()
    first = hass.states.get(NEXT).attributes
    assert len(first["departures"]) == 3

    servers.set("stop-monitoring", aiohttp.ClientConnectionError())
    await _tick(hass, freezer, 300, entry_a)
    # The only quay failed: the board stays, minus what has left.
    state = hass.states.get(NEXT)
    assert state.state != STATE_UNAVAILABLE
    assert [d["destination"] for d in state.attributes["departures"]] == [
        "Porte Démo",
        "Terminus Nord",
    ]
    assert state.attributes["errors"] == [
        f"{QUAY_A}: stop-monitoring: ClientConnectionError"
    ]
    # last_update is the time of the answer shown, not of the failed poll.
    assert state.attributes["last_update"] == first["last_update"]
    assert "Departures of STIF:StopPoint:Q:900001: unavailable" in caplog.text

    # Past the age limit there is nothing honest left to show.
    await _tick(hass, freezer, 27 * 60, entry_a)
    assert hass.states.get(NEXT).state == STATE_UNAVAILABLE

    servers.overrides.clear()
    await _tick(hass, freezer, 61, entry_a)
    state = hass.states.get(NEXT)
    assert state.state != STATE_UNAVAILABLE
    assert state.attributes["errors"] == []
    assert "available again" in caplog.text


async def test_unexpected_error_is_logged(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: Any,
) -> None:
    with patch.object(
        loaded.runtime_data.departures.client,
        "stop_monitoring",
        side_effect=RuntimeError(),
    ):
        await _tick(hass, freezer, 61, loaded)
    state = hass.states.get(NEXT)
    assert state.state != STATE_UNAVAILABLE
    assert f"{QUAY_A}: RuntimeError" in state.attributes["errors"]
    assert "Unexpected error polling" in caplog.text


async def test_rate_limit_pauses_polling(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    # The daily quota of stop-monitoring is spent: that family waits.
    servers.set(
        "stop-monitoring",
        (429, {}, {"x-ratelimit-remaining-day": "0"}),
    )
    await _tick(hass, freezer, 61, loaded)
    assert hass.states.get(NEXT).state != STATE_UNAVAILABLE
    servers.overrides.clear()
    count = len(servers.calls_to("stop-monitoring"))
    # Within the block, not a single request.
    await _tick(hass, freezer, 61, loaded)
    assert len(servers.calls_to("stop-monitoring")) == count
    assert "429" in hass.states.get(NEXT).attributes["errors"][0]
    await _tick(hass, freezer, 15 * 60, loaded)
    assert len(servers.calls_to("stop-monitoring")) > count
    assert hass.states.get(NEXT).attributes["errors"] == []


async def test_new_line_fetches_only_its_reference_data(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    servers.departures[QUAY_B] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Terminus Sud", 5), visit(LINE_RER, "Terminus Est", 7)
    )
    servers.calls.clear()
    await _tick(hass, freezer, 61, loaded)
    [ref_call] = servers.calls_to("referentiel-des-lignes")
    assert ref_call.params["where"] == f'id_line in ("{LINE_RER}")'
    lines = {line["line_id"] for line in hass.states.get(NEXT).attributes["lines"]}
    assert LINE_RER in lines


async def test_stop_without_lines_follows_seen_lines(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    # A stop entered by id has no line list.
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(stop_lines=[])],
    )
    servers.feed = line_disruption(LINE_BUS, title="Bus dévié")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.departures.message_lines() == {LINE_BUS, LINE_TRAM}
    assert hass.states.get(MESSAGES).state == "1"


async def test_expired_messages_dropped_without_request(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    servers.feed = line_disruption(periods=[bulk_period(-5, 3)])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MESSAGES).state == "1"
    # The minute tick re-renders from the cache: the period is over.
    freezer.tick(timedelta(minutes=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(MESSAGES).state == "0"
    assert hass.states.get(DISRUPTION).state == "off"
    assert len(servers.calls_to("disruptions_bulk")) == 1


async def test_unknown_line_asked_once(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    servers.departures[QUAY_B] = lambda: stop_monitoring(
        visit("C09999", "Nulle part", 5)
    )
    servers.calls.clear()
    await _tick(hass, freezer, 61, loaded)
    assert len(servers.calls_to("referentiel-des-lignes")) == 1
    await _tick(hass, freezer, 61, loaded)
    await _tick(hass, freezer, 61, loaded)
    assert len(servers.calls_to("referentiel-des-lignes")) == 1
    # The daily refresh asks again.
    await _tick(hass, freezer, 24 * 3600, loaded)
    assert len(servers.calls_to("referentiel-des-lignes")) == 2


async def test_opendata_failure_retried_later(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    servers.set("referentiel-des-lignes", (503, {}))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(NEXT).attributes["departures"][0]["color"] == "#6E6E6E"
    assert len(servers.calls_to("referentiel-des-lignes")) == 1
    await _tick(hass, freezer, 61, entry)
    assert len(servers.calls_to("referentiel-des-lignes")) == 1
    del servers.overrides["referentiel-des-lignes"]
    await _tick(hass, freezer, 15 * 60, entry)
    assert len(servers.calls_to("referentiel-des-lignes")) == 2
    assert hass.states.get(NEXT).attributes["departures"][0]["color"] == "#CF009E"


def test_last_update_is_not_recorded() -> None:
    assert "last_update" in NextDepartureSensor._unrecorded_attributes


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
    # No stop, no line: not even the traffic feed is asked.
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
    assert not [
        e
        for e in er.async_entries_for_config_entry(er.async_get(hass), loaded.entry_id)
        if e.config_subentry_id == subentry_id
    ]
    assert hass.states.get(NEXT) is None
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

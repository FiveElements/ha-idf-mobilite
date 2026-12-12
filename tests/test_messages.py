"""Tests of the traffic messages: the shared network feed and its fallback."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry

from custom_components.idf_mobilite.const import DOMAIN
from custom_components.idf_mobilite.feed import DATA_FEED
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import (
    API_KEY,
    LINE_BUS,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    bulk,
    bulk_disruption,
    bulk_line,
    line_disruption,
    stop_monitoring,
    stop_subentry,
    visit,
)

NEXT = "sensor.gare_demo_next_departure"
MESSAGES = "sensor.gare_demo_traffic_messages"
DISRUPTION = "binary_sensor.gare_demo_disruption"
TRAFFIC = "sensor.gare_demo_traffic_status"
OTHER_KEY = "other-key"


async def _messages(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    seconds: float,
    *entries: MockConfigEntry,
) -> None:
    """Advance time and refresh the messages of some entries."""
    freezer.tick(timedelta(seconds=seconds))
    for entry in entries:
        await entry.runtime_data.messages.async_refresh()
    await hass.async_block_till_done()


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _entry(key: str, refs: list[str], title: str = "Gare Démo") -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: key},
        subentries_data=[
            {
                **stop_subentry(monitoring_refs=refs),
                "title": title,
                "unique_id": ",".join(refs),
            }
        ],
    )


async def test_one_feed_request_per_interval(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    assert len(servers.calls_to("disruptions_bulk")) == 1
    await _messages(hass, freezer, 120, loaded)
    assert len(servers.calls_to("disruptions_bulk")) == 1
    await _messages(hass, freezer, 200, loaded)
    assert len(servers.calls_to("disruptions_bulk")) == 2
    # general-message answers 404 for every line: never asked any more.
    assert not servers.calls_to("general-message")
    assert not servers.calls_to("line_reports")


async def test_two_entries_share_the_feed(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    servers.other_keys.add(OTHER_KEY)
    entry_a = _entry(API_KEY, [QUAY_A])
    entry_b = _entry(OTHER_KEY, [QUAY_B], "Autre")
    await _setup(hass, entry_a)
    await _setup(hass, entry_b)
    assert len(servers.calls_to("disruptions_bulk")) == 1
    await _messages(hass, freezer, 301, entry_a, entry_b)
    assert len(servers.calls_to("disruptions_bulk")) == 2

    assert await hass.config_entries.async_unload(entry_a.entry_id)
    assert DATA_FEED in hass.data
    assert await hass.config_entries.async_unload(entry_b.entry_id)
    assert DATA_FEED not in hass.data


async def test_feed_failure_keeps_messages_then_falls_back(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    servers.feed = line_disruption(LINE_TRAM, periods=[])
    await _setup(hass, entry)
    assert hass.states.get(MESSAGES).state == "1"

    servers.set("disruptions_bulk", (500, {}))
    await _messages(hass, freezer, 301, entry)
    # Still recent: the last feed is kept, and the error is told.
    assert hass.states.get(MESSAGES).state == "1"
    errors = hass.states.get(NEXT).attributes["errors"]
    assert "disruptions_bulk/disruptions/v2: HTTP 500" in errors
    assert not servers.calls_to("line_reports")

    # Past 30 minutes without the feed, each line asks Navitia.
    await _messages(hass, freezer, 30 * 60, entry)
    assert {
        c.url.path.split("line:IDFM:")[1][:6] for c in servers.calls_to("line_reports")
    } == {
        LINE_BUS,
        LINE_TRAM,
    }
    assert hass.states.get(MESSAGES).state == "0"

    # Back: the feed wins again, Navitia is left alone.
    servers.overrides.clear()
    count = len(servers.calls_to("line_reports"))
    await _messages(hass, freezer, 301, entry)
    assert hass.states.get(MESSAGES).state == "1"
    assert hass.states.get(NEXT).attributes["errors"] == []
    await _messages(hass, freezer, 301, entry)
    assert len(servers.calls_to("line_reports")) == count


async def test_no_navitia_burst_after_restart(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    # The feed is down when Home Assistant starts: no line falls back at
    # once, so a restart never sends one Navitia request per line.
    servers.set("disruptions_bulk", (503, {}))
    await _setup(hass, entry)
    assert not servers.calls_to("line_reports")
    await _messages(hass, freezer, 10 * 60, entry)
    assert not servers.calls_to("line_reports")
    assert len(servers.calls_to("disruptions_bulk")) == 2
    await _messages(hass, freezer, 21 * 60, entry)
    assert len(servers.calls_to("line_reports")) == 2
    # Each line keeps its own interval.
    await _messages(hass, freezer, 61, entry)
    assert len(servers.calls_to("line_reports")) == 2


async def test_feed_rate_limit_does_not_stop_departures(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    servers.set("disruptions_bulk", (429, {}, {"x-ratelimit-remaining-day": "0"}))
    await _setup(hass, entry)
    assert hass.states.get(NEXT).state != STATE_UNAVAILABLE
    servers.overrides.clear()
    count = len(servers.calls_to("stop-monitoring"))
    freezer.tick(timedelta(seconds=61))
    await entry.runtime_data.departures.async_refresh()
    await entry.runtime_data.messages.async_refresh()
    await hass.async_block_till_done()
    # The departures go on; the feed waits for its own block to end.
    assert len(servers.calls_to("stop-monitoring")) == count + 2
    assert len(servers.calls_to("disruptions_bulk")) == 1
    await _messages(hass, freezer, 15 * 60, entry)
    assert len(servers.calls_to("disruptions_bulk")) == 2


async def test_refused_feed_uses_another_key(
    hass: HomeAssistant, servers: FakeServers, freezer: FrozenDateTimeFactory
) -> None:
    servers.other_keys.add(OTHER_KEY)

    def feed(call: Any) -> tuple[int, Any]:
        if call.headers["apikey"] == API_KEY:
            return 403, {}
        return 200, line_disruption(LINE_TRAM, periods=[])

    servers.set("disruptions_bulk", feed)
    entry_a = _entry(API_KEY, [QUAY_A])
    entry_b = _entry(OTHER_KEY, [QUAY_B], "Autre")
    await _setup(hass, entry_a)
    await _setup(hass, entry_b)
    await _messages(hass, freezer, 121, entry_a, entry_b)
    assert [c.headers["apikey"] for c in servers.calls_to("disruptions_bulk")] == [
        API_KEY,
        OTHER_KEY,
    ]
    assert hass.states.get(MESSAGES).state == "1"
    # A refused feed never asks for a new key.
    assert entry_a.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_refused_feed_falls_back_on_navitia(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.set("disruptions_bulk", (403, {}))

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
    await _setup(hass, entry)
    [message] = hass.states.get(MESSAGES).attributes["messages"]
    assert message["source"] == "navitia"
    assert message["effect"] == "NO_SERVICE"
    assert message["category"] == "interrupted"
    assert message["lines"] == [LINE_BUS]
    assert hass.states.get(TRAFFIC).state == "stop"


async def test_auth_failure_on_navitia_fallback(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.set("disruptions_bulk", (403, {}))
    servers.set("line_reports", (403, {}))
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    errors = hass.states.get(NEXT).attributes["errors"]
    assert any(e.startswith(f"{LINE_BUS}: v2/navitia") for e in errors)
    assert any("disruptions_bulk" in e and "HTTP 403" in e for e in errors)


async def test_stop_point_disruption_only_for_its_stop(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.feed = bulk(
        disruptions=[
            bulk_disruption("far", severity="BLOQUANTE", cause="TRAVAUX"),
            bulk_disruption(
                "here",
                severity="BLOQUANTE",
                cause="TRAVAUX",
                title="Arrêt déplacé",
                message="Arrêt Gare Démo déplacé.",
            ),
        ],
        lines=[
            bulk_line(
                LINE_TRAM,
                ("stop_point", "stop_point:IDFM:900099", ["far"]),
                ("stop_point", "stop_point:IDFM:900001", ["here"]),
            )
        ],
    )
    await _setup(hass, entry)
    [message] = hass.states.get(MESSAGES).attributes["messages"]
    assert message["id"] == "here"
    assert message["category"] == "stop_closed"
    disruption = hass.states.get(DISRUPTION)
    assert disruption.state == "on"
    assert disruption.attributes["categories"] == ["stop_closed"]
    assert hass.states.get(TRAFFIC).state == "warn"


async def test_far_stop_closure_does_not_disrupt(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.feed = bulk(
        disruptions=[bulk_disruption("far", severity="BLOQUANTE")],
        lines=[bulk_line(LINE_TRAM, ("stop_point", "stop_point:IDFM:900099", ["far"]))],
    )
    await _setup(hass, entry)
    assert hass.states.get(MESSAGES).state == "0"
    assert hass.states.get(DISRUPTION).state == "off"
    assert hass.states.get(TRAFFIC).state == "ok"


async def test_unknown_line_named_by_the_feed(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.departures[QUAY_B] = lambda: stop_monitoring(
        visit("C09999", "Nulle part", 5)
    )
    servers.feed = bulk(
        disruptions=[bulk_disruption("d1")],
        lines=[
            {
                **bulk_line("C09999", ("line", "line:IDFM:C09999", ["d1"])),
                "shortName": "Z9",
                "mode": "Metro",
            }
        ],
    )
    await _setup(hass, entry)
    lines = {
        line["line_id"]: line for line in hass.states.get(NEXT).attributes["lines"]
    }
    assert lines["C09999"]["line_label"] == "Z9"
    assert lines["C09999"]["mode"] == "metro"
    assert lines["C09999"]["traffic_status"] == "warn"


async def test_update_entity_refreshes_messages(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    runtime = loaded.runtime_data
    with (
        patch.object(runtime.messages, "async_request_refresh") as messages,
        patch.object(runtime.departures, "async_request_refresh") as departures,
    ):
        await hass.services.async_call(
            "homeassistant",
            "update_entity",
            {"entity_id": [MESSAGES, DISRUPTION, TRAFFIC]},
            blocking=True,
        )
    # Each traffic entity refreshes the messages; the departures are left
    # alone.
    assert messages.call_count == 3
    departures.assert_not_called()

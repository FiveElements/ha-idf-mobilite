"""The attributes of next_departure against the published JSON Schema."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import (
    LINE_BUS,
    LINE_RER,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    line_disruption,
    stop_monitoring,
    visit,
)

SCHEMA = json.loads(
    (
        Path(__file__).resolve().parent.parent
        / "docs"
        / "contract"
        / "next_departure.v1.json"
    ).read_text(encoding="utf-8")
)
NEXT = "sensor.gare_demo_next_departure"

# What v0.1 published: the cards read these. Never remove one.
V01_TOP = {
    "idf_mobilite",
    "stop_name",
    "commune",
    "monitoring_refs",
    "departures",
    "messages",
    "lines",
    "last_update",
    "errors",
}
V01_DEPARTURE = {
    "line_id",
    "line_ref",
    "destination",
    "direction",
    "expected",
    "aimed",
    "delay",
    "status",
    "realtime",
    "platform",
    "at_stop",
    "mission",
    "train_number",
    "stop_ref",
    "line_name",
    "line_label",
    "mode",
    "network",
    "operator",
    "color",
    "text_color",
}
V01_MESSAGE = {
    "id",
    "channel",
    "severity",
    "title",
    "text",
    "lines",
    "line_names",
    "valid_until",
    "effect",
    "source",
}
V01_LINE = {
    "line_id",
    "line_name",
    "line_label",
    "mode",
    "network",
    "operator",
    "color",
    "text_color",
}


def _validator() -> Draft202012Validator:
    return Draft202012Validator(
        SCHEMA, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


async def _attributes(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> dict[str, Any]:
    servers.departures[QUAY_A] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 3),
        visit(LINE_BUS, "Porte Démo", 6, DepartureStatus="cancelled"),
        visit(
            LINE_RER,
            "Terminus Est",
            12,
            aimed_in=8,
            DepartureStatus="onTime",
            DepartureBoardingActivity="boarding",
        ),
    )
    servers.feed = line_disruption(LINE_RER, severity="BLOQUANTE")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # What a client gets over the websocket: JSON.
    return json.loads(json.dumps(dict(hass.states.get(NEXT).attributes)))


def test_schema_is_valid() -> None:
    Draft202012Validator.check_schema(SCHEMA)


def test_schema_examples_validate() -> None:
    for example in SCHEMA["examples"]:
        _validator().validate(example)


async def test_attributes_match_schema(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    attrs = await _attributes(hass, servers, entry)
    _validator().validate(attrs)
    assert attrs["contract_version"] == 1
    assert attrs["traffic_status"] == "stop"
    statuses = {dep["line_id"]: dep for dep in attrs["departures"]}
    assert statuses[LINE_BUS]["running"] is False
    assert statuses[LINE_TRAM]["running"] is True
    assert statuses[LINE_RER]["status"] == "delayed"
    assert statuses[LINE_RER]["siri_status"] == "onTime"
    assert {line["line_id"]: line["traffic_status"] for line in attrs["lines"]}[
        LINE_RER
    ] == "stop"


async def test_smart_collection_keys(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    """Keys added by smart collection: present, described, not required."""
    attrs = await _attributes(hass, servers, entry)
    added = {"interest", "interest_reason", "poll_interval", "freshness", "data_age"}
    assert set(attrs) >= added
    assert added <= set(SCHEMA["properties"])
    assert not added & set(SCHEMA["required"])
    assert attrs["interest"] == "hot"
    assert attrs["interest_reason"] == "default"
    assert attrs["freshness"] == "fresh"
    assert attrs["data_age"] == 0
    assert attrs["poll_interval"] == 60
    assert all(dep["observed_at"] for dep in attrs["departures"])
    assert "observed_at" not in SCHEMA["$defs"]["departure"]["required"]


async def test_sync_keys(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    """Keys added by the situational sync: always present, not required."""
    attrs = await _attributes(hass, servers, entry)
    added = {"sync_mode", "sync_until"}
    assert added <= set(SCHEMA["properties"])
    assert not added & set(SCHEMA["required"])
    assert attrs["sync_mode"] == "on"
    assert attrs["sync_until"] is None
    until = dt_util.utcnow() + timedelta(hours=1)
    await entry.runtime_data.sync.async_set("timed", until, extend=False)
    await hass.async_block_till_done()
    attrs = json.loads(json.dumps(dict(hass.states.get(NEXT).attributes)))
    _validator().validate(attrs)
    assert attrs["sync_mode"] == "timed"
    assert datetime.fromisoformat(attrs["sync_until"]) == until
    await entry.runtime_data.sync.async_set("off")
    await hass.async_block_till_done()
    attrs = json.loads(json.dumps(dict(hass.states.get(NEXT).attributes)))
    _validator().validate(attrs)
    assert attrs["sync_mode"] == "off"
    assert attrs["sync_until"] is None


async def test_v01_keys_never_removed(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    attrs = await _attributes(hass, servers, entry)
    assert set(attrs) >= V01_TOP
    assert attrs["departures"]
    assert attrs["messages"]
    for departure in attrs["departures"]:
        assert set(departure) >= V01_DEPARTURE
    for message in attrs["messages"]:
        assert set(message) >= V01_MESSAGE
    for line in attrs["lines"]:
        assert set(line) >= V01_LINE
    # The schema requires the same keys.
    assert set(SCHEMA["required"]) >= V01_TOP
    assert set(SCHEMA["$defs"]["departure"]["required"]) == V01_DEPARTURE
    assert set(SCHEMA["$defs"]["message"]["required"]) == V01_MESSAGE
    assert set(SCHEMA["$defs"]["line"]["required"]) == V01_LINE


async def test_running_flag_no_boarding(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    servers.departures[QUAY_A] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 2, DepartureBoardingActivity="noBoarding"),
        visit(LINE_TRAM, "Terminus Nord", 9),
    )
    servers.departures[QUAY_B] = stop_monitoring
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    deps = hass.states.get(NEXT).attributes["departures"]
    assert deps[0]["boarding"] is False
    assert deps[0]["running"] is False
    # The next departure is the one taking passengers.
    assert hass.states.get("sensor.gare_demo_minutes_until_departure").state in (
        "8",
        "9",
    )


async def test_v060_keys(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> None:
    """v0.6.0: system_polling added; traffic_status may be null. No removal."""
    attrs = await _attributes(hass, servers, entry)
    assert "system_polling" in SCHEMA["properties"]
    assert "system_polling" not in SCHEMA["required"]
    assert attrs["system_polling"] is True
    for status in (
        SCHEMA["properties"]["traffic_status"],
        SCHEMA["$defs"]["line"]["properties"]["traffic_status"],
    ):
        assert status["enum"] == ["ok", "info", "warn", "stop", None]
    # Same closed list as before, plus null.
    _validator().validate({**attrs, "traffic_status": None})

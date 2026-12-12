"""Tests of the event detector (events.py) and the event entity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.idf_mobilite.const import BUS_EVENT, DOMAIN
from custom_components.idf_mobilite.events import (
    EVENT_TYPES,
    EventDetector,
    departure_key,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import (
    API_KEY,
    LINE_BUS,
    LINE_TRAM,
    QUAY_A,
    QUAY_B,
    FakeServers,
    bulk,
    line_disruption,
    set_home,
    stop_monitoring,
    stop_subentry,
    visit,
)

NOW = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
EVENTS = "event.gare_demo_events"


def _dep(minutes: float, **fields: Any) -> dict[str, Any]:
    when = (NOW + timedelta(minutes=minutes)).isoformat()
    return {
        "line_id": "C09001",
        "line_label": "T9",
        "destination": "Terminus Nord",
        "aimed": when,
        "expected": when,
        "status": "onTime",
        "delay": 0,
        "realtime": True,
        "platform": None,
        "journey_ref": None,
        **fields,
    }


def _msg(identifier: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": identifier,
        "severity": "perturbation",
        "title": "Trafic perturbé",
        "text": "Trafic perturbé entre Gare Démo et Porte Démo.",
        "lines": ["C09001"],
        "line_names": ["T9"],
        "effect": None,
        "category": "disrupted",
        "valid_until": None,
        **fields,
    }


def test_first_evaluation_is_silent() -> None:
    detector = EventDetector()
    events = detector.evaluate(
        [_dep(5, status="cancelled"), _dep(8, delay=9)],
        [_msg("gm-1")],
        NOW,
        leave={**_dep(10), "leave_in": 0, "warn_before": 5},
    )
    assert events == []
    # Nothing replayed at the next evaluation either, but the leaving times
    # were not looked at: the bus to take now is still announced.
    [(kind, data)] = detector.evaluate(
        [_dep(5, status="cancelled"), _dep(8, delay=9)],
        [_msg("gm-1")],
        NOW,
        leave={**_dep(10), "leave_in": 0, "warn_before": 5},
    )
    assert kind == "time_to_leave"
    assert data["late"] is False


def test_departure_over_an_hour_late_fires_once() -> None:
    detector = EventDetector()
    late = _dep(-65, expected=(NOW + timedelta(minutes=5)).isoformat(), delay=70)
    detector.evaluate([], [], NOW)
    [(kind, _)] = detector.evaluate([late], [], NOW)
    assert kind == "departure_delayed"
    # Its timetable time is more than an hour ago: it is not forgotten while
    # it is announced, so nothing fires again.
    for minute in range(1, 5):
        assert detector.evaluate([late], [], NOW + timedelta(minutes=minute)) == []


def test_time_to_leave_owed_after_leave_soon() -> None:
    detector = EventDetector()
    target = {**_dep(12), "warn_before": 5, "leave_at": "x", "walk_time": 8}
    detector.evaluate([], [], NOW)
    [(kind, _)] = detector.evaluate([], [], NOW, leaves=[{**target, "leave_in": 3}])
    assert kind == "leave_soon"
    # Announced two minutes earlier: its leaving time went by between polls.
    [(kind, data)] = detector.evaluate(
        [], [], NOW, leaves=[{**target, "leave_in": 0, "late": True}]
    )
    assert kind == "time_to_leave"
    assert data["late"] is True
    assert data["warned"] is True
    assert data["leave_in"] == 0
    assert (
        detector.evaluate([], [], NOW, leaves=[{**target, "leave_in": 0, "late": True}])
        == []
    )
    # Never warned: a departure out of reach owes nothing.
    other = {**_dep(14, journey_ref="J2"), "warn_before": 5, "leave_at": "x"}
    assert (
        detector.evaluate([], [], NOW, leaves=[{**other, "leave_in": 0, "late": True}])
        == []
    )


def test_time_to_leave_without_warning() -> None:
    detector = EventDetector()
    target = {**_dep(12), "warn_before": 5, "leave_at": "x", "walk_time": 8}
    detector.evaluate([], [], NOW)
    # Its warning window went by between two polls: an alert set to warn
    # ahead learns from warned that nothing warned yet.
    [(kind, data)] = detector.evaluate([], [], NOW, leaves=[{**target, "leave_in": 0}])
    assert kind == "time_to_leave"
    assert data["warned"] is False
    assert data["late"] is False


def test_stale_departures_fire_nothing() -> None:
    detector = EventDetector()
    old = (NOW - timedelta(minutes=6)).isoformat()
    detector.evaluate([], [], NOW)
    assert (
        detector.evaluate(
            [_dep(5, status="cancelled", observed_at=old)],
            [],
            NOW,
            leaves=[{**_dep(9), "observed_at": old, "leave_in": 0, "warn_before": 5}],
        )
        == []
    )
    # Fresh again: what is true now fires.
    fresh = NOW.isoformat()
    [(kind, _)] = detector.evaluate(
        [_dep(5, status="cancelled", observed_at=fresh)], [], NOW
    )
    assert kind == "departure_cancelled"


def test_disruptions() -> None:
    detector = EventDetector()
    detector.evaluate([], [], NOW)
    [(kind, data)] = detector.evaluate([], [_msg("gm-1"), _msg("i", severity="x")], NOW)
    assert kind == "disruption_started"
    assert data["message_id"] == "gm-1"
    assert data["line_names"] == ["T9"]
    assert "text" not in data
    assert detector.evaluate([], [_msg("gm-1")], NOW) == []
    # Gone while the messages fail: not an end.
    assert detector.evaluate([], [], NOW, messages_failed=True) == []
    [(kind, data)] = detector.evaluate([], [], NOW)
    assert kind == "disruption_ended"
    assert set(data) == {"message_id", "lines", "line_names", "title"}
    # A message without a title gives the start of its text.
    detector.evaluate([], [_msg("gm-2", title="", text="x" * 300)], NOW)
    [(kind, data)] = detector.evaluate([], [], NOW)
    assert data["title"] == "x" * 120


def test_cancelled_once() -> None:
    detector = EventDetector()
    detector.evaluate([_dep(5, journey_ref="900001-J1")], [], NOW)
    cancelled = _dep(5, journey_ref="900001-J1", status="cancelled")
    [(kind, data)] = detector.evaluate([cancelled], [], NOW)
    assert kind == "departure_cancelled"
    assert data["journey_ref"] == "900001-J1"
    assert data["line"] == "T9"
    assert detector.evaluate([cancelled], [], NOW) == []
    # Beyond the horizon, nothing is followed.
    assert detector.evaluate([_dep(90, status="cancelled")], [], NOW) == []
    # A departure without a time is skipped.
    assert detector.evaluate([{"status": "cancelled"}], [], NOW) == []


def test_delay_steps() -> None:
    detector = EventDetector(delay_threshold=5)
    detector.evaluate([_dep(20, delay=0)], [], NOW)
    fired = []
    for delay in (3, 5, 7, 10, 4):
        dep = _dep(20, delay=delay, expected=_dep(20 + delay)["expected"])
        fired += detector.evaluate([dep], [], NOW)
    assert [data["delay"] for _, data in fired] == [5, 10]
    assert [data["previous_delay"] for _, data in fired] == [0, 5]
    assert {kind for kind, _ in fired} == {"departure_delayed"}
    # No real time, or no threshold: nothing.
    assert detector.evaluate([_dep(20, delay=30, realtime=False)], [], NOW) == []
    assert (
        EventDetector(delay_threshold=0).evaluate([_dep(20, delay=30)], [], NOW) == []
    )


def test_departure_key_stable_with_delay() -> None:
    assert departure_key(_dep(5)) == departure_key(
        _dep(5, expected=_dep(9)["expected"], delay=4)
    )
    assert departure_key(_dep(5, journey_ref="J1")) == "J1"
    assert departure_key({}) == "||"


def test_leave_events_once_per_departure() -> None:
    detector = EventDetector()
    detector.evaluate([], [], NOW)
    target = {**_dep(20), "warn_before": 5, "walk_time": 8, "leave_at": "x"}
    assert detector.evaluate([], [], NOW, leave={**target, "leave_in": 7}) == []
    [(kind, data)] = detector.evaluate([], [], NOW, leave={**target, "leave_in": 5})
    assert kind == "leave_soon"
    assert data["walk_time"] == 8
    assert data["leave_in"] == 5
    assert detector.evaluate([], [], NOW, leave={**target, "leave_in": 4}) == []
    # Delayed: same departure, no second event.
    late = {**target, "expected": _dep(23)["expected"], "delay": 3}
    assert detector.evaluate([], [], NOW, leave={**late, "leave_in": 3}) == []
    [(kind, _)] = detector.evaluate([], [], NOW, leave={**target, "leave_in": 0})
    assert kind == "time_to_leave"
    assert detector.evaluate([], [], NOW, leave={**target, "leave_in": 0}) == []
    # Unusable figures: nothing.
    assert detector.evaluate([], [], NOW, leave={**target, "leave_in": None}) == []


def test_leave_events_for_every_departure() -> None:
    detector = EventDetector()
    detector.evaluate([], [], NOW)
    first = {**_dep(15), "warn_before": 5, "leave_at": "x", "leave_in": 5}
    second = {
        **_dep(25, line_id="C09003", line_label="RER Z", journey_ref="z1"),
        "warn_before": 5,
        "leave_at": "y",
        "leave_in": 15,
    }
    [(kind, data)] = detector.evaluate([], [], NOW, leaves=[first, second])
    assert (kind, data["line_id"]) == ("leave_soon", "C09001")
    # The second departure gets its own events, though another leaves first.
    events = detector.evaluate(
        [], [], NOW, leaves=[{**first, "leave_in": 0}, {**second, "leave_in": 5}]
    )
    assert [(kind, data["line_id"]) for kind, data in events] == [
        ("time_to_leave", "C09001"),
        ("leave_soon", "C09003"),
    ]
    events = detector.evaluate([], [], NOW, leaves=[{**second, "leave_in": 0}])
    assert [(kind, data["line_id"]) for kind, data in events] == [
        ("time_to_leave", "C09003")
    ]
    assert detector.evaluate([], [], NOW, leaves=[{**second, "leave_in": 0}]) == []


def test_forget_after_an_hour() -> None:
    detector = EventDetector()
    detector.evaluate([_dep(5, status="cancelled")], [], NOW)
    assert detector.evaluate([], [], NOW + timedelta(hours=2)) == []
    # Forgotten: the same departure seen again is new.
    [(kind, _)] = detector.evaluate(
        [_dep(5, status="cancelled")], [], NOW + timedelta(minutes=1)
    )
    assert kind == "departure_cancelled"
    detector.reset()
    assert detector.evaluate([_dep(5, status="cancelled")], [], NOW) == []


async def test_event_entity(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-12-12T08:00:00+00:00")
    await set_home(hass)
    board = stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 30),
        visit(LINE_BUS, "Porte Démo", 6),
    )
    servers.departures[QUAY_A] = lambda: board
    servers.departures[QUAY_B] = stop_monitoring
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    bus = async_capture_events(hass, BUS_EVENT)
    state = hass.states.get(EVENTS)
    assert state.attributes["event_types"] == EVENT_TYPES
    [subentry_id] = entry.subentries
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, subentry_id), entry.entry_id
    )

    # The bus is cancelled; a disruption of the tram starts.
    cancelled = stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 30),
        visit(LINE_BUS, "Porte Démo", 6, DepartureStatus="cancelled"),
    )
    servers.departures[QUAY_A] = lambda: cancelled
    servers.feed = line_disruption(LINE_TRAM)
    freezer.tick(timedelta(seconds=301))
    await entry.runtime_data.messages.async_refresh()
    await entry.runtime_data.departures.async_refresh()
    await hass.async_block_till_done()
    kinds = [event.data["event_type"] for event in bus]
    assert sorted(kinds) == ["departure_cancelled", "disruption_started"]
    assert all(event.data["device_id"] == device.id for event in bus)
    assert all(event.data["entity_id"] == EVENTS for event in bus)

    # The tram's leave time is 08:20 (30 min minus 7 min 43 s of walk minus
    # 2, rounded down): leave_soon at 08:15, time_to_leave at 08:20, once.
    bus.clear()
    for _ in range(17):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    kinds = [event.data["event_type"] for event in bus]
    assert kinds == ["leave_soon", "time_to_leave"]
    leave = bus[-1].data
    assert leave["line"] == "T9"
    assert leave["walk_time"] == 8
    assert leave["leave_in"] == 0
    assert leave["departure_time"]
    state = hass.states.get(EVENTS)
    assert state.attributes["event_type"] == "time_to_leave"

    # The disruption ends.
    bus.clear()
    servers.feed = bulk()
    freezer.tick(timedelta(seconds=301))
    await entry.runtime_data.messages.async_refresh()
    await hass.async_block_till_done()
    assert [event.data["event_type"] for event in bus] == ["disruption_ended"]

    # Unloaded: no listener left.
    coordinator = entry.runtime_data.departures
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not any(coordinator._event_listeners.values())


@pytest.mark.parametrize(
    ("alert_lines", "expected"),
    [
        (
            [],
            [
                ("leave_soon", "T9"),
                ("time_to_leave", "T9"),
                ("leave_soon", "999"),
                ("time_to_leave", "999"),
            ],
        ),
        ([LINE_BUS], [("leave_soon", "999"), ("time_to_leave", "999")]),
    ],
)
async def test_leave_events_for_a_later_departure(
    hass: HomeAssistant,
    servers: FakeServers,
    freezer: FrozenDateTimeFactory,
    alert_lines: list[str],
    expected: list[tuple[str, str]],
) -> None:
    """A blueprint filtered on the bus fires though the tram leaves first."""
    freezer.move_to("2026-12-12T08:00:00+00:00")
    await set_home(hass)
    board = stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 20),
        visit(LINE_BUS, "Gare Démo", 30),
    )
    servers.departures[QUAY_A] = lambda: board
    servers.departures[QUAY_B] = stop_monitoring
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(walk={"alert_lines": alert_lines})],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    bus = async_capture_events(hass, BUS_EVENT)
    reachable = hass.states.get("sensor.gare_demo_next_reachable_departure")
    # The sensors keep their meaning: the next reachable departure.
    assert reachable.attributes["line"] == ("T9" if not alert_lines else "999")
    for _ in range(25):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    fired = [(event.data["event_type"], event.data["line"]) for event in bus]
    assert fired == expected
    assert all(event.data["destination"] for event in bus)

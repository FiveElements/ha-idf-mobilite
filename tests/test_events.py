"""Tests of the event detector (events.py) and the event entity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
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
        leave={**_dep(10), "leave_in": 3, "warn_before": 5},
    )
    assert events == []
    # Nothing replayed at the next evaluation either, but the leaving times
    # were not looked at: the bus is still announced.
    [(kind, data)] = detector.evaluate(
        [_dep(5, status="cancelled"), _dep(8, delay=9)],
        [_msg("gm-1")],
        NOW,
        leave={**_dep(10), "leave_in": 2, "warn_before": 5},
    )
    assert kind == "leave_soon"
    assert data["late"] is False


def test_first_evaluation_fires_time_to_leave_now() -> None:
    """The sync turned on during the leaving minute: the alert still goes."""
    detector = EventDetector()
    target = {**_dep(10), "leave_in": 0, "warn_before": 5}
    [(kind, data)] = detector.evaluate(
        [_dep(5, status="cancelled")], [_msg("gm-1")], NOW, leave=target
    )
    assert kind == "time_to_leave"
    assert data["warned"] is False
    # Once: the next minute finds it late, and owes nothing more.
    assert (
        detector.evaluate([], [_msg("gm-1")], NOW, leave={**target, "late": True}) == []
    )
    # A late target at the first evaluation lost its minute: nothing.
    assert EventDetector().evaluate([], [], NOW, leave={**target, "late": True}) == []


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
    aimed = _dep(5)["aimed"]
    assert departure_key(_dep(5, journey_ref="J1")) == f"J1|{aimed[:16]}"
    assert departure_key({"journey_ref": "J1"}) == "J1|"
    # Neither journey nor timetable time: no key.
    assert departure_key({}) is None
    assert departure_key({"expected": aimed}) is None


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


def _target(minutes: float, leave_in: int, **fields: Any) -> dict[str, Any]:
    return {
        **_dep(minutes, **fields),
        "leave_in": leave_in,
        "warn_before": 5,
        "walk_time": 8,
        "leave_at": "x",
    }


def test_keyless_departure_follows_its_slips() -> None:
    """No journey, no timetable time: one bus, however its time slips."""
    detector = EventDetector()
    detector.evaluate([], [], NOW)
    keyless = {"aimed": None, "stop_ref": QUAY_A}
    # First seen: remembered, nothing fired yet.
    assert detector.evaluate([], [], NOW, leaves=[_target(12, 5, **keyless)]) == []
    [(kind, data)] = detector.evaluate([], [], NOW, leaves=[_target(12, 4, **keyless)])
    assert kind == "leave_soon"
    assert data["line_name"] is None
    # Two minutes later, then back: the same bus, no second leave_soon.
    for minutes in (14, 13, 12):
        assert (
            detector.evaluate([], [], NOW, leaves=[_target(minutes, 3, **keyless)])
            == []
        )
    [(kind, _)] = detector.evaluate([], [], NOW, leaves=[_target(12, 0, **keyless)])
    assert kind == "time_to_leave"
    # Another quay, or ten minutes away: another bus, first seen.
    assert (
        detector.evaluate(
            [], [], NOW, leaves=[_target(12, 4, aimed=None, stop_ref=QUAY_B)]
        )
        == []
    )
    assert detector.evaluate([], [], NOW, leaves=[_target(22, 4, **keyless)]) == []
    # A keyless cancellation is announced once it is recognised, once.
    cancelled = _dep(30, aimed=None, stop_ref=QUAY_A, status="cancelled")
    assert detector.evaluate([cancelled], [], NOW) == []
    [(kind, _)] = detector.evaluate([cancelled], [], NOW)
    assert kind == "departure_cancelled"
    assert detector.evaluate([cancelled], [], NOW) == []


def test_loop_bus_announced_at_each_pass() -> None:
    """Same journey, two passes: two departures, as in the parser's dedupe."""
    detector = EventDetector()
    detector.evaluate([], [], NOW)
    first = _target(10, 4, journey_ref="loop-1")
    second = _target(40, 4, journey_ref="loop-1")
    [(kind, _)] = detector.evaluate([], [], NOW, leaves=[first])
    assert kind == "leave_soon"
    [(kind, data)] = detector.evaluate([], [], NOW, leaves=[second])
    assert kind == "leave_soon"
    assert data["aimed"] == second["aimed"]


def test_owed_leaves_with_the_sync_off() -> None:
    """Sync off: only the time_to_leave owed after a leave_soon, from cache."""
    detector = EventDetector()
    assert detector.owed_leaves([_target(10, 0)], NOW) == []
    detector.evaluate([], [], NOW)
    warned = _target(10, 4, journey_ref="J1")
    other = _target(20, 4, journey_ref="J2")
    detector.evaluate([], [], NOW, leaves=[warned])
    fresh = NOW.isoformat()
    # Not warned: nothing; warned, still ahead: nothing.
    assert detector.owed_leaves([{**other, "leave_in": 0}], NOW) == []
    assert detector.owed_leaves([{**warned, "leave_in": 2}], NOW) == []
    # Data too old: nothing.
    old = (NOW - timedelta(minutes=6)).isoformat()
    assert (
        detector.owed_leaves([{**warned, "leave_in": 0, "observed_at": old}], NOW) == []
    )
    [(kind, data)] = detector.owed_leaves(
        [{**warned, "leave_in": 0, "observed_at": fresh}], NOW
    )
    assert (kind, data["warned"]) == ("time_to_leave", True)
    assert detector.owed_leaves([{**warned, "leave_in": 0}], NOW) == []
    # Keyless: matched like any evaluation.
    keyless = {"aimed": None, "stop_ref": QUAY_A}
    detector.evaluate([], [], NOW, leaves=[_target(30, 5, **keyless)])
    detector.evaluate([], [], NOW, leaves=[_target(30, 4, **keyless)])
    [(kind, _)] = detector.owed_leaves([_target(31, 0, **keyless)], NOW)
    assert kind == "time_to_leave"


def test_dump_and_restore() -> None:
    """What was announced survives a restart; what is new still fires."""
    detector = EventDetector(delay_threshold=5)
    detector.evaluate([], [], NOW)
    warned = _target(10, 4, journey_ref="J1")
    detector.evaluate(
        [_dep(20, journey_ref="J2", status="cancelled")],
        [_msg("d1", valid_until=(NOW + timedelta(hours=2)).isoformat())],
        NOW,
        leaves=[warned],
    )
    assert detector.changed
    stored = json.loads(json.dumps(detector.dump(NOW)))
    assert not detector.changed
    assert "text" not in json.dumps(stored)
    later = NOW + timedelta(minutes=2)
    restored = EventDetector.restore(stored, later, delay_threshold=5)
    assert restored is not None
    events = restored.evaluate(
        [_dep(20, journey_ref="J2", status="cancelled")],
        [_msg("d1"), _msg("d2", title="Nouvelle")],
        later,
        leaves=[{**warned, "leave_in": 0}],
    )
    # d1 and the cancellation were announced: not again. d2 is new. The
    # time_to_leave says a leave_soon came before the restart.
    assert [(kind, data.get("message_id")) for kind, data in events] == [
        ("disruption_started", "d2"),
        ("time_to_leave", None),
    ]
    assert events[1][1]["warned"] is True
    # Ended while Home Assistant was down: its end is announced.
    restored = EventDetector.restore(stored, later)
    assert restored is not None
    [(kind, data)] = restored.evaluate([], [], later)
    assert (kind, data["message_id"], data["title"]) == (
        "disruption_ended",
        "d1",
        "Trafic perturbé",
    )


@pytest.mark.parametrize(
    "stored",
    [
        None,
        "garbage",
        {"saved_at": "x"},
        {"saved_at": (NOW - timedelta(days=8)).isoformat()},
        {"saved_at": (NOW + timedelta(hours=1)).isoformat()},
    ],
)
def test_restore_refuses_what_it_cannot_trust(stored: Any) -> None:
    assert EventDetector.restore(stored, NOW) is None


def test_restore_drops_malformed_and_expired() -> None:
    stored = {
        "saved_at": NOW.isoformat(),
        "disruptions": {
            "gone": {"valid_until": (NOW - timedelta(minutes=1)).isoformat()},
            "kept": {"lines": ["C09001", 3], "title": 5, "valid_until": 7},
            "bad": "x",
            "3": [],
        },
        "departures": {
            "old": {"when": (NOW - timedelta(hours=2)).isoformat()},
            "J1|x": {
                "when": NOW.isoformat(),
                "delay": True,
                "fired": ["leave_soon", "bogus", 1],
                "loose": ["a", "b"],
            },
            "bad": [],
        },
    }
    detector = EventDetector.restore(stored, NOW)
    assert detector is not None
    dump = detector.dump(NOW)
    assert set(dump["disruptions"]) == {"kept"}
    assert dump["disruptions"]["kept"]["lines"] == ["C09001"]
    assert dump["disruptions"]["kept"]["title"] == ""
    assert set(dump["departures"]) == {"J1|x"}
    assert dump["departures"]["J1|x"]["fired"] == ["leave_soon"]
    assert dump["departures"]["J1|x"]["delay"] == 0
    assert dump["departures"]["J1|x"]["loose"] is None
    # Departures and disruptions not dicts at all: an empty, ready detector.
    empty = EventDetector.restore(
        {"saved_at": NOW.isoformat(), "disruptions": [], "departures": 3}, NOW
    )
    assert empty is not None
    [(kind, _)] = empty.evaluate([], [_msg("d3")], NOW)
    assert kind == "disruption_started"


def test_event_data_carries_the_short_name() -> None:
    detector = EventDetector()
    detector.evaluate([], [], NOW)
    [(_, data)] = detector.evaluate(
        [_dep(5, line_name="Z", line_label="RER Z", status="cancelled")], [], NOW
    )
    assert (data["line"], data["line_name"]) == ("RER Z", "Z")

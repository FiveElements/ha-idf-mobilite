"""Tests of the walking time and leaving time helpers (walk.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.idf_mobilite.walk import (
    coords_from_row,
    coords_from_stored,
    estimate,
    floor_minute,
    haversine,
    leave_at,
    leave_in,
    manual,
    next_reachable,
    parse_time,
    rounded_distance,
    valid_coords,
)

NOW = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)


def _iso(minutes: float) -> str:
    return (NOW + timedelta(minutes=minutes)).isoformat()


def test_haversine_reference() -> None:
    assert haversine((0.0, 0.0), (0.004, 0.0)) == pytest.approx(444.78, abs=0.5)
    assert haversine((0.0, 0.0), (0.0, 0.0)) == 0


def test_estimate_defaults() -> None:
    walk = estimate(haversine((0.0, 0.0), (0.004, 0.0)), 4.5, 1.3)
    assert walk.distance == 578
    assert walk.seconds == 463
    assert walk.source == "estimate"


def test_manual_walk() -> None:
    assert manual(4, 100.0, 1.3).seconds == 240
    assert manual(4, 100.0, 1.3).distance == 130
    assert manual(4, None, 1.3).distance is None
    assert manual(4, None, 1.3).source == "manual"


def test_leave_at_floors_to_minute() -> None:
    expected = datetime(2026, 12, 12, 8, 20, tzinfo=UTC)
    assert leave_at(expected, 463, 120) == datetime(2026, 12, 12, 8, 10, tzinfo=UTC)
    assert floor_minute(datetime(2026, 12, 12, 8, 10, 59, 5, tzinfo=UTC)) == (
        datetime(2026, 12, 12, 8, 10, tzinfo=UTC)
    )


def test_leave_in_rounds_up() -> None:
    target = NOW + timedelta(minutes=5)
    assert leave_in(target, NOW) == 5
    assert leave_in(target, NOW + timedelta(seconds=30)) == 5
    assert leave_in(target, NOW + timedelta(minutes=4, seconds=30)) == 1
    assert leave_in(target, NOW + timedelta(minutes=5)) == 0
    assert leave_in(target, NOW + timedelta(minutes=6)) == 0


def test_rounded_distance() -> None:
    assert rounded_distance(578) == 580
    assert rounded_distance(574) == 570
    assert rounded_distance(None) is None


def test_coords_from_row() -> None:
    # pointgeo first, then arrgeopoint, then the GTFS text fields.
    assert coords_from_row(
        {"pointgeo": {"lat": 0.25, "lon": 0.5}, "stop_lat": "0.1", "stop_lon": "0.2"}
    ) == (0.25, 0.5)
    assert coords_from_row({"arrgeopoint": {"lat": 0.3, "lon": 0.4}}) == (0.3, 0.4)
    assert coords_from_row({"stop_lat": "0.004", "stop_lon": "0.0"}) == (0.004, 0.0)
    assert coords_from_row(
        {"pointgeo": {"lat": "x"}, "stop_lat": "0.1", "stop_lon": "0.2"}
    ) == (0.1, 0.2)
    for row in (
        {},
        {"stop_lat": "abc", "stop_lon": "0.2"},
        {"stop_lat": "nan", "stop_lon": "0.2"},
        {"stop_lat": "123.0", "stop_lon": "0.5"},
        {"stop_lat": "0.5", "stop_lon": "181"},
        {"stop_lat": "0", "stop_lon": "0"},
        {"stop_lat": True, "stop_lon": "0.2"},
        {"stop_lat": [1], "stop_lon": "0.2"},
        {"pointgeo": "0.1,0.2"},
    ):
        assert coords_from_row(row) is None, row


def test_coords_from_stored() -> None:
    assert coords_from_stored({"latitude": 0.1, "longitude": 0.2}) == (0.1, 0.2)
    assert coords_from_stored([0.1, 0.2]) == (0.1, 0.2)
    assert coords_from_stored([0.1]) is None
    assert coords_from_stored("0.1,0.2") is None
    assert valid_coords(None, 1) is None


def test_parse_time() -> None:
    assert parse_time("2026-12-12T08:00:00") == NOW
    assert parse_time("nope") is None
    assert parse_time(None) is None
    assert parse_time("") is None


def test_next_reachable() -> None:
    departures = [
        # Leave time already past: too close.
        {"line_id": "C09001", "expected": _iso(3), "leave_at": _iso(-6)},
        {"line_id": "C09001", "expected": _iso(4), "leave_at": None},
        {
            "line_id": "C09001",
            "expected": _iso(5),
            "leave_at": _iso(1),
            "status": "cancelled",
        },
        {
            "line_id": "C09001",
            "expected": _iso(6),
            "leave_at": _iso(2),
            "running": False,
        },
        {"line_id": "C09002", "expected": _iso(12), "leave_at": _iso(2)},
        {"line_id": "C09001", "expected": _iso(11), "leave_at": _iso(1)},
    ]
    assert next_reachable(departures, NOW)["expected"] == _iso(11)
    assert next_reachable(departures, NOW, ["C09002"])["expected"] == _iso(12)
    assert next_reachable(departures, NOW, ["C09003"]) is None
    assert next_reachable([], NOW) is None
    # Within the minute of leaving, the departure still counts.
    assert next_reachable(departures, NOW + timedelta(minutes=1, seconds=40))[
        "expected"
    ] == _iso(11)

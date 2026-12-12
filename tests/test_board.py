"""Tests of the board helpers (no Home Assistant)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from custom_components.idf_mobilite.board import (
    departure_time,
    first_running,
    is_gone,
    is_running,
    minutes_until,
    next_status,
    traffic_status,
    upcoming,
    worst_traffic_status,
)

NOW = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)


def dep(minutes: float | None, **extra: Any) -> dict[str, Any]:
    """Return a departure this many minutes from NOW."""
    expected = (
        (NOW + timedelta(minutes=minutes)).isoformat() if minutes is not None else None
    )
    return {"expected": expected, "aimed": None, "status": "onTime", **extra}


@pytest.mark.parametrize(
    ("status", "running"),
    [
        ("onTime", True),
        ("early", True),
        ("delayed", True),
        ("cancelled", False),
        ("arrived", True),
        ("departed", False),
        ("missed", False),
        ("noReport", True),
        ("notExpected", False),
        (None, True),
    ],
)
def test_is_running(status: str | None, running: bool) -> None:
    assert is_running({"status": status}) is running


def test_no_boarding_is_not_running() -> None:
    assert is_running({"status": "onTime", "boarding": False}) is False
    assert is_running({"status": "onTime", "boarding": True}) is True


def test_upcoming_keeps_a_minute() -> None:
    deps = [dep(-61 / 60), dep(-59 / 60), dep(None), dep(5, status="cancelled")]
    kept = upcoming(deps, NOW)
    assert [d["expected"] for d in kept] == [
        deps[1]["expected"],
        None,
        deps[3]["expected"],
    ]
    assert is_gone(dep(-2), NOW)
    assert not is_gone({"expected": "garbage", "aimed": None}, NOW)


def test_departure_time_falls_back_on_aimed() -> None:
    naive = {"expected": None, "aimed": "2026-12-12T08:05:00"}
    assert departure_time(naive) == NOW + timedelta(minutes=5)


def test_first_running_skips_cancelled_and_departed() -> None:
    deps = [dep(1, status="cancelled"), dep(2, status="departed"), dep(4)]
    assert first_running(deps, NOW) == deps[2]
    assert first_running([dep(-3)], NOW) is None


def test_minutes_until() -> None:
    assert minutes_until(dep(4.9), NOW) == 4
    assert minutes_until(dep(-0.5), NOW) == 0
    assert minutes_until(dep(None), NOW) is None


@pytest.mark.parametrize(
    ("departure", "status"),
    [
        (None, None),
        ({"at_stop": True}, "at_stop"),
        ({"status": "arrived"}, "at_stop"),
        ({"realtime": False, "status": "noReport"}, "theoretical"),
        ({"realtime": True, "status": "delayed", "delay": 1}, "delayed"),
        ({"realtime": True, "status": "onTime", "delay": 2}, "delayed"),
        ({"realtime": True, "status": "early", "delay": -1}, "early"),
        ({"realtime": True, "status": "onTime", "delay": -3}, "early"),
        ({"realtime": True, "status": "onTime", "delay": 1}, "on_time"),
        ({"realtime": True, "status": "onTime", "delay": None}, "on_time"),
        ({"realtime": True, "status": "onTime", "delay": True}, "on_time"),
    ],
)
def test_next_status(departure: dict[str, Any] | None, status: str | None) -> None:
    assert next_status(departure) == status


def test_traffic_status() -> None:
    info = {"severity": "information", "effect": None}
    warn = {"severity": "perturbation", "effect": None}
    stop = {"severity": "perturbation", "effect": "NO_SERVICE"}
    assert traffic_status([]) == "ok"
    assert traffic_status([info]) == "info"
    assert traffic_status([info, warn]) == "warn"
    assert traffic_status([warn, stop]) == "stop"
    # A lift out of order is NO_SERVICE with the severity information.
    lift = {"severity": "information", "effect": "NO_SERVICE", "category": "equipment"}
    assert traffic_status([lift]) == "info"
    assert traffic_status([lift, warn]) == "warn"
    assert (
        traffic_status([{"severity": "information", "category": "interrupted"}])
        == "stop"
    )
    assert worst_traffic_status(["ok", "warn", "info"]) == "warn"
    assert worst_traffic_status([]) == "ok"

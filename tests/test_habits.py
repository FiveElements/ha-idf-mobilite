"""Tests of the learnt habits (habits.py), loaded by path."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any

import pytest

from .pure import load

hab = load("habits")

# Monday 1 December 2026, 08:00 local (naive local wall time is enough here).
MONDAY = datetime(2026, 11, 30, 8, 0)


def _commute(model: Any, start: datetime, days: int, at: str = "08:00") -> None:
    hour, minute = (int(part) for part in at.split(":"))
    day = start
    for _ in range(days):
        if day.weekday() < 5:
            model.record(day.replace(hour=hour, minute=minute))
        day += timedelta(days=1)


def test_one_per_bucket_per_day() -> None:
    model = hab.HabitModel()
    for minute in range(105):
        model.record(MONDAY + timedelta(minutes=minute))
    stored = model.as_dict()["buckets"]
    # 08:00 to 09:44: 7 quarter-hours, once each.
    assert len(stored) == 7
    assert all(weight == 1.0 and days == 1 for _b, weight, days, _d in stored)


def test_half_life_28_days() -> None:
    model = hab.HabitModel()
    model.record(MONDAY)
    model.record(MONDAY + timedelta(days=28, minutes=30))
    weights = {b: w for b, w, _days, _last in model.as_dict()["buckets"]}
    assert weights[hab.bucket_of(MONDAY)] == pytest.approx(0.5)


def test_not_mature_before_7_days() -> None:
    model = hab.HabitModel()
    _commute(model, MONDAY, 5)
    assert not model.mature(MONDAY.date() + timedelta(days=6))
    assert (
        model.next_peak(MONDAY + timedelta(days=4, hours=-1), timedelta(hours=3))
        is None
    )
    assert model.mature(MONDAY.date() + timedelta(days=7))


def test_weekday_pooling_and_neighbours() -> None:
    model = hab.HabitModel()
    _commute(model, MONDAY, 12)
    _commute(model, MONDAY, 12, "08:15")
    next_monday = MONDAY + timedelta(days=14)
    # Two weeks of a daily commute: own weight, neighbours and the other
    # weekdays make it hot.
    assert model.score(next_monday) >= hab.HOT_SCORE
    # One week: only warm (the pooled weekdays count a quarter).
    week = hab.HabitModel()
    _commute(week, MONDAY, 5)
    assert hab.WARM_SCORE <= week.score(MONDAY + timedelta(days=7)) < hab.HOT_SCORE
    peak = model.next_peak(next_monday - timedelta(hours=1), timedelta(hours=3))
    assert peak == next_monday
    assert model.next_peak(next_monday - timedelta(hours=4), timedelta(hours=3)) is None


def test_min_days_per_bucket() -> None:
    model = hab.HabitModel()
    model.record(MONDAY)
    model.record(MONDAY + timedelta(days=1))
    # Two days only, nothing pooled beyond: not a habit yet.
    assert model.score(MONDAY + timedelta(days=7)) == 0.0
    saturday = MONDAY + timedelta(days=5, hours=2)
    model.record(saturday)
    model.record(saturday + timedelta(days=1))
    model.record(saturday + timedelta(days=7))
    assert model.score(saturday + timedelta(days=8)) > 0


def test_sparse_cap() -> None:
    model = hab.HabitModel()
    when = MONDAY
    for _ in range(hab.MAX_BUCKETS + 50):
        model.record(when)
        when += timedelta(minutes=15)
    assert len(model.as_dict()["buckets"]) <= hab.MAX_BUCKETS


@pytest.mark.parametrize(
    "data",
    [
        None,
        "x",
        [],
        {"buckets": "x"},
        {"ref_day": True, "started": -3, "buckets": [[1, 2]]},
        {"buckets": [[1000, 1.0, 1, 739000]]},
        {"buckets": [[1, float("nan"), 1, 739000]]},
        {"buckets": [[1, -1.0, 1, 739000]]},
        {"buckets": [[True, 1.0, 1, 739000]]},
        {"buckets": [[1, 1.0, "2", 739000]]},
        {"buckets": [[1, 1.0, 2, 0]]},
        {"buckets": [[1, True, 2, 739000]]},
    ],
)
def test_from_dict_garbage_is_empty(data: Any) -> None:
    model = hab.HabitModel.from_dict(data)
    assert model.as_dict()["buckets"] == []
    assert model.summary(MONDAY.date())["mature"] is False


def test_roundtrip_and_no_raw_timestamp() -> None:
    model = hab.HabitModel()
    _commute(model, MONDAY, 14)
    data = json.loads(json.dumps(model.as_dict()))
    again = hab.HabitModel.from_dict(data)
    assert again.as_dict() == model.as_dict()
    # Indexes, weights, counts and day ordinals: no time of day, no date.
    assert set(data) == {"ref_day", "started", "buckets"}
    assert all(
        isinstance(value, (int, float)) for row in data["buckets"] for value in row
    )
    assert "2026" not in json.dumps(data)
    summary = again.summary(MONDAY.date() + timedelta(days=14))
    assert summary == {"buckets": 5, "weight": summary["weight"], "mature": True}
    assert summary["weight"] > 5

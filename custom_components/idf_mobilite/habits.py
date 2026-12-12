"""Habits: the quarter-hours when a stop is wanted, learnt on this machine.

No Home Assistant import and no relative import (loaded by path by the
tests and the fuzz harness). A model is a sparse week of 7 x 96
quarter-hours, local wall time. Every signal of interest (an explicit
request, a watch, a demand entity turning on, leaving the presence zone)
counts at most once per quarter-hour and per day; the weights halve every
HALF_LIFE_DAYS. Nothing but bucket indexes, weights and day ordinals is
kept: no timestamp, and the model never leaves the machine nor enters the
diagnostics (it says when the house empties).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import math
from typing import Any, Final

BUCKET: Final = timedelta(minutes=15)
PER_DAY: Final = 96
BUCKETS: Final = 7 * PER_DAY  # Monday 00:00 = 0
HALF_LIFE_DAYS: Final = 28
MATURITY_DAYS: Final = 7  # no prediction before
MIN_DAYS: Final = 3  # distinct days for a quarter-hour to count
HOT_SCORE: Final = 2.0
WARM_SCORE: Final = 1.0
MAX_BUCKETS: Final = 300  # per stop
MAX_DAYS_COUNTED: Final = 8
_POOL_WEIGHT: Final = 0.25
_NEIGHBOUR_WEIGHT: Final = 0.5


@dataclass(slots=True)
class _Bucket:
    """One quarter-hour of the week."""

    weight: float
    days: int
    last_day: int


def bucket_of(at_local: datetime) -> int:
    """Return the quarter-hour of the week of a local time."""
    return at_local.weekday() * PER_DAY + at_local.hour * 4 + at_local.minute // 15


def _finite(value: Any) -> float | None:
    """Return a finite, non-negative float, None otherwise."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _ordinal(value: Any) -> int | None:
    """Return a plausible day ordinal, None otherwise."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= date.max.toordinal() else None


class HabitModel:
    """The learnt quarter-hours of one stop."""

    def __init__(self, *, started: date | None = None) -> None:
        """Start empty; started is the first day observed."""
        self._buckets: dict[int, _Bucket] = {}
        self._started = started.toordinal() if started else None
        self._ref_day: int | None = None

    def _decay_to(self, day: int) -> None:
        """Age every weight to a new day (lazy, once per day)."""
        if self._ref_day is None or day <= self._ref_day:
            self._ref_day = day if self._ref_day is None else self._ref_day
            return
        factor = float(0.5 ** ((day - self._ref_day) / HALF_LIFE_DAYS))
        for bucket in self._buckets.values():
            bucket.weight *= factor
        self._ref_day = day

    def record(self, at_local: datetime) -> None:
        """Count a signal of interest at a local time."""
        day = at_local.date().toordinal()
        if self._started is None:
            self._started = day
        self._decay_to(day)
        index = bucket_of(at_local)
        bucket = self._buckets.get(index)
        if bucket is None:
            bucket = self._buckets[index] = _Bucket(0.0, 0, 0)
        if bucket.last_day == day:
            return
        bucket.weight += 1.0
        bucket.days = min(bucket.days + 1, MAX_DAYS_COUNTED)
        bucket.last_day = day
        if len(self._buckets) > MAX_BUCKETS:
            weakest = min(
                (i for i in self._buckets if i != index),
                key=lambda i: self._buckets[i].weight,
            )
            del self._buckets[weakest]

    def _factor(self, day: int) -> float:
        """Return the decay from the reference day to a day."""
        if self._ref_day is None or day <= self._ref_day:
            return 1.0
        return float(0.5 ** ((day - self._ref_day) / HALF_LIFE_DAYS))

    def _weight(self, index: int) -> float:
        bucket = self._buckets.get(index % BUCKETS)
        return bucket.weight if bucket else 0.0

    def _days(self, index: int) -> int:
        bucket = self._buckets.get(index % BUCKETS)
        return bucket.days if bucket else 0

    def score(self, at_local: datetime) -> float:
        """Return how much a quarter-hour is wanted (0 when unproven).

        Its own weight, half its neighbours', and a quarter of the mean of
        the same quarter-hour on the other weekdays (resp. the other day of
        the weekend): a daily commute is learnt in days, not weeks.
        """
        index = bucket_of(at_local)
        own = self._weight(index) + _NEIGHBOUR_WEIGHT * (
            self._weight(index - 1) + self._weight(index + 1)
        )
        weekday = at_local.weekday()
        slot = index % PER_DAY
        others = (
            [d for d in range(5) if d != weekday]
            if weekday < 5
            else [d for d in (5, 6) if d != weekday]
        )
        pooled = sum(self._weight(d * PER_DAY + slot) for d in others) / len(others)
        own_days = max(self._days(index + delta) for delta in (-1, 0, 1))
        pooled_days = sum(self._days(d * PER_DAY + slot) for d in others) + self._days(
            index
        )
        if own_days < MIN_DAYS and pooled_days < MIN_DAYS:
            return 0.0
        return (own + _POOL_WEIGHT * pooled) * self._factor(at_local.date().toordinal())

    def mature(self, today: date) -> bool:
        """Return True once a week of observation has passed."""
        return (
            self._started is not None
            and today.toordinal() - self._started >= MATURITY_DAYS
        )

    def next_peak(self, now_local: datetime, horizon: timedelta) -> datetime | None:
        """Return the start of the first hot quarter-hour ahead, if any."""
        if not self.mature(now_local.date()) or not self._buckets:
            return None
        start = now_local.replace(second=0, microsecond=0)
        start += timedelta(minutes=15 - start.minute % 15)
        when = start
        while when - now_local <= horizon:
            if self.score(when) >= HOT_SCORE:
                return when
            when += BUCKET
        return None

    def as_dict(self) -> dict[str, Any]:
        """Return the model as stored: indexes, weights and day ordinals."""
        return {
            "ref_day": self._ref_day,
            "started": self._started,
            "buckets": [
                [index, round(bucket.weight, 2), bucket.days, bucket.last_day]
                for index, bucket in sorted(self._buckets.items())
            ],
        }

    @classmethod
    def from_dict(cls, data: Any) -> HabitModel:
        """Read a stored model; anything unreadable gives an empty one."""
        model = cls()
        if not isinstance(data, dict):
            return model
        model._ref_day = _ordinal(data.get("ref_day"))
        model._started = _ordinal(data.get("started"))
        rows = data.get("buckets")
        if not isinstance(rows, list):
            return model
        for row in rows[:MAX_BUCKETS]:
            if not isinstance(row, list) or len(row) != 4:
                continue
            index, weight, days, last_day = row
            weight_value = _finite(weight)
            last = _ordinal(last_day)
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or not 0 <= index < BUCKETS
                or weight_value is None
                or isinstance(days, bool)
                or not isinstance(days, int)
                or last is None
            ):
                continue
            model._buckets[index] = _Bucket(
                weight_value, max(0, min(days, MAX_DAYS_COUNTED)), last
            )
        return model

    def summary(self, today: date) -> dict[str, Any]:
        """Return what diagnostics may show: counts, never the histogram."""
        return {
            "buckets": len(self._buckets),
            "weight": round(sum(b.weight for b in self._buckets.values()), 2),
            "mature": self.mature(today),
        }

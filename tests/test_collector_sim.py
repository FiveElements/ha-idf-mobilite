"""A day of polling, simulated: the collector alone, a synthetic network.

The clock only jumps from one wake-up to the next; requests are answered at
once by a synthetic network (quays 900001 to 900010, a departure every
8 minutes from 05:30 to 01:00). Five stops of two quays each, a trip window
07:45-09:30 on every stop, someone home 00:00-09:30 and 18:30-24:00.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
import random
from typing import Any

import pytest

from .pure import load

col = load("collector")

QUAYS = [f"STIF:StopPoint:Q:9000{n:02d}:" for n in range(1, 11)]
STOPS = {f"stop{n}": QUAYS[2 * n : 2 * n + 2] for n in range(5)}
HEADWAY = timedelta(minutes=8)
DAY = datetime(2026, 12, 14, tzinfo=UTC)  # a Monday


def _in_service(now: datetime) -> bool:
    clock = now.time()
    return clock >= time(5, 30) or clock < time(1, 0)


def _first_in(ref: str, now: datetime) -> timedelta | None:
    """Return the wait for the next departure of a quay."""
    if not _in_service(now):
        return None
    offset = timedelta(minutes=QUAYS.index(ref) % 8)
    since = (now - DAY - offset) % HEADWAY
    return HEADWAY - since


@dataclass
class Report:
    """What a simulated day did."""

    total: int = 0
    per_second: Counter[datetime] = field(default_factory=Counter)
    gaps: dict[str, list[tuple[datetime, timedelta, Any]]] = field(default_factory=dict)


def _signals(now: datetime, window: bool, home: bool) -> dict[str, Any]:
    clock = now.time()
    in_window = window and time(7, 45) <= clock < time(9, 30)
    present = clock < time(9, 30) or clock >= time(18, 30)
    return {
        sid: col.StopSignals(
            configured=True,
            window=in_window,
            presence=(1 if present else 0) if home else None,
        )
        for sid in STOPS
    }


def simulate(mode: str, *, configured: bool = True) -> Report:
    """Run the collector from 00:00 to 24:00."""
    c = col.Collector(
        col.Mode(mode), timedelta(seconds=60), passive=False, rng=random.Random(7)
    )
    c.sync_refs(STOPS)
    report = Report()
    last: dict[str, datetime] = {}
    now = DAY
    while now < DAY + timedelta(days=1):
        signals = (
            _signals(now, True, True)
            if configured
            else {sid: col.StopSignals() for sid in STOPS}
        )
        useful = {
            sid: {ref: _first_in(ref, now) for ref in refs}
            for sid, refs in STOPS.items()
        }
        plan = c.plan(now, signals, useful)
        for fetch in plan.fetches:
            report.total += 1
            report.per_second[now.replace(microsecond=0)] += 1
            if fetch.ref in last:
                level, _ = c._quay_level(fetch.ref)
                report.gaps.setdefault(fetch.ref, []).append(
                    (now, now - last[fetch.ref], level)
                )
            last[fetch.ref] = now
            c.record_result(
                fetch,
                now,
                col.Outcome(ok=True, empty=_first_in(fetch.ref, now) is None),
            )
        now = c.reschedule(now, useful)
    return report


@pytest.fixture(scope="module")
def balanced() -> Report:
    return simulate("balanced")


def test_sim_balanced_workday(balanced: Report) -> None:
    # Spec 06 section 9: about 4 290 requests for 10 quays (+/- 8 %).
    assert 4290 * 0.92 <= balanced.total <= 4290 * 1.08


def test_sim_economy_and_responsive() -> None:
    economy = simulate("economy").total
    responsive = simulate("responsive").total
    assert economy < 4290 * 0.6
    assert responsive > 4290 * 1.5


def test_sim_no_burst(balanced: Report) -> None:
    assert max(balanced.per_second.values()) <= col.MAX_FETCH_PER_WAKE


def test_sim_hot_window_is_fresh(balanced: Report) -> None:
    for gaps in balanced.gaps.values():
        for when, gap, _level in gaps:
            if time(7, 50) <= when.time() < time(9, 30):
                # 60 s + 10 % of jitter, and a quay held back a stagger.
                assert gap <= timedelta(seconds=66) + col.FETCH_STAGGER


def test_sim_planned_age_ceiling(balanced: Report) -> None:
    for gaps in balanced.gaps.values():
        for _when, gap, _level in gaps:
            assert gap <= col.MAX_JITTERED_AGE


def test_sim_economy_idle_when_away() -> None:
    economy = simulate("economy")
    for gaps in economy.gaps.values():
        for when, _gap, _level in gaps:
            assert not time(9, 31) <= when.time() < time(18, 30)


def test_sim_no_signal_is_lot1() -> None:
    """Without any signal the collector polls as the adaptive rule alone."""
    unconfigured = simulate("balanced", configured=False).total
    # 19 h 30 of service at 60 s, 4 h 30 of night at 15 min, 10 quays.
    lot1 = 10 * (19.5 * 60 + 4.5 * 4)
    assert lot1 * 0.95 <= unconfigured <= lot1 * 1.05

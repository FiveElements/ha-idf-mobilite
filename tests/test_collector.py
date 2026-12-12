"""Tests of the collection policy (collector.py), loaded by path."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
import json
import random
from typing import Any

import pytest

from .pure import load

col = load("collector")

NOW = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)  # a Monday
SCAN = timedelta(seconds=60)
Q = [f"STIF:StopPoint:Q:9000{n:02d}:" for n in range(1, 11)]
HOT, WARM, COLD, SUSP = (
    col.Interest.HOT,
    col.Interest.WARM,
    col.Interest.COLD,
    col.Interest.SUSPENDED,
)
R = col.Reason


def _sig(**fields: Any) -> Any:
    return col.StopSignals(**fields)


def _collector(mode: str = "balanced", *, passive: bool = False) -> Any:
    return col.Collector(col.Mode(mode), SCAN, passive=passive, rng=random.Random(0))


def _poll_all(c: Any, now: datetime, plan: Any, *, empty: bool = False) -> None:
    for fetch in plan.fetches:
        c.record_result(fetch, now, col.Outcome(ok=True, empty=empty))


BALANCED = col.profile_for(col.Mode.BALANCED, SCAN)
ECONOMY = col.profile_for(col.Mode.ECONOMY, SCAN)


@pytest.mark.parametrize(
    ("signals", "profile", "expected"),
    [
        (_sig(gate="switch", window=True), BALANCED, (SUSP, R.SWITCH)),
        (_sig(explicit_at=NOW - timedelta(minutes=4)), BALANCED, (HOT, R.EXPLICIT)),
        (_sig(explicit_at=NOW - timedelta(minutes=6)), BALANCED, (HOT, R.DEFAULT)),
        (_sig(watch_until=NOW + timedelta(minutes=1)), BALANCED, (HOT, R.WATCH)),
        (_sig(configured=True, window=True), BALANCED, (HOT, R.WINDOW)),
        (_sig(configured=True, habit_now=2.5), BALANCED, (HOT, R.HABIT)),
        (
            _sig(configured=True, habit_next=NOW + timedelta(minutes=10)),
            BALANCED,
            (HOT, R.HABIT),
        ),
        (_sig(configured=True, presence=2), BALANCED, (WARM, R.PRESENCE)),
        (_sig(configured=True, habit_now=1.2), BALANCED, (WARM, R.HABIT)),
        (_sig(), BALANCED, (HOT, R.DEFAULT)),
        (_sig(), ECONOMY, (COLD, R.DEFAULT)),
        (_sig(automation_floor=True), ECONOMY, (WARM, R.AUTOMATION)),
        (_sig(configured=True, presence=0), BALANCED, (COLD, R.NONE)),
        (_sig(configured=True, presence=0), ECONOMY, (SUSP, R.IDLE)),
        (
            _sig(configured=True, presence=0, habit_next=NOW + timedelta(hours=1)),
            ECONOMY,
            (COLD, R.NONE),
        ),
        (
            _sig(configured=True, presence=0, automation_floor=True),
            ECONOMY,
            (WARM, R.AUTOMATION),
        ),
        # The floor never lowers a level.
        (_sig(automation_floor=True), BALANCED, (HOT, R.DEFAULT)),
    ],
)
def test_decide_interest_table(signals: Any, profile: Any, expected: tuple) -> None:
    assert col.decide_interest(signals, profile, NOW) == expected


def test_prewarm_follows_walk() -> None:
    sig = _sig(
        configured=True,
        walk=timedelta(minutes=20),
        margin=timedelta(minutes=2),
        habit_next=NOW + timedelta(minutes=25),
    )
    # max(15 min, 20 + 2 + 5 min) = 27 min before the peak.
    assert col.decide_interest(sig, BALANCED, NOW) == (HOT, R.HABIT)
    far = _sig(walk=timedelta(hours=3), habit_next=NOW + timedelta(minutes=25))
    # A walk of three hours is no walk to the stop.
    assert far.reach == timedelta()


@pytest.mark.parametrize(
    ("mode", "hot", "warm", "cold"),
    [
        ("economy", 90, 300, 900),
        ("balanced", 60, 120, 900),
        ("responsive", 30, 60, 300),
    ],
)
def test_profiles(mode: str, hot: int, warm: int, cold: int) -> None:
    profile = col.profile_for(col.Mode(mode), SCAN)
    assert profile.base(HOT).total_seconds() == hot
    assert profile.base(WARM).total_seconds() == warm
    assert profile.base(COLD).total_seconds() == cold
    assert profile.base(SUSP) is None


def test_poll_delay_never_below_base() -> None:
    assert col.poll_delay(timedelta(minutes=21), timedelta(minutes=3)) == timedelta(
        minutes=3
    )


def test_first_plan_polls_every_quay() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:2], "b": Q[2:3]})
    plan = c.plan(NOW, {}, {})
    assert sorted(f.ref for f in plan.fetches) == Q[:3]
    _poll_all(c, NOW, plan)
    wake = c.reschedule(NOW, {})
    # Warm-up: the base interval, with +/- 10 % of jitter.
    assert NOW + timedelta(seconds=54) <= wake <= NOW + timedelta(seconds=66)
    assert c.plan(NOW + timedelta(seconds=10), {}, {}).fetches == ()


def _warm_up(c: Any, refs: list[str], useful: Any) -> datetime:
    """Poll every quay past the warm-up; return the time after."""
    now = NOW
    for _ in range(4):
        for ref in refs:
            c.quays()[ref].next_due = now
        plan = c.plan(now, c._signals or {}, useful)
        _poll_all(c, now, plan)
        c.reschedule(now, useful)
        now += timedelta(minutes=1)
    return now


@pytest.mark.parametrize("first_in", [None, 0, 5, 19, 25, 45, 90, 300])
@pytest.mark.parametrize("mode", ["economy", "balanced", "responsive"])
@pytest.mark.parametrize(
    "signals",
    [
        _sig(),
        _sig(configured=True, presence=1),
        _sig(configured=True, presence=0),
        _sig(configured=True, window=True),
    ],
)
def test_planned_age_ceiling(first_in: int | None, mode: str, signals: Any) -> None:
    for seed in (1, 2, 3):
        c = col.Collector(col.Mode(mode), SCAN, passive=False, rng=random.Random(seed))
        c.sync_refs({"a": Q[:1]})
        c._signals = {"a": signals}
        useful = {
            "a": {Q[0]: None if first_in is None else timedelta(minutes=first_in)}
        }
        now = _warm_up(c, Q[:1], useful)
        quay = c.quays()[Q[0]]
        level = c.decisions["a"].interest
        if level is SUSP:
            continue
        assert quay.next_due - (now - timedelta(minutes=1)) <= col.MAX_JITTERED_AGE


def test_near_horizon_follows_walk() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    walk = _sig(walk=timedelta(minutes=15), margin=timedelta(minutes=2))
    c._signals = {"a": walk}
    useful = {"a": {Q[0]: timedelta(minutes=25)}}
    _warm_up(c, Q[:1], useful)
    # near = max(20, 17 + 10) = 27 min: a departure 25 min ahead is near.
    delay, anchored = c._delay(c.quays()[Q[0]], useful, NOW)
    assert (delay, anchored) == (SCAN, False)
    c._signals = {"a": _sig()}
    delay, _ = c._delay(c.quays()[Q[0]], useful, NOW)
    assert delay == timedelta(minutes=5)


def test_anchor_polls_before_leave_at() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    leave = NOW + timedelta(minutes=10)
    sig = _sig(
        configured=True,
        presence=1,
        walk=timedelta(minutes=7),
        margin=timedelta(minutes=2),
        warn_before=timedelta(minutes=5),
        leave_at=leave,
    )
    useful = {"a": {Q[0]: None}}
    c.plan(NOW, {"a": sig}, useful)
    c.record_result(col.Fetch(Q[0], R.PRESENCE), NOW, col.Outcome(ok=True))
    c.quays()[Q[0]].polls = 5
    c.reschedule(NOW, useful)
    due = c.quays()[Q[0]].next_due
    # leave_soon at leave - 5 min: a poll 60 s before, no jitter.
    assert due == leave - timedelta(minutes=5, seconds=60)
    assert c.wake_at(NOW) == due
    # Then the one before time_to_leave.
    later = due
    c.record_result(col.Fetch(Q[0], R.PRESENCE), later, col.Outcome(ok=True))
    c.reschedule(later, useful)
    assert c.quays()[Q[0]].next_due == leave - timedelta(seconds=60)


def test_anchor_does_not_count_as_a_rate() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    # The leave_soon anchor is one second away.
    sig = _sig(
        configured=True,
        presence=1,
        walk=timedelta(minutes=7),
        margin=timedelta(minutes=2),
        warn_before=timedelta(minutes=5),
        leave_at=NOW + timedelta(minutes=6, seconds=1),
    )
    useful = {"a": {Q[0]: None}}
    c.plan(NOW, {"a": sig}, useful)
    delay, anchored = c._delay(c.quays()[Q[0]], useful, NOW)
    assert anchored
    assert delay == timedelta(seconds=1)
    # One poll, not 3600 an hour: no quota degradation.
    assert c._planned_per_hour(useful, NOW) == pytest.approx(30)
    c._degrade(useful, lambda planned: planned / 60, NOW)
    assert c.degradation == 0


def test_phase_stable_and_spread() -> None:
    phases = [col.phase(ref, timedelta(seconds=60)) for ref in Q]
    assert phases == [col.phase(ref, timedelta(seconds=60)) for ref in Q]
    assert len(set(phases)) >= 8
    assert all(timedelta() <= p < timedelta(seconds=60) for p in phases)


def test_max_fetch_per_wake() -> None:
    c = _collector()
    c.sync_refs({f"s{n}": [ref] for n, ref in enumerate(Q)})
    # Even the first polls after a start: four at once, the rest seconds later.
    plan = c.plan(NOW, {}, {})
    assert len(plan.fetches) == col.MAX_FETCH_PER_WAKE
    for quay in c.quays().values():
        quay.fetched, quay.polls = NOW, 1
    later = NOW + timedelta(minutes=3)
    for quay in c.quays().values():
        quay.next_due = later
    plan = c.plan(later, {}, {})
    assert len(plan.fetches) == col.MAX_FETCH_PER_WAKE
    waiting = [
        q.next_due
        for q in c.quays().values()
        if q.ref not in {f.ref for f in plan.fetches}
    ]
    assert all(later < due <= later + timedelta(seconds=6) for due in waiting)
    assert c.wake_at(later) == later + col.WAKE_MIN


def test_explicit_requests_skip_the_cap_and_keep_a_cooldown() -> None:
    c = _collector()
    c.sync_refs({"a": Q})
    for quay in c.quays().values():
        quay.fetched = NOW
    soon = NOW + timedelta(seconds=10)
    assert c.mark_due(Q, soon, cooldown=c.cooldown()) == []
    later = NOW + timedelta(seconds=30)
    assert c.mark_due(Q, later, cooldown=c.cooldown()) == Q
    plan = c.plan(later, {}, {})
    assert len(plan.fetches) == len(Q)
    assert {f.reason for f in plan.fetches} == {R.EXPLICIT}
    assert c.mark_due(["unknown"], later, cooldown=c.cooldown()) == []


def test_explicit_never_polls_a_switched_off_stop() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    off = {"a": _sig(gate="switch")}
    assert c.plan(NOW, off, {}).fetches == ()
    c.mark_due(Q[:1], NOW, cooldown=timedelta())
    plan = c.plan(NOW, off, {})
    # The switch says "no request": an update_entity does not override it.
    assert plan.fetches == ()
    assert plan.decisions["a"].interest is SUSP
    assert plan.message_factor is None


def test_shared_quay_takes_highest_interest() -> None:
    c = _collector()
    c.sync_refs({"hot": Q[:1], "cold": Q[:1]})
    signals = {
        "hot": _sig(configured=True, window=True),
        "cold": _sig(configured=True, presence=0),
    }
    plan = c.plan(NOW, signals, {})
    assert len(plan.fetches) == 1
    assert plan.fetches[0].reason is R.WINDOW
    delay, _ = c._delay(c.quays()[Q[0]], {}, NOW)
    assert delay == SCAN
    assert plan.message_factor == 1.0


def test_level_rise_pulls_the_next_poll_in() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    cold = {"a": _sig(configured=True, presence=0)}
    useful = {"a": {Q[0]: None}}
    _poll_all(c, NOW, c.plan(NOW, cold, useful))
    c.reschedule(NOW, useful)
    assert c.quays()[Q[0]].next_due - NOW >= timedelta(minutes=13)
    hot = {"a": _sig(configured=True, window=True)}
    later = NOW + timedelta(minutes=2)
    plan = c.plan(later, hot, useful)
    # Polled now, or within the startup spread (a third of it when hot).
    assert [f.ref for f in plan.fetches] == Q[:1] or c.quays()[
        Q[0]
    ].next_due <= later + timedelta(seconds=10)


def test_empty_answers_backoff_hot_then_far() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    hot = {"a": _sig(configured=True, window=True)}
    useful = {"a": {Q[0]: None}}
    c.plan(NOW, hot, useful)
    quay = c.quays()[Q[0]]
    quay.polls = 5
    c.record_result(col.Fetch(Q[0], R.WINDOW), NOW, col.Outcome(ok=True, empty=True))
    c.reschedule(NOW, useful)
    assert (
        timedelta(minutes=4, seconds=29)
        <= quay.next_due - NOW
        <= timedelta(minutes=5, seconds=31)
    )
    c.record_result(col.Fetch(Q[0], R.WINDOW), NOW, col.Outcome(ok=True, empty=True))
    c.reschedule(NOW, useful)
    assert quay.next_due - NOW >= timedelta(minutes=13)
    c.record_result(col.Fetch(Q[0], R.WINDOW), NOW, col.Outcome(ok=True))
    assert quay.empty_streak == 0


def test_failures_back_off_and_are_not_pulled_in() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    c.plan(NOW, {}, {})
    fetch = col.Fetch(Q[0], R.DEFAULT)
    c.record_result(fetch, NOW, col.Outcome(ok=False, error="other"))
    quay = c.quays()[Q[0]]
    assert timedelta(seconds=27) <= quay.next_due - NOW <= timedelta(seconds=33)
    assert c.plan(NOW + timedelta(seconds=5), {}, {}).fetches == ()
    c.record_result(fetch, NOW, col.Outcome(ok=False, error="not_found"))
    assert quay.next_due == NOW + col.NOT_FOUND_FOR
    assert c.plan(NOW + timedelta(minutes=30), {}, {}).fetches == ()
    retry = NOW + timedelta(seconds=40)
    c.record_result(
        fetch, NOW, col.Outcome(ok=False, error="rate_limited", retry_at=retry)
    )
    assert quay.next_due == retry
    c.record_result(fetch, NOW, col.Outcome(ok=False, error="rate_limited"))
    assert quay.next_due == NOW + SCAN


def test_degradation_ladder() -> None:
    c = _collector()
    c.sync_refs({"hot": Q[:1], "warm": Q[1:2], "cold": Q[2:3]})
    signals = {
        "hot": _sig(configured=True, window=True),
        "warm": _sig(configured=True, presence=1),
        "cold": _sig(configured=True, presence=0),
    }
    useful = {
        sid: {ref: timedelta(minutes=5)}
        for sid, ref in zip(signals, Q[:3], strict=False)
    }
    _poll_all(c, NOW, c.plan(NOW, signals, useful))
    for quay in c.quays().values():
        quay.polls = 5
    # 60 + 30 + 4 per hour planned; a little less allowed: the cold stop goes.
    plan = c.plan(NOW, signals, useful, lambda planned: 1.03)
    assert plan.degradation == 1
    assert plan.decisions["cold"].reason is R.QUOTA
    assert plan.decisions["warm"].interest is WARM
    # Much less: warm stretched, hot stretched, warm suspended, then all.
    steps = [
        c.plan(NOW, signals, useful, lambda planned, f=factor: f).degradation
        for factor in (1.03, 1.2, 1.6, 2.5, 4.0, 10.0)
    ]
    # One step at a time, stopping as soon as the quota holds.
    assert steps == sorted(steps)
    assert set(steps) >= {1, 3, 5}
    c.plan(NOW, signals, useful, lambda planned: 1.6)
    assert c.cooldown() == col.EXPLICIT_COOLDOWN_DEGRADED
    plan = c.plan(NOW, signals, useful, lambda planned: 10.0)
    assert plan.decisions["warm"].reason is R.QUOTA
    assert plan.degradation == 5
    delay, _ = c._delay(c.quays()[Q[0]], useful, NOW)
    assert delay <= col.MAX_PLANNED_AGE
    plan = c.plan(NOW, signals, useful)
    assert plan.degradation == 0


@pytest.mark.parametrize(
    ("signals", "factor"),
    [
        ({"a": _sig(configured=True, window=True)}, 1.0),
        ({"a": _sig(configured=True, presence=1)}, 2.0),
        ({"a": _sig(configured=True, presence=0)}, 6.0),
        ({"a": _sig(gate="switch")}, None),
    ],
)
def test_message_factor_follows_highest_level(
    signals: dict[str, Any], factor: float | None
) -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    assert c.plan(NOW, signals, {}).message_factor == factor


def test_message_factor_without_stops() -> None:
    c = _collector()
    assert c.plan(NOW, {}, {}).message_factor == 1.0


def test_passive_plans_only_marked_quays() -> None:
    c = _collector(passive=True)
    c.sync_refs({"a": Q[:2]})
    plan = c.plan(NOW, {"a": _sig()}, {})
    assert plan.decisions["a"].interest is col.Interest.MANUAL
    assert plan.decisions["a"].reason is R.MANUAL
    assert len(plan.fetches) == 2
    _poll_all(c, NOW, plan)
    c.reschedule(NOW, {})
    later = NOW + timedelta(hours=2)
    assert c.plan(later, {"a": _sig()}, {}).fetches == ()
    assert c.stop_interval("a", {}, later) == (None, None)
    assert c.planned_per_hour({}, later) == 0.0
    c.mark_due(Q[:2], later, cooldown=timedelta(seconds=20))
    assert len(c.plan(later, {"a": _sig()}, {}).fetches) == 2
    # Passive too: two quays over two hours at the 60 s scan interval.
    assert c.counters.baseline == 240
    off = c.plan(later, {"a": _sig(gate="switch")}, {})
    assert off.decisions["a"].interest is SUSP


def test_passive_usage() -> None:
    c = _collector(passive=True)
    for day in range(1, 10):
        for _ in range(5):
            c.note_passive_request(date(2026, 12, day), 2)
    requests, days, per_day = c.passive_usage()
    # Only the last 7 days count.
    assert (requests, days, per_day) == (35, 7, 10)


def test_counters_baseline_and_saved() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:2]})
    # At a start, the day counts from the tracker's zero.
    c.counters.roll(date(2026, 12, 14), {})
    c.plan(NOW, {}, {})
    c.plan(NOW + timedelta(hours=1), {}, {})
    assert c.counters.baseline == pytest.approx(120)
    c.counters.roll(date(2026, 12, 14), {"stop_monitoring": 30, "navitia": 2})
    assert c.counters.made == {"stop_monitoring": 30, "navitia": 2}
    assert c.counters.saved() == 90
    assert c.counters.total() == 32
    c.counters.roll(date(2026, 12, 15), {"stop_monitoring": 131})
    assert c.counters.made == {"stop_monitoring": 0}
    assert c.counters.baseline == 0
    assert c.counters.as_dict()["day"] == "2026-12-15"


def test_switched_off_stop_adds_nothing_to_the_baseline() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:2]})
    c.plan(NOW, {"a": _sig(gate="switch")}, {})
    c.plan(NOW + timedelta(hours=1), {"a": _sig(gate="switch")}, {})
    assert c.counters.baseline == 0


def _departure(**fields: Any) -> dict[str, Any]:
    return {
        "line_id": "C09001",
        "expected": (NOW + timedelta(minutes=5)).isoformat(),
        "vehicle_features": [],
        "delay": 0,
        **fields,
    }


def test_dump_load_roundtrip() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:2]})
    _poll_all(c, NOW, c.plan(NOW, {}, {}))
    c.reschedule(NOW, {})
    c.counters.roll(date(2026, 12, 14), {"stop_monitoring": 12})
    c.note_passive_request(date(2026, 12, 14), 2)
    dump = c.dump({Q[0]: [_departure()] * 30}, NOW)
    # JSON only: the store is a file.
    data = json.loads(json.dumps(dump))
    other = _collector()
    other.sync_refs({"a": Q[:2]})
    boards = other.load(data, NOW + timedelta(minutes=5), date(2026, 12, 14))
    assert set(boards) == set(Q[:2])
    fetched, departures = boards[Q[0]]
    assert fetched == NOW
    assert len(departures) == col.RESTORE_MAX_DEPARTURES
    assert other.quays()[Q[0]].restored is True
    assert other.counters.made == {"stop_monitoring": 12}
    assert other.passive_days == {"2026-12-14": [1, 2]}
    # The tracker restarts at zero: today's count goes on from there.
    other.counters.roll(date(2026, 12, 14), {"stop_monitoring": 3})
    assert other.counters.made["stop_monitoring"] == 15
    # A restored quay is not polled at once: it keeps its own schedule
    # (here 15 min: nothing announced).
    plan = other.plan(NOW + timedelta(minutes=5), {}, {})
    assert plan.fetches == ()
    assert other.quays()[Q[0]].next_due == NOW + col.FAR_INTERVAL


def test_load_drops_old_or_invalid_boards() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:3]})
    data = {
        "quays": {
            Q[0]: {
                "fetched": (NOW - timedelta(minutes=31)).isoformat(),
                "departures": [_departure()],
            },
            Q[1]: {
                "fetched": NOW.isoformat(),
                "departures": [
                    _departure(),
                    _departure(expected=3),
                    _departure(nested={"a": 1}),
                    _departure(vehicle_features=[1]),
                    {1: "x", "expected": "x", "line_id": None},
                    _departure(line_id=4),
                    "nope",
                ],
                "empty_streak": "x",
            },
            Q[2]: {"fetched": NOW.isoformat(), "departures": "nope"},
            "unknown": {"fetched": NOW.isoformat(), "departures": []},
        },
        "counters": {"day": "2026-12-13", "made": {"stop_monitoring": 5}},
    }
    boards = c.load(data, NOW, date(2026, 12, 14))
    assert list(boards) == [Q[1]]
    assert len(boards[Q[1]][1]) == 1
    assert c.counters.made == {}


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        "x",
        {"quays": []},
        {"quays": {Q[0]: []}},
        {"quays": {Q[0]: {"fetched": "not a time"}}},
        {"quays": {Q[0]: {"fetched": "2026-12-14T08:00:00"}}},
        {"quays": {Q[0]: {"fetched": 5}}},
        {
            "counters": {
                "day": "2026-12-14",
                "made": [],
                "by_reason": 3,
                "baseline": "x",
            }
        },
        {"counters": {"day": "2026-12-14", "baseline": float("nan")}},
        {"passive_days": {"2026-12-14": [1], "x": "y", "2026-12-13": [True, 2]}},
    ],
)
def test_load_never_raises(data: Any) -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    assert c.load(data, NOW, date(2026, 12, 14)) == {}


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"has_board": False}, "none"),
        ({"failing": True}, "stale"),
        ({"data_age": timedelta(minutes=17)}, "stale"),
        ({"data_age": timedelta(minutes=3), "interval": SCAN}, "stale"),
        ({"restored": True}, "restored"),
        ({"data_age": timedelta(seconds=100)}, "fresh"),
        (
            {"data_age": timedelta(minutes=10), "interval": timedelta(minutes=15)},
            "recent",
        ),
        ({"data_age": None}, "none"),
    ],
)
def test_freshness(fields: dict[str, Any], expected: str) -> None:
    base = {
        "has_board": True,
        "failing": False,
        "restored": False,
        "data_age": timedelta(seconds=30),
        "interval": None,
    }
    assert col.freshness(**{**base, **fields}) == expected


def test_freshness_never_fresh_when_old() -> None:
    for seconds in range(0, 2000, 7):
        state = col.freshness(
            has_board=True,
            failing=False,
            restored=False,
            data_age=timedelta(seconds=seconds),
            interval=None,
        )
        assert state != "fresh" or seconds <= 120


def test_wake_follows_signal_deadlines() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    signals = {
        "a": _sig(
            gate="switch",
            explicit_at=NOW - timedelta(minutes=4),
            watch_until=NOW + timedelta(minutes=3),
            habit_next=NOW + timedelta(hours=2),
        )
    }
    c.plan(NOW, signals, {})
    # The explicit request stops counting in 1 min.
    assert c.wake_at(NOW) == NOW + timedelta(minutes=1)
    # Then the watch ends, then the habit's prewarm (15 min before the peak).
    assert c.wake_at(NOW + timedelta(minutes=2)) == NOW + timedelta(minutes=3)
    assert c.wake_at(NOW + timedelta(minutes=90)) == NOW + timedelta(minutes=105)
    c._signals = {"a": _sig(gate="switch", watch_until=NOW)}
    assert c.wake_at(NOW) == NOW + col.WAKE_MAX


def test_set_mode_and_as_dict() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    c.plan(NOW, {}, {})
    c.set_mode(col.Mode.RESPONSIVE, SCAN)
    info = c.as_dict()
    assert info["mode"] == "responsive"
    assert info["profile"]["hot"] == 30
    assert info["stops"]["a"] == {"interest": "hot", "reason": "default"}
    assert set(info["quays"]) == {Q[0]}
    c.sync_refs({})
    assert c.quays() == {}
    assert c.stop_interval("a", {}, NOW) == (None, None)


def test_timed_sync_makes_open_stops_hot() -> None:
    until = NOW + timedelta(minutes=30)
    sig = _sig(configured=True, presence=0, sync_until=until)
    assert col.decide_interest(sig, ECONOMY, NOW) == (HOT, R.SYNC)
    # The switch still wins; past its end the sync says nothing.
    assert col.decide_interest(_sig(gate="switch", sync_until=until), ECONOMY, NOW) == (
        SUSP,
        R.SWITCH,
    )
    assert col.decide_interest(sig, ECONOMY, until) == (SUSP, R.IDLE)
    c = _collector("economy")
    c.sync_refs({"a": Q[:1]})
    c.sync_until = until
    plan = c.plan(NOW, {"a": _sig(configured=True, presence=0)}, {})
    assert plan.decisions["a"].reason is R.SYNC
    # The end of the sync is a deadline: the level drops on time.
    c.reschedule(NOW, {})
    assert c.wake_at(NOW + timedelta(minutes=29, seconds=50)) <= until + timedelta(
        seconds=5
    )


def test_sync_off_polls_nothing_even_forced() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:2]})
    c.sync_off = True
    c.mark_due(Q[:2], NOW, cooldown=timedelta())
    plan = c.plan(NOW, {"a": _sig()}, {})
    assert plan.fetches == ()
    assert plan.decisions["a"].interest is SUSP
    assert plan.decisions["a"].reason is R.SYNC_OFF
    assert plan.message_factor is None
    assert c.planned_per_hour({}, NOW) == 0.0
    # The request is dropped, not kept for later.
    c.sync_off = False
    assert [f.reason for f in c.plan(NOW, {"a": _sig()}, {}).fetches] == [
        R.DEFAULT,
        R.DEFAULT,
    ]
    assert c.as_dict()["sync_off"] is False


def test_passive_restart_with_a_recent_board_polls_nothing() -> None:
    c = _collector(passive=True)
    c.sync_refs({"a": Q[:2]})
    dump = {
        "quays": {
            Q[0]: {
                "fetched": (NOW - timedelta(minutes=10)).isoformat(),
                "departures": [{"expected": NOW.isoformat(), "line_id": "C09001"}],
            }
        }
    }
    assert Q[0] in c.load(dump, NOW, NOW.date())
    plan = c.plan(NOW, {"a": _sig()}, {})
    # Only the quay with nothing restored is polled.
    assert [f.ref for f in plan.fetches] == [Q[1]]
    _poll_all(c, NOW, plan)
    c.reschedule(NOW, {})
    # An explicit request still polls it.
    c.mark_due(Q[:1], NOW, cooldown=timedelta(seconds=20))
    assert [f.ref for f in c.plan(NOW, {"a": _sig()}, {}).fetches] == [Q[0]]


def test_request_without_poll_is_not_counted_for_the_migration() -> None:
    c = _collector(passive=True)
    c.note_passive_request(date(2026, 12, 14), 0)
    assert c.passive_usage() == (0, 0, 0)


def test_local_refusal_is_not_counted_by_reason() -> None:
    c = _collector()
    c.sync_refs({"a": Q[:1]})
    fetch = col.Fetch(Q[0], R.DEFAULT)
    c.record_result(fetch, NOW, col.Outcome(ok=False, error="rate_limited", sent=False))
    assert c.counters.by_reason == {}
    c.record_result(fetch, NOW, col.Outcome(ok=False, error="rate_limited"))
    assert c.counters.by_reason == {"default": 1}

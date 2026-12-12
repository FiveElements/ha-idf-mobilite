"""Smart collection: when, and how often, each quay is polled.

No Home Assistant import and no relative import: the coordinator feeds it
the signals of each stop (demand.py) and runs the requests it plans; the
tests and the fuzz harness load it by path. Every stop gets an interest
level (hot, warm, cold, suspended) from its signals; the level sets the base
interval of its quays, which the adaptive rule (poll_delay) still stretches
while the first departure one can reach is far away.

What it guarantees, whatever the signals:

- a quay of a stop that is not suspended never waits more than
  MAX_JITTERED_AGE (16 min 30 s) for a planned poll: the cards call a board
  failed after 20 min, the coordinator drops a quay after 30 min;
- never a burst: at most MAX_FETCH_PER_WAKE quays per wake-up, the rest a
  few seconds later, and the client's token bucket behind;
- without any signal configured, a stop is polled as before smart
  collection (balanced and responsive modes).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from enum import StrEnum
import math
import random
from typing import Any, Final
import zlib

# Adaptive polling (lot 1): a quay whose next departure is within
# NEAR_HORIZON is polled at the base interval; beyond, every MID_INTERVAL,
# and every FAR_INTERVAL beyond an hour or with nothing announced (night).
NEAR_HORIZON: Final = timedelta(minutes=20)
MID_INTERVAL: Final = timedelta(minutes=5)
FAR_INTERVAL: Final = timedelta(minutes=15)

# The longest planned wait between two polls of a quay that is not
# suspended, and the same with the jitter on top.
MAX_PLANNED_AGE: Final = timedelta(minutes=15)
MAX_JITTERED_AGE: Final = timedelta(minutes=16, seconds=30)
# Two polls of a quay are at least this far apart, anchors aside.
MIN_GAP: Final = timedelta(seconds=20)
# Quays due within this window are polled together.
GROUP_WINDOW: Final = timedelta(seconds=5)
# At most this many quays per wake-up; the others follow every few seconds.
MAX_FETCH_PER_WAKE: Final = 4
FETCH_STAGGER: Final = timedelta(seconds=2)
# A quay with nothing recent is first polled within this, at a phase of its
# own, so a restart or a level going up does not poll everything at once.
STARTUP_SPREAD: Final = timedelta(seconds=30)
WAKE_MIN: Final = timedelta(seconds=5)
WAKE_MAX: Final = timedelta(minutes=15)
# A hot quay answering nothing is asked again after this, then after
# FAR_INTERVAL: one gap in the feed must not leave the trip without data.
EMPTY_HOT_DELAY: Final = timedelta(minutes=5)
# A quay PRIM does not know (404) is asked again after this.
NOT_FOUND_FOR: Final = timedelta(hours=1)
# A failing quay waits 30 s, 60 s, 120 s... up to 10 min.
QUAY_BACKOFF: Final = timedelta(seconds=30)
QUAY_BACKOFF_MAX: Final = timedelta(minutes=10)
# The first polls of a quay use the base interval: nothing is known yet.
WARMUP_POLLS: Final = 2
# An explicit request polls a quay again only after this (60 s when the
# quota is tight, from degradation step 3).
EXPLICIT_COOLDOWN: Final = timedelta(seconds=20)
EXPLICIT_COOLDOWN_DEGRADED: Final = timedelta(seconds=60)
# Anchors: a poll is placed this long before a leaving time (window of
# +/- ANCHOR_SLACK), so leave_soon and time_to_leave fire on fresh data.
ANCHOR_LEAD: Final = timedelta(seconds=60)
ANCHOR_SLACK: Final = timedelta(seconds=30)
# A walk longer than this is not a walk to the stop (an origin far away,
# the default location of a fresh install): it is ignored.
REACH_MAX: Final = timedelta(hours=1)
# Freshness: "fresh" up to this age.
FRESH_AGE: Final = timedelta(seconds=120)
# Hot from a habit this long before its peak (at least).
IDLE_HORIZON: Final = timedelta(hours=2)
# What a stored board may hold, and how old it may be to come back.
RESTORE_MAX_AGE: Final = timedelta(minutes=30)
RESTORE_MAX_DEPARTURES: Final = 20
# Degradation step 3 never sets the hot interval above this.
DEGRADED_HOT_MAX: Final = timedelta(minutes=3)
HOT_DEGRADE_MAX: Final = 2.0


def poll_delay(
    first_in: timedelta | None, base: timedelta, near: timedelta = NEAR_HORIZON
) -> timedelta:
    """Return how long a quay can wait before its next poll.

    The quay is back to the base interval by the time its next departure is
    near, so an announced delay is seen at least NEAR_HORIZON ahead.
    """
    if first_in is None:
        return max(base, FAR_INTERVAL)
    if first_in <= near:
        return base
    cap = MID_INTERVAL if first_in <= near + timedelta(minutes=40) else FAR_INTERVAL
    return max(base, min(cap, first_in - near))


class Interest(StrEnum):
    """How much a stop is wanted now."""

    HOT = "hot"
    WARM = "warm"
    COLD = "cold"
    SUSPENDED = "suspended"
    # Polling disabled in the entry's system options: polled on request only.
    MANUAL = "manual"


class Reason(StrEnum):
    """Why a stop has its level."""

    EXPLICIT = "explicit"
    WATCH = "watch"
    WINDOW = "window"
    HABIT = "habit"
    PRESENCE = "presence"
    AUTOMATION = "automation"
    DEFAULT = "default"
    NONE = "none"
    SWITCH = "switch"
    IDLE = "idle"
    QUOTA = "quota"
    MANUAL = "manual"
    # Situational sync (sync.py): on for a while, or off for the whole entry.
    SYNC = "sync"
    SYNC_OFF = "sync_off"


class Mode(StrEnum):
    """The collection mode of an entry."""

    ECONOMY = "economy"
    BALANCED = "balanced"
    RESPONSIVE = "responsive"


INTEREST_STATES: Final = [level.value for level in Interest]
FRESHNESS_STATES: Final = ["fresh", "recent", "stale", "restored", "none"]
_RANK: Final = {
    Interest.SUSPENDED: 0,
    Interest.COLD: 1,
    Interest.WARM: 2,
    Interest.HOT: 3,
    Interest.MANUAL: 3,
}


@dataclass(frozen=True, slots=True)
class Profile:
    """The intervals of a mode."""

    hot: timedelta
    warm: timedelta
    cold: timedelta
    auto_idle: bool
    no_signal: Interest
    explicit_hot_for: timedelta
    prewarm: timedelta
    # Message interval factors at the highest level: hot, warm, cold.
    message_factors: tuple[float, float, float]

    def base(self, level: Interest) -> timedelta | None:
        """Return the base interval of a level, None when not polled."""
        if level in (Interest.HOT, Interest.MANUAL):
            return self.hot
        if level is Interest.WARM:
            return self.warm
        if level is Interest.COLD:
            return self.cold
        return None


def profile_for(mode: Mode, scan_interval: timedelta) -> Profile:
    """Return the profile of a mode; scan_interval sets the hot interval."""
    if mode is Mode.ECONOMY:
        return Profile(
            hot=max(scan_interval, timedelta(seconds=90)),
            warm=timedelta(minutes=5),
            cold=timedelta(minutes=15),
            auto_idle=True,
            no_signal=Interest.COLD,
            explicit_hot_for=timedelta(minutes=5),
            prewarm=timedelta(minutes=10),
            message_factors=(2, 3, 12),
        )
    if mode is Mode.RESPONSIVE:
        return Profile(
            hot=max(timedelta(seconds=30), scan_interval / 2),
            warm=timedelta(seconds=60),
            cold=timedelta(minutes=5),
            auto_idle=False,
            no_signal=Interest.HOT,
            explicit_hot_for=timedelta(minutes=10),
            prewarm=timedelta(minutes=20),
            message_factors=(1, 1, 3),
        )
    return Profile(
        hot=scan_interval,
        warm=timedelta(minutes=2),
        cold=timedelta(minutes=15),
        auto_idle=False,
        no_signal=Interest.HOT,
        explicit_hot_for=timedelta(minutes=5),
        prewarm=timedelta(minutes=15),
        message_factors=(1, 2, 6),
    )


@dataclass(frozen=True, slots=True)
class StopSignals:
    """What the house says about one stop, at one time.

    configured: at least one signal source exists (a demand entity, a known
    presence). Habits and automations only raise the level: a stop with
    neither configured keeps the behaviour of before smart collection.
    """

    gate: str = "open"
    configured: bool = False
    window: bool = False
    watch_until: datetime | None = None
    presence: int | None = None
    explicit_at: datetime | None = None
    habit_now: float = 0.0
    habit_next: datetime | None = None
    automation_floor: bool = False
    walk: timedelta | None = None
    margin: timedelta = timedelta()
    warn_before: timedelta = timedelta()
    leave_at: datetime | None = None
    # Situational sync on until then (timed mode of the entry).
    sync_until: datetime | None = None

    @property
    def reach(self) -> timedelta:
        """Return how long it takes to get on a departure from home."""
        if self.walk is None or self.walk > REACH_MAX:
            return timedelta()
        return self.walk + self.margin


# Habit scores of habits.py, repeated: no relative import here.
HOT_SCORE: Final = 2.0
WARM_SCORE: Final = 1.0


def prewarm(sig: StopSignals, profile: Profile) -> timedelta:
    """Return how long before a habit peak a stop gets hot."""
    return max(profile.prewarm, sig.reach + timedelta(minutes=5))


def decide_interest(
    sig: StopSignals, profile: Profile, now: datetime
) -> tuple[Interest, Reason]:
    """Return the level of a stop and why: the first rule that applies."""
    if sig.gate != "open":
        return Interest.SUSPENDED, Reason.SWITCH
    # Timed sync: the user said the trip is on, whatever the habits say.
    if sig.sync_until is not None and sig.sync_until > now:
        return Interest.HOT, Reason.SYNC
    if (
        sig.explicit_at is not None
        and now - sig.explicit_at <= profile.explicit_hot_for
    ):
        return Interest.HOT, Reason.EXPLICIT
    if sig.watch_until is not None and sig.watch_until > now:
        return Interest.HOT, Reason.WATCH
    if sig.window:
        return Interest.HOT, Reason.WINDOW
    if sig.habit_now >= HOT_SCORE or (
        sig.habit_next is not None and sig.habit_next - now <= prewarm(sig, profile)
    ):
        return Interest.HOT, Reason.HABIT
    if sig.presence is not None and sig.presence > 0:
        return Interest.WARM, Reason.PRESENCE
    if sig.habit_now >= WARM_SCORE:
        return Interest.WARM, Reason.HABIT
    level: Interest
    reason: Reason
    if not sig.configured:
        level, reason = profile.no_signal, Reason.DEFAULT
    elif (
        profile.auto_idle
        and sig.presence == 0
        and (sig.habit_next is None or sig.habit_next - now > IDLE_HORIZON)
    ):
        level, reason = Interest.SUSPENDED, Reason.IDLE
    else:
        level, reason = Interest.COLD, Reason.NONE
    # An automation reading the stop would otherwise read old data.
    if sig.automation_floor and _RANK[level] < _RANK[Interest.WARM]:
        return Interest.WARM, Reason.AUTOMATION
    return level, reason


def phase(ref: str, interval: timedelta) -> timedelta:
    """Return a stable share of an interval for a quay.

    crc32, not hash(): hash() is salted at every start, and the phases
    must stay spread the same way from one start to the next.
    """
    return interval * ((zlib.crc32(ref.encode()) % 1000) / 1000)


def anchors(sig: StopSignals) -> list[datetime]:
    """Return when polls are wanted for the leave alerts of a stop."""
    if sig.leave_at is None:
        return []
    result = [sig.leave_at - ANCHOR_LEAD]
    if sig.warn_before > timedelta():
        result.insert(0, sig.leave_at - sig.warn_before - ANCHOR_LEAD)
    return result


def freshness(
    *,
    has_board: bool,
    failing: bool,
    restored: bool,
    data_age: timedelta | None,
    interval: timedelta | None,
) -> str:
    """Return how fresh the board of a stop is (FRESHNESS_STATES)."""
    if not has_board or data_age is None:
        return "none"
    if (
        failing
        or data_age > MAX_JITTERED_AGE
        or (interval is not None and data_age > interval * 1.1 + timedelta(seconds=30))
    ):
        return "stale"
    if restored:
        return "restored"
    if data_age <= FRESH_AGE:
        return "fresh"
    return "recent"


@dataclass(slots=True)
class QuayState:
    """The polling state of one quay."""

    ref: str
    fetched: datetime | None = None
    # The board came from the store and was not polled since the start.
    restored: bool = False
    empty_streak: int = 0
    failures: int = 0
    polls: int = 0
    not_found_until: datetime | None = None
    # None: never scheduled.
    next_due: datetime | None = None
    # Due at the next plan whatever its level (explicit request, refresh).
    forced: Reason | None = None
    # Polled and answered: to be scheduled from its new board.
    pending: bool = False
    # Waiting after a failure (backoff, rate limit): never pulled in.
    backing_off: bool = False


@dataclass(frozen=True, slots=True)
class StopDecision:
    """The level of a stop and its interval."""

    interest: Interest
    reason: Reason
    # Base of its quays before the adaptive rule; None when not polled.
    interval: timedelta | None
    next_poll: datetime | None = None


@dataclass(frozen=True, slots=True)
class Fetch:
    """One request to send now."""

    ref: str
    reason: Reason


@dataclass(frozen=True, slots=True)
class Plan:
    """What to poll now, and the levels behind it."""

    fetches: tuple[Fetch, ...]
    decisions: Mapping[str, StopDecision]
    # None: no stop is active, the messages need no refresh.
    message_factor: float | None
    degradation: int


@dataclass(frozen=True, slots=True)
class Outcome:
    """The answer to one fetch."""

    ok: bool
    # No departure one could take (valid answer).
    empty: bool = False
    error: str | None = None  # not_found, rate_limited, auth, other
    retry_at: datetime | None = None
    # False when the client refused it locally (API blocked): it cost nothing.
    sent: bool = True


@dataclass(slots=True)
class Counters:
    """Requests of the current local day, made and saved."""

    day: date | None = None
    made: dict[str, int] = field(default_factory=dict)
    by_reason: dict[str, int] = field(default_factory=dict)
    # What a fixed poll of every quay at the scan interval would have made.
    baseline: float = 0.0
    # Totals of the quota tracker at the start of the day.
    _start: dict[str, int] = field(default_factory=dict)

    def roll(self, day: date, totals: Mapping[str, int]) -> None:
        """Start a new day at local midnight, then follow the totals."""
        if self.day != day:
            # At midnight the day starts from the totals so far; at a start
            # (no day yet) from the tracker's zero.
            # The polls of the first plan, counted before the first roll,
            # belong to the day that starts.
            if self.day is not None:
                self._start = dict(totals)
                self.by_reason = {}
                self.baseline = 0.0
            else:
                self._start = {}
            self.day = day
            self.made = {}
        for api, total in totals.items():
            # A count restored from the store goes on from the tracker's zero.
            start = self._start.setdefault(api, -self.made.get(api, 0))
            self.made[api] = max(total - start, 0)

    def saved(self) -> int:
        """Return the stop-monitoring requests saved against the baseline."""
        return max(0, round(self.baseline) - self.made.get("stop_monitoring", 0))

    def total(self) -> int:
        """Return every request of the day."""
        return sum(self.made.values())

    def as_dict(self) -> dict[str, Any]:
        """Return the counters, for the store and diagnostics."""
        return {
            "day": self.day.isoformat() if self.day else None,
            "made": dict(self.made),
            "by_reason": dict(self.by_reason),
            "baseline": round(self.baseline, 1),
            "saved": self.saved(),
        }


_JSON_SCALARS: Final = (str, int, float, bool, type(None))


def valid_departure(value: Any) -> bool:
    """Return True for a stored departure the coordinator can show.

    The store is a file: a hand-edited or truncated one must not put
    anything but plain values on a board.
    """
    if not isinstance(value, dict) or not isinstance(value.get("expected"), str):
        return False
    if not isinstance(value.get("line_id"), (str, type(None))):
        return False
    for key, item in value.items():
        if not isinstance(key, str):
            return False
        if isinstance(item, list):
            if not all(isinstance(element, str) for element in item):
                return False
        elif not isinstance(item, _JSON_SCALARS):
            return False
    return True


def _parse_time(value: Any) -> datetime | None:
    """Parse a stored ISO time with its offset, None when unusable."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _int(value: Any) -> int:
    """Return a stored count, 0 when unusable."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class Collector:
    """Decide when each quay of an entry is polled."""

    def __init__(
        self,
        mode: Mode,
        scan_interval: timedelta,
        *,
        passive: bool,
        adaptive: bool = True,
        rng: random.Random | None = None,
    ) -> None:
        """Start with no quay; sync_refs adds them."""
        self.mode = mode
        self.scan_interval = scan_interval
        self.profile = profile_for(mode, scan_interval)
        self.passive = passive
        self.adaptive = adaptive
        self._rng = rng or random.Random()
        self._quays: dict[str, QuayState] = {}
        self._stops: dict[str, tuple[str, ...]] = {}
        self._signals: dict[str, StopSignals] = {}
        self.decisions: dict[str, StopDecision] = {}
        self.degradation = 0
        self.counters = Counters()
        self._last_plan: datetime | None = None
        self._last_baseline: datetime | None = None
        # Situational sync of the entry (sync.py): off polls nothing at all,
        # forced quays included; sync_until keeps every open stop hot.
        self.sync_off = False
        self.sync_until: datetime | None = None
        # Effective profile after degradation (the base one at step 0).
        self._effective = self.profile
        # Last resort (step 5): every interval stretched by what is left.
        self._uniform = 1.0
        # Days with explicit requests in passive mode: {day: [requests, polls]}.
        self.passive_days: dict[str, list[int]] = {}

    def set_mode(self, mode: Mode, scan_interval: timedelta) -> None:
        """Change the mode (options changed)."""
        self.mode = mode
        self.scan_interval = scan_interval
        self.profile = self._effective = profile_for(mode, scan_interval)

    def quays(self) -> Mapping[str, QuayState]:
        """Return the state of every quay."""
        return self._quays

    def sync_refs(self, stops: Mapping[str, Sequence[str]]) -> None:
        """Follow the quays of the current stops (subentries)."""
        self._stops = {sid: tuple(refs) for sid, refs in stops.items()}
        wanted = {ref for refs in self._stops.values() for ref in refs}
        for ref in list(self._quays):
            if ref not in wanted:
                del self._quays[ref]
        for ref in sorted(wanted):
            self._quays.setdefault(ref, QuayState(ref))

    def cooldown(self) -> timedelta:
        """Return the cooldown of an explicit request."""
        return (
            EXPLICIT_COOLDOWN_DEGRADED if self.degradation >= 3 else EXPLICIT_COOLDOWN
        )

    def mark_due(
        self,
        refs: Iterable[str],
        now: datetime,
        *,
        cooldown: timedelta,
        reason: Reason = Reason.EXPLICIT,
    ) -> list[str]:
        """Have quays polled at the next plan, unless polled very recently."""
        marked: list[str] = []
        for ref in refs:
            quay = self._quays.get(ref)
            if quay is None:
                continue
            if quay.fetched is not None and now - quay.fetched < cooldown:
                continue
            quay.forced = reason
            marked.append(ref)
        return marked

    def _stops_of(self, ref: str) -> list[str]:
        """Return the stops following a quay."""
        return [sid for sid, refs in self._stops.items() if ref in refs]

    def _quay_level(self, ref: str) -> tuple[Interest, list[str]]:
        """Return the highest level of the stops following a quay."""
        best = Interest.SUSPENDED
        stops: list[str] = []
        for sid in self._stops_of(ref):
            decision = self.decisions.get(sid)
            if decision is None or decision.interest is Interest.SUSPENDED:
                continue
            stops.append(sid)
            if _RANK[decision.interest] > _RANK[best]:
                best = decision.interest
        return best, stops

    def _delay(
        self,
        quay: QuayState,
        first_useful: Mapping[str, Mapping[str, timedelta | None]],
        now: datetime,
        *,
        with_anchors: bool = True,
    ) -> tuple[timedelta | None, bool]:
        """Return the wait after a poll of a quay, and whether an anchor set it.

        The shortest over the stops following it; None when all are
        suspended. Without anchors: the steady interval, for a rate.
        """
        best: timedelta | None = None
        anchored = False
        for sid in self._stops_of(quay.ref):
            decision = self.decisions.get(sid)
            if decision is None:
                continue
            base = self._effective.base(decision.interest)
            if base is None:
                continue
            sig = self._signals.get(sid, StopSignals())
            delay = base
            if self.adaptive and quay.polls > WARMUP_POLLS:
                near = max(NEAR_HORIZON, sig.reach + timedelta(minutes=10))
                delay = poll_delay(first_useful.get(sid, {}).get(quay.ref), base, near)
            if quay.empty_streak == 1 and decision.interest is Interest.HOT:
                delay = min(delay, max(EMPTY_HOT_DELAY, base))
            delay = min(delay * self._uniform, MAX_PLANNED_AGE)
            stop_anchored = False
            if with_anchors and _RANK[decision.interest] >= _RANK[Interest.WARM]:
                for anchor in anchors(sig):
                    if anchor - now > timedelta() and anchor - now < delay:
                        delay, stop_anchored = anchor - now, True
                        break
            if best is None or delay < best:
                best, anchored = delay, stop_anchored
        return best, anchored

    def _jitter(self, delay: timedelta) -> timedelta:
        """Spread a delay by +/- 10 %, within the planned age ceiling."""
        jittered = delay * self._rng.uniform(0.9, 1.1)
        return min(max(jittered, MIN_GAP), MAX_JITTERED_AGE)

    def _decide(self, now: datetime) -> dict[str, StopDecision]:
        """Return the level of every stop with the current profile."""
        decisions: dict[str, StopDecision] = {}
        for sid in self._stops:
            sig = self._signals.get(sid, StopSignals())
            if self.sync_off:
                decisions[sid] = StopDecision(Interest.SUSPENDED, Reason.SYNC_OFF, None)
                continue
            if self.sync_until is not None and sig.sync_until is None:
                sig = replace(sig, sync_until=self.sync_until)
            if self.passive:
                level, reason = (
                    (Interest.SUSPENDED, Reason.SWITCH)
                    if sig.gate != "open"
                    else (Interest.MANUAL, Reason.MANUAL)
                )
            else:
                level, reason = decide_interest(sig, self.profile, now)
            decisions[sid] = StopDecision(level, reason, None)
        return decisions

    def _planned_per_hour(
        self,
        first_useful: Mapping[str, Mapping[str, timedelta | None]],
        now: datetime,
    ) -> float:
        """Return the requests per hour the current levels plan."""
        total = 0.0
        for quay in self._quays.values():
            # An anchor is a single poll: a leave time a second away must not
            # read as 3600 requests an hour and suspend every stop for quota.
            delay, _ = self._delay(quay, first_useful, now, with_anchors=False)
            if delay is not None and delay > timedelta():
                total += 3600 / max(delay.total_seconds(), 1)
        return total

    def _degrade(
        self,
        first_useful: Mapping[str, Mapping[str, timedelta | None]],
        stretch: Callable[[float], float],
        now: datetime,
    ) -> None:
        """Lower the levels step by step until the quota holds.

        1: cold stops suspended; 2: warm interval stretched; 3: hot
        interval stretched (at most twice, 3 min); 4: warm stops suspended;
        5: every interval stretched by what is still missing (the ceiling
        of MAX_PLANNED_AGE holds).
        """
        self._effective = self.profile
        self._uniform = 1.0
        self.degradation = 0
        planned = self._planned_per_hour(first_useful, now)
        factor = stretch(planned) if planned > 0 else 1.0
        if not math.isfinite(factor) or factor <= 1.0:
            return
        allowed = planned / factor
        for step in range(1, 5):
            self.degradation = step
            if step in (1, 4):
                level = Interest.COLD if step == 1 else Interest.WARM
                for sid, decision in list(self.decisions.items()):
                    if decision.interest is level:
                        self.decisions[sid] = StopDecision(
                            Interest.SUSPENDED, Reason.QUOTA, None
                        )
            elif step == 2:
                self._effective = replace(
                    self._effective,
                    warm=min(self.profile.warm * factor, MAX_PLANNED_AGE),
                )
            else:
                hot = self.profile.hot
                self._effective = replace(
                    self._effective,
                    hot=max(
                        hot, min(hot * min(factor, HOT_DEGRADE_MAX), DEGRADED_HOT_MAX)
                    ),
                )
            if self._planned_per_hour(first_useful, now) <= allowed:
                return
        # Still too much (only hot stops, a nearly spent quota): stretch
        # every interval as before smart collection, within the ceiling.
        self.degradation = 5
        remaining = self._planned_per_hour(first_useful, now)
        if remaining > 0 and allowed > 0:
            self._uniform = remaining / allowed

    def plan(
        self,
        now: datetime,
        signals: Mapping[str, StopSignals],
        first_useful: Mapping[str, Mapping[str, timedelta | None]],
        stretch: Callable[[float], float] = lambda planned: 1.0,
    ) -> Plan:
        """Decide the level of each stop and the quays to poll now.

        first_useful: per stop and quay, the wait until the first departure
        one can still reach (None: nothing announced).
        """
        self._signals = dict(signals)
        self._levels(first_useful, stretch, now)
        # Passive too: on request only is the mode that saves the most.
        self.accrue_baseline(now)
        self._last_plan = now

        due: list[tuple[datetime, int, QuayState, Reason]] = []
        for quay in self._quays.values():
            level, stops = self._quay_level(quay.ref)
            if quay.forced is not None:
                # A request never overrides a switch turned off, nor the
                # sync turned off: "off" means no request at all. It does
                # wake a stop asleep (idle) or held back by the quota.
                if not self.sync_off and self._gate_open(quay.ref):
                    due.append((now, 0, quay, quay.forced))
                quay.forced = None
                continue
            if not stops or (self.passive and quay.next_due is not None):
                continue
            if quay.not_found_until is not None and now < quay.not_found_until:
                continue
            if self.passive:
                if quay.fetched is not None:
                    # A board restored from the store (less than 30 min
                    # old): a restart or a reload costs no request.
                    quay.next_due = now
                    continue
                # Never polled yet (first refresh): due now.
                due.append((now, 0, quay, Reason.MANUAL))
                continue
            self._pull_in(quay, level, first_useful, now)
            if quay.next_due is not None and quay.next_due <= now + GROUP_WINDOW:
                reason = self._best_reason(stops)
                due.append((quay.next_due, -_RANK[level], quay, reason))

        due.sort(key=lambda item: (item[0], item[1], item[2].ref))
        fetches: list[Fetch] = []
        waiting = 0
        for _when, _rank, quay, reason in due:
            # Explicit requests (and every request in passive mode) go at
            # once: the client's token bucket spaces them. Other polls, the
            # first ones after a start included, are capped per wake-up.
            urgent = reason in (Reason.EXPLICIT, Reason.MANUAL)
            timer_fetches = sum(
                1 for f in fetches if f.reason not in (Reason.EXPLICIT, Reason.MANUAL)
            )
            if not urgent and timer_fetches >= MAX_FETCH_PER_WAKE:
                waiting += 1
                quay.next_due = now + FETCH_STAGGER * (
                    1 + (waiting - 1) // MAX_FETCH_PER_WAKE
                )
                continue
            fetches.append(Fetch(quay.ref, reason))

        return Plan(
            fetches=tuple(fetches),
            decisions=dict(self.decisions),
            message_factor=self._message_factor(),
            degradation=self.degradation,
        )

    def _levels(
        self,
        first_useful: Mapping[str, Mapping[str, timedelta | None]],
        stretch: Callable[[float], float],
        now: datetime,
    ) -> None:
        """Set the level of every stop, degraded to what the quota allows."""
        self.decisions = self._decide(now)
        if not self.passive:
            self._degrade(first_useful, stretch, now)

    def _gate_open(self, ref: str) -> bool:
        """Return True when a stop following a quay has its switch on."""
        return any(
            self._signals.get(sid, StopSignals()).gate == "open"
            for sid in self._stops_of(ref)
        )

    def _best_reason(self, stops: Sequence[str]) -> Reason:
        """Return the reason of the highest stop among some."""
        best = max(stops, key=lambda sid: _RANK[self.decisions[sid].interest])
        return self.decisions[best].reason

    def _pull_in(
        self,
        quay: QuayState,
        level: Interest,
        first_useful: Mapping[str, Mapping[str, timedelta | None]],
        now: datetime,
    ) -> None:
        """Bring a quay's next poll closer when its level went up.

        Its next poll was planned with the old level; a stop turning hot
        (a window opens) must not wait for a 15 min cold poll. A quay never
        scheduled, or restored from the store, gets a phase of its own
        within STARTUP_SPREAD (a third of it when hot).
        """
        if quay.backing_off:
            return
        delay, anchored = self._delay(quay, first_useful, now)
        if delay is None:
            return
        spread = min(phase(quay.ref, delay), STARTUP_SPREAD)
        if level is Interest.HOT:
            spread = spread / 3
        if quay.fetched is None:
            if quay.next_due is None:
                quay.next_due = now
            return
        target = quay.fetched + delay
        if quay.next_due is None:
            quay.next_due = max(target, now + spread)
            return
        if anchored:
            if target < quay.next_due:
                quay.next_due = max(target, now)
            return
        # Planned with a longer interval than the current one: pull it in,
        # never later than it already is (an overdue quay stays due).
        if quay.next_due > target + delay * 0.1:
            quay.next_due = min(quay.next_due, max(target, now + spread))

    def _message_factor(self) -> float | None:
        """Return the factor of the message interval, None when all sleep."""
        levels = [d.interest for d in self.decisions.values()]
        if not levels:
            return 1.0
        if Interest.HOT in levels or Interest.MANUAL in levels:
            return float(self.profile.message_factors[0])
        if Interest.WARM in levels:
            return float(self.profile.message_factors[1])
        if Interest.COLD in levels:
            return float(self.profile.message_factors[2])
        return None

    def accrue_baseline(self, now: datetime) -> None:
        """Count what a fixed poll at the scan interval would have made.

        Called at every plan and every minute: in passive mode a plan may
        not run for hours, and the count must not wait for it.
        """
        last = self._last_baseline
        self._last_baseline = now
        if last is None or now <= last:
            return
        elapsed = (now - last).total_seconds()
        open_quays = {
            ref
            for sid, refs in self._stops.items()
            if self._signals.get(sid, StopSignals()).gate == "open"
            for ref in refs
        }
        self.counters.baseline += (
            len(open_quays) * elapsed / max(self.scan_interval.total_seconds(), 1)
        )

    def record_result(self, fetch: Fetch, now: datetime, outcome: Outcome) -> None:
        """Note the answer to a fetch, and when to try again on failure."""
        quay = self._quays.get(fetch.ref)
        if outcome.sent:
            # A request the client refused locally cost nothing.
            self.counters.by_reason[fetch.reason.value] = (
                self.counters.by_reason.get(fetch.reason.value, 0) + 1
            )
        if quay is None:
            return
        if outcome.ok:
            quay.fetched = now
            quay.restored = False
            quay.failures = 0
            quay.polls += 1
            quay.not_found_until = None
            quay.empty_streak = quay.empty_streak + 1 if outcome.empty else 0
            quay.pending = True
            quay.backing_off = False
            return
        quay.backing_off = True
        if outcome.error == "not_found":
            quay.not_found_until = now + NOT_FOUND_FOR
            quay.next_due = quay.not_found_until
        elif outcome.error == "rate_limited":
            quay.next_due = outcome.retry_at or now + self.scan_interval
        else:
            quay.failures += 1
            backoff = min(
                QUAY_BACKOFF * 2 ** min(quay.failures - 1, 10), QUAY_BACKOFF_MAX
            )
            quay.next_due = now + backoff * self._rng.uniform(0.9, 1.1)

    def reschedule(
        self,
        now: datetime,
        first_useful: Mapping[str, Mapping[str, timedelta | None]],
        stretch: Callable[[float], float] | None = None,
    ) -> datetime:
        """Schedule the quays just polled; return when to wake up next.

        The answers just received carry fresh quota figures: with stretch,
        the levels are degraded again before scheduling.
        """
        if stretch is not None:
            self._levels(first_useful, stretch, now)
        for quay in self._quays.values():
            if not quay.pending:
                continue
            quay.pending = False
            delay, anchored = self._delay(quay, first_useful, now)
            if delay is None:
                # Every stop following it is suspended: the level going up
                # pulls it in again.
                delay, anchored = MAX_PLANNED_AGE, False
            quay.next_due = now + (delay if anchored else self._jitter(delay))
        return self.wake_at(now)

    def wake_at(self, now: datetime) -> datetime:
        """Return when the next plan is needed."""
        dues: list[datetime] = []
        for quay in self._quays.values():
            _level, stops = self._quay_level(quay.ref)
            if stops and quay.next_due is not None:
                dues.append(quay.next_due)
        deadlines: list[datetime] = []
        for sid, sig in self._signals.items():
            decision = self.decisions.get(sid)
            if (
                decision is not None
                and _RANK[decision.interest] >= _RANK[Interest.WARM]
            ):
                deadlines.extend(anchors(sig))
            if sig.explicit_at is not None:
                deadlines.append(sig.explicit_at + self.profile.explicit_hot_for)
            if sig.watch_until is not None:
                deadlines.append(sig.watch_until)
            if sig.habit_next is not None:
                deadlines.append(sig.habit_next - prewarm(sig, self.profile))
        # A quay overdue is polled at the next wake-up; a signal deadline
        # already past changes nothing any more.
        if self.sync_until is not None:
            deadlines.append(self.sync_until)
        later = [when for when in [*dues, *deadlines] if when > now]
        wake = min(later, default=now + WAKE_MAX)
        if any(when <= now for when in dues):
            wake = now
        return min(max(wake, now + WAKE_MIN), now + WAKE_MAX)

    def stop_interval(
        self,
        sid: str,
        first_useful: Mapping[str, Mapping[str, timedelta | None]],
        now: datetime,
    ) -> tuple[timedelta | None, datetime | None]:
        """Return the shortest wait of a stop's quays, and its next poll."""
        decision = self.decisions.get(sid)
        if decision is None or decision.interest in (
            Interest.SUSPENDED,
            Interest.MANUAL,
        ):
            return None, None
        delays: list[timedelta] = []
        dues: list[datetime] = []
        for ref in self._stops.get(sid, ()):
            quay = self._quays.get(ref)
            if quay is None:
                continue
            delay, _ = self._delay(quay, first_useful, now)
            if delay is not None:
                delays.append(delay)
            if quay.next_due is not None:
                dues.append(quay.next_due)
        return min(delays, default=None), min(dues, default=None)

    def planned_per_hour(
        self, first_useful: Mapping[str, Mapping[str, timedelta | None]], now: datetime
    ) -> float:
        """Return the requests per hour of the current plan (quota sensor)."""
        if self.passive or self.sync_off:
            return 0.0
        return self._planned_per_hour(first_useful, now)

    def note_passive_request(self, day: date, polls: int) -> None:
        """Count an explicit request in passive mode (migration proposal).

        Only a request that polled: an automation calling every minute,
        most of it within the cooldown, must not read as 1440 a day.
        """
        if polls <= 0:
            return
        key = day.isoformat()
        counts = self.passive_days.setdefault(key, [0, 0])
        counts[0] += 1
        counts[1] += polls
        cutoff = (day - timedelta(days=6)).isoformat()
        for old in [k for k in self.passive_days if k < cutoff]:
            del self.passive_days[old]

    def passive_usage(self) -> tuple[int, int, int]:
        """Return explicit requests, distinct days and polls per day (7 days)."""
        requests = sum(counts[0] for counts in self.passive_days.values())
        days = sum(1 for counts in self.passive_days.values() if counts[0] > 0)
        polls = sum(counts[1] for counts in self.passive_days.values())
        return requests, days, round(polls / days) if days else 0

    def as_dict(self) -> dict[str, Any]:
        """Return the state of the collector, for diagnostics."""
        return {
            "mode": self.mode.value,
            "passive": self.passive,
            "sync_off": self.sync_off,
            "sync_until": self.sync_until.isoformat() if self.sync_until else None,
            "adaptive": self.adaptive,
            "degradation": self.degradation,
            "profile": {
                "hot": self.profile.hot.total_seconds(),
                "warm": self.profile.warm.total_seconds(),
                "cold": self.profile.cold.total_seconds(),
                "auto_idle": self.profile.auto_idle,
            },
            "stops": {
                sid: {
                    "interest": decision.interest.value,
                    "reason": decision.reason.value,
                }
                for sid, decision in self.decisions.items()
            },
            "quays": {
                ref: {
                    "fetched": quay.fetched.isoformat() if quay.fetched else None,
                    "restored": quay.restored,
                    "empty_streak": quay.empty_streak,
                    "failures": quay.failures,
                    "next_due": quay.next_due.isoformat() if quay.next_due else None,
                    "not_found_until": quay.not_found_until.isoformat()
                    if quay.not_found_until
                    else None,
                }
                for ref, quay in self._quays.items()
            },
            "counters": self.counters.as_dict(),
        }

    def dump(
        self, boards: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime
    ) -> dict[str, Any]:
        """Return what survives a restart: boards, counters, passive usage."""
        quays: dict[str, Any] = {}
        for ref, quay in self._quays.items():
            if quay.fetched is None:
                continue
            quays[ref] = {
                "fetched": quay.fetched.isoformat(),
                "empty_streak": quay.empty_streak,
                "departures": [
                    dict(dep)
                    for dep in list(boards.get(ref, []))[:RESTORE_MAX_DEPARTURES]
                ],
            }
        return {
            "saved_at": now.isoformat(),
            "quays": quays,
            "counters": self.counters.as_dict(),
            "passive_days": {k: list(v) for k, v in self.passive_days.items()},
        }

    def load(
        self, data: Any, now: datetime, today: date
    ) -> dict[str, tuple[datetime, list[dict[str, Any]]]]:
        """Read a dump; return the boards still worth showing.

        Never raises: a broken store only costs what it held.
        """
        boards: dict[str, tuple[datetime, list[dict[str, Any]]]] = {}
        if not isinstance(data, dict):
            return boards
        quays = data.get("quays")
        for ref, raw in quays.items() if isinstance(quays, dict) else []:
            quay = self._quays.get(ref) if isinstance(ref, str) else None
            if quay is None or not isinstance(raw, dict):
                continue
            fetched = _parse_time(raw.get("fetched"))
            if fetched is None or not timedelta() <= now - fetched < RESTORE_MAX_AGE:
                continue
            departures = raw.get("departures")
            if not isinstance(departures, list):
                continue
            kept = [
                dict(dep)
                for dep in departures[:RESTORE_MAX_DEPARTURES]
                if valid_departure(dep)
            ]
            quay.fetched = fetched
            quay.restored = True
            quay.empty_streak = min(_int(raw.get("empty_streak")), 10)
            # Restored boards count as known: no warm-up at the base interval.
            quay.polls = WARMUP_POLLS + 1
            boards[ref] = (fetched, kept)
        counters = data.get("counters")
        if isinstance(counters, dict) and counters.get("day") == today.isoformat():
            made = counters.get("made")
            by_reason = counters.get("by_reason")
            self.counters.day = today
            self.counters.made = {
                str(k): _int(v)
                for k, v in (made.items() if isinstance(made, dict) else [])
            }
            self.counters.by_reason = {
                str(k): _int(v)
                for k, v in (by_reason.items() if isinstance(by_reason, dict) else [])
            }
            baseline = counters.get("baseline")
            if isinstance(baseline, (int, float)) and math.isfinite(baseline):
                self.counters.baseline = max(float(baseline), 0.0)
            # The tracker restarts from zero: today's counts stay, and the
            # start is set again at the first roll.
            self.counters._start = {}
        days = data.get("passive_days")
        if isinstance(days, dict):
            for key, counts in days.items():
                if (
                    isinstance(key, str)
                    and isinstance(counts, list)
                    and len(counts) == 2
                ):
                    self.passive_days[key] = [_int(counts[0]), _int(counts[1])]
        return boards

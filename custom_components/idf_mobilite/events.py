"""Events of a stop, found by comparing what it published from one time to the next.

No Home Assistant import: the coordinator feeds a detector the board of a
stop after every poll and every minute, and gets back the events to fire.
The first evaluation only takes a reference, so a restart or a reload never
replays a burst of events; leave_soon and time_to_leave fire once per
departure, keyed by its journey (or line, destination and timetable time,
which stay put when the delay changes).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

EVENT_TYPES: Final = [
    "disruption_started",
    "disruption_ended",
    "departure_cancelled",
    "departure_delayed",
    "leave_soon",
    "time_to_leave",
]
# Departures further away are not followed: a delay announced two hours
# ahead says little.
HORIZON: Final = timedelta(minutes=60)
# What is remembered of a departure is dropped this long after its latest
# known time (aimed or expected, whichever is later).
FORGET_AFTER: Final = timedelta(hours=1)
# A departure from a poll older than this fires nothing: after the sync
# stops, or a quay that keeps failing, the cache holds times nobody checks
# any more (a cancellation would go unseen).
STALE_AFTER: Final = timedelta(minutes=5)
TITLE_LENGTH: Final = 120

type Event = tuple[str, dict[str, Any]]


def _when(value: Any) -> datetime | None:
    """Parse an ISO time published by the coordinator."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def departure_key(dep: Mapping[str, Any]) -> str:
    """Return a key of a departure that survives a change of delay."""
    journey = dep.get("journey_ref")
    if isinstance(journey, str) and journey:
        return journey
    line = dep.get("line_id") or dep.get("line_ref") or ""
    when = dep.get("aimed") or dep.get("expected") or ""
    return f"{line}|{dep.get('destination') or ''}|{when}"


def _delay(dep: Mapping[str, Any]) -> int | None:
    """Return the delay of a departure in minutes, None without real time."""
    delay = dep.get("delay")
    if dep.get("realtime") is False or isinstance(delay, bool):
        return None
    return delay if isinstance(delay, int) else None


def _latest(dep: Mapping[str, Any]) -> datetime | None:
    """Return the later of the aimed and expected times of a departure."""
    times = [t for t in (_when(dep.get("aimed")), _when(dep.get("expected"))) if t]
    return max(times, default=None)


def _stale(dep: Mapping[str, Any], now: datetime) -> bool:
    """Return True when a departure comes from a poll too old to act on."""
    observed = _when(dep.get("observed_at"))
    return observed is not None and now - observed > STALE_AFTER


def _departure_data(dep: Mapping[str, Any]) -> dict[str, Any]:
    """Return what an event says about a departure."""
    return {
        "journey_ref": dep.get("journey_ref"),
        "line_id": dep.get("line_id"),
        "line": dep.get("line_label"),
        "destination": dep.get("destination"),
        "platform": dep.get("platform"),
        "aimed": dep.get("aimed"),
        "expected": dep.get("expected"),
        # When the quay was polled: how old the news is.
        "observed_at": dep.get("observed_at"),
    }


def _message_data(msg: Mapping[str, Any]) -> dict[str, Any]:
    """Return what an event says about a disruption: never its full text."""
    title = msg.get("title") or str(msg.get("text") or "")[:TITLE_LENGTH]
    return {
        "message_id": msg.get("id"),
        "lines": list(msg.get("lines") or []),
        "line_names": list(msg.get("line_names") or []),
        "title": str(title)[:TITLE_LENGTH],
        "effect": msg.get("effect"),
        "category": msg.get("category"),
        "valid_until": msg.get("valid_until"),
    }


@dataclass(slots=True)
class _Seen:
    """What was announced about one departure."""

    when: datetime | None
    cancelled: bool = False
    delay: int = 0
    fired: set[str] = field(default_factory=set)


@dataclass(slots=True)
class EventDetector:
    """Compare the successive boards of one stop."""

    delay_threshold: int = 5
    _ready: bool = False
    _disruptions: dict[str, dict[str, Any]] = field(default_factory=dict)
    _departures: dict[str, _Seen] = field(default_factory=dict)

    def reset(self) -> None:
        """Forget everything: the next evaluation takes a new reference."""
        self._ready = False
        self._disruptions.clear()
        self._departures.clear()

    def evaluate(
        self,
        departures: Iterable[Mapping[str, Any]],
        messages: Iterable[Mapping[str, Any]],
        now: datetime,
        *,
        messages_failed: bool = False,
        leave: Mapping[str, Any] | None = None,
        leaves: Iterable[Mapping[str, Any]] = (),
    ) -> list[Event]:
        """Return the events since the last evaluation.

        messages_failed: the messages could not be refreshed, so a message
        that went missing may still run; it does not end a disruption.
        leave, leaves: the departures one can walk to, each with leave_in
        and warn_before. Every one gets its own leave_soon and
        time_to_leave: an alert filtered on a line must fire even when
        another line leaves first. A target with late set lost its leaving
        time (the departure came earlier): it only gets the time_to_leave
        owed after a leave_soon.

        The first evaluation does not look at the leaving times: marking
        them fired there would silence the alert of a bus to take now,
        right after a restart or the sync turned on.
        """
        events: list[Event] = []
        self._compare_messages(messages, events, messages_failed=messages_failed)
        self._compare_departures(departures, now, events)
        if self._ready:
            for target in [*leaves, *([leave] if leave is not None else [])]:
                self._check_leave(target, now, events)
        self._forget(now)
        first = not self._ready
        self._ready = True
        return [] if first else events

    def _compare_messages(
        self,
        messages: Iterable[Mapping[str, Any]],
        events: list[Event],
        *,
        messages_failed: bool,
    ) -> None:
        """Note the disruptions that started or ended."""
        current = {
            str(msg["id"]): dict(msg)
            for msg in messages
            if msg.get("severity") == "perturbation" and msg.get("id")
        }
        for message_id, msg in current.items():
            if message_id not in self._disruptions:
                events.append(("disruption_started", _message_data(msg)))
        for message_id, msg in list(self._disruptions.items()):
            if message_id in current:
                continue
            if messages_failed:
                # Unknown, not ended: keep it until the messages answer.
                current[message_id] = msg
                continue
            data = _message_data(msg)
            events.append(
                (
                    "disruption_ended",
                    {
                        key: data[key]
                        for key in ("message_id", "lines", "line_names", "title")
                    },
                )
            )
        self._disruptions = current

    def _seen(self, dep: Mapping[str, Any]) -> _Seen:
        """Return what was announced about a departure."""
        key = departure_key(dep)
        latest = _latest(dep)
        seen = self._departures.get(key)
        if seen is None:
            seen = self._departures[key] = _Seen(when=latest)
        elif latest is not None and (seen.when is None or latest > seen.when):
            # A departure an hour late is still on the board: forgetting it
            # at its timetable time would fire its events again every minute.
            seen.when = latest
        return seen

    def _compare_departures(
        self,
        departures: Iterable[Mapping[str, Any]],
        now: datetime,
        events: list[Event],
    ) -> None:
        """Note the departures newly cancelled or further delayed.

        Only the departures on the board are compared: one that vanished
        with a failing quay is neither cancelled nor delayed.
        """
        for dep in departures:
            when = _when(dep.get("expected")) or _when(dep.get("aimed"))
            if when is None or when > now + HORIZON or _stale(dep, now):
                continue
            seen = self._seen(dep)
            if dep.get("status") == "cancelled":
                if not seen.cancelled:
                    seen.cancelled = True
                    events.append(("departure_cancelled", _departure_data(dep)))
                continue
            delay = _delay(dep)
            if delay is None or self.delay_threshold <= 0:
                continue
            if delay >= max(seen.delay, 0) + self.delay_threshold:
                events.append(
                    (
                        "departure_delayed",
                        {
                            **_departure_data(dep),
                            "delay": delay,
                            "previous_delay": seen.delay,
                        },
                    )
                )
                seen.delay = delay

    def _check_leave(
        self, leave: Mapping[str, Any], now: datetime, events: list[Event]
    ) -> None:
        """Fire leave_soon, then time_to_leave, once for the departure."""
        minutes = leave.get("leave_in")
        warn_before = leave.get("warn_before")
        if not isinstance(minutes, int) or not isinstance(warn_before, int):
            return
        if _stale(leave, now):
            return
        seen = self._seen(leave)
        late = leave.get("late") is True
        if late:
            # Announced earlier than at its leave_soon: its leaving time
            # went by between two polls. The alert is owed, at once.
            if "leave_soon" not in seen.fired or "time_to_leave" in seen.fired:
                return
            minutes = 0
        if minutes == 0:
            kind = "time_to_leave"
        elif minutes <= warn_before:
            kind = "leave_soon"
        else:
            return
        if kind in seen.fired:
            return
        # warned: a leave_soon came first. An alert set to warn ahead of
        # time takes a time_to_leave that came without one (a departure
        # first seen at its leaving time).
        warned = "leave_soon" in seen.fired
        # A departure first seen at leave time gets its time_to_leave, but
        # never a late leave_soon after it.
        seen.fired.update({"leave_soon", kind})
        events.append(
            (
                kind,
                {
                    **_departure_data(leave),
                    "departure": leave.get("expected"),
                    "departure_time": leave.get("departure_time"),
                    "leave_at": leave.get("leave_at"),
                    "leave_in": minutes,
                    "walk_time": leave.get("walk_time"),
                    "late": late,
                    "warned": warned,
                },
            )
        )

    def _forget(self, now: datetime) -> None:
        """Drop the departures long gone: the memory stays bounded.

        when follows the latest time announced, so a departure still on the
        board, however late, is never forgotten.
        """
        for key, seen in list(self._departures.items()):
            if seen.when is None or seen.when < now - FORGET_AFTER:
                del self._departures[key]

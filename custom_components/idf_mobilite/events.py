"""Events of a stop, found by comparing what it published from one time to the next.

No Home Assistant import: the coordinator feeds a detector the board of a
stop after every poll and every minute, and gets back the events to fire.
The first evaluation only takes a reference, so a restart or a reload never
replays a burst of events, unless the detector starts from what it saved
(dump / restore): then a disruption announced before the restart is not
announced again, and one that started meanwhile is. leave_soon and
time_to_leave fire once per departure, keyed by its journey and timetable
time (or line, destination and timetable time), which stay put when the
delay changes.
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
# A departure with neither journey nor timetable time is the one already
# known on the same line, destination and quay within this window: its
# expected time slips with the delay, and a key built on it would announce
# the same bus again at every slip.
LOOSE_WINDOW: Final = timedelta(minutes=3)
# What was saved is not trusted after this long: a disruption announced a
# week ago is announced again rather than kept forever.
MEMORY_MAX_AGE: Final = timedelta(days=7)
TITLE_LENGTH: Final = 120

type Event = tuple[str, dict[str, Any]]
type _Loose = tuple[str, str, str]


def _when(value: Any) -> datetime | None:
    """Parse an ISO time published by the coordinator."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def departure_key(dep: Mapping[str, Any]) -> str | None:
    """Return a key of a departure that survives a change of delay.

    The journey with its timetable minute: a loop bus passing twice on the
    same journey is two departures (as in the parser's dedupe). None when
    the departure has neither journey nor timetable time: only its
    expected time would tell it apart, and that one moves.
    """
    journey = dep.get("journey_ref")
    aimed = dep.get("aimed")
    aimed = aimed if isinstance(aimed, str) else ""
    if isinstance(journey, str) and journey:
        return f"{journey}|{aimed[:16]}"
    if not aimed:
        return None
    line = dep.get("line_id") or dep.get("line_ref") or ""
    return f"{line}|{dep.get('destination') or ''}|{aimed}"


def _loose_identity(dep: Mapping[str, Any]) -> _Loose:
    """Return what a departure without a key is matched on."""
    return (
        str(dep.get("line_id") or dep.get("line_ref") or ""),
        str(dep.get("destination") or ""),
        str(dep.get("stop_ref") or ""),
    )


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
        # The short name (Z for the RER Z): an alert may be filtered on it.
        "line_name": dep.get("line_name"),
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


def _stored_disruption(msg: Mapping[str, Any]) -> dict[str, Any]:
    """Return what is saved of a disruption: what its end event says."""
    data = _message_data(msg)
    return {
        key: data[key]
        for key in ("message_id", "lines", "line_names", "title", "valid_until")
    }


def _strings(value: Any) -> list[str]:
    """Return the strings of a stored list, nothing else."""
    return (
        [item for item in value if isinstance(item, str)]
        if isinstance(value, list)
        else []
    )


@dataclass(slots=True)
class _Seen:
    """What was announced about one departure."""

    when: datetime | None
    cancelled: bool = False
    delay: int = 0
    fired: set[str] = field(default_factory=set)
    # A departure without a key: what it is matched on, and its last
    # expected time.
    loose: _Loose | None = None
    anchor: datetime | None = None


@dataclass(slots=True)
class EventDetector:
    """Compare the successive boards of one stop."""

    delay_threshold: int = 5
    _ready: bool = False
    _disruptions: dict[str, dict[str, Any]] = field(default_factory=dict)
    _departures: dict[str, _Seen] = field(default_factory=dict)
    # Departures without a key matched in this evaluation (the board and
    # the leave targets are copies of the same departure), and those first
    # seen in it: they fire nothing yet.
    _matched: dict[tuple[_Loose, str], str | None] = field(default_factory=dict)
    _fresh: set[str] = field(default_factory=set)
    # Something worth saving changed since the last dump.
    changed: bool = False

    def reset(self) -> None:
        """Forget everything: the next evaluation takes a new reference."""
        self._ready = False
        self._disruptions.clear()
        self._departures.clear()
        self.changed = True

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

        The first evaluation of a new detector fires nothing but the
        time_to_leave of a departure to leave for now (leave_in 0): the
        sync turned on, or Home Assistant restarted, during that minute,
        and the next minute would find it late, never warned, and owe it
        nothing.
        """
        self._matched.clear()
        self._fresh.clear()
        events: list[Event] = []
        self._compare_messages(messages, events, messages_failed=messages_failed)
        self._compare_departures(departures, now, events)
        first = not self._ready
        if first:
            events.clear()
        for target in [*leaves, *([leave] if leave is not None else [])]:
            if first and (target.get("leave_in") != 0 or target.get("late") is True):
                continue
            self._check_leave(target, now, events)
        self._forget(now)
        self._ready = True
        if events:
            self.changed = True
        return events

    def owed_leaves(
        self, leaves: Iterable[Mapping[str, Any]], now: datetime
    ) -> list[Event]:
        """Return the time_to_leave owed after a leave_soon, and nothing else.

        The sync is off: nothing is polled and the other events are frozen,
        but an alert already warned must still say when to leave, from the
        cache, as long as that cache is fresh (STALE_AFTER).
        """
        if not self._ready:
            return []
        self._matched.clear()
        self._fresh.clear()
        events: list[Event] = []
        for target in leaves:
            key = departure_key(target)
            if key is None:
                key = self._find_loose(target)
            seen = self._departures.get(key) if key is not None else None
            if (
                seen is None
                or "leave_soon" not in seen.fired
                or "time_to_leave" in seen.fired
            ):
                continue
            self._check_leave(target, now, events)
        if events:
            self.changed = True
        return events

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
        if current.keys() != self._disruptions.keys():
            self.changed = True
        self._disruptions = current

    def _find_loose(self, dep: Mapping[str, Any]) -> str | None:
        """Return the key of the known departure a keyless one is, if any.

        The closest one of the same line, destination and quay within
        LOOSE_WINDOW of its expected time, each matched once per evaluation.
        """
        expected = _when(dep.get("expected"))
        if expected is None:
            return None
        identity = _loose_identity(dep)
        cached = self._matched.get((identity, expected.isoformat()), "")
        if cached != "":
            return cached
        taken = {key for key in self._matched.values() if key}
        best: tuple[timedelta, str] | None = None
        for key, seen in self._departures.items():
            if seen.loose != identity or seen.anchor is None or key in taken:
                continue
            gap = abs(seen.anchor - expected)
            if gap <= LOOSE_WINDOW and (best is None or gap < best[0]):
                best = (gap, key)
        found = best[1] if best else None
        self._matched[(identity, expected.isoformat())] = found
        return found

    def _seen(self, dep: Mapping[str, Any]) -> _Seen | None:
        """Return what was announced about a departure.

        None for a departure without a key seen for the first time: it is
        remembered, but fires nothing until it is recognised.
        """
        key = departure_key(dep)
        latest = _latest(dep)
        if key is None:
            expected = _when(dep.get("expected"))
            if expected is None:
                return None
            found = self._find_loose(dep)
            if found is None:
                identity = _loose_identity(dep)
                found = "~" + "|".join((*identity, expected.isoformat()))
                self._departures[found] = _Seen(
                    when=latest, loose=identity, anchor=expected
                )
                self._matched[(identity, expected.isoformat())] = found
                self._fresh.add(found)
                self.changed = True
            if found in self._fresh:
                return None
            seen = self._departures[found]
            seen.anchor = expected
        elif key in self._departures:
            seen = self._departures[key]
        else:
            seen = self._departures[key] = _Seen(when=latest)
            self.changed = True
            return seen
        if latest is not None and (seen.when is None or latest > seen.when):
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
            if seen is None:
                continue
            if dep.get("status") == "cancelled":
                if not seen.cancelled:
                    seen.cancelled = True
                    self.changed = True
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
                self.changed = True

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
        if seen is None:
            return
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
                self.changed = True

    def dump(self, now: datetime) -> dict[str, Any]:
        """Return what must survive a restart: what was announced.

        The disruptions current at the last evaluation (id and what their
        end event says, never their text), and the departures still
        remembered with what fired for them.
        """
        self.changed = False
        return {
            "saved_at": now.isoformat(),
            "disruptions": {
                message_id: _stored_disruption(msg)
                for message_id, msg in self._disruptions.items()
            },
            "departures": {
                key: {
                    "when": seen.when.isoformat() if seen.when else None,
                    "cancelled": seen.cancelled,
                    "delay": seen.delay,
                    "fired": sorted(seen.fired),
                    "loose": list(seen.loose) if seen.loose else None,
                    "anchor": seen.anchor.isoformat() if seen.anchor else None,
                }
                for key, seen in self._departures.items()
            },
        }

    @classmethod
    def restore(
        cls, stored: Any, now: datetime, *, delay_threshold: int = 5
    ) -> EventDetector | None:
        """Return a detector that starts from what was saved, None if unusable.

        It is ready at once: its first evaluation announces what is new
        since the save, not a blank reference. Anything malformed is
        dropped; a save older than MEMORY_MAX_AGE is not used; an expired
        disruption is forgotten.
        """
        if not isinstance(stored, dict):
            return None
        saved_at = _when(stored.get("saved_at"))
        if saved_at is None or saved_at > now or now - saved_at > MEMORY_MAX_AGE:
            return None
        detector = cls(delay_threshold=delay_threshold, _ready=True)
        disruptions = stored.get("disruptions")
        for message_id, raw in (
            disruptions.items() if isinstance(disruptions, dict) else ()
        ):
            if not isinstance(message_id, str) or not isinstance(raw, dict):
                continue
            valid_until = _when(raw.get("valid_until"))
            if valid_until is not None and valid_until < now:
                continue
            title = raw.get("title")
            detector._disruptions[message_id] = {
                "id": message_id,
                "severity": "perturbation",
                "lines": _strings(raw.get("lines")),
                "line_names": _strings(raw.get("line_names")),
                "title": title if isinstance(title, str) else "",
                "valid_until": raw.get("valid_until")
                if isinstance(raw.get("valid_until"), str)
                else None,
            }
        departures = stored.get("departures")
        for key, raw in departures.items() if isinstance(departures, dict) else ():
            if not isinstance(key, str) or not isinstance(raw, dict):
                continue
            delay = raw.get("delay")
            loose = _strings(raw.get("loose"))
            detector._departures[key] = _Seen(
                when=_when(raw.get("when")),
                cancelled=raw.get("cancelled") is True,
                delay=delay
                if isinstance(delay, int) and not isinstance(delay, bool)
                else 0,
                fired={
                    kind
                    for kind in _strings(raw.get("fired"))
                    if kind in ("leave_soon", "time_to_leave")
                },
                loose=(loose[0], loose[1], loose[2]) if len(loose) == 3 else None,
                anchor=_when(raw.get("anchor")),
            )
        detector._forget(now)
        detector.changed = False
        return detector

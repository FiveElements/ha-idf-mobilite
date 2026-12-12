"""What a board shows at a given minute, computed from the last answers.

No Home Assistant import and no request: the entities call these every
minute between two polls, so the next departure and the minutes left keep
up with the clock. The rules mirror the Lovelace cards (time.ts, traffic.ts),
so an automation and a card never disagree about the next departure.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
import math
from typing import Any, Final

# Statuses of a departure nobody can catch any more.
NOT_RUNNING_STATUSES: Final = frozenset(
    {"cancelled", "departed", "missed", "notExpected"}
)
# A departure stays on the board this long after its time, as on the cards.
GONE_AFTER: Final = timedelta(minutes=1)
# Delay from which a departure the operator calls on time is late.
DELAYED_FROM_MINUTES: Final = 2

NEXT_STATUSES: Final = ["on_time", "delayed", "early", "at_stop", "theoretical"]
# Worst last.
TRAFFIC_STATUSES: Final = ["ok", "info", "warn", "stop"]
_TRAFFIC_RANK: Final = {status: rank for rank, status in enumerate(TRAFFIC_STATUSES)}


def _when(value: Any) -> datetime | None:
    """Parse an ISO time published by the coordinator."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def departure_time(departure: Mapping[str, Any]) -> datetime | None:
    """Return the expected time of a departure, else its aimed time."""
    return _when(departure.get("expected")) or _when(departure.get("aimed"))


def is_running(departure: Mapping[str, Any]) -> bool:
    """Return True when a departure can still be caught.

    Neither cancelled, departed, missed nor skipped, and taking passengers.
    """
    return (
        departure.get("status") not in NOT_RUNNING_STATUSES
        and departure.get("boarding") is not False
    )


def is_gone(departure: Mapping[str, Any], now: datetime) -> bool:
    """Return True when the time of a departure is more than a minute past.

    A departure without a readable time is never gone.
    """
    when = departure_time(departure)
    return when is not None and when < now - GONE_AFTER


def upcoming(
    departures: Iterable[Mapping[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    """Return the departures not yet gone, in order; cancelled ones stay."""
    return [dict(dep) for dep in departures if not is_gone(dep, now)]


def first_running(
    departures: Iterable[Mapping[str, Any]], now: datetime
) -> dict[str, Any] | None:
    """Return the next departure that can be caught."""
    return next(
        (dict(dep) for dep in departures if is_running(dep) and not is_gone(dep, now)),
        None,
    )


def minutes_until(departure: Mapping[str, Any], now: datetime) -> int | None:
    """Return the whole minutes before a departure, never negative."""
    when = departure_time(departure)
    if when is None:
        return None
    return max(0, math.floor((when - now).total_seconds() / 60))


def next_status(departure: Mapping[str, Any] | None) -> str | None:
    """Return how the next departure runs: one of NEXT_STATUSES."""
    if departure is None:
        return None
    if departure.get("at_stop") is True or departure.get("status") == "arrived":
        return "at_stop"
    if departure.get("realtime") is False:
        return "theoretical"
    status = departure.get("status")
    delay = departure.get("delay")
    delay = delay if isinstance(delay, int) and not isinstance(delay, bool) else 0
    if status == "delayed" or delay >= DELAYED_FROM_MINUTES:
        return "delayed"
    if status == "early" or delay <= -DELAYED_FROM_MINUTES:
        return "early"
    return "on_time"


def traffic_status(messages: Sequence[Mapping[str, Any]]) -> str:
    """Return the traffic status of some messages, like the cards do.

    stop: an interruption (category interrupted, or no service with the
    severity of a disruption); warn: a disruption; info: any other message;
    ok: none. A lift or escalator out of order is NO_SERVICE too, but with
    the severity information: it must not read as an interrupted line.
    """
    if not messages:
        return "ok"
    if any(_interrupted(message) for message in messages):
        return "stop"
    if any(message.get("severity") == "perturbation" for message in messages):
        return "warn"
    return "info"


def _interrupted(message: Mapping[str, Any]) -> bool:
    """Return whether a message interrupts its line, as the cards read it."""
    if message.get("category") == "interrupted":
        return True
    return (
        message.get("effect") == "NO_SERVICE"
        and message.get("severity") == "perturbation"
    )


def worst_traffic_status(statuses: Iterable[str]) -> str:
    """Return the worst of some traffic statuses, ok for none."""
    return max(statuses, key=lambda status: _TRAFFIC_RANK.get(status, 0), default="ok")

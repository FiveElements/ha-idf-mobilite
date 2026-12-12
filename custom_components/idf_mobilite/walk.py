"""Walking time from a zone to a stop, and when to leave for a departure.

Pure functions, no Home Assistant import and no request: the coordinator
calls them at every poll and every minute between two polls, and the fuzz
harness loads this module by path. Nothing here logs: coordinates go in,
only rounded distances and minutes come out.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import math
from typing import Any, Final

EARTH_RADIUS_M: Final = 6_371_008.8
# Published distances are rounded to this: less precision about where home
# is, no loss for deciding when to leave.
DISTANCE_ROUNDING_M: Final = 10

type Coords = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Walk:
    """The walk to one quay."""

    # Metres; None when unknown (fixed time and no coordinates).
    distance: int | None
    seconds: int
    # "estimate" or "manual".
    source: str


def haversine(a: Coords, b: Coords) -> float:
    """Return the great-circle distance between two points, in metres."""
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def _number(value: Any) -> float | None:
    """Return a finite float from a number or a decimal string."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def valid_coords(lat: Any, lon: Any) -> Coords | None:
    """Return a usable position, None when out of bounds or (0, 0).

    (0, 0) is the usual blank of GTFS data, not a place in Île-de-France.
    """
    latitude, longitude = _number(lat), _number(lon)
    if latitude is None or longitude is None:
        return None
    if abs(latitude) > 90 or abs(longitude) > 180:
        return None
    if latitude == 0 and longitude == 0:
        return None
    return latitude, longitude


def coords_from_row(row: Mapping[str, Any]) -> Coords | None:
    """Return the position of a quay from an open data row.

    pointgeo / arrgeopoint ({"lat", "lon"}) first, else stop_lat / stop_lon
    (decimal strings in GTFS).
    """
    for key in ("pointgeo", "arrgeopoint"):
        point = row.get(key)
        if isinstance(point, Mapping):
            coords = valid_coords(point.get("lat"), point.get("lon"))
            if coords is not None:
                return coords
    return valid_coords(row.get("stop_lat"), row.get("stop_lon"))


def coords_from_stored(value: Any) -> Coords | None:
    """Return a position stored in a subentry: a dict or a [lat, lon] pair."""
    if isinstance(value, Mapping):
        return valid_coords(value.get("latitude"), value.get("longitude"))
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return valid_coords(value[0], value[1])
    return None


def estimate(distance_m: float, speed_kmh: float, detour: float) -> Walk:
    """Return the walk for a straight-line distance.

    Streets are longer than the straight line by the detour factor (1.3 in
    most towns).
    """
    distance = round(distance_m * detour)
    speed = max(speed_kmh, 0.1) / 3.6
    return Walk(
        distance=distance, seconds=math.ceil(distance / speed), source="estimate"
    )


def manual(minutes: int, distance_m: float | None, detour: float) -> Walk:
    """Return a walk of a fixed time; the distance is for display only."""
    distance = round(distance_m * detour) if distance_m is not None else None
    return Walk(distance=distance, seconds=minutes * 60, source="manual")


def rounded_distance(distance: int | None) -> int | None:
    """Return a distance rounded to DISTANCE_ROUNDING_M."""
    if distance is None:
        return None
    return int(round(distance / DISTANCE_ROUNDING_M) * DISTANCE_ROUNDING_M)


def floor_minute(when: datetime) -> datetime:
    """Return a time with its seconds dropped."""
    return when.replace(second=0, microsecond=0)


def leave_at(expected: datetime, walk_s: int, margin_s: int) -> datetime:
    """Return when to leave for a departure, rounded down to the minute.

    Down: the advice is to leave a little early, never late.
    """
    return floor_minute(expected - timedelta(seconds=walk_s + margin_s))


def parse_time(value: Any) -> datetime | None:
    """Parse an ISO time published by the coordinator."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def next_reachable(
    departures: Iterable[Mapping[str, Any]],
    now: datetime,
    lines: Collection[str] = (),
) -> dict[str, Any] | None:
    """Return the first departure one can still walk to in time.

    Running, with a leave_at not yet past (within the current minute), and
    on one of the lines when some are given.
    """
    floor = floor_minute(now)
    candidates: list[tuple[datetime, dict[str, Any]]] = []
    for dep in departures:
        if dep.get("running") is False or dep.get("status") == "cancelled":
            continue
        if lines and dep.get("line_id") not in lines:
            continue
        leave = parse_time(dep.get("leave_at"))
        expected = parse_time(dep.get("expected"))
        if leave is None or expected is None or leave < floor:
            continue
        candidates.append((expected, dict(dep)))
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[0])[1]


def leave_in(target_leave_at: datetime, now: datetime) -> int:
    """Return the minutes before leaving, rounded up, never negative.

    Up: "leave in 0 min" means now, not in 59 seconds, so the time_to_leave
    event fires at the advised minute and not before.
    """
    return max(0, math.ceil((target_leave_at - now).total_seconds() / 60))

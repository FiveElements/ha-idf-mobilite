"""Parsing of PRIM answers (SIRI Lite and Navitia).

No Home Assistant import: the tests and the fuzz harness load it on its own.
Every field is read defensively, because PRIM omits, nests or wraps fields
differently from one operator to the next; a malformed visit is skipped,
never allowed to fail the whole board.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import html
import re
from typing import Any
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")

_LINE_ID_RE = re.compile(r"(C\d{5})")
_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_SPACES_RE = re.compile(r"[ \t\xa0]+")

# Navitia effects that count as a disruption.
DISRUPTIVE_EFFECTS = frozenset(
    {
        "NO_SERVICE",
        "REDUCED_SERVICE",
        "SIGNIFICANT_DELAYS",
        "DETOUR",
        "MODIFIED_SERVICE",
        "STOP_MOVED",
    }
)


def unwrap(value: Any) -> Any:
    """Unwrap SIRI `{"value": x}` and `[{"value": x}]` envelopes."""
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        return value.get("value")
    return value


def _text(value: Any) -> str | None:
    """Return an unwrapped scalar as a string, or None."""
    value = unwrap(value)
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    return str(value)


def _dicts(value: Any) -> list[dict[str, Any]]:
    """Return the dict items of a list (or a lone dict), dropping the rest."""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _get(value: Any, key: str) -> Any:
    """Return value[key] when value is a dict, else None."""
    return value.get(key) if isinstance(value, dict) else None


def _deliveries(payload: Any, kind: str) -> list[dict[str, Any]]:
    """Return the deliveries of a SIRI answer, whatever its shape."""
    return _dicts(_get(_get(_get(payload, "Siri"), "ServiceDelivery"), kind))


def parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO 8601 (SIRI) date into an aware UTC datetime."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    try:
        return parsed.astimezone(UTC)
    except OverflowError:
        return None


def parse_navitia_datetime(value: Any) -> datetime | None:
    """Parse a Navitia date (`20241201T083000`, Paris time)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%S")
        return parsed.replace(tzinfo=PARIS).astimezone(UTC)
    except ValueError, OverflowError:
        return None


def line_id_from_ref(ref: Any) -> str | None:
    """Extract the line id (`C01742`) from any line reference."""
    if not isinstance(ref, str) or not ref:
        return None
    match = _LINE_ID_RE.search(ref)
    return match.group(1) if match else None


def line_ref(line_id: str) -> str:
    """Return the SIRI reference of a line."""
    return f"STIF:Line::{line_id}:"


def monitoring_ref_from_stop_id(stop_id: str) -> str:
    """Convert an IDFM stop id into a SIRI MonitoringRef.

    - IDFM:12345 -> STIF:StopPoint:Q:12345: (quay)
    - IDFM:monomodalStopPlace:45102 -> STIF:StopArea:SP:45102: (stop area)
    - STIF:... is kept, with its trailing colon.
    """
    value = stop_id.strip()
    if value.startswith("STIF:"):
        return value if value.endswith(":") else f"{value}:"
    parts = [part for part in value.split(":") if part]
    if not parts or not parts[-1].isascii() or not parts[-1].isdigit():
        raise ValueError(f"Unrecognised stop id: {stop_id}")
    code = parts[-1]
    if "monomodalStopPlace" in value or "StopArea" in value:
        return f"STIF:StopArea:SP:{code}:"
    return f"STIF:StopPoint:Q:{code}:"


def _iso(value: datetime | None) -> str | None:
    """Return an ISO string or None."""
    return value.isoformat() if value else None


def clean_text(value: Any) -> str:
    """Strip HTML from a message and normalise its whitespace."""
    if not isinstance(value, str) or not value:
        return ""
    text = html.unescape(_TAG_RE.sub("", _BR_RE.sub("\n", value)))
    lines = [_SPACES_RE.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def parse_stop_monitoring(
    payload: Any, now: datetime, *, grace: timedelta = timedelta(minutes=1)
) -> list[dict[str, Any]]:
    """Turn a stop-monitoring answer into a sorted list of departures."""
    departures: list[dict[str, Any]] = []
    for delivery in _deliveries(payload, "StopMonitoringDelivery"):
        for visit in _dicts(delivery.get("MonitoredStopVisit")):
            departure = _parse_visit(visit, now, grace)
            if departure is not None:
                departures.append(departure)
    return sort_and_dedupe_departures(departures)


def _parse_visit(
    visit: dict[str, Any], now: datetime, grace: timedelta
) -> dict[str, Any] | None:
    """Turn one MonitoredStopVisit into a departure, or None to skip it."""
    journey = visit.get("MonitoredVehicleJourney")
    journey = journey if isinstance(journey, dict) else {}
    call = journey.get("MonitoredCall")
    call = call if isinstance(call, dict) else {}

    expected = parse_datetime(call.get("ExpectedDepartureTime")) or parse_datetime(
        call.get("ExpectedArrivalTime")
    )
    aimed = parse_datetime(call.get("AimedDepartureTime")) or parse_datetime(
        call.get("AimedArrivalTime")
    )
    when = expected or aimed
    if when is None or when < now - grace:
        return None

    status = (
        _text(call.get("DepartureStatus"))
        or _text(call.get("ArrivalStatus"))
        or ("onTime" if expected else "noReport")
    )
    delay = (
        round((expected - aimed).total_seconds() / 60) if expected and aimed else None
    )
    raw_line_ref = _text(journey.get("LineRef"))
    return {
        "line_id": line_id_from_ref(raw_line_ref),
        "line_ref": raw_line_ref,
        "destination": _text(call.get("DestinationDisplay"))
        or _text(journey.get("DestinationName"))
        or "",
        "direction": _text(journey.get("DirectionName")) or "",
        "expected": _iso(when),
        "aimed": _iso(aimed),
        "delay": delay,
        "status": status,
        "realtime": expected is not None,
        "platform": _text(call.get("ArrivalPlatformName"))
        or _text(call.get("DeparturePlatformName")),
        "at_stop": call.get("VehicleAtStop") is True,
        "mission": _text(journey.get("JourneyNote")),
        "train_number": _text(_get(journey.get("TrainNumbers"), "TrainNumberRef")),
        "stop_ref": _text(visit.get("MonitoringRef")),
    }


def sort_and_dedupe_departures(
    departures: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Sort by time and drop duplicates (same line, destination and time).

    A stop area and one of its quays can both be monitored; the same
    vehicle then appears twice.
    """
    seen: set[tuple[Any, ...]] = set()
    result: list[dict[str, Any]] = []
    for departure in sorted(departures, key=lambda dep: dep["expected"] or ""):
        key = (departure["line_id"], departure["destination"], departure["expected"])
        if key in seen:
            continue
        seen.add(key)
        result.append(departure)
    return result


def _severity_from_channel(channel: str) -> str:
    """Map a SIRI info channel to a severity."""
    lowered = channel.lower()
    if "perturbation" in lowered:
        return "perturbation"
    if "commercial" in lowered:
        return "commercial"
    return "information"


def parse_general_messages(payload: Any, now: datetime) -> list[dict[str, Any]]:
    """Turn a SIRI general-message answer into a list of messages."""
    messages: list[dict[str, Any]] = []
    for delivery in _deliveries(payload, "GeneralMessageDelivery"):
        for info in _dicts(delivery.get("InfoMessage")):
            valid_until = parse_datetime(info.get("ValidUntilTime"))
            if valid_until and valid_until < now:
                continue
            content = info.get("Content")
            content = content if isinstance(content, dict) else {}
            texts = [
                clean_text(_text(message.get("MessageText")))
                for message in _dicts(content.get("Message"))
            ]
            texts = [text for text in texts if text]
            if not texts:
                continue
            # PRIM sends a short and a long variant; the long one is the body.
            text = max(texts, key=len)
            title = min(texts, key=len)
            lines = sorted(
                {
                    line_id
                    for item in _dicts(content.get("LineRef"))
                    if (line_id := line_id_from_ref(_text(item)))
                }
            )
            channel = _text(info.get("InfoChannelRef")) or "Information"
            identifier = _text(info.get("InfoMessageIdentifier")) or f"gm-{text[:64]}"
            messages.append(
                {
                    "id": identifier,
                    "channel": channel,
                    "severity": _severity_from_channel(channel),
                    "title": title if title != text else "",
                    "text": text,
                    "lines": lines,
                    "valid_until": _iso(valid_until),
                    "effect": None,
                    "source": "siri",
                }
            )
    return messages


def parse_navitia_line_reports(
    payload: Any, now: datetime, line_id: str
) -> list[dict[str, Any]]:
    """Turn a Navitia line_reports answer into a list of messages."""
    messages: list[dict[str, Any]] = []
    for disruption in _dicts(_get(payload, "disruptions")):
        if disruption.get("status") not in (None, "active"):
            continue
        spans = [
            (
                parse_navitia_datetime(period.get("begin")) or now,
                parse_navitia_datetime(period.get("end")) or now,
            )
            for period in _dicts(disruption.get("application_periods"))
        ]
        if spans and not any(begin <= now <= end for begin, end in spans):
            continue

        title = ""
        body = ""
        for message in _dicts(disruption.get("messages")):
            types = _get(message.get("channel"), "types")
            types = types if isinstance(types, list) else []
            text = clean_text(message.get("text"))
            if "title" in types and not title:
                title = text
            elif ("web" in types or "mobile" in types) and len(text) > len(body):
                body = text
        text = body or title
        if not text:
            continue

        severity = disruption.get("severity")
        severity = severity if isinstance(severity, dict) else {}
        effect = _text(severity.get("effect")) or ""
        end = max((end for _, end in spans), default=None)
        messages.append(
            {
                "id": _text(disruption.get("disruption_id"))
                or _text(disruption.get("id"))
                or f"nav-{text[:64]}",
                "channel": _text(severity.get("name")) or "Information",
                "severity": "perturbation"
                if effect in DISRUPTIVE_EFFECTS
                else "information",
                "title": title if title != text else "",
                "text": text,
                "lines": [line_id],
                "valid_until": _iso(end),
                "effect": effect or None,
                "source": "navitia",
            }
        )
    return messages

"""Parsing of PRIM answers (SIRI Lite and Navitia).

No Home Assistant import: the tests and the fuzz harness load it on its own.
Every field is read defensively, because PRIM omits, nests or wraps fields
differently from one operator to the next; a malformed visit is skipped,
never allowed to fail the whole board.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import html
import re
from typing import Any
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")

# Anchored on non-alphanumerics: `C017420` or `XC01742` is not line C01742.
_LINE_ID_RE = re.compile(r"(?<![A-Za-z0-9])(C\d{5})(?![A-Za-z0-9])")
# Only real tags: a bare "<" in "Attente < 5 min" is text, not markup.
_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_STIF_REF_RE = re.compile(r"^STIF:Stop(Point|Area):([A-Za-z]+):(\d+):?$", re.IGNORECASE)
# Equipment outages (lifts, escalators) never stop a line: shown as
# information, not as a disruption.
_EQUIPMENT_RE = re.compile(
    r"ascenseur|escalier|escalator|elevator|\blift\b|trottoir roulant",
    re.IGNORECASE,
)
# SIRI keys naming a stop rather than a line, in Content or Affects.
_SIRI_STOP_KEYS = frozenset(
    {
        "StopPointRef",
        "StopPlaceRef",
        "StopAreaRef",
        "AffectedStopPoint",
        "AffectedStopPlace",
        "StopPoints",
        "StopPlaces",
    }
)
_NAVITIA_LINE_TYPES = frozenset({"line", "route"})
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


def _texts(value: Any) -> list[str]:
    """Return every scalar of a list (wrapped or bare), or of a lone value."""
    items = value if isinstance(value, list) else [value]
    return [text for item in items if (text := _text(item))]


def _find(value: Any, keys: frozenset[str], depth: int = 6) -> list[Any]:
    """Return the values under any of `keys`, anywhere in a nested answer."""
    if depth <= 0:
        return []
    found: list[Any] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in keys:
                found.append(item)
            else:
                found.extend(_find(item, keys, depth - 1))
    elif isinstance(value, list):
        for item in value:
            found.extend(_find(item, keys, depth - 1))
    return found


def _fallback_id(prefix: str, text: str) -> str:
    """Return a stable id for a message that has none.

    Hashing the whole text: a prefix of it collides for templated messages
    ("En raison de travaux…") and one of them would be deduplicated away.
    """
    return f"{prefix}-{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def is_equipment(*texts: Any) -> bool:
    """Return True when a message is about a lift or an escalator."""
    return any(isinstance(t, str) and _EQUIPMENT_RE.search(t) for t in texts)


def _deliveries(payload: Any, kind: str) -> list[dict[str, Any]]:
    """Return the deliveries of a SIRI answer, whatever its shape."""
    return _dicts(_get(_get(_get(payload, "Siri"), "ServiceDelivery"), kind))


def parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO 8601 (SIRI) date into an aware UTC datetime.

    A date without offset is Paris time, like Navitia's: reading it as UTC
    would shift departures by one or two hours.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=PARIS)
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
    - STIF:StopPoint:Q:123 / STIF:StopArea:SP:123 are normalised, with their
      trailing colon; any other STIF: string is refused, so a typo does not
      become a stop that fails at every poll.

    The prefixes are matched whatever their case.
    """
    value = stop_id.strip()
    if value.upper().startswith("STIF:"):
        match = _STIF_REF_RE.match(value)
        if match is None or not match.group(3).isascii():
            raise ValueError(f"Unrecognised stop id: {stop_id}")
        kind = "Point" if match.group(1).lower() == "point" else "Area"
        return f"STIF:Stop{kind}:{match.group(2).upper()}:{match.group(3)}:"
    parts = [part for part in value.split(":") if part]
    if not parts or not parts[-1].isascii() or not parts[-1].isdigit():
        raise ValueError(f"Unrecognised stop id: {stop_id}")
    code = parts[-1]
    lowered = value.lower()
    if "monomodalstopplace" in lowered or "stoparea" in lowered:
        return f"STIF:StopArea:SP:{code}:"
    return f"STIF:StopPoint:Q:{code}:"


def _iso(value: datetime | None) -> str | None:
    """Return an ISO string or None."""
    return value.isoformat() if value else None


def clean_text(value: Any) -> str:
    """Strip HTML from a message and normalise its whitespace.

    Entities are decoded first, then tags removed: the other way round,
    `&lt;img onerror=…&gt;` would come out as a live tag.
    """
    if not isinstance(value, str) or not value:
        return ""
    text = _TAG_RE.sub("", _BR_RE.sub("\n", html.unescape(value)))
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

    expected_dep = parse_datetime(call.get("ExpectedDepartureTime"))
    expected_arr = parse_datetime(call.get("ExpectedArrivalTime"))
    aimed_dep = parse_datetime(call.get("AimedDepartureTime"))
    aimed_arr = parse_datetime(call.get("AimedArrivalTime"))
    expected = expected_dep or expected_arr
    aimed = aimed_dep or aimed_arr
    when = expected or aimed
    if when is None or when < now - grace:
        return None

    # Departure against departure, else arrival against arrival: mixing them
    # counts the dwell time as a delay.
    delay: int | None = None
    if expected_dep and aimed_dep:
        delay = round((expected_dep - aimed_dep).total_seconds() / 60)
    elif expected_arr and aimed_arr:
        delay = round((expected_arr - aimed_arr).total_seconds() / 60)
    status = (
        _text(call.get("DepartureStatus"))
        or _text(call.get("ArrivalStatus"))
        or _default_status(expected is not None, delay)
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
        # A departure board: the departure platform wins when both differ.
        "platform": _text(call.get("DeparturePlatformName"))
        or _text(call.get("ArrivalPlatformName")),
        "at_stop": call.get("VehicleAtStop") is True,
        "mission": _text(journey.get("JourneyNote")),
        "train_number": _text(_get(journey.get("TrainNumbers"), "TrainNumberRef")),
        "stop_ref": _text(visit.get("MonitoringRef")),
    }


def _default_status(realtime: bool, delay: int | None) -> str:
    """Return the SIRI status implied by the times when none is given."""
    if not realtime:
        return "noReport"
    if delay and delay > 0:
        return "delayed"
    if delay and delay < 0:
        return "early"
    return "onTime"


def sort_and_dedupe_departures(
    departures: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Sort by time and drop duplicates (same line, destination and time).

    A stop area and one of its quays can both be monitored; the same
    vehicle then appears twice. The raw line reference stands in for the
    line id when there is none, so two unknown lines are not merged.
    """
    seen: set[tuple[Any, ...]] = set()
    result: list[dict[str, Any]] = []
    for departure in sorted(departures, key=lambda dep: dep["expected"] or ""):
        key = (
            departure["line_id"] or departure.get("line_ref"),
            departure["destination"],
            departure["expected"],
        )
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


def parse_general_messages(
    payload: Any, now: datetime, line_id: str | None = None
) -> list[dict[str, Any]]:
    """Turn a SIRI general-message answer into a list of messages.

    `line_id` is the line the answer was asked for: a message naming no line
    is about it, unless it names stops only. Those (a lift, an entrance)
    are skipped, so they cannot read as a disruption of the whole line.
    """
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
            scopes = [content, info.get("Affects")]
            refs = [
                ref
                for scope in scopes
                for found in _find(scope, frozenset({"LineRef"}))
                for ref in _texts(found)
            ]
            lines = sorted({lid for ref in refs if (lid := line_id_from_ref(ref))})
            if not lines:
                if any(
                    found for scope in scopes for found in _find(scope, _SIRI_STOP_KEYS)
                ):
                    continue
                if line_id:
                    lines = [line_id]
            channel = _text(info.get("InfoChannelRef")) or "Information"
            identifier = _text(info.get("InfoMessageIdentifier")) or _fallback_id(
                "gm", text
            )
            severity = _severity_from_channel(channel)
            if severity == "perturbation" and is_equipment(*texts):
                severity = "information"
            messages.append(
                {
                    "id": identifier,
                    "channel": channel,
                    "severity": severity,
                    "title": title if title != text else "",
                    "text": text,
                    "lines": lines,
                    "valid_until": _iso(valid_until),
                    "effect": None,
                    "source": "siri",
                }
            )
    return messages


def _navitia_line_links(payload: Any, line_id: str) -> set[str] | None:
    """Return the disruption ids the line itself links to.

    None when the answer has no `line_reports`: then nothing says which
    disruptions are the line's and which only its stops'.
    """
    reports = _get(payload, "line_reports")
    if not isinstance(reports, list):
        return None
    ids: set[str] = set()
    for report in _dicts(reports):
        line = _get(report, "line")
        if line_id_from_ref(_text(_get(line, "id"))) not in (None, line_id):
            continue
        for link in _dicts(_get(line, "links")):
            if (link_id := _text(link.get("id"))) and link.get("type") in (
                None,
                "disruption",
            ):
                ids.add(link_id)
    return ids


def _navitia_impacts_line(disruption: dict[str, Any], line_id: str) -> bool | None:
    """Return whether the impacted objects include the line (or a route of it).

    None when the disruption lists no impacted object.
    """
    objects = [
        _get(item, "pt_object") for item in _dicts(disruption.get("impacted_objects"))
    ]
    objects = [obj for obj in objects if isinstance(obj, dict)]
    if not objects:
        return None
    for obj in objects:
        kind = _text(obj.get("embedded_type"))
        if kind not in _NAVITIA_LINE_TYPES:
            continue
        refs = [_text(obj.get("id")), _text(_get(obj.get("line"), "id"))]
        refs.append(_text(_get(_get(obj.get("route"), "line"), "id")))
        found = {lid for ref in refs if (lid := line_id_from_ref(ref))}
        if not found or line_id in found:
            return True
    return False


def parse_navitia_line_reports(
    payload: Any, now: datetime, line_id: str
) -> list[dict[str, Any]]:
    """Turn a Navitia line_reports answer into a list of messages.

    /line_reports also returns the disruptions of every stop the line
    serves (a lift out of order at a station). Only those the line links to,
    or whose impacted objects include the line or one of its routes, are
    the line's; the others are skipped.
    """
    messages: list[dict[str, Any]] = []
    linked = _navitia_line_links(payload, line_id)
    for disruption in _dicts(_get(payload, "disruptions")):
        if disruption.get("status") not in (None, "active"):
            continue
        ids = {
            text
            for key in ("id", "disruption_id", "impact_id")
            if (text := _text(disruption.get(key)))
        }
        impacts = _navitia_impacts_line(disruption, line_id)
        if not (linked and ids & linked) and (
            impacts is False or (impacts is None and linked is not None)
        ):
            continue
        # A period without an end runs until further notice.
        spans = [
            (
                parse_navitia_datetime(period.get("begin")),
                parse_navitia_datetime(period.get("end")),
            )
            for period in _dicts(disruption.get("application_periods"))
        ]
        if spans and not any(
            (begin is None or begin <= now) and (end is None or now <= end)
            for begin, end in spans
        ):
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
        ends = [end for _, end in spans]
        end = None if not ends or None in ends else max(e for e in ends if e)
        tags = [_text(_get(tag, "name")) for tag in _dicts(disruption.get("tags"))]
        equipment = is_equipment(_text(disruption.get("category")), *tags, title, text)
        messages.append(
            {
                "id": _text(disruption.get("disruption_id"))
                or _text(disruption.get("id"))
                or _fallback_id("nav", text),
                "channel": _text(severity.get("name")) or "Information",
                "severity": "perturbation"
                if effect in DISRUPTIVE_EFFECTS and not equipment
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

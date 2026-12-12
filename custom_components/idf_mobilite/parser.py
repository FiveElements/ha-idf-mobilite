"""Parsing of PRIM answers (SIRI Lite and Navitia).

No Home Assistant import: the tests and the fuzz harness load it on its own.
Every field is read defensively, because PRIM omits, nests or wraps fields
differently from one operator to the next; a malformed visit is skipped,
never allowed to fail the whole board.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import html
import json
import re
from typing import Any, Final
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
# A train reported "onTime" this many minutes late is delayed.
_DELAYED_FROM_MINUTES: Final = 2
# Passages that take no passenger: not a departure anyone can catch.
_NO_BOARDING: Final = frozenset({"noBoarding", "passthru"})
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
# PRIM writes a pictogram after a station name as a pseudo tag ("Gare Démo
# <RER>"); stripped as a tag, it left an orphan full stop. Case-sensitive:
# <b> and <p> stay markup.
_PICTOGRAM_RE = re.compile(r"<(RER|METRO|TRAIN|TRAM|BUS)>")
_PICTOGRAMS: Final = {
    "RER": "(RER)",
    "METRO": "(Métro)",
    "TRAIN": "(Train)",
    "TRAM": "(Tram)",
    "BUS": "(Bus)",
}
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


def stop_id_from_monitoring_ref(ref: str) -> str | None:
    """Return the open data stop_id of a SIRI MonitoringRef, None if none.

    The inverse of monitoring_ref_from_stop_id for quays and stop areas.
    """
    match = re.fullmatch(r"STIF:Stop(Point|Area):(Q|SP):(\d+):?", ref.strip())
    if match is None or not match.group(3).isascii():
        return None
    if match.group(1) == "Point" and match.group(2) == "Q":
        return f"IDFM:{match.group(3)}"
    if match.group(1) == "Area" and match.group(2) == "SP":
        return f"IDFM:monomodalStopPlace:{match.group(3)}"
    return None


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
    text = html.unescape(value)
    text = _PICTOGRAM_RE.sub(lambda match: _PICTOGRAMS[match.group(1)], text)
    text = _TAG_RE.sub("", _BR_RE.sub("\n", text))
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
    siri_status = _text(call.get("DepartureStatus")) or _text(call.get("ArrivalStatus"))
    status = siri_status or _default_status(expected is not None, delay)
    # The SNCF says "onTime" for a train three minutes late: the times win.
    if status == "onTime" and delay is not None and delay >= _DELAYED_FROM_MINUTES:
        status = "delayed"
    raw_line_ref = _text(journey.get("LineRef"))
    destination = (
        _text(call.get("DestinationDisplay"))
        or _text(journey.get("DestinationName"))
        or ""
    )
    features = _texts(journey.get("VehicleFeatureRef"))
    quay_ref = _text(
        _get(call.get("DepartureStopAssignment"), "ExpectedQuayRef")
    ) or _text(_get(call.get("ArrivalStopAssignment"), "ExpectedQuayRef"))
    return {
        "line_id": line_id_from_ref(raw_line_ref),
        "line_ref": raw_line_ref,
        "destination": destination,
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
        "journey_ref": _text(
            _get(journey.get("FramedVehicleJourneyRef"), "DatedVehicleJourneyRef")
        )
        or None,
        "direction_ref": _text(journey.get("DirectionRef")) or None,
        # The bus gives a long name here and a short one on the display.
        "destination_name": _text(journey.get("DestinationName")) or destination,
        "quay_ref": quay_ref or None,
        "boarding": _text(call.get("DepartureBoardingActivity")) not in _NO_BOARDING,
        "vehicle_features": features,
        "train_length": "short"
        if "shortTrain" in features
        else "long"
        if "longTrain" in features
        else None,
        "siri_status": siri_status,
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
    """Sort by time and drop duplicates: same journey, else same line and time.

    The key without a journey is line, destination and time. A stop area
    and one of its quays can both be monitored; the same vehicle then
    appears twice, sometimes with times a second apart from
    two producers: the journey reference catches those. It is paired with
    the hour of the time, so a loop bus passing twice is kept twice. The raw
    line reference stands in for the line id when there is none, so two
    unknown lines are not merged.
    """
    seen: set[tuple[Any, ...]] = set()
    result: list[dict[str, Any]] = []
    for departure in sorted(departures, key=lambda dep: dep["expected"] or ""):
        journey = departure.get("journey_ref")
        key: tuple[Any, ...] = (
            ("j", journey, (departure["expected"] or "")[:13])
            if journey
            else (
                departure["line_id"] or departure.get("line_ref"),
                departure["destination"],
                departure["expected"],
            )
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(departure)
    return result


def _message_extras(
    category: str,
    *,
    cause: str | None = None,
    scope: str = "line",
    active_from: str | None = None,
    updated_at: str | None = None,
    sections: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Return the keys every message source publishes since v0.2.0."""
    return {
        "category": category,
        "cause": cause,
        "scope": scope,
        "active_from": active_from,
        "updated_at": updated_at,
        "sections": sections or [],
    }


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
                    **_message_extras(
                        "equipment"
                        if is_equipment(*texts)
                        else "disrupted"
                        if severity == "perturbation"
                        else "information"
                    ),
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
        disruptive = effect in DISRUPTIVE_EFFECTS and not equipment
        messages.append(
            {
                "id": _text(disruption.get("disruption_id"))
                or _text(disruption.get("id"))
                or _fallback_id("nav", text),
                "channel": _text(severity.get("name")) or "Information",
                "severity": "perturbation" if disruptive else "information",
                "title": title if title != text else "",
                "text": text,
                "lines": [line_id],
                "valid_until": _iso(end),
                "effect": effect or None,
                "source": "navitia",
                **_message_extras(
                    "equipment"
                    if equipment
                    else "interrupted"
                    if disruptive and effect == "NO_SERVICE"
                    else "disrupted"
                    if disruptive
                    else "information",
                    updated_at=_iso(
                        parse_navitia_datetime(disruption.get("updated_at"))
                    ),
                ),
            }
        )
    return messages


# Gravest first. The cards know NO_SERVICE (interrupted) and severities; the
# categories let automations tell a closed stop from a works notice.
CATEGORY_ORDER: Final = (
    "interrupted",
    "partially_interrupted",
    "stop_closed",
    "disrupted",
    "information",
    "equipment",
)
_CATEGORY_RANK: Final = {category: rank for rank, category in enumerate(CATEGORY_ORDER)}
_SCOPE_RANK: Final = {"network": 0, "line": 1, "stop": 2}
_BULK_CAUSES: Final = {
    "TRAVAUX": ("travaux", "Travaux"),
    "PERTURBATION": ("perturbation", "Perturbation"),
    "INFORMATION": ("information", "Information"),
}
_BULK_KINDS: Final = frozenset({"line", "network", "stop_point"})
BULK_MODES: Final = {
    "Metro": "metro",
    "RapidTransit": "rail",
    "LocalTrain": "rail",
    "Tramway": "tram",
    "Bus": "bus",
    "Funicular": "funicular",
    "CableWay": "cableway",
}
_QUAY_REF_RE = re.compile(r"^STIF:StopPoint:Q:(\d+):?$")
_AREA_REF_RE = re.compile(r"^STIF:StopArea:SP:(\d+):?$")


@dataclass(slots=True, frozen=True)
class BulkDisruption:
    """One disruption of the network-wide feed."""

    id: str
    cause: str | None
    severity: str
    title: str
    text: str
    periods: tuple[tuple[datetime | None, datetime | None], ...]
    updated: datetime | None
    # (line id, from, to) of each section the disruption cuts.
    sections: tuple[tuple[str, str, str], ...]


@dataclass(slots=True, frozen=True)
class BulkRef:
    """A disruption attached to a line by one of its impacted objects."""

    disruption_id: str
    kind: str
    object_id: str


@dataclass(slots=True)
class BulkIndex:
    """The network-wide feed, indexed by line."""

    disruptions: dict[str, BulkDisruption]
    by_line: dict[str, list[BulkRef]]
    # Short name and mode of each line the feed names: a display fallback for
    # lines the reference data does not know.
    line_names: dict[str, tuple[str, str]]
    last_updated: datetime | None


def _bulk_disruption(item: dict[str, Any]) -> BulkDisruption | None:
    """Read one disruption, None when it has no id or no text."""
    identifier = _text(item.get("id"))
    if not identifier:
        return None
    title = clean_text(_text(item.get("title")))
    text = (
        clean_text(_text(item.get("message")))
        or clean_text(_text(item.get("shortMessage")))
        or title
    )
    if not text:
        return None
    periods = tuple(
        (
            parse_navitia_datetime(period.get("begin")),
            parse_navitia_datetime(period.get("end")),
        )
        for period in _dicts(item.get("applicationPeriods"))
    )
    sections: list[tuple[str, str, str]] = []
    for section in _dicts(item.get("impactedSections")):
        line_id = line_id_from_ref(_text(section.get("lineId")))
        if line_id:
            sections.append(
                (
                    line_id,
                    _text(_get(section.get("from"), "name")) or "",
                    _text(_get(section.get("to"), "name")) or "",
                )
            )
    cause = _BULK_CAUSES.get(_text(item.get("cause")) or "")
    return BulkDisruption(
        id=identifier,
        cause=cause[0] if cause else None,
        severity=_text(item.get("severity")) or "",
        title=title if title != text else "",
        text=text,
        periods=periods,
        updated=parse_navitia_datetime(item.get("lastUpdate")),
        sections=tuple(sections),
    )


def parse_disruptions_bulk(payload: Any) -> BulkIndex:
    """Index the network-wide disruption feed by line."""
    disruptions: dict[str, BulkDisruption] = {}
    for item in _dicts(_get(payload, "disruptions")):
        disruption = _bulk_disruption(item)
        if disruption is not None:
            disruptions[disruption.id] = disruption
    by_line: dict[str, list[BulkRef]] = {}
    line_names: dict[str, tuple[str, str]] = {}
    for line in _dicts(_get(payload, "lines")):
        line_id = line_id_from_ref(_text(line.get("id")))
        if line_id is None:
            continue
        name = _text(line.get("shortName")) or _text(line.get("name"))
        if name:
            line_names[line_id] = (name, _text(line.get("mode")) or "")
        refs = by_line.setdefault(line_id, [])
        for obj in _dicts(line.get("impactedObjects")):
            kind = _text(obj.get("type"))
            if kind not in _BULK_KINDS:
                continue
            object_id = _text(obj.get("id")) or ""
            refs.extend(
                BulkRef(disruption_id, kind, object_id)
                for disruption_id in _texts(obj.get("disruptionIds"))
            )
    return BulkIndex(
        disruptions=disruptions,
        by_line=by_line,
        line_names=line_names,
        last_updated=parse_datetime(_get(payload, "lastUpdatedDate")),
    )


def parse_disruptions_bulk_bytes(body: bytes) -> BulkIndex:
    """Decode and index the feed; an undecodable body gives an empty index."""
    try:
        payload = json.loads(body)
    except ValueError, RecursionError:
        payload = None
    return parse_disruptions_bulk(payload)


def bulk_stop_ids(monitoring_refs: Iterable[str]) -> frozenset[str]:
    """Return the feed's ids of the quays and stop areas monitored."""
    ids: set[str] = set()
    for ref in monitoring_refs:
        if match := _QUAY_REF_RE.match(ref):
            ids.add(f"stop_point:IDFM:{match.group(1)}")
        elif match := _AREA_REF_RE.match(ref):
            ids.add(f"stop_point:IDFM:monomodalStopPlace:{match.group(1)}")
    return frozenset(ids)


def classify_bulk(
    disruption: BulkDisruption, scope: str, line_id: str
) -> tuple[str, str | None, str]:
    """Return (severity, effect, category) of a disruption for one line."""
    if is_equipment(disruption.title, disruption.text):
        # A lift out of order never stops a line.
        return "information", "ACCESSIBILITY_ISSUE", "equipment"
    if disruption.severity == "BLOQUANTE":
        if scope == "stop":
            return "perturbation", "STOP_MOVED", "stop_closed"
        if any(section[0] == line_id for section in disruption.sections):
            return "perturbation", "REDUCED_SERVICE", "partially_interrupted"
        return "perturbation", "NO_SERVICE", "interrupted"
    if disruption.severity == "PERTURBEE":
        return "perturbation", None, "disrupted"
    return "information", None, "information"


def _current_period(
    disruption: BulkDisruption, now: datetime
) -> tuple[bool, datetime | None, datetime | None]:
    """Return whether a disruption applies now, and its current period.

    No period at all means until further notice; a night closure outside
    its nights must not light a disruption sensor all day.
    """
    if not disruption.periods:
        return True, None, None
    for begin, end in disruption.periods:
        if (begin is None or begin <= now) and (end is None or now <= end):
            return True, begin, end
    return False, None, None


def bulk_messages(
    index: BulkIndex,
    line_ids: Iterable[str],
    stop_ids: frozenset[str],
    now: datetime,
) -> list[dict[str, Any]]:
    """Return the current messages of some lines, seen from some stops.

    A stop point object concerns that stop only: a bus stop moved at the
    other end of the line is not this stop's business.
    """
    found: dict[str, dict[str, Any]] = {}
    for line_id in sorted(set(line_ids)):
        scopes: dict[str, str] = {}
        for ref in index.by_line.get(line_id, []):
            if ref.kind == "stop_point":
                if ref.object_id not in stop_ids:
                    continue
                scope = "stop"
            else:
                scope = ref.kind
            current = scopes.get(ref.disruption_id)
            if current is None or _SCOPE_RANK[scope] < _SCOPE_RANK[current]:
                scopes[ref.disruption_id] = scope
        for disruption_id, scope in scopes.items():
            disruption = index.disruptions.get(disruption_id)
            if disruption is None:
                continue
            active, begin, end = _current_period(disruption, now)
            if not active:
                continue
            severity, effect, category = classify_bulk(disruption, scope, line_id)
            sections = [
                {"line_id": section[0], "from": section[1], "to": section[2]}
                for section in disruption.sections
                if section[0] == line_id
            ]
            message = found.get(disruption_id)
            if message is None:
                cause = _BULK_CAUSES.get((disruption.cause or "").upper())
                found[disruption_id] = {
                    "id": disruption_id,
                    "channel": cause[1] if cause else "Information",
                    "severity": severity,
                    "title": disruption.title,
                    "text": disruption.text,
                    "lines": [line_id],
                    "valid_until": _iso(end),
                    "effect": effect,
                    "source": "bulk",
                    **_message_extras(
                        category,
                        cause=disruption.cause,
                        scope=scope,
                        active_from=_iso(begin),
                        updated_at=_iso(disruption.updated),
                        sections=sections,
                    ),
                }
                continue
            message["lines"].append(line_id)
            message["sections"].extend(sections)
            if _SCOPE_RANK[scope] < _SCOPE_RANK[message["scope"]]:
                message["scope"] = scope
            if _CATEGORY_RANK[category] < _CATEGORY_RANK[message["category"]]:
                message.update(severity=severity, effect=effect, category=category)
    return list(found.values())

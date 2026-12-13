"""Atheris harness for the PRIM answer parser.

PRIM answers vary from one operator to the next, and one malformed visit
must never take the whole board down. Properties checked on arbitrary JSON:
the parsers never raise, and every departure and message they return has
the documented shape (the Lovelace cards index these fields blindly); the
network-wide feed (disruptions_bulk) gives messages with the same keys as
the other sources. The board helpers (board.py) never raise on what the
parser returns. monitoring_ref_from_stop_id either raises ValueError or
returns a SIRI reference ending with a colon. The walk helpers
(walk.py) read any open data row without raising and only return
positions within bounds; the event detector (events.py) never raises on
what the parser returns, the leave targets included (leave, leaves, owed
leaves after the sync stops), and what it saves is JSON that it reads
back. The feed decoded from raw bytes is a well-formed index. These
modules are loaded by path: no Home Assistant is needed.

Random bytes rarely make a SIRI answer, so half the inputs are built from
the real structure instead (visits, messages, Navitia line reports, the
network feed) with fuzzed leaves: dates, wrappers, lists where a value is
expected.

    python fuzz/fuzz_parser.py -max_total_time=60
"""

from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any

import atheris

_PACKAGE = Path(__file__).resolve().parent.parent / "custom_components" / "idf_mobilite"


def _load(name: str, filename: str) -> Any:
    """Load a module of the integration by path."""
    spec = importlib.util.spec_from_file_location(name, _PACKAGE / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


with atheris.instrument_imports():
    parser = _load("idf_parser", "parser.py")
    board = _load("idf_board", "board.py")
    walk = _load("idf_walk", "walk.py")
    events = _load("idf_events", "events.py")

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
DEPARTURE_KEYS = {
    "line_id",
    "line_ref",
    "destination",
    "direction",
    "expected",
    "aimed",
    "delay",
    "status",
    "realtime",
    "platform",
    "at_stop",
    "mission",
    "train_number",
    "stop_ref",
    "journey_ref",
    "direction_ref",
    "destination_name",
    "quay_ref",
    "boarding",
    "vehicle_features",
    "train_length",
    "siri_status",
}
MESSAGE_KEYS = {
    "id",
    "channel",
    "severity",
    "title",
    "text",
    "lines",
    "valid_until",
    "effect",
    "source",
    "category",
    "cause",
    "scope",
    "active_from",
    "updated_at",
    "sections",
}
CATEGORIES = {
    "interrupted",
    "partially_interrupted",
    "stop_closed",
    "disrupted",
    "information",
    "equipment",
}


def _wrap(value: object, kind: str, item: str) -> object:
    """Nest a fuzzed value where PRIM puts its list of items."""
    return {"Siri": {"ServiceDelivery": {kind: [{item: value}]}}}


_DATES = (
    "2026-12-12T10:05:00Z",
    "2026-12-12T11:05:00",
    "2026-12-12T10:05:00+01:00",
    "20261212T100500",
    "20261212T090000",
    "20261212T120000",
    "",
    "9999-12-31T23:59:59-23:59",
)
_REFS = (
    "STIF:Line::C01742:",
    "line:IDFM:C01742",
    "C017420",
    "STIF:StopPoint:Q:900001:",
    "stop_point:IDFM:900001",
    "BLOQUANTE",
    "PERTURBEE",
    "TRAVAUX",
    "shortTrain",
    "noBoarding",
)


def _leaf(fdp: atheris.FuzzedDataProvider) -> object:
    """Return a value in one of the shapes PRIM uses, or a wrong one."""
    pick = fdp.ConsumeIntInRange(0, 7)
    if pick == 0:
        return fdp.PickValueInList(list(_DATES))
    if pick == 1:
        return fdp.PickValueInList(list(_REFS))
    if pick == 2:
        return {"value": _leaf(fdp)}
    if pick == 3:
        return [_leaf(fdp) for _ in range(fdp.ConsumeIntInRange(0, 2))]
    if pick == 4:
        return fdp.ConsumeInt(4)
    if pick == 5:
        return fdp.ConsumeBool()
    if pick == 6:
        return None
    return fdp.ConsumeUnicodeNoSurrogates(24)


def _record(fdp: atheris.FuzzedDataProvider, keys: tuple[str, ...]) -> dict:
    """Return a dict holding a fuzzed subset of keys."""
    return {key: _leaf(fdp) for key in keys if fdp.ConsumeBool()}


def _structured(
    fdp: atheris.FuzzedDataProvider,
) -> tuple[object, object, object, object]:
    """Return stop-monitoring, general-message, line_reports and bulk answers."""
    call_keys = (
        "ExpectedDepartureTime",
        "ExpectedArrivalTime",
        "AimedDepartureTime",
        "AimedArrivalTime",
        "DepartureStatus",
        "DestinationDisplay",
        "DeparturePlatformName",
        "ArrivalPlatformName",
        "VehicleAtStop",
        "DepartureBoardingActivity",
        "DepartureStopAssignment",
    )
    visits = [
        {
            "MonitoringRef": _leaf(fdp),
            "MonitoredVehicleJourney": {
                **_record(
                    fdp,
                    (
                        "LineRef",
                        "DirectionName",
                        "JourneyNote",
                        "DirectionRef",
                        "DestinationName",
                        "VehicleFeatureRef",
                    ),
                ),
                "FramedVehicleJourneyRef": _record(fdp, ("DatedVehicleJourneyRef",)),
                "MonitoredCall": _record(fdp, call_keys),
            },
        }
        for _ in range(fdp.ConsumeIntInRange(0, 4))
    ]
    infos = [
        {
            **_record(
                fdp, ("InfoMessageIdentifier", "InfoChannelRef", "ValidUntilTime")
            ),
            "Content": {
                **_record(fdp, ("LineRef", "StopPointRef")),
                "Message": [{"MessageText": _leaf(fdp)}],
            },
            "Affects": _record(fdp, ("LineRef", "StopPoints")),
        }
        for _ in range(fdp.ConsumeIntInRange(0, 3))
    ]
    disruptions = [
        {
            **_record(fdp, ("id", "status", "category")),
            "severity": _record(fdp, ("effect", "name")),
            "application_periods": [_record(fdp, ("begin", "end"))],
            "messages": [{"text": _leaf(fdp), "channel": {"types": ["web"]}}],
            "impacted_objects": [{"pt_object": _record(fdp, ("id", "embedded_type"))}],
        }
        for _ in range(fdp.ConsumeIntInRange(0, 3))
    ]
    reports = [{"line": {"id": _leaf(fdp), "links": [_record(fdp, ("id", "type"))]}}]
    feed = {
        "disruptions": [
            {
                **_record(
                    fdp,
                    ("id", "cause", "severity", "title", "message", "shortMessage"),
                ),
                "applicationPeriods": [_record(fdp, ("begin", "end"))],
                "impactedSections": [
                    {"lineId": _leaf(fdp), "from": _record(fdp, ("name",))}
                ],
            }
            for _ in range(fdp.ConsumeIntInRange(0, 3))
        ],
        "lines": [
            {
                **_record(fdp, ("id", "shortName", "mode")),
                "impactedObjects": [
                    _record(fdp, ("type", "id", "disruptionIds"))
                    for _ in range(fdp.ConsumeIntInRange(0, 3))
                ],
            }
            for _ in range(fdp.ConsumeIntInRange(0, 2))
        ],
        "lastUpdatedDate": _leaf(fdp),
    }
    return (
        _wrap(visits, "StopMonitoringDelivery", "MonitoredStopVisit"),
        _wrap(infos, "GeneralMessageDelivery", "InfoMessage"),
        {"disruptions": disruptions, "line_reports": reports},
        feed,
    )


def _check_departure(dep: dict) -> None:
    """Assert the documented shape of a departure."""
    assert set(dep) == DEPARTURE_KEYS, dep
    assert isinstance(dep["destination"], str)
    assert isinstance(dep["direction"], str)
    assert isinstance(dep["expected"], str)
    assert dep["aimed"] is None or isinstance(dep["aimed"], str)
    assert dep["delay"] is None or type(dep["delay"]) is int
    assert isinstance(dep["status"], str)
    assert isinstance(dep["realtime"], bool)
    assert isinstance(dep["at_stop"], bool)
    assert dep["line_id"] is None or isinstance(dep["line_id"], str)
    for key in (
        "line_ref",
        "platform",
        "mission",
        "train_number",
        "stop_ref",
        "journey_ref",
        "direction_ref",
        "quay_ref",
        "siri_status",
    ):
        assert dep[key] is None or isinstance(dep[key], str), key
    assert isinstance(dep["destination_name"], str)
    assert isinstance(dep["boarding"], bool)
    assert isinstance(dep["vehicle_features"], list)
    assert all(isinstance(item, str) for item in dep["vehicle_features"])
    assert dep["train_length"] in (None, "short", "long")


def _check_message(msg: dict) -> None:
    """Assert the documented shape of a message."""
    assert set(msg) == MESSAGE_KEYS, msg
    assert isinstance(msg["id"], str)
    assert msg["text"]
    assert isinstance(msg["title"], str)
    assert msg["severity"] in ("perturbation", "information", "commercial")
    assert isinstance(msg["lines"], list)
    assert all(isinstance(line, str) for line in msg["lines"])
    assert msg["valid_until"] is None or isinstance(msg["valid_until"], str)
    assert msg["category"] in CATEGORIES, msg
    assert msg["scope"] in ("line", "network", "stop")
    assert isinstance(msg["sections"], list)
    for key in ("cause", "active_from", "updated_at", "effect"):
        assert msg[key] is None or isinstance(msg[key], str), key


def _check_board(departures: list[dict]) -> None:
    """Assert the board helpers accept what the parser returns."""
    kept = board.upcoming(departures, NOW)
    first = board.first_running(kept, NOW)
    if first is not None:
        assert board.is_running(first)
        minutes = board.minutes_until(first, NOW)
        assert minutes is None or minutes >= 0
    assert board.next_status(first) in (None, *board.NEXT_STATUSES)


def _check_index(index: Any, now: datetime) -> list[dict]:
    """Assert an index of the feed gives well-formed messages; return them."""
    assert isinstance(index, parser.BulkIndex)
    assert isinstance(index.disruptions, dict)
    assert isinstance(index.by_line, dict)
    assert all(isinstance(line, str) for line in index.by_line)
    assert index.last_updated is None or isinstance(index.last_updated, datetime)
    stops = parser.bulk_stop_ids(["STIF:StopPoint:Q:900001:"])
    messages = parser.bulk_messages(index, ["C01742", *index.by_line], stops, now)
    for msg in messages:
        _check_message(msg)
        assert msg["source"] == "bulk"
    assert board.traffic_status(messages) in board.TRAFFIC_STATUSES
    return messages


def _check_feed(feed: object, now: datetime) -> list[dict]:
    """Assert the network feed gives well-formed messages; return them."""
    return _check_index(parser.parse_disruptions_bulk(feed), now)


def _check_walk(fdp: atheris.FuzzedDataProvider, departures: list[dict]) -> None:
    """Assert the walk helpers accept any row and any board."""
    row = _record(fdp, ("pointgeo", "arrgeopoint", "stop_lat", "stop_lon"))
    if fdp.ConsumeBool():
        row["pointgeo"] = {"lat": _leaf(fdp), "lon": _leaf(fdp)}
    coords = walk.coords_from_row(row)
    if coords is not None:
        assert abs(coords[0]) <= 90 and abs(coords[1]) <= 180, coords
        assert coords != (0.0, 0.0)
    stored = walk.coords_from_stored(_leaf(fdp))
    assert stored is None or (abs(stored[0]) <= 90 and abs(stored[1]) <= 180)
    board_with_leave = [
        {**dep, "leave_at": dep["expected"], "running": board.is_running(dep)}
        for dep in departures
    ]
    target = walk.next_reachable(board_with_leave, NOW, ())
    assert target is None or target["leave_at"] is not None


def _leave_target(fdp: atheris.FuzzedDataProvider, dep: dict) -> dict:
    """Return a departure as the coordinator passes it to _check_leave."""
    target = {**dep}
    for key in ("leave_in", "warn_before"):
        target[key] = fdp.ConsumeIntInRange(-5, 30) if fdp.ConsumeBool() else _leaf(fdp)
    target["late"] = fdp.ConsumeBool() if fdp.ConsumeBool() else _leaf(fdp)
    target["observed_at"] = (
        (NOW - timedelta(minutes=fdp.ConsumeIntInRange(0, 10))).isoformat()
        if fdp.ConsumeBool()
        else _leaf(fdp)
    )
    for key in ("leave_at", "walk_time", "departure_time", "line_name"):
        target[key] = _leaf(fdp)
    return target


def _check_events(
    fdp: atheris.FuzzedDataProvider, departures: list[dict], messages: list[dict]
) -> None:
    """Assert the event detector accepts what the parsers return.

    With leave targets built from those departures (leave and leaves), the
    owed leaves of a sync turned off, and a save read back after a restart.
    """
    detector = events.EventDetector(delay_threshold=fdp.ConsumeIntInRange(-1, 10))
    for _ in range(3):
        targets = [_leave_target(fdp, dep) for dep in departures[:5]]
        found = detector.evaluate(
            departures,
            messages,
            NOW,
            messages_failed=fdp.ConsumeBool(),
            leave=targets[0] if targets and fdp.ConsumeBool() else None,
            leaves=targets[1:],
        )
        found += detector.owed_leaves(targets, NOW)
        for kind, data in found:
            assert kind in events.EVENT_TYPES
            assert isinstance(data, dict)
            if kind in ("leave_soon", "time_to_leave"):
                assert isinstance(data["warned"], bool)
                assert isinstance(data["late"], bool)
    saved = json.loads(json.dumps(detector.dump(NOW)))
    restored = events.EventDetector.restore(saved, NOW + timedelta(minutes=1))
    assert restored is not None
    for kind, _data in restored.evaluate(departures, messages, NOW):
        assert kind in events.EVENT_TYPES
    other = events.EventDetector.restore(_leaf(fdp), NOW)
    assert other is None or isinstance(other, events.EventDetector)


def test_one_input(data: bytes) -> None:
    """Check the properties for one input."""
    fdp = atheris.FuzzedDataProvider(data)
    stop_id = fdp.ConsumeUnicodeNoSurrogates(40)
    now = NOW + timedelta(minutes=fdp.ConsumeIntInRange(-600, 600))
    grace = timedelta(seconds=fdp.ConsumeIntInRange(0, 600))
    if fdp.ConsumeBool():
        departures, general, navitia, feed = _structured(fdp)
    else:
        raw = fdp.ConsumeUnicodeNoSurrogates(4096)
        try:
            value = json.loads(raw)
        except ValueError, RecursionError:
            value = raw
        departures = _wrap(value, "StopMonitoringDelivery", "MonitoredStopVisit")
        general = _wrap(value, "GeneralMessageDelivery", "InfoMessage")
        navitia = {"disruptions": value, "line_reports": value}
        feed = {"disruptions": value, "lines": value}
        for dep in parser.parse_stop_monitoring(value, now, grace=grace):
            _check_departure(dep)
        _check_index(parser.parse_disruptions_bulk_bytes(raw.encode()), now)

    parsed = parser.parse_stop_monitoring(departures, now, grace=grace)
    for dep in parsed:
        _check_departure(dep)
    _check_board(parsed)
    _check_walk(fdp, parsed)
    # The messages the coordinator really compares: the network feed's
    # (general-message is no longer polled).
    _check_events(fdp, parsed, _check_feed(feed, now))
    for line_id in (None, "C01742"):
        for msg in parser.parse_general_messages(general, now, line_id):
            _check_message(msg)
    for msg in parser.parse_navitia_line_reports(navitia, now, "C01742"):
        _check_message(msg)
        assert msg["lines"] == ["C01742"]
    assert isinstance(parser.clean_text(stop_id), str)

    try:
        ref = parser.monitoring_ref_from_stop_id(stop_id)
    except ValueError:
        return
    assert ref.startswith("STIF:"), ref
    assert ref.endswith(":"), ref


def main() -> None:
    """Run the fuzzer."""
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()

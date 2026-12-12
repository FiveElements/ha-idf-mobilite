"""Atheris harness for the PRIM answer parser.

PRIM answers vary from one operator to the next, and one malformed visit
must never take the whole board down. Properties checked on arbitrary JSON:
the three parsers never raise, and every departure and message they return
has the documented shape (the Lovelace cards index these fields blindly).
monitoring_ref_from_stop_id either raises ValueError or returns a SIRI
reference ending with a colon. parser.py is loaded by path: no Home
Assistant is needed.

Random bytes rarely make a SIRI answer, so half the inputs are built from
the real structure instead (visits, messages, Navitia line reports) with
fuzzed leaves: dates, wrappers, lists where a value is expected.

    python fuzz/fuzz_parser.py -max_total_time=60
"""

from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
import sys

import atheris

with atheris.instrument_imports():
    _PATH = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / "idf_mobilite"
        / "parser.py"
    )
    _SPEC = importlib.util.spec_from_file_location("idf_parser", _PATH)
    assert _SPEC is not None and _SPEC.loader is not None
    parser = importlib.util.module_from_spec(_SPEC)
    sys.modules["idf_parser"] = parser
    _SPEC.loader.exec_module(parser)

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
}


def _wrap(value: object, kind: str, item: str) -> object:
    """Nest a fuzzed value where PRIM puts its list of items."""
    return {"Siri": {"ServiceDelivery": {kind: [{item: value}]}}}


_DATES = (
    "2026-12-12T10:05:00Z",
    "2026-12-12T11:05:00",
    "2026-12-12T10:05:00+01:00",
    "20261212T100500",
    "",
    "9999-12-31T23:59:59-23:59",
)
_REFS = (
    "STIF:Line::C01742:",
    "line:IDFM:C01742",
    "C017420",
    "STIF:StopPoint:Q:900001:",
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


def _structured(fdp: atheris.FuzzedDataProvider) -> tuple[object, object, object]:
    """Return a stop-monitoring, a general-message and a line_reports answer."""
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
    )
    visits = [
        {
            "MonitoringRef": _leaf(fdp),
            "MonitoredVehicleJourney": {
                **_record(fdp, ("LineRef", "DirectionName", "JourneyNote")),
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
    return (
        _wrap(visits, "StopMonitoringDelivery", "MonitoredStopVisit"),
        _wrap(infos, "GeneralMessageDelivery", "InfoMessage"),
        {"disruptions": disruptions, "line_reports": reports},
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
    for key in ("line_ref", "platform", "mission", "train_number", "stop_ref"):
        assert dep[key] is None or isinstance(dep[key], str), key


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


def test_one_input(data: bytes) -> None:
    """Check the properties for one input."""
    fdp = atheris.FuzzedDataProvider(data)
    stop_id = fdp.ConsumeUnicodeNoSurrogates(40)
    now = NOW + timedelta(minutes=fdp.ConsumeIntInRange(-600, 600))
    grace = timedelta(seconds=fdp.ConsumeIntInRange(0, 600))
    if fdp.ConsumeBool():
        departures, general, navitia = _structured(fdp)
    else:
        raw = fdp.ConsumeUnicodeNoSurrogates(4096)
        try:
            value = json.loads(raw)
        except ValueError, RecursionError:
            value = raw
        departures = _wrap(value, "StopMonitoringDelivery", "MonitoredStopVisit")
        general = _wrap(value, "GeneralMessageDelivery", "InfoMessage")
        navitia = {"disruptions": value, "line_reports": value}
        for dep in parser.parse_stop_monitoring(value, now, grace=grace):
            _check_departure(dep)

    for dep in parser.parse_stop_monitoring(departures, now, grace=grace):
        _check_departure(dep)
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

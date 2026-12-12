"""Atheris harness for the PRIM answer parser.

PRIM answers vary from one operator to the next, and one malformed visit
must never take the whole board down. Properties checked on arbitrary JSON:
the three parsers never raise, and every departure and message they return
has the documented shape (the Lovelace cards index these fields blindly).
monitoring_ref_from_stop_id either raises ValueError or returns a SIRI
reference ending with a colon. parser.py is loaded by path: no Home
Assistant is needed.

    python fuzz/fuzz_parser.py -max_total_time=60
"""

from datetime import UTC, datetime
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


def test_one_input(data: bytes) -> None:
    """Check the properties for one input."""
    fdp = atheris.FuzzedDataProvider(data)
    stop_id = fdp.ConsumeUnicodeNoSurrogates(40)
    raw = fdp.ConsumeUnicodeNoSurrogates(4096)
    try:
        value = json.loads(raw)
    except ValueError, RecursionError:
        value = raw

    for payload in (
        value,
        _wrap(value, "StopMonitoringDelivery", "MonitoredStopVisit"),
    ):
        for dep in parser.parse_stop_monitoring(payload, NOW):
            assert set(dep) == DEPARTURE_KEYS, dep
            assert isinstance(dep["destination"], str)
            assert isinstance(dep["expected"], str)
            assert isinstance(dep["status"], str)
            assert isinstance(dep["at_stop"], bool)
    for payload in (value, _wrap(value, "GeneralMessageDelivery", "InfoMessage")):
        for msg in parser.parse_general_messages(payload, NOW):
            assert set(msg) == MESSAGE_KEYS, msg
            assert msg["text"]
            assert all(isinstance(line, str) for line in msg["lines"])
    for payload in (value, {"disruptions": value}):
        for msg in parser.parse_navitia_line_reports(payload, NOW, "C00001"):
            assert set(msg) == MESSAGE_KEYS, msg
            assert msg["text"]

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

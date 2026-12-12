"""Tests of the PRIM answer parser."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from custom_components.idf_mobilite import parser

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


def _visit(line: str, dest: str, expected: str | None, **call: Any) -> dict[str, Any]:
    monitored: dict[str, Any] = {"DestinationDisplay": [{"value": dest}], **call}
    if expected is not None:
        monitored.setdefault("ExpectedDepartureTime", expected)
        monitored.setdefault("AimedDepartureTime", expected)
    return {
        "MonitoringRef": {"value": "STIF:StopPoint:Q:900001:"},
        "MonitoredVehicleJourney": {
            "LineRef": {"value": f"STIF:Line::{line}:"},
            "DirectionName": [{"value": dest}],
            "JourneyNote": [{"value": "ABCD"}],
            "TrainNumbers": {"TrainNumberRef": [{"value": "123456"}]},
            "MonitoredCall": monitored,
        },
    }


def _sm(*visits: dict[str, Any]) -> dict[str, Any]:
    return {
        "Siri": {
            "ServiceDelivery": {
                "StopMonitoringDelivery": [{"MonitoredStopVisit": list(visits)}]
            }
        }
    }


@pytest.mark.parametrize(
    ("stop_id", "expected"),
    [
        ("IDFM:900001", "STIF:StopPoint:Q:900001:"),
        ("IDFM:monomodalStopPlace:45102", "STIF:StopArea:SP:45102:"),
        ("STIF:StopPoint:Q:900003", "STIF:StopPoint:Q:900003:"),
        ("STIF:StopArea:SP:45102:", "STIF:StopArea:SP:45102:"),
        ("  123  ", "STIF:StopPoint:Q:123:"),
    ],
)
def test_monitoring_ref(stop_id: str, expected: str) -> None:
    assert parser.monitoring_ref_from_stop_id(stop_id) == expected


@pytest.mark.parametrize("stop_id", ["IDFM:abc", "", "IDFM:", "IDFM:١٢"])
def test_monitoring_ref_invalid(stop_id: str) -> None:
    with pytest.raises(ValueError):
        parser.monitoring_ref_from_stop_id(stop_id)


def test_line_ids() -> None:
    assert parser.line_id_from_ref("STIF:Line::C01742:") == "C01742"
    assert parser.line_id_from_ref("IDFM:C01728") == "C01728"
    assert parser.line_id_from_ref("nothing") is None
    assert parser.line_id_from_ref(None) is None
    assert parser.line_ref("C01742") == "STIF:Line::C01742:"


def test_dates() -> None:
    assert parser.parse_datetime("2026-12-12T10:00:00Z") == NOW
    assert parser.parse_datetime("2026-12-12T11:00:00+01:00") == NOW
    assert parser.parse_datetime("2026-12-12T10:00:00") == NOW
    assert parser.parse_datetime("garbage") is None
    assert parser.parse_datetime(12) is None
    assert parser.parse_navitia_datetime("20261212T110000") == NOW
    assert parser.parse_navitia_datetime("2026") is None
    assert parser.parse_navitia_datetime(None) is None


def test_clean_text() -> None:
    assert parser.clean_text("A<br/>B &amp; <b>C</b>\n\n  D  ") == "A\nB & C\nD"
    assert parser.clean_text(None) == ""


def test_departures_sorted_with_delay_and_stale_dropped() -> None:
    payload = _sm(
        _visit("C09001", "Nord", "2026-12-12T10:12:00Z"),
        _visit(
            "C09001",
            "Sud",
            "2026-12-12T10:05:00Z",
            AimedDepartureTime="2026-12-12T10:02:00Z",
            ArrivalPlatformName={"value": "2"},
            VehicleAtStop=True,
        ),
        _visit("C09001", "Sud", "2026-12-12T09:50:00Z"),
    )
    deps = parser.parse_stop_monitoring(payload, NOW)
    assert [d["destination"] for d in deps] == ["Sud", "Nord"]
    first = deps[0]
    assert first["delay"] == 3
    assert first["platform"] == "2"
    assert first["at_stop"] is True
    assert first["line_id"] == "C09001"
    assert first["mission"] == "ABCD"
    assert first["train_number"] == "123456"
    assert first["realtime"] is True
    assert first["status"] == "onTime"


def test_aimed_only_is_theoretical() -> None:
    visit = _visit("C09001", "Nord", None, AimedArrivalTime="2026-12-12T10:20:00Z")
    [dep] = parser.parse_stop_monitoring(_sm(visit), NOW)
    assert dep["realtime"] is False
    assert dep["status"] == "noReport"
    assert dep["delay"] is None


def test_duplicates_removed() -> None:
    v = _visit("C09001", "Nord", "2026-12-12T10:12:00Z")
    assert len(parser.parse_stop_monitoring(_sm(v, v), NOW)) == 1


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        [],
        "x",
        {"Siri": []},
        {"Siri": {"ServiceDelivery": "x"}},
        {
            "Siri": {
                "ServiceDelivery": {"StopMonitoringDelivery": {"MonitoredStopVisit": 1}}
            }
        },
        _sm(
            {"MonitoredVehicleJourney": []},
            "x",
            {"MonitoredVehicleJourney": {"MonitoredCall": 3}},
        ),
    ],
)
def test_malformed_departures(payload: Any) -> None:
    assert parser.parse_stop_monitoring(payload, NOW) == []


def test_general_message() -> None:
    payload = {
        "Siri": {
            "ServiceDelivery": {
                "GeneralMessageDelivery": [
                    {
                        "InfoMessage": [
                            {
                                "InfoMessageIdentifier": {"value": "m1"},
                                "InfoChannelRef": {"value": "Perturbation"},
                                "ValidUntilTime": "2026-12-12T18:00:00Z",
                                "Content": {
                                    "LineRef": [{"value": "STIF:Line::C09001:"}],
                                    "Message": [
                                        {"MessageText": {"value": "Trafic perturbé"}},
                                        {
                                            "MessageText": {
                                                "value": "Trafic perturbé<br>entre A &amp; B"  # noqa: E501
                                            }
                                        },
                                    ],
                                },
                            },
                            {
                                "InfoMessageIdentifier": {"value": "old"},
                                "ValidUntilTime": "2026-12-11T18:00:00Z",
                                "Content": {
                                    "Message": [{"MessageText": {"value": "Expiré"}}]
                                },
                            },
                            {"Content": {"Message": [{"MessageText": {"value": ""}}]}},
                            {
                                "InfoChannelRef": {"value": "Commercial"},
                                "Content": {
                                    "LineRef": {"value": "STIF:Line::C09002:"},
                                    "Message": {"MessageText": {"value": "Promo"}},
                                },
                            },
                            {
                                "Content": {
                                    "Message": [{"MessageText": {"value": "Info"}}]
                                }
                            },
                        ]
                    }
                ]
            }
        }
    }
    msgs = parser.parse_general_messages(payload, NOW)
    assert [m["severity"] for m in msgs] == [
        "perturbation",
        "commercial",
        "information",
    ]
    first = msgs[0]
    assert first["lines"] == ["C09001"]
    assert first["title"] == "Trafic perturbé"
    assert first["text"] == "Trafic perturbé\nentre A & B"
    assert first["source"] == "siri"
    assert msgs[1]["lines"] == ["C09002"]
    assert msgs[1]["title"] == ""
    assert msgs[2]["id"].startswith("gm-")


def test_navitia_line_reports() -> None:
    payload = {
        "disruptions": [
            {
                "id": "d1",
                "status": "active",
                "severity": {"name": "Perturbée", "effect": "NO_SERVICE"},
                "application_periods": [
                    {"begin": "20261212T060000", "end": "20261212T230000"}
                ],
                "messages": [
                    {"text": "Travaux", "channel": {"types": ["title"]}},
                    {
                        "text": "<p>Travaux entre X et Y</p>",
                        "channel": {"types": ["web"]},
                    },
                ],
            },
            {
                "id": "d2",
                "status": "future",
                "messages": [{"text": "x", "channel": {"types": ["web"]}}],
            },
            {
                "id": "d3",
                "application_periods": [
                    {"begin": "20261213T060000", "end": "20261213T230000"}
                ],
                "messages": [{"text": "Demain", "channel": {"types": ["web"]}}],
            },
            {"id": "d4", "messages": [{"text": "", "channel": {"types": ["web"]}}]},
            {"messages": [{"text": "Info seule", "channel": {"types": ["title"]}}]},
        ]
    }
    msgs = parser.parse_navitia_line_reports(payload, NOW, "C09003")
    assert len(msgs) == 2
    first = msgs[0]
    assert first["severity"] == "perturbation"
    assert first["effect"] == "NO_SERVICE"
    assert first["title"] == "Travaux"
    assert first["text"] == "Travaux entre X et Y"
    assert first["lines"] == ["C09003"]
    assert first["valid_until"] is not None
    assert msgs[1]["severity"] == "information"
    assert msgs[1]["id"].startswith("nav-")
    assert parser.parse_navitia_line_reports("x", NOW, "C09003") == []

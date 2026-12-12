"""Tests of the PRIM answer parser."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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
        # Case is tolerated and normalised.
        ("idfm:monomodalstopplace:45102", "STIF:StopArea:SP:45102:"),
        ("stif:stoparea:sp:45102", "STIF:StopArea:SP:45102:"),
        ("Stif:StopPoint:q:900001:", "STIF:StopPoint:Q:900001:"),
    ],
)
def test_monitoring_ref(stop_id: str, expected: str) -> None:
    assert parser.monitoring_ref_from_stop_id(stop_id) == expected


@pytest.mark.parametrize(
    "stop_id",
    [
        "IDFM:abc",
        "",
        "IDFM:",
        "IDFM:١٢",
        "STIF:",
        "STIF:StopArea:SP:",
        "STIF:StopPoint:Q:abc:",
        "STIF:Line::C01742:",
        "STIF:StopArea:SP:45102:extra",
        "STIF:StopArea:SP:١٢:",
    ],
)
def test_monitoring_ref_invalid(stop_id: str) -> None:
    with pytest.raises(ValueError):
        parser.monitoring_ref_from_stop_id(stop_id)


def test_line_ids() -> None:
    assert parser.line_id_from_ref("STIF:Line::C01742:") == "C01742"
    assert parser.line_id_from_ref("IDFM:C01728") == "C01728"
    assert parser.line_id_from_ref("line:IDFM:C01742") == "C01742"
    assert parser.line_id_from_ref("C01742") == "C01742"
    # Part of a longer token: not a line id.
    assert parser.line_id_from_ref("STIF:Line::C017420:") is None
    assert parser.line_id_from_ref("XC01742") is None
    assert parser.line_id_from_ref("nothing") is None
    assert parser.line_id_from_ref(None) is None
    assert parser.line_ref("C01742") == "STIF:Line::C01742:"


def test_dates() -> None:
    assert parser.parse_datetime("2026-12-12T10:00:00Z") == NOW
    assert parser.parse_datetime("2026-12-12T11:00:00+01:00") == NOW
    # No offset: Paris time, like Navitia (UTC+1 in December, +2 in July).
    assert parser.parse_datetime("2026-12-12T11:00:00") == NOW
    assert parser.parse_datetime("2026-07-01T12:00:00") == datetime(
        2026, 7, 1, 10, 0, tzinfo=UTC
    )
    assert parser.parse_datetime("garbage") is None
    assert parser.parse_datetime(12) is None
    assert parser.parse_navitia_datetime("20261212T110000") == NOW
    assert parser.parse_navitia_datetime("2026") is None
    assert parser.parse_navitia_datetime(None) is None


def test_clean_text() -> None:
    assert parser.clean_text("A<br/>B &amp; <b>C</b>\n\n  D  ") == "A\nB & C\nD"
    assert parser.clean_text(None) == ""
    # A bare < or > is text, not a tag.
    assert (
        parser.clean_text("Attente < 5 min sur RER B > 10 trains")
        == "Attente < 5 min sur RER B > 10 trains"
    )
    # Encoded markup is decoded, then stripped: it never comes out live.
    assert parser.clean_text("&lt;img src=x onerror=alert(1)&gt;Texte") == "Texte"
    assert parser.clean_text("A&lt;br&gt;B") == "A\nB"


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
    # No status in the answer: the delay says it.
    assert first["status"] == "delayed"
    assert deps[1]["status"] == "onTime"


def test_delay_compares_like_with_like() -> None:
    arrival_only = _visit(
        "C09001",
        "Nord",
        None,
        ExpectedArrivalTime="2026-12-12T10:10:00Z",
        AimedArrivalTime="2026-12-12T10:12:00Z",
    )
    mixed = _visit(
        "C09002",
        "Sud",
        None,
        ExpectedArrivalTime="2026-12-12T10:20:00Z",
        AimedDepartureTime="2026-12-12T10:18:00Z",
    )
    early, other = parser.parse_stop_monitoring(_sm(arrival_only, mixed), NOW)
    assert early["delay"] == -2
    assert early["status"] == "early"
    # An expected arrival against an aimed departure is no delay at all.
    assert other["delay"] is None
    assert other["status"] == "onTime"


def test_departure_platform_wins() -> None:
    visit = _visit(
        "C09001",
        "Nord",
        "2026-12-12T10:12:00Z",
        ArrivalPlatformName={"value": "A"},
        DeparturePlatformName={"value": "D"},
    )
    [dep] = parser.parse_stop_monitoring(_sm(visit), NOW)
    assert dep["platform"] == "D"


def test_aimed_only_is_theoretical() -> None:
    visit = _visit("C09001", "Nord", None, AimedArrivalTime="2026-12-12T10:20:00Z")
    [dep] = parser.parse_stop_monitoring(_sm(visit), NOW)
    assert dep["realtime"] is False
    assert dep["status"] == "noReport"
    assert dep["delay"] is None


def test_duplicates_removed() -> None:
    v = _visit("C09001", "Nord", "2026-12-12T10:12:00Z")
    assert len(parser.parse_stop_monitoring(_sm(v, v), NOW)) == 1


def test_unknown_lines_not_merged() -> None:
    a = _visit("X1", "Nord", "2026-12-12T10:12:00Z")
    b = _visit("X2", "Nord", "2026-12-12T10:12:00Z")
    deps = parser.parse_stop_monitoring(_sm(a, b, a), NOW)
    assert [d["line_ref"] for d in deps] == ["STIF:Line::X1:", "STIF:Line::X2:"]
    assert all(d["line_id"] is None for d in deps)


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
    # No line in the message: it is about the line that was asked for.
    assert msgs[2]["lines"] == []
    with_line = parser.parse_general_messages(payload, NOW, "C09003")
    assert with_line[2]["lines"] == ["C09003"]


def _gm(*infos: dict[str, Any]) -> dict[str, Any]:
    return {
        "Siri": {
            "ServiceDelivery": {
                "GeneralMessageDelivery": [{"InfoMessage": list(infos)}]
            }
        }
    }


def _info(text: str, **content: Any) -> dict[str, Any]:
    return {
        "InfoChannelRef": {"value": "Perturbation"},
        "Content": {"Message": [{"MessageText": {"value": text}}], **content},
    }


def test_general_message_line_refs_as_strings_and_affects() -> None:
    payload = _gm(
        _info("Bare strings", LineRef=["STIF:Line::C09001:", "STIF:Line::C09002:"]),
        _info("One string", LineRef="STIF:Line::C09003:"),
        {
            **_info("In Affects"),
            "Affects": {
                "Networks": {
                    "AffectedNetwork": [
                        {"AffectedLine": [{"LineRef": {"value": "STIF:Line::C09004:"}}]}
                    ]
                }
            },
        },
    )
    msgs = parser.parse_general_messages(payload, NOW, "C09009")
    assert [m["lines"] for m in msgs] == [
        ["C09001", "C09002"],
        ["C09003"],
        ["C09004"],
    ]


def test_general_message_about_stops_only_is_skipped() -> None:
    payload = _gm(
        _info("Accès fermé", StopPointRef=[{"value": "STIF:StopPoint:Q:900001:"}]),
        {
            **_info("Sortie fermée"),
            "Affects": {
                "StopPoints": {
                    "AffectedStopPoint": [
                        {"StopPointRef": {"value": "STIF:StopPoint:Q:900002:"}}
                    ]
                }
            },
        },
        # Empty stop lists name no stop.
        _info("Ligne perturbée", StopPointRef=[]),
    )
    [msg] = parser.parse_general_messages(payload, NOW, "C09001")
    assert msg["text"] == "Ligne perturbée"
    assert msg["lines"] == ["C09001"]


def test_general_message_equipment_is_information() -> None:
    payload = _gm(
        _info("Ascenseur hors service", LineRef=[{"value": "STIF:Line::C09001:"}])
    )
    [msg] = parser.parse_general_messages(payload, NOW)
    assert msg["severity"] == "information"


def test_fallback_ids_hash_the_whole_text() -> None:
    common = "En raison de travaux " * 5
    payload = _gm(_info(common + "ligne A"), _info(common + "ligne B"))
    first, second = parser.parse_general_messages(payload, NOW, "C09001")
    assert first["id"] != second["id"]
    again = parser.parse_general_messages(payload, NOW, "C09001")
    assert again[0]["id"] == first["id"]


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


def _disruption(ident: str, text: str, *objects: dict[str, Any], **extra: Any) -> dict:
    return {
        "id": ident,
        "disruption_id": f"dis-{ident}",
        "status": "active",
        "severity": {"name": "Bloquante", "effect": "NO_SERVICE"},
        "application_periods": [{"begin": "20261212T060000", "end": "20261212T230000"}],
        "messages": [{"text": text, "channel": {"types": ["web"]}}],
        "impacted_objects": [{"pt_object": obj} for obj in objects],
        **extra,
    }


LINE_OBJ = {"id": "line:IDFM:C09002", "embedded_type": "line", "line": {}}
STOP_OBJ = {"id": "stop_area:IDFM:900001", "embedded_type": "stop_area"}


def test_navitia_keeps_only_the_line_disruptions() -> None:
    # The shape of a real /line_reports answer: the line links its own
    # disruptions, its stops (pt_objects) link theirs.
    payload = {
        "line_reports": [
            {
                "line": {
                    "id": "line:IDFM:C09002",
                    "links": [
                        {"id": "i1", "type": "disruption", "rel": "disruptions"},
                        {"id": "x", "type": "other"},
                    ],
                },
                "pt_objects": [
                    {
                        "id": "stop_area:IDFM:900001",
                        "embedded_type": "stop_area",
                        "links": [{"id": "i2", "type": "disruption"}],
                    }
                ],
            },
            {"line": {"id": "line:IDFM:C09009", "links": [{"id": "i3"}]}},
        ],
        "disruptions": [
            _disruption("i1", "Trafic interrompu", LINE_OBJ),
            _disruption("i2", "Panne d'un ascenseur", STOP_OBJ),
            # Linked by another line of the answer, and not this one.
            _disruption("i3", "Autre ligne"),
            # Not linked, but its impacted objects name a route of the line.
            _disruption(
                "i4",
                "Déviation",
                {
                    "id": "route:IDFM:R1",
                    "embedded_type": "route",
                    "route": {"line": {"id": "line:IDFM:C09002"}},
                },
            ),
            # Not linked and no impacted object: a stop's, by elimination.
            _disruption("i5", "Sans objet"),
        ],
    }
    msgs = parser.parse_navitia_line_reports(payload, NOW, "C09002")
    assert [m["text"] for m in msgs] == ["Trafic interrompu", "Déviation"]
    assert msgs[0]["severity"] == "perturbation"
    assert msgs[0]["id"] == "dis-i1"


def test_navitia_without_line_reports_uses_impacted_objects() -> None:
    payload = {
        "disruptions": [
            _disruption("i1", "Ligne coupée", LINE_OBJ),
            _disruption("i2", "Quai fermé", STOP_OBJ),
            _disruption(
                "i3",
                "Autre ligne",
                {"id": "line:IDFM:C09009", "embedded_type": "line"},
            ),
        ]
    }
    msgs = parser.parse_navitia_line_reports(payload, NOW, "C09002")
    assert [m["text"] for m in msgs] == ["Ligne coupée"]


def test_navitia_malformed_impacted_objects() -> None:
    # Found by the fuzzer: an unhashable embedded_type.
    payload = {
        "disruptions": [_disruption("i1", "x", {"embedded_type": ["line"], "id": 1})]
    }
    # A wrapped "line" still reads as the line.
    [msg] = parser.parse_navitia_line_reports(payload, NOW, "C09002")
    assert msg["lines"] == ["C09002"]


def test_navitia_equipment_is_not_blocking() -> None:
    payload = {
        "disruptions": [
            _disruption("i1", "Hors service", LINE_OBJ, category="Ascenseur"),
            _disruption(
                "i2", "Hors service", LINE_OBJ, tags=[{"name": "Escalier mécanique"}]
            ),
            _disruption("i3", "Escalator arrêté", LINE_OBJ),
        ]
    }
    msgs = parser.parse_navitia_line_reports(payload, NOW, "C09002")
    assert [m["severity"] for m in msgs] == ["information"] * 3


def test_navitia_open_ended_period() -> None:
    payload = {
        "disruptions": [
            {
                "id": "d1",
                "messages": [
                    {"text": "Jusqu'à nouvel ordre", "channel": {"types": ["web"]}}
                ],
                "application_periods": [{"begin": "20261201T060000"}],
            },
            {
                "id": "d2",
                "messages": [{"text": "Pas encore", "channel": {"types": ["web"]}}],
                "application_periods": [{"begin": "20261213T060000"}],
            },
            {
                "id": "d3",
                "messages": [{"text": "Fin seule", "channel": {"types": ["web"]}}],
                "application_periods": [{"end": "20261212T230000"}],
            },
        ]
    }
    msgs = parser.parse_navitia_line_reports(payload, NOW, "C09002")
    assert [m["text"] for m in msgs] == ["Jusqu'à nouvel ordre", "Fin seule"]
    # No end: valid until further notice, not until now.
    assert msgs[0]["valid_until"] is None
    assert msgs[1]["valid_until"] is not None


def _train_visit(**call: Any) -> dict[str, Any]:
    visit = _visit("C09003", "Terminus Est", "2026-12-12T10:05:00Z", **call)
    journey = visit["MonitoredVehicleJourney"]
    journey["FramedVehicleJourneyRef"] = {
        "DataFrameRef": {"value": "any"},
        "DatedVehicleJourneyRef": "900001-J1",
    }
    journey["DirectionRef"] = {"value": "Aller"}
    journey["DestinationName"] = [{"value": "Terminus Est"}]
    journey["VehicleFeatureRef"] = ["shortTrain"]
    return visit


def test_visit_extra_keys_train() -> None:
    [dep] = parser.parse_stop_monitoring(
        _sm(
            _train_visit(
                DepartureStopAssignment={
                    "ExpectedQuayRef": {"value": "STIF:StopPoint:Q:900001:"}
                },
                DepartureBoardingActivity="boarding",
            )
        ),
        NOW,
    )
    assert dep["journey_ref"] == "900001-J1"
    assert dep["direction_ref"] == "Aller"
    assert dep["quay_ref"] == "STIF:StopPoint:Q:900001:"
    assert dep["vehicle_features"] == ["shortTrain"]
    assert dep["train_length"] == "short"
    assert dep["boarding"] is True
    assert dep["destination_name"] == "Terminus Est"


def test_visit_extra_keys_bus() -> None:
    visit = {
        "MonitoringRef": {"value": "STIF:StopPoint:Q:900001:"},
        "MonitoredVehicleJourney": {
            "LineRef": {"value": "STIF:Line::C09002:"},
            "DestinationName": [{"value": "Porte Démo par le centre-ville"}],
            "VehicleFeatureRef": [],
            "MonitoredCall": {
                "DestinationDisplay": [{"value": "Porte Démo"}],
                "ExpectedDepartureTime": "2026-12-12T10:05:00+01:00",
                "ArrivalStopAssignment": {"ExpectedQuayRef": {"value": ""}},
            },
        },
    }
    [dep] = parser.parse_stop_monitoring(_sm(visit), NOW - timedelta(hours=1))
    assert dep["destination"] == "Porte Démo"
    assert dep["destination_name"] == "Porte Démo par le centre-ville"
    assert dep["quay_ref"] is None
    assert dep["train_length"] is None
    assert dep["journey_ref"] is None
    assert dep["direction_ref"] is None
    assert dep["delay"] is None
    assert dep["realtime"] is True
    assert dep["siri_status"] is None


def test_long_train_wrapped() -> None:
    visit = _train_visit()
    visit["MonitoredVehicleJourney"]["VehicleFeatureRef"] = [{"value": "longTrain"}]
    [dep] = parser.parse_stop_monitoring(_sm(visit), NOW)
    assert dep["train_length"] == "long"


@pytest.mark.parametrize(
    ("activity", "boarding"),
    [("noBoarding", False), ("passthru", False), ("boarding", True), (None, True)],
)
def test_no_boarding(activity: str | None, boarding: bool) -> None:
    call = {"DepartureBoardingActivity": activity} if activity else {}
    [dep] = parser.parse_stop_monitoring(_sm(_train_visit(**call)), NOW)
    assert dep["boarding"] is boarding


@pytest.mark.parametrize(
    ("status", "seconds", "expected", "delay"),
    [
        ("onTime", 170, "delayed", 3),
        ("onTime", 44, "onTime", 1),
        ("cancelled", 300, "cancelled", 5),
    ],
)
def test_ontime_status_overridden_by_delay(
    status: str, seconds: int, expected: str, delay: int
) -> None:
    aimed = datetime(2026, 12, 12, 10, 5, tzinfo=UTC)
    visit = _train_visit(
        AimedDepartureTime=aimed.isoformat(),
        ExpectedDepartureTime=(aimed + timedelta(seconds=seconds)).isoformat(),
        DepartureStatus=status,
    )
    [dep] = parser.parse_stop_monitoring(_sm(visit), NOW)
    assert dep["status"] == expected
    assert dep["siri_status"] == status
    assert dep["delay"] == delay


def test_dedupe_by_journey_ref() -> None:
    first = _train_visit(ExpectedDepartureTime="2026-12-12T10:05:00Z")
    second = _train_visit(ExpectedDepartureTime="2026-12-12T10:05:01Z")
    second["MonitoringRef"] = {"value": "STIF:StopArea:SP:900100:"}
    deps = parser.parse_stop_monitoring(_sm(first, second), NOW)
    assert len(deps) == 1
    # A loop bus passing twice, 40 minutes apart, is two departures.
    later = _train_visit(ExpectedDepartureTime="2026-12-12T11:15:00Z")
    deps = parser.parse_stop_monitoring(_sm(first, later), NOW)
    assert len(deps) == 2


def test_clean_text_pictograms() -> None:
    text = parser.clean_text(
        "<p>Gare Démo <RER>. Suivez&nbsp;les&#233; <METRO> "
        "&lt;img onerror=x&gt;</p><br/>"
    )
    assert text == "Gare Démo (RER). Suivez lesé (Métro)"


BULK_NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


def _nav(delta_minutes: int) -> str:
    when = BULK_NOW + timedelta(minutes=delta_minutes)
    return when.astimezone(parser.PARIS).strftime("%Y%m%dT%H%M%S")


def _bulk_disruption(identifier: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": identifier,
        "applicationPeriods": [{"begin": _nav(-60), "end": _nav(60)}],
        "lastUpdate": _nav(-30),
        "cause": "PERTURBATION",
        "severity": "PERTURBEE",
        "title": "Trafic perturbé",
        "message": "<p>Trafic perturbé entre Gare Démo et Porte Démo.</p>",
        **fields,
    }


def _line(line_id: str, *objects: tuple[str, str, list[str]]) -> dict[str, Any]:
    return {
        "id": f"line:IDFM:{line_id}",
        "shortName": "T9",
        "mode": "Tramway",
        "impactedObjects": [
            {"type": kind, "id": oid, "disruptionIds": ids}
            for kind, oid, ids in objects
        ],
    }


def _bulk_messages(
    disruptions: list[dict[str, Any]],
    lines: list[dict[str, Any]],
    line_ids: tuple[str, ...] = ("C09001",),
    refs: tuple[str, ...] = ("STIF:StopPoint:Q:900001:",),
    now: datetime = BULK_NOW,
) -> list[dict[str, Any]]:
    index = parser.parse_disruptions_bulk(
        {
            "disruptions": disruptions,
            "lines": lines,
            "lastUpdatedDate": "2026-12-12T09:59:00.000Z",
        }
    )
    return parser.bulk_messages(index, line_ids, parser.bulk_stop_ids(refs), now)


LINE_OBJ = ("line", "line:IDFM:C09001", ["d1"])


def test_bulk_blocking_line() -> None:
    [msg] = _bulk_messages(
        [_bulk_disruption("d1", severity="BLOQUANTE")], [_line("C09001", LINE_OBJ)]
    )
    assert msg["severity"] == "perturbation"
    assert msg["effect"] == "NO_SERVICE"
    assert msg["category"] == "interrupted"
    assert msg["scope"] == "line"
    assert msg["source"] == "bulk"
    assert msg["cause"] == "perturbation"
    assert msg["channel"] == "Perturbation"
    assert msg["lines"] == ["C09001"]
    assert msg["updated_at"] == (BULK_NOW - timedelta(minutes=30)).isoformat()
    assert msg["active_from"] == (BULK_NOW - timedelta(minutes=60)).isoformat()
    assert msg["valid_until"] == (BULK_NOW + timedelta(minutes=60)).isoformat()


def test_bulk_blocking_section() -> None:
    section = {
        "lineId": "line:IDFM:C09001",
        "from": {"type": "stop_area", "id": "x", "name": "Gare Démo"},
        "to": {"type": "stop_area", "id": "y", "name": "Porte Démo"},
    }
    [msg] = _bulk_messages(
        [_bulk_disruption("d1", severity="BLOQUANTE", impactedSections=[section])],
        [_line("C09001", LINE_OBJ)],
    )
    assert msg["effect"] == "REDUCED_SERVICE"
    assert msg["category"] == "partially_interrupted"
    assert msg["sections"] == [
        {"line_id": "C09001", "from": "Gare Démo", "to": "Porte Démo"}
    ]


def test_bulk_stop_point_only_for_monitored_stop() -> None:
    disruptions = [_bulk_disruption("d1", severity="BLOQUANTE", cause="TRAVAUX")]
    [msg] = _bulk_messages(
        disruptions,
        [_line("C09001", ("stop_point", "stop_point:IDFM:900001", ["d1"]))],
    )
    assert msg["category"] == "stop_closed"
    assert msg["effect"] == "STOP_MOVED"
    assert msg["scope"] == "stop"
    assert msg["channel"] == "Travaux"
    assert msg["cause"] == "travaux"
    assert not _bulk_messages(
        disruptions,
        [_line("C09001", ("stop_point", "stop_point:IDFM:900099", ["d1"]))],
    )
    [area] = _bulk_messages(
        disruptions,
        [
            _line(
                "C09001",
                ("stop_point", "stop_point:IDFM:monomodalStopPlace:900010", ["d1"]),
            )
        ],
        refs=("STIF:StopArea:SP:900010:",),
    )
    assert area["scope"] == "stop"


def test_bulk_line_and_stop_point_is_line_scope() -> None:
    [msg] = _bulk_messages(
        [_bulk_disruption("d1", severity="BLOQUANTE")],
        [
            _line(
                "C09001",
                ("stop_point", "stop_point:IDFM:900001", ["d1"]),
                LINE_OBJ,
            )
        ],
    )
    assert msg["scope"] == "line"
    assert msg["category"] == "interrupted"


@pytest.mark.parametrize(
    ("severity", "category", "level"),
    [
        ("PERTURBEE", "disrupted", "perturbation"),
        ("INFORMATION", "information", "information"),
        ("AUTRE", "information", "information"),
        ("", "information", "information"),
    ],
)
def test_bulk_severity_mapping(severity: str, category: str, level: str) -> None:
    [msg] = _bulk_messages(
        [_bulk_disruption("d1", severity=severity, cause="?")],
        [_line("C09001", LINE_OBJ)],
    )
    assert msg["category"] == category
    assert msg["severity"] == level
    assert msg["effect"] is None
    assert msg["cause"] is None
    assert msg["channel"] == "Information"


def test_bulk_equipment() -> None:
    [msg] = _bulk_messages(
        [
            _bulk_disruption(
                "d1",
                severity="BLOQUANTE",
                title="Ascenseur hors service",
                message="Ascenseur hors service à Gare Démo",
            )
        ],
        [_line("C09001", LINE_OBJ)],
    )
    assert msg["category"] == "equipment"
    assert msg["severity"] == "information"
    assert msg["effect"] == "ACCESSIBILITY_ISSUE"


def test_bulk_periods() -> None:
    lines = [_line("C09001", LINE_OBJ)]
    future = [{"begin": _nav(30), "end": _nav(90)}]
    past = [{"begin": _nav(-90), "end": _nav(-30)}]
    assert not _bulk_messages(
        [_bulk_disruption("d1", applicationPeriods=future)], lines
    )
    assert not _bulk_messages([_bulk_disruption("d1", applicationPeriods=past)], lines)
    current = {"begin": _nav(-10), "end": _nav(10)}
    [msg] = _bulk_messages(
        [_bulk_disruption("d1", applicationPeriods=[*past, current, *future])], lines
    )
    assert msg["valid_until"] == (BULK_NOW + timedelta(minutes=10)).isoformat()
    assert msg["active_from"] == (BULK_NOW - timedelta(minutes=10)).isoformat()
    [msg] = _bulk_messages([_bulk_disruption("d1", applicationPeriods=[])], lines)
    assert msg["valid_until"] is None
    assert msg["active_from"] is None
    [msg] = _bulk_messages([_bulk_disruption("d1", applicationPeriods=[{}])], lines)
    assert msg["valid_until"] is None


def test_bulk_one_message_for_several_lines() -> None:
    [msg] = _bulk_messages(
        [_bulk_disruption("d1")],
        [
            _line("C09001", LINE_OBJ),
            {
                **_line("C09002", ("line", "line:IDFM:C09002", ["d1"])),
                "shortName": "999",
            },
            _line("C09003", ("network", "network:IDFM:Demo", ["d1"])),
        ],
        line_ids=("C09002", "C09001", "C09003"),
    )
    assert msg["lines"] == ["C09001", "C09002", "C09003"]
    assert msg["scope"] == "network"


def test_bulk_gravest_category_kept() -> None:
    section = {"lineId": "line:IDFM:C09002", "from": {"name": "A"}, "to": {"name": "B"}}
    [msg] = _bulk_messages(
        [_bulk_disruption("d1", severity="BLOQUANTE", impactedSections=[section])],
        [
            _line("C09001", ("stop_point", "stop_point:IDFM:900001", ["d1"])),
            _line("C09002", ("line", "line:IDFM:C09002", ["d1"])),
            _line("C09003", ("line", "line:IDFM:C09003", ["d1"])),
        ],
        line_ids=("C09001", "C09002", "C09003"),
    )
    assert msg["category"] == "interrupted"
    assert msg["effect"] == "NO_SERVICE"
    assert msg["sections"] == [{"line_id": "C09002", "from": "A", "to": "B"}]


def test_bulk_text_fallbacks() -> None:
    lines = [_line("C09001", LINE_OBJ)]
    [msg] = _bulk_messages(
        [_bulk_disruption("d1", message="", shortMessage="Court")], lines
    )
    assert msg["text"] == "Court"
    assert msg["title"] == "Trafic perturbé"
    [msg] = _bulk_messages([_bulk_disruption("d1", message=None)], lines)
    assert msg["text"] == "Trafic perturbé"
    assert msg["title"] == ""
    assert not _bulk_messages([_bulk_disruption("d1", message="", title="")], lines)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"disruptions": "x", "lines": 3},
        {"disruptions": [1, {"id": None}, {"title": "x"}], "lines": [1, {"id": 2}]},
        {
            "disruptions": [
                _bulk_disruption("d1", applicationPeriods=[{"begin": "bad"}])
            ],
            "lines": [
                {
                    "id": "line:IDFM:C09001",
                    "impactedObjects": [
                        {"type": "line", "disruptionIds": "d1"},
                        {"type": "other", "disruptionIds": ["d1"]},
                        "x",
                    ],
                }
            ],
        },
    ],
)
def test_bulk_malformed(payload: Any) -> None:
    index = parser.parse_disruptions_bulk(payload)
    assert index.last_updated is None
    parser.bulk_messages(index, ["C09001"], frozenset(), BULK_NOW)


def test_bulk_bytes() -> None:
    assert not parser.parse_disruptions_bulk_bytes(b"not json").disruptions
    assert not parser.parse_disruptions_bulk_bytes(b"[]").by_line
    index = parser.parse_disruptions_bulk_bytes(
        b'{"lastUpdatedDate": "2026-12-12T09:59:00.000Z", "lines": '
        b'[{"id": "line:IDFM:C09001", "name": "T9", "mode": "Tramway"}]}'
    )
    assert index.last_updated == datetime(2026, 12, 12, 9, 59, tzinfo=UTC)
    assert index.line_names == {"C09001": ("T9", "Tramway")}


def test_bulk_stop_ids() -> None:
    assert parser.bulk_stop_ids(
        ["STIF:StopPoint:Q:900001:", "STIF:StopArea:SP:900010:", "other"]
    ) == frozenset(
        {"stop_point:IDFM:900001", "stop_point:IDFM:monomodalStopPlace:900010"}
    )


def test_all_sources_share_message_keys() -> None:
    siri = parser.parse_general_messages(
        {
            "Siri": {
                "ServiceDelivery": {
                    "GeneralMessageDelivery": [
                        {
                            "InfoMessage": [
                                {
                                    "InfoChannelRef": {"value": "Perturbation"},
                                    "Content": {
                                        "Message": [
                                            {"MessageText": {"value": "Incident"}}
                                        ]
                                    },
                                }
                            ]
                        }
                    ]
                }
            }
        },
        BULK_NOW,
        "C09001",
    )
    navitia = parser.parse_navitia_line_reports(
        {
            "disruptions": [
                {
                    "id": "n1",
                    "updated_at": _nav(-5),
                    "severity": {"effect": "NO_SERVICE"},
                    "messages": [{"text": "Coupé", "channel": {"types": ["web"]}}],
                }
            ]
        },
        BULK_NOW,
        "C09001",
    )
    [bulk] = _bulk_messages([_bulk_disruption("d1")], [_line("C09001", LINE_OBJ)])
    assert set(siri[0]) == set(navitia[0]) == set(bulk)
    assert siri[0]["category"] == "disrupted"
    assert navitia[0]["category"] == "interrupted"
    assert navitia[0]["updated_at"] == (BULK_NOW - timedelta(minutes=5)).isoformat()


def test_stop_id_from_monitoring_ref() -> None:
    to_stop_id = parser.stop_id_from_monitoring_ref
    assert to_stop_id("STIF:StopPoint:Q:900001:") == "IDFM:900001"
    assert to_stop_id(" STIF:StopPoint:Q:900001") == "IDFM:900001"
    assert (
        parser.stop_id_from_monitoring_ref("STIF:StopArea:SP:900010:")
        == "IDFM:monomodalStopPlace:900010"
    )
    for ref in (
        "STIF:StopPoint:SP:900001:",
        "STIF:StopArea:Q:900001:",
        "STIF:StopPoint:Q:abc:",
        "STIF:StopPoint:Q:٣:",
        "IDFM:900001",
    ):
        assert parser.stop_id_from_monitoring_ref(ref) is None, ref

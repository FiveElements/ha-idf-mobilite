"""The blueprints shipped in blueprints/: load, validate and run them."""

from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any

import pytest
from pytest_homeassistant.common import async_mock_service

from custom_components.idf_mobilite.const import BUS_EVENT
from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint import models
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import load_yaml_dict

SOURCE = Path(__file__).resolve().parent.parent / "blueprints" / "automation"
DEPART = "idf_mobilite/alerte_depart.yaml"
PERTURBATION = "idf_mobilite/alerte_perturbation.yaml"


def _load(path: str) -> models.Blueprint:
    return models.Blueprint(
        load_yaml_dict(str(SOURCE / path)),
        expected_domain="automation",
        schema=AUTOMATION_BLUEPRINT_SCHEMA,
    )


def test_blueprints_load() -> None:
    depart = _load(DEPART)
    assert depart.name == "Alerte de départ IDF"
    assert set(depart.inputs) == {
        "stop",
        "advance",
        "line",
        "destination",
        "days",
        "condition_entities",
        "notify_targets",
        "actions",
    }
    assert depart.inputs["stop"]["selector"]["device"]["filter"] == [
        {"integration": "idf_mobilite"}
    ]
    perturbation = _load(PERTURBATION)
    assert perturbation.name == "Alerte perturbation avant trajet"
    assert set(perturbation.inputs) == {
        "stop",
        "line",
        "after",
        "before",
        "days",
        "notify_targets",
        "actions",
    }
    for blueprint in (depart, perturbation):
        url = blueprint.metadata["source_url"]
        assert url.startswith("https://github.com/FiveElements/ha-idf-mobilite/")
        assert blueprint.metadata["domain"] == "automation"


async def _automation(
    hass: HomeAssistant, tmp_path: Path, path: str, inputs: dict[str, Any]
) -> None:
    hass.config.config_dir = str(tmp_path)
    shutil.copytree(SOURCE, tmp_path / "blueprints" / "automation")
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "id": "test",
                "use_blueprint": {"path": path, "input": inputs},
            }
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get("automation.alerte") or hass.states.async_all("automation")


def _fire(hass: HomeAssistant, event_type: str, **data: Any) -> None:
    hass.bus.async_fire(
        BUS_EVENT,
        {
            "device_id": "stop-device",
            "entity_id": "event.gare_demo_events",
            "event_type": event_type,
            **data,
        },
    )


LEAVE = {
    "line": "T9",
    "line_id": "C09001",
    "destination": "Terminus Nord",
    "departure_time": "08:20",
    "walk_time": 8,
}


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_depart_alert(hass: HomeAssistant, tmp_path: Path) -> None:
    sent = async_mock_service(hass, "notify", "send_message")
    extra = async_mock_service(hass, "test", "extra")
    await _automation(
        hass,
        tmp_path,
        DEPART,
        {
            "stop": "stop-device",
            "line": "t9",
            "notify_targets": ["notify.telephone_demo"],
            "actions": [{"action": "test.extra", "data": {"message": "{{ message }}"}}],
        },
    )
    # Without advance, leave_soon alone does nothing.
    _fire(hass, "leave_soon", leave_in=5, **LEAVE)
    # Another stop, another line, another destination: nothing.
    hass.bus.async_fire(
        BUS_EVENT, {"device_id": "other", "event_type": "time_to_leave", **LEAVE}
    )
    _fire(
        hass,
        "time_to_leave",
        leave_in=0,
        **{**LEAVE, "line": "999", "line_id": "C09002"},
    )
    await hass.async_block_till_done()
    assert sent == []

    _fire(hass, "time_to_leave", leave_in=0, **LEAVE)
    await hass.async_block_till_done()
    [call] = sent
    assert call.data["entity_id"] == ["notify.telephone_demo"]
    assert call.data["title"] == "Partir pour le T9"
    assert call.data["message"] == (
        "T9 vers Terminus Nord à 08:20 : 8 min à pied, partez maintenant."
    )
    assert extra[0].data["message"] == call.data["message"]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_depart_alert_with_advance_and_conditions(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    sent = async_mock_service(hass, "notify", "send_message")
    hass.states.async_set("input_boolean.rappels", "off")
    await _automation(
        hass,
        tmp_path,
        DEPART,
        {
            "stop": "stop-device",
            "advance": 7,
            "destination": "nord",
            "condition_entities": ["input_boolean.rappels"],
            "notify_targets": ["notify.telephone_demo"],
        },
    )
    _fire(hass, "leave_soon", leave_in=5, **LEAVE)
    await hass.async_block_till_done()
    assert sent == []
    hass.states.async_set("input_boolean.rappels", "on")
    # Advance beyond the warning: sent at once, from leave_soon.
    _fire(hass, "leave_soon", leave_in=5, **LEAVE)
    _fire(hass, "time_to_leave", leave_in=0, **LEAVE)
    await hass.async_block_till_done()
    [call] = sent
    assert call.data["message"].endswith("partez dans 7 min.")


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_perturbation_alert(hass: HomeAssistant, tmp_path: Path) -> None:
    await hass.config.async_set_time_zone("UTC")
    sent = async_mock_service(hass, "notify", "send_message")
    await _automation(
        hass,
        tmp_path,
        PERTURBATION,
        {
            "stop": "stop-device",
            "line": "T9",
            "after": "00:00:00",
            "before": "23:59:59",
            "notify_targets": ["notify.telephone_demo"],
        },
    )
    disruption = {
        "message_id": "m1",
        "lines": ["C09001"],
        "line_names": ["T9"],
        "title": "Trafic perturbé",
    }
    _fire(
        hass,
        "disruption_started",
        **{**disruption, "line_names": ["999"], "lines": ["C09002"]},
    )
    _fire(hass, "disruption_started", **disruption)
    _fire(hass, "disruption_ended", **disruption)
    await hass.async_block_till_done()
    assert [call.data["title"] for call in sent] == [
        "Perturbation T9",
        "Fin de perturbation T9",
    ]
    assert sent[0].data["message"] == "Trafic perturbé"

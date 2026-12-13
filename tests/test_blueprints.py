"""The blueprints shipped in blueprints/: load, validate and run them."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
import shutil
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from custom_components.idf_mobilite.const import BUS_EVENT
from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint import models
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import load_yaml_dict

SOURCE = Path(__file__).resolve().parent.parent / "blueprints" / "automation"
DEPART = "idf_mobilite/alerte_depart.yaml"
PERTURBATION = "idf_mobilite/alerte_perturbation.yaml"
SYNC = "idf_mobilite/synchro_trajet.yaml"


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
    # model_id: the stops only, never the PRIM API device.
    assert depart.inputs["stop"]["selector"]["device"]["filter"] == [
        {"integration": "idf_mobilite", "model_id": "stop"}
    ]
    perturbation = _load(PERTURBATION)
    assert perturbation.name == "Alerte perturbation avant trajet"
    assert set(perturbation.inputs) == {
        "stop",
        "line",
        "after",
        "before",
        "sync",
        "days",
        "notify_targets",
        "actions",
    }
    sync = _load(SYNC)
    assert sync.name == "Synchro trajet IDF"
    assert set(sync.inputs) == {"entry", "stops", "after", "before", "days"}
    assert sync.inputs["entry"]["selector"]["config_entry"] == {
        "integration": "idf_mobilite"
    }
    for blueprint in (depart, perturbation, sync):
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
    # Advance beyond the warning: sent at once, from leave_soon, with the
    # minutes really left (5), not the advance set (7).
    _fire(hass, "leave_soon", leave_in=5, **LEAVE)
    _fire(hass, "time_to_leave", leave_in=0, **LEAVE)
    await hass.async_block_till_done()
    [call] = sent
    assert call.data["message"].endswith("partez dans 5 min.")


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


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_depart_alert_with_advance_takes_an_unwarned_time_to_leave(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    sent = async_mock_service(hass, "notify", "send_message")
    await _automation(
        hass,
        tmp_path,
        DEPART,
        {"stop": "stop-device", "advance": 5, "notify_targets": ["notify.demo"]},
    )
    # Warned before: the leave_soon did the alert, the time_to_leave not.
    _fire(hass, "time_to_leave", leave_in=0, warned=True, **LEAVE)
    await hass.async_block_till_done()
    assert sent == []
    # First seen at its leaving time: no leave_soon ever came.
    _fire(hass, "time_to_leave", leave_in=0, warned=False, **LEAVE)
    await hass.async_block_till_done()
    [call] = sent
    assert call.data["message"].endswith("partez maintenant.")


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_sync_trip(hass: HomeAssistant, tmp_path: Path) -> None:
    await hass.config.async_set_time_zone("UTC")
    activate = async_mock_service(hass, "idf_mobilite", "activate")
    await _automation(
        hass,
        tmp_path,
        SYNC,
        {
            "entry": "entry-id",
            "after": "00:00:00",
            "before": "23:59:59",
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        },
    )
    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "all"}, blocking=True
    )
    await hass.async_block_till_done()
    [call] = activate
    assert call.data == {"config_entry_id": "entry-id", "until": "23:59:59"}


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_sync_trip_with_stops(hass: HomeAssistant, tmp_path: Path) -> None:
    await hass.config.async_set_time_zone("UTC")
    activate = async_mock_service(hass, "idf_mobilite", "activate")
    await _automation(
        hass,
        tmp_path,
        SYNC,
        {
            "entry": "entry-id",
            "stops": ["stop-device"],
            "after": "00:00:00",
            "before": "23:59:59",
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        },
    )
    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "all"}, blocking=True
    )
    await hass.async_block_till_done()
    [call] = activate
    assert call.data == {"device_id": ["stop-device"], "until": "23:59:59"}


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_perturbation_alert_syncs_its_window(
    hass: HomeAssistant, tmp_path: Path, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("UTC")
    # A Monday, a second before the window opens.
    freezer.move_to("2026-12-14 07:59:59+00:00")
    activate = async_mock_service(hass, "idf_mobilite", "activate")
    sent = async_mock_service(hass, "notify", "send_message")
    await _automation(
        hass,
        tmp_path,
        PERTURBATION,
        {
            "stop": "stop-device",
            "after": "08:00:00",
            "before": "09:00:00",
            "sync": True,
            "notify_targets": ["notify.demo"],
        },
    )
    freezer.move_to("2026-12-14 08:00:00+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    [call] = activate
    assert call.data == {"device_id": "stop-device", "until": "09:00:00"}
    assert sent == []


async def _settle(hass: HomeAssistant) -> None:
    """Let the automation runs go on, without waiting for them to end.

    A run waiting for a trigger (or a timeout) never ends with the clock
    frozen: async_block_till_done would wait for it forever.
    """
    for _ in range(30):
        await asyncio.sleep(0)


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: float
) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await _settle(hass)


JOURNEY = {**LEAVE, "journey_ref": "J1", "aimed": "2026-12-14T08:20:00+00:00"}


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_depart_alert_says_the_minutes_left(
    hass: HomeAssistant, tmp_path: Path, freezer: FrozenDateTimeFactory
) -> None:
    """Advance 3 min, warned 5 min ahead: the alert waits 2 min, says 3."""
    sent = async_mock_service(hass, "notify", "send_message")
    await _automation(
        hass,
        tmp_path,
        DEPART,
        {"stop": "stop-device", "advance": 3, "notify_targets": ["notify.demo"]},
    )
    _fire(hass, "leave_soon", leave_in=5, **JOURNEY)
    await _settle(hass)
    await _tick(hass, freezer, 1)
    assert sent == []
    await _tick(hass, freezer, 1.1)
    [call] = sent
    assert call.data["message"].endswith("partez dans 3 min.")


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_depart_alert_departure_announced_earlier(
    hass: HomeAssistant, tmp_path: Path, freezer: FrozenDateTimeFactory
) -> None:
    """The bus comes earlier while the alert waits: one alert, at once."""
    sent = async_mock_service(hass, "notify", "send_message")
    await _automation(
        hass,
        tmp_path,
        DEPART,
        {"stop": "stop-device", "advance": 2, "notify_targets": ["notify.demo"]},
    )
    _fire(hass, "leave_soon", leave_in=5, **JOURNEY)
    await _settle(hass)
    await _tick(hass, freezer, 1)
    # Another departure leaving now does not end this wait.
    _fire(
        hass,
        "time_to_leave",
        leave_in=0,
        late=True,
        warned=True,
        **{**JOURNEY, "journey_ref": "J2", "destination": "Ailleurs"},
    )
    await _settle(hass)
    sent.clear()
    # Its leaving time went by between two polls: late, warned.
    _fire(hass, "time_to_leave", leave_in=0, late=True, warned=True, **JOURNEY)
    await _settle(hass)
    [call] = sent
    assert call.data["message"].endswith("partez maintenant.")
    # The wait it ended says nothing more, at its old minute or later.
    await _tick(hass, freezer, 5)
    assert len(sent) == 1


@pytest.mark.parametrize("expected_lingering_timers", [True])
@pytest.mark.parametrize(
    "departure",
    [JOURNEY, {**LEAVE, "journey_ref": None, "aimed": None}],
    ids=["journey", "no_journey"],
)
async def test_depart_alert_leaving_time_comes_sooner(
    hass: HomeAssistant,
    tmp_path: Path,
    freezer: FrozenDateTimeFactory,
    departure: dict[str, Any],
) -> None:
    """Not late, but sooner than the wait: the waiting run alerts, once."""
    sent = async_mock_service(hass, "notify", "send_message")
    await _automation(
        hass,
        tmp_path,
        DEPART,
        {"stop": "stop-device", "advance": 1, "notify_targets": ["notify.demo"]},
    )
    _fire(hass, "leave_soon", leave_in=5, **departure)
    await _settle(hass)
    await _tick(hass, freezer, 1)
    _fire(hass, "time_to_leave", leave_in=0, late=False, warned=True, **departure)
    await _settle(hass)
    [call] = sent
    assert call.data["message"].endswith("partez maintenant.")
    await _tick(hass, freezer, 5)
    assert len(sent) == 1


@pytest.mark.parametrize("expected_lingering_timers", [True])
@pytest.mark.parametrize("line", ["c09001", "C09001", "rer z", "z", "Z"])
async def test_depart_alert_line_filter_any_case(
    hass: HomeAssistant, tmp_path: Path, line: str
) -> None:
    sent = async_mock_service(hass, "notify", "send_message")
    await _automation(
        hass,
        tmp_path,
        DEPART,
        {"stop": "stop-device", "line": line, "notify_targets": ["notify.demo"]},
    )
    data = (
        {**LEAVE, "line": "RER Z", "line_name": "Z", "line_id": "C09003"}
        if line.lower().endswith("z")
        else LEAVE
    )
    _fire(hass, "time_to_leave", leave_in=0, **data)
    _fire(
        hass,
        "time_to_leave",
        leave_in=0,
        **{**LEAVE, "line": "999", "line_name": "999", "line_id": "C09002"},
    )
    await hass.async_block_till_done()
    assert len(sent) == 1


@pytest.mark.parametrize("expected_lingering_timers", [True])
@pytest.mark.parametrize("line", ["c09001", "C09001", "t9"])
async def test_perturbation_alert_line_filter_any_case(
    hass: HomeAssistant, tmp_path: Path, line: str
) -> None:
    await hass.config.async_set_time_zone("UTC")
    sent = async_mock_service(hass, "notify", "send_message")
    await _automation(
        hass,
        tmp_path,
        PERTURBATION,
        {
            "stop": "stop-device",
            "line": line,
            "after": "00:00:00",
            "before": "23:59:59",
            "notify_targets": ["notify.telephone_demo"],
        },
    )
    _fire(
        hass,
        "disruption_started",
        message_id="m1",
        lines=["C09001"],
        line_names=["T9"],
        title="Trafic perturbé",
    )
    await hass.async_block_till_done()
    assert [call.data["title"] for call in sent] == ["Perturbation T9"]

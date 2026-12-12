"""Tests of the polling switch of a stop."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.idf_mobilite.const import DOMAIN
from homeassistant.const import CONF_API_KEY, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import (
    API_KEY,
    LINE_RER,
    QUAY_A,
    QUAY_B,
    FakeServers,
    stop_subentry,
)

SWITCH = "switch.gare_demo_polling"
NEXT = "sensor.gare_demo_next_departure"
OTHER = "STIF:StopPoint:Q:900003:"


def _polls(servers: FakeServers, ref: str) -> int:
    return sum(
        1
        for call in servers.calls_to("stop-monitoring")
        if call.params["MonitoringRef"] == ref
    )


async def _switch(hass: HomeAssistant, service: str) -> None:
    await hass.services.async_call(
        "switch", service, {"entity_id": SWITCH}, blocking=True
    )
    await hass.async_block_till_done()


async def test_switch_off_stops_polling(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    entity = er.async_get(hass).async_get(SWITCH)
    assert entity is not None
    assert entity.entity_category == "config"
    assert hass.states.get(SWITCH).state == STATE_ON
    assert hass.states.get(NEXT).attributes["polling"] is True

    await _switch(hass, "turn_off")
    assert hass.states.get(SWITCH).state == STATE_OFF
    before = _polls(servers, QUAY_A)
    freezer.tick(timedelta(minutes=2))
    # Every stop is off: no request, and no failure either.
    await loaded.runtime_data.departures.async_refresh()
    await hass.async_block_till_done()
    assert _polls(servers, QUAY_A) == before
    assert loaded.runtime_data.departures.last_update_success
    state = hass.states.get(NEXT)
    assert state.attributes["polling"] is False
    assert state.attributes["next_poll"] is None
    # The board drains from the cache; the entities stay available.
    assert state.state != "unavailable"

    await _switch(hass, "turn_on")
    assert hass.states.get(SWITCH).state == STATE_ON
    assert _polls(servers, QUAY_A) == before + 1
    assert hass.states.get(NEXT).attributes["polling"] is True


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_switch_state_survives_reload(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    other = stop_subentry(
        stop_name="Gare Démo RER",
        monitoring_refs=[OTHER],
        stop_lines=[LINE_RER],
    )
    other["title"] = "Gare Démo RER"
    other["unique_id"] = OTHER
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry(), other],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _switch(hass, "turn_off")

    servers.calls.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    # Read before the first poll: the stop switched off costs nothing.
    assert hass.states.get(SWITCH).state == STATE_OFF
    assert _polls(servers, QUAY_A) == 0
    assert _polls(servers, QUAY_B) == 0
    # The stop still on shows its board from the store at once.
    assert _polls(servers, OTHER) == 0
    assert hass.states.get(NEXT).attributes["polling"] is False

    # Removing the entry forgets the stored switches.
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

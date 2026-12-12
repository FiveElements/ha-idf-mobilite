"""Tests of the actions get_departures and refresh."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.idf_mobilite.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .conftest import (
    API_KEY,
    LINE_BUS,
    QUAY_A,
    FakeServers,
    stop_monitoring,
    stop_subentry,
    visit,
)


def _device_id(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    [subentry_id] = entry.subentries
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, subentry_id), entry.entry_id
    )
    assert device is not None
    return device.id


async def _get(hass: HomeAssistant, **data: object) -> dict:
    response = await hass.services.async_call(
        DOMAIN, "get_departures", data, blocking=True, return_response=True
    )
    assert isinstance(response, dict)
    return response


async def test_get_departures(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    device_id = _device_id(hass, loaded)
    calls = len(servers.calls)
    response = await _get(hass, device_id=device_id)
    # From the cache: no request.
    assert len(servers.calls) == calls
    [stop] = response["stops"]
    assert stop["device_id"] == device_id
    assert stop["stop_name"] == "Gare Démo"
    assert stop["contract_version"] == 1
    assert stop["polling"] is True
    assert stop["traffic_status"] == "ok"
    assert stop["walk"]["minutes"] == 8
    assert len(stop["departures"]) == 4
    first = stop["departures"][0]
    assert first["minutes"] in (2, 3)
    assert first["line_label"] == "T9"
    assert "leave_at" in first

    only_bus = await _get(hass, device_id=[device_id], lines=["999"])
    assert [d["line_id"] for d in only_bus["stops"][0]["departures"]] == [LINE_BUS]
    by_id = await _get(hass, device_id=device_id, lines="c09002")
    assert [d["line_id"] for d in by_id["stops"][0]["departures"]] == [LINE_BUS]
    south = await _get(hass, device_id=device_id, destination="sud")
    assert [d["destination"] for d in south["stops"][0]["departures"]] == [
        "Terminus Sud"
    ]
    limited = await _get(hass, device_id=device_id, limit=1)
    assert len(limited["stops"][0]["departures"]) == 1


async def test_get_departures_polling_matches_sensor(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    """With polling disabled in the system options, both say polling false."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        pref_disable_polling=True,
        subentries_data=[stop_subentry()],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    response = await _get(hass, device_id=_device_id(hass, entry))
    assert response["stops"][0]["polling"] is False
    state = hass.states.get("sensor.gare_demo_next_departure")
    assert state is not None
    assert state.attributes["polling"] is False


async def test_device_lookup_uses_single_entry_fields(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The stop of a device is read without the deprecated mapping."""
    await _get(hass, device_id=_device_id(hass, loaded))
    assert "config_entries_subentries" not in caplog.text


async def test_get_departures_not_running(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    servers.departures[QUAY_A] = lambda: stop_monitoring(
        visit(LINE_BUS, "Porte Démo", 6, DepartureStatus="cancelled"),
    )
    await loaded.runtime_data.departures.async_refresh()
    await hass.async_block_till_done()
    device_id = _device_id(hass, loaded)
    response = await _get(hass, device_id=device_id)
    assert all(d["running"] for d in response["stops"][0]["departures"])
    response = await _get(hass, device_id=device_id, include_not_running=True)
    assert any(not d["running"] for d in response["stops"][0]["departures"])


async def test_get_departures_unknown_device(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await _get(hass, device_id="nope")
    assert err.value.translation_key == "device_not_found"
    # The API device of the entry is not a stop.
    api = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, loaded.entry_id), loaded.entry_id
    )
    assert api is not None
    with pytest.raises(ServiceValidationError) as err:
        await _get(hass, device_id=api.id)
    assert err.value.translation_key == "device_not_found"


async def test_get_departures_entry_not_loaded(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    device_id = _device_id(hass, loaded)
    assert await hass.config_entries.async_unload(loaded.entry_id)
    await hass.async_block_till_done()
    assert loaded.state is ConfigEntryState.NOT_LOADED
    with pytest.raises(ServiceValidationError) as err:
        await _get(hass, device_id=device_id)
    assert err.value.translation_key == "entry_not_loaded"


async def test_refresh(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    # Just polled at setup: too soon.
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    assert err.value.translation_key == "refresh_too_soon"
    assert err.value.translation_placeholders == {"seconds": "20"}

    freezer.tick(timedelta(seconds=21))
    polls = len(servers.calls_to("stop-monitoring"))
    await hass.services.async_call(
        DOMAIN, "refresh", {"config_entry_id": loaded.entry_id}, blocking=True
    )
    # One request per quay.
    assert len(servers.calls_to("stop-monitoring")) == polls + 2

    freezer.tick(timedelta(seconds=5))
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    assert err.value.translation_key == "refresh_too_soon"

    freezer.tick(timedelta(seconds=30))
    feeds = len(servers.calls_to("disruptions_bulk"))
    freezer.tick(timedelta(minutes=5))
    await hass.services.async_call(
        DOMAIN, "refresh", {"include_messages": True}, blocking=True
    )
    assert len(servers.calls_to("disruptions_bulk")) == feeds + 1


async def test_refresh_refused_during_quota_pause(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.tick(timedelta(seconds=30))
    quota = loaded.runtime_data.quota
    quota.block("stop_monitoring", quota.now() + timedelta(minutes=1), daily=False)
    polls = len(servers.calls_to("stop-monitoring"))
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    assert err.value.translation_key == "rate_limited"
    assert len(servers.calls_to("stop-monitoring")) == polls


async def test_refresh_unknown_entry(
    hass: HomeAssistant, servers: FakeServers, loaded: MockConfigEntry
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "refresh", {"config_entry_id": "nope"}, blocking=True
        )
    assert err.value.translation_key == "entry_not_found"

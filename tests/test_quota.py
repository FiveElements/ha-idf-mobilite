"""Tests of the quota sensors, repair issues and diagnostics."""

from __future__ import annotations

from datetime import timedelta
import json

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.idf_mobilite.const import CONF_QUAY_COORDS, DOMAIN
from custom_components.idf_mobilite.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.const import CONF_API_KEY, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from .conftest import API_KEY, QUAY_A, FakeServers, stop_subentry

QUOTA = "sensor.prim_api_quota_left_departures"


async def _refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    seconds: float,
    entry: MockConfigEntry,
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    await entry.runtime_data.departures.async_refresh()
    await hass.async_block_till_done()


async def test_quota_sensors(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    registry = er.async_get(hass)
    entries = {
        e.translation_key: e
        for e in er.async_entries_for_config_entry(registry, loaded.entry_id)
        if e.translation_key and e.translation_key.startswith("quota_")
    }
    assert set(entries) == {
        "quota_stop_monitoring",
        "quota_navitia",
        "quota_disruptions_bulk",
    }
    assert entries["quota_stop_monitoring"].disabled_by is None
    assert entries["quota_navitia"].disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert (
        entries["quota_disruptions_bulk"].disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    assert all(
        e.entity_category is EntityCategory.DIAGNOSTIC and e.config_subentry_id is None
        for e in entries.values()
    )
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, loaded.entry_id), loaded.entry_id
    )
    assert device is not None
    assert device.name == "PRIM API"
    assert entries["quota_stop_monitoring"].device_id == device.id

    state = hass.states.get(QUOTA)
    assert state.state == "99000"
    assert state.attributes["unit_of_measurement"] == "requests"
    assert state.attributes["limit_day"] == 100000
    assert state.attributes["used_today"] == 1000
    assert state.attributes["limit_second"] == 100
    # Two quays a minute, all day.
    assert state.attributes["planned_per_day"] == 2880
    assert state.attributes["stretch"] == 1.0
    assert state.attributes["blocked_until"] is None
    assert "set-cookie" not in json.dumps(dict(state.attributes))


async def test_quota_sensor_writes_once_a_minute(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _refresh(hass, freezer, 61, loaded)
    servers.quota_headers["stop-monitoring"] = {"x-ratelimit-remaining-day": "98000"}
    await _refresh(hass, freezer, 10, loaded)
    assert hass.states.get(QUOTA).state == "99000"
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(QUOTA).state == "98000"


async def test_quota_low_issue_hysteresis(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    issue_id = f"quota_low_stop_monitoring_{loaded.entry_id}"
    registry = ir.async_get(hass)
    for remaining, present in (("9000", True), ("15000", True), ("21000", False)):
        servers.quota_headers["stop-monitoring"] = {
            "x-ratelimit-remaining-day": remaining
        }
        await _refresh(hass, freezer, 61, loaded)
        assert (registry.async_get_issue(DOMAIN, issue_id) is not None) is present
    servers.quota_headers["stop-monitoring"] = {"x-ratelimit-remaining-day": "5000"}
    await _refresh(hass, freezer, 61, loaded)
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders["remaining"] == "5000"
    assert issue.translation_placeholders["api"] == "stop-monitoring"
    # Unloading the entry takes its issues away.
    assert await hass.config_entries.async_unload(loaded.entry_id)
    assert registry.async_get_issue(DOMAIN, issue_id) is None


async def test_quota_exhausted_is_a_low_quota(
    hass: HomeAssistant,
    servers: FakeServers,
    loaded: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An exhausted quota asks what a low one asks: one issue, quota_low."""
    low_id = f"quota_low_stop_monitoring_{loaded.entry_id}"
    registry = ir.async_get(hass)
    servers.set("stop-monitoring", (429, {}, {"x-ratelimit-remaining-day": "0"}))
    await _refresh(hass, freezer, 61, loaded)
    issue = registry.async_get_issue(DOMAIN, low_id)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders["remaining"] == "0"
    # No issue that asks nothing of the user; a warning in the log instead.
    assert (
        registry.async_get_issue(
            DOMAIN, f"quota_exhausted_stop_monitoring_{loaded.entry_id}"
        )
        is None
    )
    assert "daily quota of stop-monitoring exhausted" in caplog.text
    # The sensor writes at most once a minute.
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.prim_api_quota_left_departures")
    assert state.attributes["exhausted"] is True
    servers.overrides.clear()
    await _refresh(hass, freezer, 15 * 60, loaded)
    assert registry.async_get_issue(DOMAIN, low_id) is None
    assert not loaded.runtime_data.quota.daily_blocked("stop_monitoring")


async def test_diagnostics_include_quota_without_secrets(
    hass: HomeAssistant, servers: FakeServers
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: API_KEY},
        subentries_data=[
            stop_subentry(
                # Digits no timestamp nor rate can contain by chance.
                **{
                    CONF_QUAY_COORDS: {
                        QUAY_A: {"latitude": 0.123457, "longitude": 0.654321}
                    }
                }
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag, default=str)
    assert API_KEY not in text
    assert "secret" not in text
    assert "0.123457" not in text
    assert "0.654321" not in text
    [subentry] = diag["entry"]["subentries"]
    assert subentry["data"][CONF_QUAY_COORDS] == "**REDACTED**"
    assert all(stop[CONF_QUAY_COORDS] == "**REDACTED**" for stop in diag["stops"])
    assert diag["quota"]["stop_monitoring"]["snapshot"]["remaining_day"] == 99000
    assert diag["traffic_feed"]["entries"] == 1
    assert diag["traffic_feed"]["last_error"] is None
    assert diag["messages"]["source"] == "bulk"
    assert diag["polling"]["enabled"] is True
    assert set(diag["polling"]["next_due"]) == {QUAY_A, "STIF:StopPoint:Q:900002:"}
    assert diag["contract_version"] == 1

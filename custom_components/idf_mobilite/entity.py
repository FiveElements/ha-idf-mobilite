"""Base entities: one service device per monitored stop, one for the API."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    ATTRIBUTION,
    CONF_COMMUNE,
    CONF_WALK,
    DOMAIN,
    MANUFACTURER,
    PRIM_PORTAL_URL,
)
from .coordinator import DeparturesCoordinator, StopData, WalkSettings
from .sync import SyncController
from .walk import leave_in


def walk_enabled(subentry: ConfigSubentry) -> bool:
    """Return True when a stop has the walking entities.

    Read at setup: changing it goes through the reconfiguration, which
    reloads the entry.
    """
    return WalkSettings.from_data(subentry.data.get(CONF_WALK)).enabled


# model_id of the devices: the action and blueprint selectors offer the
# stops alone (model_id stop), never the API device, which no stop action
# accepts. model stays the stop's town, as before.
MODEL_ID_STOP = "stop"
MODEL_ID_API = "api"


def api_device_info(hass: HomeAssistant, entry: ConfigEntry) -> DeviceInfo:
    """Return the device of an entry's API key (the quota sensors).

    It has no next_departure entity, so the cards never offer it as a stop.
    Named "API PRIM" when the integration has one key: the entity ids of
    that single key never change. With several keys each device is named
    after its entry, or every entity of the second one would end in _2.
    """
    named = len(hass.config_entries.async_entries(DOMAIN)) > 1
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        translation_key="prim_api_named" if named else "prim_api",
        translation_placeholders={"title": entry.title} if named else None,
        manufacturer=MANUFACTURER,
        model="PRIM",
        model_id=MODEL_ID_API,
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=PRIM_PORTAL_URL,
    )


class SyncEntity(Entity):
    """An entity of the situational sync, on the API device of the entry.

    Written on every change of the sync, never polled: none of them sends
    a request of its own.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, sync: SyncController, entry_id: str, key: str) -> None:
        """Attach the entity to the API device of the entry."""
        self._sync = sync
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = api_device_info(sync.hass, sync.entry)

    async def async_added_to_hass(self) -> None:
        """Follow the sync."""
        await super().async_added_to_hass()
        self.async_on_remove(self._sync.add_listener(self.async_write_ha_state))


class IdfMobiliteEntity(CoordinatorEntity[DeparturesCoordinator]):
    """An entity of one stop (subentry)."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(
        self, coordinator: DeparturesCoordinator, subentry: ConfigSubentry, key: str
    ) -> None:
        """Attach the entity to the device of its stop."""
        super().__init__(coordinator)
        self._subentry = subentry
        self._attr_unique_id = f"{subentry.subentry_id}_{key}"
        self._attr_translation_key = key
        commune = subentry.data.get(CONF_COMMUNE)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            manufacturer=MANUFACTURER,
            model=commune or None,
            model_id=MODEL_ID_STOP,
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=PRIM_PORTAL_URL,
        )

    async def async_update(self) -> None:
        """Poll this stop when the user (or an automation) asks for it.

        homeassistant.update_entity lands here: only this stop's quays are
        polled, and it gets hot for a while. With polling disabled in the
        system options every quay of the entry is polled, as before.
        """
        if not self.enabled:
            return
        await self.coordinator.async_request_stops({self._subentry.subentry_id})

    @property
    def stop_data(self) -> StopData | None:
        """Return the data of this entity's stop."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get(self._subentry.subentry_id)

    @property
    def available(self) -> bool:
        """Return True when the last poll produced data for this stop."""
        return super().available and self.stop_data is not None


class TrafficEntity(IdfMobiliteEntity):
    """An entity showing traffic messages.

    homeassistant.update_entity on it refreshes the messages, not the
    departures: an automation can drive each at its own pace.
    """

    async def async_update(self) -> None:
        """Refresh the traffic messages now."""
        if not self.enabled:
            return
        await self.coordinator.messages.async_request_refresh()


class WalkEntity(IdfMobiliteEntity):
    """An entity about walking to the stop.

    Re-rendered every minute with the board (no request), so "leave in"
    counts down between two polls.
    """

    @property
    def walk(self) -> dict[str, Any] | None:
        """Return the walk summary of the stop."""
        data = self.stop_data
        return data.walk if data else None

    @property
    def target(self) -> dict[str, Any] | None:
        """Return the first departure one can still walk to."""
        data = self.stop_data
        return data.reachable if data else None

    @property
    def leave_in(self) -> int | None:
        """Return the minutes before leaving for that departure."""
        target = self.target
        when = dt_util.parse_datetime(target["leave_at"]) if target else None
        return leave_in(when, dt_util.utcnow()) if when else None

    @property
    def available(self) -> bool:
        """Return True while walking is computed for the stop."""
        return super().available and self.walk is not None

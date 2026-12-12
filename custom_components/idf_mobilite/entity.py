"""Base entities: one service device per monitored stop, one for the API."""

from __future__ import annotations

from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, CONF_COMMUNE, DOMAIN, MANUFACTURER, PRIM_PORTAL_URL
from .coordinator import DeparturesCoordinator, StopData


def api_device_info(entry_id: str) -> DeviceInfo:
    """Return the device of an entry's API key (the quota sensors).

    It has no next_departure entity, so the cards never offer it as a stop.
    """
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        translation_key="prim_api",
        manufacturer=MANUFACTURER,
        model="PRIM",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=PRIM_PORTAL_URL,
    )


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
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=PRIM_PORTAL_URL,
        )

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

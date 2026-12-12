"""Base entity: one service device per monitored stop."""

from __future__ import annotations

from homeassistant.config_entries import ConfigSubentry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, CONF_COMMUNE, DOMAIN, MANUFACTURER
from .coordinator import IdfMobiliteCoordinator, StopData


class IdfMobiliteEntity(CoordinatorEntity[IdfMobiliteCoordinator]):
    """An entity of one stop (subentry)."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(
        self, coordinator: IdfMobiliteCoordinator, subentry: ConfigSubentry, key: str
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
            configuration_url="https://prim.iledefrance-mobilites.fr",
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

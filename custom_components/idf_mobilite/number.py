"""Number of the API device: how long the sync stays on when started."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SYNC_DURATION_MAX, SYNC_DURATION_MIN, SYNC_DURATION_STEP
from .coordinator import IdfMobiliteConfigEntry
from .entity import SyncEntity

# The sync controller does the work; nothing is polled here.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the sync duration of the entry."""
    async_add_entities(
        [SyncDurationNumber(entry.runtime_data.sync, entry.entry_id, "sync_duration")]
    )


class SyncDurationNumber(SyncEntity, NumberEntity):
    """Minutes of a timed sync started by the button or the select.

    Kept in the sync's store, with the mode: no restore state needed.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = SYNC_DURATION_MIN
    _attr_native_max_value = SYNC_DURATION_MAX
    _attr_native_step = SYNC_DURATION_STEP
    _attr_mode = NumberMode.BOX

    @property
    def native_value(self) -> float:
        """Return the duration in minutes."""
        return self._sync.duration

    async def async_set_native_value(self, value: float) -> None:
        """Change the duration."""
        await self._sync.async_set_duration(round(value))

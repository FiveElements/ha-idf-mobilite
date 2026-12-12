"""Switch of a stop: poll it or not (to save the quota at night)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SUBENTRY_STOP
from .coordinator import IdfMobiliteConfigEntry
from .entity import IdfMobiliteEntity

# The coordinator does all the I/O.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the polling switch of every stop."""
    coordinator = entry.runtime_data.departures
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_STOP:
            continue
        async_add_entities(
            [PollingSwitch(coordinator, subentry, "polling")],
            config_subentry_id=subentry.subentry_id,
        )


class PollingSwitch(IdfMobiliteEntity, SwitchEntity):
    """On while the stop is polled.

    Off, the stop costs no request: its board drains from the cache and its
    entities stay available (switching off is not a failure). The state is
    kept by the coordinator's store, read before the first poll.
    """

    _attr_entity_category = EntityCategory.CONFIG

    @property
    def is_on(self) -> bool:
        """Return True while the stop is polled."""
        return self._subentry.subentry_id not in self.coordinator.polling_off

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Poll the stop again, at once."""
        await self.coordinator.async_set_polling(self._subentry.subentry_id, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop polling the stop."""
        await self.coordinator.async_set_polling(self._subentry.subentry_id, False)
        self.async_write_ha_state()

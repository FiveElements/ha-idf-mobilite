"""Select of the API device: the situational sync, off, on or timed."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SYNC_MODES, SYNC_OFF, SYNC_ON, SYNC_TIMED
from .coordinator import IdfMobiliteConfigEntry
from .entity import SyncEntity

# The sync controller does the work; nothing is polled here.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the sync select of the entry."""
    async_add_entities(
        [SyncModeSelect(entry.runtime_data.sync, entry.entry_id, "sync_mode")]
    )


class SyncModeSelect(SyncEntity, SelectEntity):
    """Off: no request at all. On: smart collection. Timed: on for a while.

    Choosing "timed" starts a new period of the sync duration (number
    entity), replacing the current end.
    """

    _attr_options = SYNC_MODES

    @property
    def current_option(self) -> str:
        """Return the mode of the sync."""
        return self._sync.mode

    async def async_select_option(self, option: str) -> None:
        """Change the mode of the sync."""
        if option == SYNC_TIMED:
            await self._sync.async_set(
                SYNC_TIMED, self._sync.timed_until(), extend=False
            )
        elif option == SYNC_ON:
            await self._sync.async_set(SYNC_ON)
        else:
            await self._sync.async_set(SYNC_OFF)

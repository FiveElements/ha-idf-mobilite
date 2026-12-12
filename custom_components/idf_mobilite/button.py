"""Button of the API device: start the sync for its duration."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SYNC_TIMED
from .coordinator import IdfMobiliteConfigEntry
from .entity import SyncEntity

# The sync controller does the work; nothing is polled here.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the sync button of the entry."""
    async_add_entities(
        [SyncActivateButton(entry.runtime_data.sync, entry.entry_id, "sync_activate")]
    )


class SyncActivateButton(SyncEntity, ButtonEntity):
    """Sync on for the duration (number entity), from now.

    Never shortens a later end nor turns a permanent sync into a timed one:
    pressing it twice is harmless.
    """

    async def async_press(self) -> None:
        """Start, or extend, a timed sync."""
        await self._sync.async_set(SYNC_TIMED, self._sync.timed_until())

"""The Île-de-France Mobilités (PRIM) integration."""

from __future__ import annotations

from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import OpenDataClient, PrimClient
from .coordinator import IdfMobiliteConfigEntry, IdfMobiliteCoordinator

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: IdfMobiliteConfigEntry) -> bool:
    """Set up one API key and the stops added under it."""
    session = async_get_clientsession(hass)
    coordinator = IdfMobiliteCoordinator(
        hass,
        entry,
        PrimClient(session, entry.data[CONF_API_KEY]),
        OpenDataClient(session),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: IdfMobiliteConfigEntry
) -> bool:
    """Unload an entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload_entry(
    hass: HomeAssistant, entry: IdfMobiliteConfigEntry
) -> None:
    """Reload when options change or a stop is added or removed.

    Subentries carry their own entities; a reload is the simplest way to
    create or drop them together with the coordinator's list of stops.
    """
    await hass.config_entries.async_reload(entry.entry_id)

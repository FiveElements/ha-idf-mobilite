"""The Île-de-France Mobilités (PRIM) integration."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .api import OpenDataClient, PrimClient, QuotaTracker
from .const import CONF_MESSAGE_INTERVAL, DEFAULT_MESSAGE_INTERVAL, DOMAIN
from .coordinator import IdfMobiliteConfigEntry, setup_runtime
from .feed import DATA_FEED, DisruptionFeed
from .issues import QuotaIssues
from .services import async_setup_services

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.SENSOR,
    Platform.SWITCH,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions: they exist even before an entry loads."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: IdfMobiliteConfigEntry) -> bool:
    """Set up one API key and the stops added under it."""
    session = async_get_clientsession(hass)
    client = PrimClient(session, entry.data[CONF_API_KEY], QuotaTracker())
    feed = hass.data.get(DATA_FEED)
    if feed is None:
        feed = hass.data[DATA_FEED] = DisruptionFeed(hass)
    feed.register(
        entry.entry_id,
        client,
        timedelta(
            seconds=entry.options.get(CONF_MESSAGE_INTERVAL, DEFAULT_MESSAGE_INTERVAL)
        ),
    )
    entry.async_on_unload(lambda: _release_feed(hass, entry.entry_id))
    runtime = setup_runtime(hass, entry, client, OpenDataClient(session), feed)
    issues = QuotaIssues(hass, entry.entry_id, client.quota)
    entry.async_on_unload(issues.async_start())

    await runtime.departures.async_config_entry_first_refresh()
    # Messages are secondary: a failure here never blocks the setup.
    await runtime.messages.async_refresh()
    entry.runtime_data = runtime

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


def _release_feed(hass: HomeAssistant, entry_id: str) -> None:
    """Stop sharing the traffic feed with an entry; drop it with the last."""
    feed = hass.data.get(DATA_FEED)
    if feed is not None and feed.unregister(entry_id):
        hass.data.pop(DATA_FEED)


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


async def async_remove_entry(
    hass: HomeAssistant, entry: IdfMobiliteConfigEntry
) -> None:
    """Forget the stored polling switches of a removed entry."""
    await Store[dict[str, list[str]]](
        hass, 1, f"{DOMAIN}.{entry.entry_id}"
    ).async_remove()

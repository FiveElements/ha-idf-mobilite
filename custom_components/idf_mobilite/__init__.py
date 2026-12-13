"""The Île-de-France Mobilités (PRIM) integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .api import OpenDataClient, PrimClient, QuotaTracker
from .const import (
    CONF_COLLECTION_MODE,
    CONF_DEFAULT_PRESENCE_ZONE,
    CONF_LEARNING,
    CONF_MESSAGE_INTERVAL,
    DEFAULT_COLLECTION_MODE,
    DEFAULT_LEARNING,
    DEFAULT_MESSAGE_INTERVAL,
    DOMAIN,
    ISSUE_COLLECTOR_MIGRATION,
)
from .coordinator import IdfMobiliteConfigEntry, reference_store_key, setup_runtime
from .demand import DemandTracker
from .feed import DATA_FEED, DisruptionFeed
from .issues import QuotaIssues
from .services import async_setup_services
from .sync import SyncController

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.NUMBER,
    Platform.SELECT,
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
    runtime.demand = DemandTracker(hass, entry, runtime.departures)
    await runtime.demand.async_start()
    issues = QuotaIssues(hass, entry.entry_id, client.quota)
    entry.async_on_unload(issues.async_start())
    # Read before the first refresh: a sync off costs no request at start.
    runtime.sync = SyncController(hass, entry, runtime)
    await runtime.sync.async_load()

    await runtime.departures.async_config_entry_first_refresh()
    if runtime.sync.active:
        # Messages are secondary: a failure here never blocks the setup.
        await runtime.messages.async_refresh()
    entry.runtime_data = runtime

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The entities exist now: an automation reading them can raise a stop.
    runtime.demand.async_entities_ready()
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


async def async_migrate_entry(
    hass: HomeAssistant, entry: IdfMobiliteConfigEntry
) -> bool:
    """Migrate an entry: 1.1 -> 1.2 adds the smart collection options.

    With no presence zone and no demand entity, a migrated entry polls
    exactly as before: an update changes nothing until the user opts in.
    """
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        hass.config_entries.async_update_entry(
            entry,
            options={
                CONF_COLLECTION_MODE: DEFAULT_COLLECTION_MODE,
                CONF_LEARNING: DEFAULT_LEARNING,
                CONF_DEFAULT_PRESENCE_ZONE: "",
                **entry.options,
            },
            minor_version=2,
        )
    return True


async def async_remove_entry(
    hass: HomeAssistant, entry: IdfMobiliteConfigEntry
) -> None:
    """Forget what the entry stored: switches, boards, habits, sync, events."""
    for key in (
        f"{DOMAIN}.{entry.entry_id}",
        f"{DOMAIN}.{entry.entry_id}.collector",
        f"{DOMAIN}.{entry.entry_id}.habits",
        f"{DOMAIN}.{entry.entry_id}.sync",
        f"{DOMAIN}.{entry.entry_id}.events",
        reference_store_key(entry.entry_id),
    ):
        await Store[dict[str, Any]](hass, 1, key).async_remove()
    # Its fix would only find the entry gone.
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_COLLECTOR_MIGRATION}_{entry.entry_id}")

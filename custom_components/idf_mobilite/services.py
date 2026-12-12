"""Actions: departures from the cache, and a guarded refresh."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import probatio

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.util import dt as dt_util

from .board import is_running, minutes_until
from .const import (
    CONTRACT_VERSION,
    DEFAULT_WATCH_MINUTES,
    DOMAIN,
    REFRESH_COOLDOWN_SECONDS,
    WATCH_MAX_MINUTES,
)
from .coordinator import IdfMobiliteConfigEntry

SERVICE_GET_DEPARTURES = "get_departures"
SERVICE_REFRESH = "refresh"
SERVICE_WATCH = "watch"
SERVICE_RESET_LEARNING = "reset_learning"
ATTR_MINUTES = "minutes"

ATTR_DEVICE_ID = "device_id"
ATTR_LINES = "lines"
ATTR_DESTINATION = "destination"
ATTR_LIMIT = "limit"
ATTR_INCLUDE_NOT_RUNNING = "include_not_running"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_INCLUDE_MESSAGES = "include_messages"

DEFAULT_LIMIT = 10
MAX_LIMIT = 50

GET_DEPARTURES_SCHEMA = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): probatio.All(cv.ensure_list, [cv.string]),
        probatio.Optional(ATTR_LINES, default=[]): probatio.All(
            cv.ensure_list, [cv.string]
        ),
        probatio.Optional(ATTR_DESTINATION): cv.string,
        probatio.Optional(ATTR_LIMIT, default=DEFAULT_LIMIT): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=MAX_LIMIT)
        ),
        probatio.Optional(ATTR_INCLUDE_NOT_RUNNING, default=False): cv.boolean,
    }
)
REFRESH_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        probatio.Optional(ATTR_DEVICE_ID): probatio.All(cv.ensure_list, [cv.string]),
        probatio.Optional(ATTR_INCLUDE_MESSAGES, default=False): cv.boolean,
    }
)
WATCH_SCHEMA = probatio.Schema(
    {
        probatio.Required(ATTR_DEVICE_ID): probatio.All(cv.ensure_list, [cv.string]),
        probatio.Optional(ATTR_MINUTES, default=DEFAULT_WATCH_MINUTES): probatio.All(
            probatio.Coerce(int), probatio.Range(min=0, max=WATCH_MAX_MINUTES)
        ),
    }
)
RESET_LEARNING_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_DEVICE_ID): probatio.All(cv.ensure_list, [cv.string]),
    }
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions of the integration (once, at its setup)."""

    async def get_departures(call: ServiceCall) -> ServiceResponse:
        return _get_departures(hass, call)

    async def refresh(call: ServiceCall) -> None:
        await _async_refresh(hass, call)

    async def watch(call: ServiceCall) -> None:
        for entry, subentry_ids in _stops_by_entry(hass, call.data[ATTR_DEVICE_ID]):
            await entry.runtime_data.demand.async_watch(
                subentry_ids, call.data[ATTR_MINUTES]
            )

    async def reset_learning(call: ServiceCall) -> None:
        if devices := call.data.get(ATTR_DEVICE_ID):
            for entry, subentry_ids in _stops_by_entry(hass, devices):
                await entry.runtime_data.demand.async_reset(subentry_ids)
            return
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            await entry.runtime_data.demand.async_reset(None)

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_DEPARTURES,
        get_departures,
        schema=GET_DEPARTURES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_REFRESH, refresh, schema=REFRESH_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_WATCH, watch, schema=WATCH_SCHEMA)
    hass.services.async_register(
        DOMAIN,
        SERVICE_RESET_LEARNING,
        reset_learning,
        schema=RESET_LEARNING_SCHEMA,
    )


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> IdfMobiliteConfigEntry:
    """Return a loaded entry of the integration, else raise."""
    entry: IdfMobiliteConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_found",
            translation_placeholders={"entry_id": entry_id},
        )
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="entry_not_loaded"
        )
    return entry


def _matches_line(dep: dict[str, Any], wanted: set[str]) -> bool:
    """Return True when a departure is on one of the wanted lines.

    A line is named by its id (C09001), its label (RER Z) or its short name
    (Z), whatever the case: the same names the cards accept.
    """
    names = {
        str(dep.get(key)).casefold()
        for key in ("line_id", "line_label", "line_name")
        if dep.get(key)
    }
    return bool(names & wanted)


def _get_departures(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """Return the departures of some stops, from the last poll: no request."""
    registry = dr.async_get(hass)
    now = dt_util.utcnow()
    wanted = {line.strip().casefold() for line in call.data[ATTR_LINES] if line.strip()}
    destination = str(call.data.get(ATTR_DESTINATION) or "").strip().casefold()
    stops: list[dict[str, Any]] = []
    for device_id in call.data[ATTR_DEVICE_ID]:
        device = registry.async_get(device_id)
        subentry_id, entry_id = _stop_of_device(device)
        if subentry_id is None or entry_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={"device_id": device_id},
            )
        entry = _loaded_entry(hass, entry_id)
        coordinator = entry.runtime_data.departures
        data = (coordinator.data or {}).get(subentry_id)
        subentry = entry.subentries[subentry_id]
        departures: list[dict[str, Any]] = []
        for dep in data.departures if data else []:
            if not call.data[ATTR_INCLUDE_NOT_RUNNING] and not is_running(dep):
                continue
            if wanted and not _matches_line(dep, wanted):
                continue
            if (
                destination
                and destination not in str(dep.get("destination")).casefold()
            ):
                continue
            departures.append({**dep, "minutes": minutes_until(dep, now)})
        stops.append(
            {
                "device_id": device_id,
                "stop_name": subentry.title,
                "contract_version": CONTRACT_VERSION,
                "last_update": data.last_update.isoformat()
                if data and data.last_update
                else None,
                "polling": coordinator.published_polling(data),
                "traffic_status": data.traffic_status if data else None,
                "walk": dict(data.walk) if data and data.walk else None,
                "departures": departures[: call.data[ATTR_LIMIT]],
            }
        )
    return cast(ServiceResponse, {"stops": stops})


def _stop_of_device(
    device: dr.DeviceEntry | dr.ChildDeviceEntry | None,
) -> tuple[str | None, str | None]:
    """Return the subentry and entry of a stop device, None for any other."""
    if device is None:
        return None, None
    # A device belongs to a single entry and subentry: config_entry_id and
    # config_subentry_id replace config_entries_subentries (deprecated,
    # removed in 2027.10). The API device has no subentry: not a stop.
    entry_id = device.config_entry_id
    subentry_id = device.config_subentry_id
    if entry_id is None or subentry_id is None:
        return None, None
    if (DOMAIN, subentry_id) not in device.identifiers:
        return None, None
    return subentry_id, entry_id


def _stops_by_entry(
    hass: HomeAssistant, device_ids: list[str]
) -> list[tuple[IdfMobiliteConfigEntry, set[str]]]:
    """Return the loaded entries of some stop devices, with their stops."""
    registry = dr.async_get(hass)
    grouped: dict[str, set[str]] = {}
    for device_id in device_ids:
        subentry_id, entry_id = _stop_of_device(registry.async_get(device_id))
        if subentry_id is None or entry_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={"device_id": device_id},
            )
        grouped.setdefault(entry_id, set()).add(subentry_id)
    return [(_loaded_entry(hass, eid), ids) for eid, ids in grouped.items()]


async def _async_refresh(hass: HomeAssistant, call: ServiceCall) -> None:
    """Poll now, unless a poll just ran or PRIM asked to wait.

    With device_id, only those stops are polled (and get hot for a while);
    each quay keeps the cooldown of an explicit request.
    """
    if devices := call.data.get(ATTR_DEVICE_ID):
        for entry, subentry_ids in _stops_by_entry(hass, devices):
            _check_not_blocked(entry)
            if call.data[ATTR_INCLUDE_MESSAGES]:
                await entry.runtime_data.messages.async_refresh()
            await entry.runtime_data.departures.async_request_stops(subentry_ids)
        return
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
        entries = [_loaded_entry(hass, entry_id)]
    else:
        entries = list(hass.config_entries.async_loaded_entries(DOMAIN))
    now = dt_util.utcnow()
    cooldown = timedelta(seconds=REFRESH_COOLDOWN_SECONDS)
    for entry in entries:
        runtime = entry.runtime_data
        _check_not_blocked(entry)
        last = runtime.departures.last_poll
        if last is not None and now - last < cooldown:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="refresh_too_soon",
                translation_placeholders={"seconds": str(REFRESH_COOLDOWN_SECONDS)},
            )
    for entry in entries:
        runtime = entry.runtime_data
        if call.data[ATTR_INCLUDE_MESSAGES]:
            await runtime.messages.async_refresh()
        await runtime.departures.async_refresh()


def _check_not_blocked(entry: IdfMobiliteConfigEntry) -> None:
    """Refuse a refresh while PRIM asked to wait."""
    until = entry.runtime_data.quota.blocked_until("stop_monitoring")
    if until is not None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="rate_limited",
            translation_placeholders={
                "until": dt_util.as_local(until).strftime("%H:%M:%S")
            },
        )

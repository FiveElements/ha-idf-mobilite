"""Actions: departures from the cache, a guarded refresh, the sync."""

from __future__ import annotations

from datetime import datetime, timedelta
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
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .board import is_running, minutes_until
from .const import (
    ACTIVATE_MAX_MINUTES,
    CONTRACT_VERSION,
    DEFAULT_WATCH_MINUTES,
    DOMAIN,
    REFRESH_COOLDOWN_SECONDS,
    SYNC_OFF,
    SYNC_ON,
    SYNC_TIMED,
    WATCH_MAX_MINUTES,
)
from .coordinator import IdfMobiliteConfigEntry

SERVICE_GET_DEPARTURES = "get_departures"
SERVICE_REFRESH = "refresh"
SERVICE_WATCH = "watch"
SERVICE_RESET_LEARNING = "reset_learning"
SERVICE_ACTIVATE = "activate"
SERVICE_DEACTIVATE = "deactivate"
ATTR_MINUTES = "minutes"
ATTR_DURATION = "duration"
ATTR_UNTIL = "until"
ATTR_EXTEND = "extend"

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
# An entry, or stops: both at once would leave one of them ignored.
_TARGET = {
    probatio.Exclusive(ATTR_CONFIG_ENTRY_ID, "target"): cv.string,
    probatio.Exclusive(ATTR_DEVICE_ID, "target"): probatio.All(
        cv.ensure_list, [cv.string]
    ),
}
REFRESH_SCHEMA = probatio.Schema(
    {
        **_TARGET,
        probatio.Optional(ATTR_INCLUDE_MESSAGES, default=False): cv.boolean,
    }
)
ACTIVATE_SCHEMA = probatio.Schema(
    {
        **_TARGET,
        probatio.Exclusive(ATTR_DURATION, "end"): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=ACTIVATE_MAX_MINUTES)
        ),
        probatio.Exclusive(ATTR_UNTIL, "end"): cv.string,
        probatio.Optional(ATTR_EXTEND, default=True): cv.boolean,
    }
)
DEACTIVATE_SCHEMA = probatio.Schema(_TARGET)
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
        minutes = call.data[ATTR_MINUTES]
        targets = _stops_by_entry(hass, call.data[ATTR_DEVICE_ID])
        if minutes > 0:
            # A stop switched off is never watched: it must not wake its key
            # up either. Checked for every target before anything changes.
            targets = [
                (entry, ids - entry.runtime_data.departures.polling_off)
                for entry, ids in targets
            ]
            if not any(ids for _entry, ids in targets):
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="stop_polling_off"
                )
        for entry, subentry_ids in targets:
            if not subentry_ids:
                continue
            sync = entry.runtime_data.sync
            if sync.mode != SYNC_ON and minutes > 0:
                # Watching a stop of an entry asleep wakes the entry up for
                # that long, then lets it sleep again; a timed sync ending
                # sooner is extended to the end of the watch, never cut.
                await sync.async_set(SYNC_TIMED, sync.timed_until(minutes), extend=True)
            await entry.runtime_data.demand.async_watch(subentry_ids, minutes)

    async def reset_learning(call: ServiceCall) -> None:
        if devices := call.data.get(ATTR_DEVICE_ID):
            for entry, subentry_ids in _stops_by_entry(hass, devices):
                await entry.runtime_data.demand.async_reset(subentry_ids)
            return
        for entry in _all_loaded(hass):
            await entry.runtime_data.demand.async_reset(None)

    async def activate(call: ServiceCall) -> None:
        await _async_activate(hass, call)

    async def deactivate(call: ServiceCall) -> None:
        for entry, _stops in _target_entries(hass, call):
            await entry.runtime_data.sync.async_set(SYNC_OFF)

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
    # Erasing what was learnt is not for every user of the house.
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_RESET_LEARNING,
        reset_learning,
        schema=RESET_LEARNING_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_ACTIVATE, activate, schema=ACTIVATE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_DEACTIVATE, deactivate, schema=DEACTIVATE_SCHEMA
    )


def _all_loaded(hass: HomeAssistant) -> list[IdfMobiliteConfigEntry]:
    """Return the loaded entries, else raise: an action must not do nothing."""
    entries: list[IdfMobiliteConfigEntry] = list(
        hass.config_entries.async_loaded_entries(DOMAIN)
    )
    if not entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="entry_not_loaded"
        )
    return entries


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
                "system_polling": coordinator.polling,
                "sync_mode": coordinator.sync_mode,
                "sync_until": coordinator.sync_until.isoformat()
                if coordinator.sync_until
                else None,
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


def _target_entries(
    hass: HomeAssistant, call: ServiceCall
) -> list[tuple[IdfMobiliteConfigEntry, set[str]]]:
    """Return the entries an action targets, with the stops named.

    config_entry_id: that entry. device_id: the entries of those stops
    (or of an "PRIM API" device, with no stop). Neither: every loaded entry.
    """
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
        return [(_loaded_entry(hass, entry_id), set())]
    devices = call.data.get(ATTR_DEVICE_ID)
    if not devices:
        return [(entry, set()) for entry in _all_loaded(hass)]
    registry = dr.async_get(hass)
    grouped: dict[str, set[str]] = {}
    for device_id in devices:
        device = registry.async_get(device_id)
        subentry_id, entry_id = _stop_of_device(device)
        if subentry_id is not None and entry_id is not None:
            grouped.setdefault(entry_id, set()).add(subentry_id)
            continue
        if (
            device is not None
            and device.config_entry_id is not None
            and (DOMAIN, device.config_entry_id) in device.identifiers
        ):
            grouped.setdefault(device.config_entry_id, set())
            continue
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"device_id": device_id},
        )
    return [(_loaded_entry(hass, eid), ids) for eid, ids in grouped.items()]


def _parse_until(text: str, now: datetime) -> datetime:
    """Return the end of an activation: a time today, or a date and time.

    A time already past is refused rather than moved to tomorrow: an
    automation late by a minute must not keep the sync on for a day.
    """
    when = dt_util.parse_datetime(text)
    if when is None:
        clock = dt_util.parse_time(text)
        if clock is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="sync_until_invalid",
                translation_placeholders={"until": text},
            )
        when = datetime.combine(dt_util.as_local(now).date(), clock)
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt_util.get_default_time_zone())
    when = dt_util.as_utc(when)
    if when <= now:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="sync_until_past",
            translation_placeholders={"until": text},
        )
    if when - now > timedelta(minutes=ACTIVATE_MAX_MINUTES):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="sync_until_too_far",
            translation_placeholders={"hours": str(ACTIVATE_MAX_MINUTES // 60)},
        )
    return when


async def _async_activate(hass: HomeAssistant, call: ServiceCall) -> None:
    """Turn the sync on, for good or until a time; stops named are watched."""
    now = dt_util.utcnow()
    until: datetime | None = None
    if duration := call.data.get(ATTR_DURATION):
        until = now + timedelta(minutes=duration)
    elif text := call.data.get(ATTR_UNTIL):
        until = _parse_until(str(text), now)
    targets = _target_entries(hass, call)
    for entry, subentry_ids in targets:
        sync = entry.runtime_data.sync
        if until is None:
            await sync.async_set(SYNC_ON)
        else:
            await sync.async_set(SYNC_TIMED, until, extend=call.data[ATTR_EXTEND])
        if subentry_ids:
            await entry.runtime_data.demand.async_watch(
                subentry_ids,
                DEFAULT_WATCH_MINUTES,
                until=until or now + timedelta(minutes=DEFAULT_WATCH_MINUTES),
            )


def _check_sync(entry: IdfMobiliteConfigEntry) -> None:
    """Refuse a refresh while the entry's sync is off."""
    if not entry.runtime_data.sync.active:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="sync_disabled"
        )


def _check_refreshed(entry: IdfMobiliteConfigEntry) -> None:
    """Raise when the refresh just asked for did not get its answers."""
    departures = entry.runtime_data.departures
    if departures.last_update_success and not departures.last_poll_errors:
        return
    if departures.last_poll_errors:
        error = "; ".join(departures.last_poll_errors)
    else:
        error = type(departures.last_exception).__name__
    raise HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="refresh_failed",
        translation_placeholders={"error": error},
    )


async def _async_refresh(hass: HomeAssistant, call: ServiceCall) -> None:
    """Poll now, unless a poll just ran, PRIM asked to wait or sync is off.

    With device_id, only those stops are polled (and get hot for a while);
    each quay keeps the cooldown of an explicit request. A failure of PRIM
    raises: an automation can tell.
    """
    if devices := call.data.get(ATTR_DEVICE_ID):
        targets = _stops_by_entry(hass, devices)
        if all(
            ids <= entry.runtime_data.departures.polling_off for entry, ids in targets
        ):
            # Polling a stop switched off would do nothing, in silence.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="stop_polling_off"
            )
        for entry, subentry_ids in targets:
            _check_sync(entry)
            _check_not_blocked(entry)
            if call.data[ATTR_INCLUDE_MESSAGES]:
                await entry.runtime_data.messages.async_refresh()
            await entry.runtime_data.departures.async_request_stops(
                subentry_ids, wait=True
            )
            _check_refreshed(entry)
        return
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
        entries = [_loaded_entry(hass, entry_id)]
    else:
        entries = _all_loaded(hass)
    now = dt_util.utcnow()
    cooldown = timedelta(seconds=REFRESH_COOLDOWN_SECONDS)
    for entry in entries:
        runtime = entry.runtime_data
        _check_sync(entry)
        stops = {stop.subentry_id for stop in runtime.departures.stops()}
        if stops and stops <= runtime.departures.polling_off:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="stop_polling_off"
            )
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
        _check_refreshed(entry)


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

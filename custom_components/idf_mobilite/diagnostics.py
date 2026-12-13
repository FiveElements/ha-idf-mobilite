"""Diagnostics, with the API key and the quay coordinates redacted."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DEFAULT_PRESENCE_ZONE,
    CONF_DEMAND_ENTITIES,
    CONF_PRESENCE_ZONE,
    CONF_QUAY_COORDS,
    CONF_WALK_MINUTES,
    CONTRACT_VERSION,
)
from .coordinator import IdfMobiliteConfigEntry

# A stop near home says where home is: its coordinates, and the walking
# distance and time to it, stay out of reports; so do whether someone is
# home and when the stops were asked for (a routine); so do the presence
# zones (a zone named after a workplace or a school says who goes there)
# and the demand entities (their names say routines and people): only how
# many there are. The walk's origin zone stays: it helps support, and is
# home in nearly every case.
TO_REDACT = {
    CONF_API_KEY,
    CONF_QUAY_COORDS,
    CONF_WALK_MINUTES,
    CONF_PRESENCE_ZONE,
    CONF_DEFAULT_PRESENCE_ZONE,
    "latitude",
    "longitude",
    "distance_m",
    "minutes",
    "present",
    "explicit_at",
}


def _count_demand_entities(data: Any) -> Any:
    """Replace every list of demand entities by its length, recursively."""
    if isinstance(data, dict):
        return {
            key: len(value)
            if key == CONF_DEMAND_ENTITIES and isinstance(value, list)
            else _count_demand_entities(value)
            for key, value in data.items()
        }
    if isinstance(data, list):
        return [_count_demand_entities(item) for item in data]
    return data


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: IdfMobiliteConfigEntry
) -> dict[str, Any]:
    """Return the state of the integration for a bug report."""
    runtime = entry.runtime_data
    departures = runtime.departures
    now = dt_util.utcnow()
    return {
        "entry": _count_demand_entities(async_redact_data(entry.as_dict(), TO_REDACT)),
        "contract_version": CONTRACT_VERSION,
        "stops": [
            async_redact_data(asdict(stop), TO_REDACT) for stop in departures.stops()
        ],
        "polling_off": sorted(departures.polling_off),
        "data": {
            subentry_id: {
                "departures": stop.departures,
                "messages": stop.messages,
                "lines": stop.lines,
                "last_update": stop.last_update.isoformat()
                if stop.last_update
                else None,
                "errors": stop.errors,
                "traffic_status": stop.traffic_status,
                "polling": stop.polling,
                "walk": async_redact_data(stop.walk, TO_REDACT) if stop.walk else None,
            }
            for subentry_id, stop in (departures.data or {}).items()
        },
        "known_lines": sorted(departures.line_info),
        # Dates and counts of the cache kept across restarts; the quay
        # positions it holds stay out of the report.
        "reference": departures.reference_diagnostics(),
        "polling": {
            "enabled": departures.polling,
            "adaptive": departures.adaptive,
            "base_interval": departures.base_interval.total_seconds(),
            "update_interval": departures.update_interval.total_seconds()
            if departures.update_interval
            else None,
            "next_due": {
                ref: due.isoformat() if (due := departures.next_due(ref)) else None
                for stop in departures.stops()
                for ref in stop.monitoring_refs
            },
        },
        "messages": {
            "source": "bulk"
            if runtime.messages.data and runtime.messages.data.snapshot
            else "line",
            "fallback_needed": runtime.feed.fallback_needed(now),
            "line_errors": runtime.messages.data.errors
            if runtime.messages.data
            else {},
        },
        "traffic_feed": runtime.feed.diagnostics(),
        "quota": runtime.quota.as_dict(),
        "sync": runtime.sync.diagnostics(),
        # Levels, intervals and counters; signals as booleans. Never the
        # habits histogram nor the number of people in a zone.
        "collector": {
            **departures.collector.as_dict(),
            "signals": async_redact_data(runtime.demand.diagnostics(), TO_REDACT),
        },
    }

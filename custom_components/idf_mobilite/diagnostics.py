"""Diagnostics, with the API key and the quay coordinates redacted."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONTRACT_VERSION
from .coordinator import IdfMobiliteConfigEntry

# A stop near home says where home is: its coordinates stay out of reports.
TO_REDACT = {CONF_API_KEY, "latitude", "longitude"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: IdfMobiliteConfigEntry
) -> dict[str, Any]:
    """Return the state of the integration for a bug report."""
    runtime = entry.runtime_data
    departures = runtime.departures
    now = dt_util.utcnow()
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "contract_version": CONTRACT_VERSION,
        "stops": [asdict(stop) for stop in departures.stops()],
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
            }
            for subentry_id, stop in (departures.data or {}).items()
        },
        "known_lines": sorted(departures.line_info),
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
    }

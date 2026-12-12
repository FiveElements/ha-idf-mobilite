"""Diagnostics, with the API key redacted."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from .coordinator import IdfMobiliteConfigEntry

TO_REDACT = {CONF_API_KEY}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: IdfMobiliteConfigEntry
) -> dict[str, Any]:
    """Return the state of the integration for a bug report."""
    coordinator = entry.runtime_data
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "stops": [asdict(stop) for stop in coordinator.stops()],
        "data": {
            subentry_id: {
                "departures": stop.departures,
                "messages": stop.messages,
                "lines": stop.lines,
                "last_update": stop.last_update.isoformat()
                if stop.last_update
                else None,
                "errors": stop.errors,
            }
            for subentry_id, stop in (coordinator.data or {}).items()
        },
        "known_lines": sorted(coordinator.line_info),
    }

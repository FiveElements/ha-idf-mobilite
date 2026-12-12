"""Sensors: next departure, minutes until it, traffic messages."""

from __future__ import annotations

from datetime import datetime
import math
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import CONF_COMMUNE, CONF_MONITORING_REFS, CONF_STOP_NAME, SUBENTRY_STOP
from .coordinator import IdfMobiliteConfigEntry
from .entity import IdfMobiliteEntity

# The coordinator does all the I/O.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the sensors of every stop."""
    coordinator = entry.runtime_data
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_STOP:
            continue
        async_add_entities(
            [
                NextDepartureSensor(coordinator, subentry, "next_departure"),
                MinutesUntilNextSensor(coordinator, subentry, "minutes_until_next"),
                TrafficMessagesSensor(coordinator, subentry, "traffic_messages"),
            ],
            config_subentry_id=subentry.subentry_id,
        )


def _first_running(departures: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the first departure that is not cancelled."""
    return next((dep for dep in departures if dep["status"] != "cancelled"), None)


class NextDepartureSensor(IdfMobiliteEntity, SensorEntity):
    """Time of the next departure; the full board is in the attributes.

    The Lovelace cards read this entity.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    # The board changes every minute; recording it, or the time of the poll
    # that produced it, would add a row of attributes per stop and per poll
    # with nothing anyone charts.
    _unrecorded_attributes = frozenset(
        {"departures", "messages", "lines", "monitoring_refs", "errors", "last_update"}
    )

    @property
    def native_value(self) -> datetime | None:
        """Return the time of the next departure."""
        data = self.stop_data
        first = _first_running(data.departures) if data else None
        return dt_util.parse_datetime(first["expected"]) if first else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the board, the messages and the lines of the stop."""
        data = self.stop_data
        return {
            "idf_mobilite": True,
            "stop_name": self._subentry.data.get(CONF_STOP_NAME, self._subentry.title),
            "commune": self._subentry.data.get(CONF_COMMUNE, ""),
            "monitoring_refs": self._subentry.data.get(CONF_MONITORING_REFS, []),
            "departures": data.departures if data else [],
            "messages": data.messages if data else [],
            "lines": data.lines if data else [],
            "last_update": data.last_update.isoformat()
            if data and data.last_update
            else None,
            "errors": data.errors if data else [],
        }


class MinutesUntilNextSensor(IdfMobiliteEntity, SensorEntity):
    """Minutes until the next departure, for numeric_state triggers."""

    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    @property
    def native_value(self) -> int | None:
        """Return the whole minutes left, never negative."""
        data = self.stop_data
        first = _first_running(data.departures) if data else None
        when = dt_util.parse_datetime(first["expected"]) if first else None
        if when is None:
            return None
        return max(0, math.floor((when - dt_util.utcnow()).total_seconds() / 60))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return what the next departure is."""
        data = self.stop_data
        first = _first_running(data.departures) if data else None
        if first is None:
            return {}
        return {
            "line": first.get("line_label"),
            "destination": first.get("destination"),
            "platform": first.get("platform"),
            "delay": first.get("delay"),
        }


class TrafficMessagesSensor(IdfMobiliteEntity, SensorEntity):
    """Number of current traffic messages on the stop's lines."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"messages"})

    @property
    def native_value(self) -> int | None:
        """Return the number of messages."""
        data = self.stop_data
        return len(data.messages) if data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the messages."""
        data = self.stop_data
        return {"messages": data.messages if data else []}

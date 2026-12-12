"""Binary sensor: a disruption affects one of the stop's lines."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SUBENTRY_STOP
from .coordinator import IdfMobiliteConfigEntry
from .entity import TrafficEntity

# The coordinator does all the I/O.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the disruption sensor of every stop."""
    coordinator = entry.runtime_data.departures
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_STOP:
            continue
        async_add_entities(
            [DisruptionBinarySensor(coordinator, subentry, "disruption")],
            config_subentry_id=subentry.subentry_id,
        )


class DisruptionBinarySensor(TrafficEntity, BinarySensorEntity):
    """On when a disruption message concerns the stop."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    # Message titles change with every disruption: nothing to chart.
    _unrecorded_attributes = frozenset({"titles"})

    def _disruptions(self) -> list[dict[str, Any]]:
        """Return the disruption messages of the stop."""
        data = self.stop_data
        if data is None:
            return []
        return [msg for msg in data.messages if msg["severity"] == "perturbation"]

    @property
    def is_on(self) -> bool:
        """Return True when a line of the stop is disrupted."""
        return bool(self._disruptions())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the disrupted lines, the message titles and categories."""
        disruptions = self._disruptions()
        return {
            "categories": sorted(
                {msg["category"] for msg in disruptions if msg.get("category")}
            ),
            "lines": sorted(
                {name for msg in disruptions for name in msg["line_names"]}
            ),
            "titles": [msg["title"] or msg["text"][:120] for msg in disruptions],
        }

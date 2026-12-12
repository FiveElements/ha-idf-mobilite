"""Binary sensors: a disruption on the stop's lines; time to leave for it."""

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
from .entity import TrafficEntity, WalkEntity, walk_enabled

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
        entities: list[BinarySensorEntity] = [
            DisruptionBinarySensor(coordinator, subentry, "disruption")
        ]
        if walk_enabled(subentry):
            entities.append(
                TimeToLeaveBinarySensor(coordinator, subentry, "time_to_leave")
            )
        async_add_entities(entities, config_subentry_id=subentry.subentry_id)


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


class TimeToLeaveBinarySensor(WalkEntity, BinarySensorEntity):
    """On from the warning before the advised leaving time.

    On a line that runs every few minutes it can stay on for long: the
    event entity is the one-shot trigger.
    """

    @property
    def is_on(self) -> bool:
        """Return True when leaving is due within the warning."""
        minutes, walk = self.leave_in, self.walk
        return (
            minutes is not None and walk is not None and minutes <= walk["warn_before"]
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the departure and when to leave for it."""
        target = self.target
        if target is None:
            return {}
        return {
            "leave_at": target.get("leave_at"),
            "leave_in": self.leave_in,
            "line": target.get("line_label"),
            "destination": target.get("destination"),
            "departure": target.get("expected"),
        }

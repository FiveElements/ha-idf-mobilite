"""Event entity of a stop: disruptions, cancellations, delays, time to leave."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import BUS_EVENT, SUBENTRY_STOP
from .coordinator import IdfMobiliteConfigEntry
from .entity import IdfMobiliteEntity
from .events import EVENT_TYPES

# The coordinator does all the I/O.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the event entity of every stop."""
    coordinator = entry.runtime_data.departures
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_STOP:
            continue
        async_add_entities(
            [StopEventEntity(coordinator, subentry, "events")],
            config_subentry_id=subentry.subentry_id,
        )


class StopEventEntity(IdfMobiliteEntity, EventEntity):
    """Fires what changed at a stop.

    The event types are fixed, the walking ones included even when walking
    is off: an automation does not depend on how the stop is set up.
    """

    _attr_event_types = EVENT_TYPES
    # Event data say which departure or message: nothing to chart.
    _unrecorded_attributes = frozenset(
        {
            "journey_ref",
            "aimed",
            "expected",
            "departure",
            "leave_at",
            "message_id",
            "valid_until",
        }
    )

    async def async_added_to_hass(self) -> None:
        """Subscribe to the events of the stop; unsubscribed on removal."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_subscribe_events(
                self._subentry.subentry_id, self._async_handle_event
            )
        )

    @callback
    def _async_handle_event(self, event_type: str, data: dict[str, Any]) -> None:
        """Fire an event on the entity and on the bus.

        The bus event carries the device id, which a blueprint gets from a
        device selector: no entity id to guess, whatever the language.
        """
        self._trigger_event(event_type, data)
        self.async_write_ha_state()
        device_id = self.registry_entry.device_id if self.registry_entry else None
        self.hass.bus.async_fire(
            BUS_EVENT,
            {
                "device_id": device_id,
                "entity_id": self.entity_id,
                "event_type": event_type,
                **data,
            },
        )

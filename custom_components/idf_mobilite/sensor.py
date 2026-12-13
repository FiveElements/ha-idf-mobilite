"""Sensors of a stop (departures, delays, traffic) and of the API (quotas)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfLength, UnitOfTime
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import ApiName, QuotaTracker
from .board import (
    NEXT_STATUSES,
    TRAFFIC_STATUSES,
    first_running,
    is_running,
    minutes_until,
    next_status,
)
from .collector import INTEREST_STATES
from .const import (
    CONF_COMMUNE,
    CONF_MONITORING_REFS,
    CONF_STOP_NAME,
    CONTRACT_VERSION,
    SUBENTRY_STOP,
    SYNC_TIMED,
)
from .coordinator import DeparturesCoordinator, IdfMobiliteConfigEntry
from .entity import (
    IdfMobiliteEntity,
    SyncEntity,
    TrafficEntity,
    WalkEntity,
    api_device_info,
    walk_enabled,
)

# The coordinators do all the I/O.
PARALLEL_UPDATES = 0

# The families with a quota sensor, and whether it is enabled by default.
# general-message is no longer polled: a sensor would stay unknown.
QUOTA_SENSORS: dict[ApiName, bool] = {
    "stop_monitoring": True,
    "navitia": False,
    "disruptions_bulk": False,
}
# The tracker notifies at every request; the state is written at most this
# often, which is plenty for a daily count.
QUOTA_WRITE_INTERVAL = timedelta(minutes=1)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the sensors of every stop, and the quota sensors."""
    coordinator = entry.runtime_data.departures
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_STOP:
            continue
        async_add_entities(
            [
                NextDepartureSensor(coordinator, subentry, "next_departure"),
                MinutesUntilNextSensor(coordinator, subentry, "minutes_until_next"),
                NextDelaySensor(coordinator, subentry, "next_delay"),
                NextStatusSensor(coordinator, subentry, "next_status"),
                TrafficStatusSensor(coordinator, subentry, "traffic_status"),
                TrafficMessagesSensor(coordinator, subentry, "traffic_messages"),
                LastUpdateSensor(coordinator, subentry, "last_update"),
                CollectionLevelSensor(coordinator, subentry, "collection_level"),
                PollIntervalSensor(coordinator, subentry, "poll_interval"),
            ],
            config_subentry_id=subentry.subentry_id,
        )
        if walk_enabled(subentry):
            async_add_entities(
                [
                    WalkDistanceSensor(coordinator, subentry, "walk_distance"),
                    WalkTimeSensor(coordinator, subentry, "walk_time"),
                    NextReachableDepartureSensor(
                        coordinator, subentry, "next_reachable_departure"
                    ),
                    LeaveAtSensor(coordinator, subentry, "leave_at"),
                    LeaveInSensor(coordinator, subentry, "leave_in"),
                ],
                config_subentry_id=subentry.subentry_id,
            )
    async_add_entities(
        QuotaSensor(hass, entry, entry.runtime_data.quota, api, enabled)
        for api, enabled in QUOTA_SENSORS.items()
    )
    async_add_entities(
        [
            RequestsTodaySensor(coordinator, entry.entry_id, "requests_today"),
            RequestsSavedSensor(coordinator, entry.entry_id, "requests_saved_today"),
            SyncUntilSensor(entry.runtime_data.sync, entry.entry_id, "sync_until"),
        ]
    )


class _NextDepartureEntity(IdfMobiliteEntity):
    """An entity about the next departure that can be caught."""

    def _first(self) -> dict[str, Any] | None:
        """Return the next departure that runs, as of now."""
        data = self.stop_data
        return first_running(data.departures, dt_util.utcnow()) if data else None


class NextDepartureSensor(_NextDepartureEntity, SensorEntity):
    """Time of the next departure; the full board is in the attributes.

    The Lovelace cards read this entity: its attributes are a contract
    (docs/contract/next_departure.v1.json), where keys are only ever added.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    # The board changes every minute; recording it, or the time of the poll
    # that produced it, would add a row of attributes per stop and per poll
    # with nothing anyone charts.
    _unrecorded_attributes = frozenset(
        {
            "departures",
            "messages",
            "lines",
            "monitoring_refs",
            "errors",
            "last_update",
            "next_poll",
            "walk",
            "poll_interval",
            "freshness",
            "data_age",
        }
    )

    @property
    def native_value(self) -> datetime | None:
        """Return the time of the next departure."""
        first = self._first()
        return dt_util.parse_datetime(first["expected"]) if first else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the board, the messages and the lines of the stop."""
        data = self.stop_data
        return {
            "idf_mobilite": True,
            "contract_version": CONTRACT_VERSION,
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
            "traffic_status": data.traffic_status if data else None,
            "polling": self.coordinator.published_polling(data),
            # Polling allowed by the entry's system options (addition to
            # contract v1): polling alone cannot tell it from a stop asleep.
            "system_polling": self.coordinator.polling,
            "next_poll": data.next_poll.isoformat()
            if data and data.next_poll
            else None,
            # Minutes and a rounded distance, never a coordinate.
            "walk": dict(data.walk) if data and data.walk else None,
            # Smart collection (additions to contract v1).
            "interest": data.interest if data else None,
            "interest_reason": data.interest_reason if data else None,
            "poll_interval": data.poll_interval if data else None,
            "freshness": data.freshness if data else "none",
            "data_age": data.data_age if data else None,
            # Situational sync (additions to contract v1): always there.
            "sync_mode": self.coordinator.sync_mode,
            "sync_until": self.coordinator.sync_until.isoformat()
            if self.coordinator.sync_until
            else None,
        }


class MinutesUntilNextSensor(_NextDepartureEntity, SensorEntity):
    """Minutes until the next departure, for numeric_state triggers.

    No state class: a countdown is not a measurement worth long-term
    statistics.
    """

    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_suggested_display_precision = 0
    _unrecorded_attributes = frozenset({"journey_ref"})

    @property
    def native_value(self) -> int | None:
        """Return the whole minutes left, never negative."""
        first = self._first()
        return minutes_until(first, dt_util.utcnow()) if first else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return what the next departure is."""
        first = self._first()
        if first is None:
            return {}
        return {
            "line": first.get("line_label"),
            "destination": first.get("destination"),
            "platform": first.get("platform"),
            "delay": first.get("delay"),
            "realtime": first.get("realtime"),
            "mission": first.get("mission"),
            "train_number": first.get("train_number"),
            "train_length": first.get("train_length"),
            "journey_ref": first.get("journey_ref"),
        }


class NextDelaySensor(_NextDepartureEntity, SensorEntity):
    """Delay of the next departure in minutes; negative when early."""

    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _unrecorded_attributes = frozenset({"aimed", "expected"})

    @property
    def native_value(self) -> int | None:
        """Return the delay, None without real-time data."""
        first = self._first()
        if first is None or not first.get("realtime"):
            return None
        delay = first.get("delay")
        return delay if isinstance(delay, int) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return which departure the delay is about."""
        first = self._first()
        if first is None:
            return {}
        return {
            "line": first.get("line_label"),
            "destination": first.get("destination"),
            "aimed": first.get("aimed"),
            "expected": first.get("expected"),
        }


class NextStatusSensor(_NextDepartureEntity, SensorEntity):
    """How the next departure runs: on time, delayed, early, at the stop."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = NEXT_STATUSES

    @property
    def native_value(self) -> str | None:
        """Return the status of the next departure that runs."""
        return next_status(self._first())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return how many departures on the board cannot be caught."""
        data = self.stop_data
        return {
            "cancelled_count": sum(
                1 for dep in (data.departures if data else []) if not is_running(dep)
            )
        }


class TrafficStatusSensor(TrafficEntity, SensorEntity):
    """Worst traffic status of the stop's lines, as the cards show it."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = TRAFFIC_STATUSES

    @property
    def native_value(self) -> str | None:
        """Return ok, info, warn or stop."""
        data = self.stop_data
        return data.traffic_status if data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the status of each line, by its signage label."""
        data = self.stop_data
        return {
            "lines": {
                str(line["line_label"]): line["traffic_status"]
                for line in (data.lines if data else [])
            }
        }


class TrafficMessagesSensor(TrafficEntity, SensorEntity):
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


class LastUpdateSensor(IdfMobiliteEntity, SensorEntity):
    """Time of the oldest answer shown on the board."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unrecorded_attributes = frozenset({"errors"})

    @property
    def native_value(self) -> datetime | None:
        """Return when the board was last answered."""
        data = self.stop_data
        return data.last_update if data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the errors of the stop."""
        data = self.stop_data
        return {"errors": data.errors if data else []}


class CollectionLevelSensor(IdfMobiliteEntity, SensorEntity):
    """How much the stop is wanted now: hot, warm, cold, suspended, manual."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = INTEREST_STATES
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unrecorded_attributes = frozenset({"interval", "next_poll", "freshness"})

    @property
    def native_value(self) -> str | None:
        """Return the collection level of the stop."""
        data = self.stop_data
        return data.interest if data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return why, how often, when next, how fresh."""
        data = self.stop_data
        return {
            "reason": data.interest_reason if data else None,
            "interval": data.poll_interval if data else None,
            "next_poll": data.next_poll.isoformat()
            if data and data.next_poll
            else None,
            "freshness": data.freshness if data else "none",
        }


class PollIntervalSensor(IdfMobiliteEntity, SensorEntity):
    """Current poll interval of the stop; none while suspended or manual."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    @property
    def native_value(self) -> int | None:
        """Return the interval in seconds."""
        data = self.stop_data
        return data.poll_interval if data else None


class _RequestsSensor(CoordinatorEntity[DeparturesCoordinator], SensorEntity):
    """A daily request counter of the entry, on its API device.

    Written at most once per QUOTA_WRITE_INTERVAL: the coordinator updates
    far more often than a daily count needs. Reset at local midnight, which
    TOTAL_INCREASING reads as a new cycle.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(
        self, coordinator: DeparturesCoordinator, entry_id: str, key: str
    ) -> None:
        """Attach the sensor to the API device of the entry."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = api_device_info(
            coordinator.hass, coordinator.config_entry
        )
        self._last_write: datetime | None = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write the state, at most once per QUOTA_WRITE_INTERVAL."""
        now = dt_util.utcnow()
        if self._last_write is None or now - self._last_write >= QUOTA_WRITE_INTERVAL:
            self._last_write = now
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return True once the counters exist: they survive a failed poll."""
        return True


class RequestsTodaySensor(_RequestsSensor):
    """PRIM requests sent today by the entry, every API."""

    _unrecorded_attributes = frozenset({"by_api", "by_reason"})

    @property
    def native_value(self) -> int:
        """Return the requests of the day."""
        return self.coordinator.collector.counters.total()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the requests per API and per reason."""
        counters = self.coordinator.collector.counters
        return {"by_api": dict(counters.made), "by_reason": dict(counters.by_reason)}


class RequestsSavedSensor(_RequestsSensor):
    """stop-monitoring requests saved today against a fixed poll.

    A measurement, not a total: during a sync the requests made can outgrow
    the reference for a while, so the count saved goes down, which the
    recorder refuses from a TOTAL_INCREASING sensor (it read a new cycle).
    """

    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"baseline", "saved_percent"})

    @property
    def native_value(self) -> int:
        """Return the requests saved today."""
        return self.coordinator.collector.counters.saved()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the reference and the share saved."""
        counters = self.coordinator.collector.counters
        baseline = round(counters.baseline)
        return {
            "baseline": baseline,
            "saved_percent": round(100 * counters.saved() / baseline, 1)
            if baseline
            else 0.0,
        }


class SyncUntilSensor(SyncEntity, SensorEntity):
    """End of a timed sync; unknown when the sync is off or on for good."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        """Return when the sync turns off on its own."""
        return self._sync.until if self._sync.mode == SYNC_TIMED else None


class WalkDistanceSensor(WalkEntity, SensorEntity):
    """Walking distance to the nearest quay, rounded to 10 m."""

    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.METERS
    _attr_suggested_display_precision = 0

    @property
    def native_value(self) -> int | None:
        """Return the distance, None when unknown."""
        walk = self.walk
        return walk["distance_m"] if walk else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return how the walk was obtained."""
        walk = self.walk
        return {"source": walk["source"] if walk else None}


class WalkTimeSensor(WalkEntity, SensorEntity):
    """Walking time to the nearest quay, in minutes."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    @property
    def native_value(self) -> int | None:
        """Return the minutes of walk, None when unknown."""
        walk = self.walk
        return walk["minutes"] if walk else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return how the walk was obtained and the margin added."""
        walk = self.walk
        return {
            "source": walk["source"] if walk else None,
            "margin": walk["margin"] if walk else None,
        }


class NextReachableDepartureSensor(WalkEntity, SensorEntity):
    """Time of the first departure one can still walk to."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        """Return the time of that departure."""
        target = self.target
        return dt_util.parse_datetime(target["expected"]) if target else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return what that departure is."""
        target = self.target
        if target is None:
            return {}
        return {
            "line": target.get("line_label"),
            "destination": target.get("destination"),
            "platform": target.get("platform"),
            "delay": target.get("delay"),
            "realtime": target.get("realtime"),
        }


class LeaveAtSensor(WalkEntity, SensorEntity):
    """When to leave for the first departure one can still walk to."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        """Return the advised leaving time."""
        target = self.target
        return dt_util.parse_datetime(target["leave_at"]) if target else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the departure it is for."""
        target = self.target
        if target is None:
            return {}
        return {
            "line": target.get("line_label"),
            "destination": target.get("destination"),
            "departure": target.get("expected"),
        }


class LeaveInSensor(WalkEntity, SensorEntity):
    """Minutes before leaving, counting down every minute without a request.

    No state class: a countdown is not a measurement worth long-term
    statistics.
    """

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    @property
    def native_value(self) -> int | None:
        """Return the minutes left before leaving."""
        return self.leave_in

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the departure it is for."""
        target = self.target
        if target is None:
            return {}
        return {
            "line": target.get("line_label"),
            "destination": target.get("destination"),
            "leave_at": target.get("leave_at"),
            "departure": target.get("expected"),
        }


class QuotaSensor(SensorEntity):
    """Requests left today on one PRIM API family, from PRIM's headers."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset(
        {"observed_at", "blocked_until", "last_reset", "remaining_second"}
    )

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IdfMobiliteConfigEntry,
        quota: QuotaTracker,
        api: ApiName,
        enabled: bool,
    ) -> None:
        """Attach the sensor to the API device of the entry."""
        self._quota = quota
        self._api = api
        self._attr_unique_id = f"{entry.entry_id}_quota_{api}"
        self._attr_translation_key = f"quota_{api}"
        self._attr_entity_registry_enabled_default = enabled
        self._attr_device_info = api_device_info(hass, entry)
        self._last_write: datetime | None = None
        self._pending: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        """Follow the tracker."""
        await super().async_added_to_hass()
        self.async_on_remove(self._quota.add_listener(self._async_quota_changed))
        self.async_on_remove(self._cancel_pending)

    @callback
    def _cancel_pending(self) -> None:
        """Drop a delayed write."""
        if self._pending is not None:
            self._pending()
            self._pending = None

    @callback
    def _async_quota_changed(self) -> None:
        """Write the state, at most once per QUOTA_WRITE_INTERVAL."""
        now = dt_util.utcnow()
        if self._last_write is None or now - self._last_write >= QUOTA_WRITE_INTERVAL:
            self._async_write(now)
        elif self._pending is None:
            self._pending = async_call_later(
                self.hass,
                QUOTA_WRITE_INTERVAL - (now - self._last_write),
                self._async_delayed_write,
            )

    @callback
    def _async_delayed_write(self, now: datetime) -> None:
        """Write the state held back by the rate limit."""
        self._pending = None
        self._async_write(dt_util.utcnow())

    @callback
    def _async_write(self, now: datetime) -> None:
        """Write the state now."""
        self._last_write = now
        self.async_write_ha_state()

    @property
    def native_value(self) -> int | None:
        """Return the requests left in the daily window."""
        snap = self._quota.snapshot(self._api)
        return snap.remaining_day if snap else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the limits and what the polling plans."""
        snap = self._quota.snapshot(self._api)
        blocked = self._quota.blocked_until(self._api)
        reset = self._quota.last_reset(self._api)
        planned = self._quota.planned_per_hour(self._api)
        return {
            "limit_day": snap.limit_day if snap else None,
            "used_today": self._quota.used_today(self._api),
            "limit_second": snap.limit_second if snap else None,
            "remaining_second": snap.remaining_second if snap else None,
            "planned_per_day": round(planned * 24) if planned is not None else None,
            "stretch": round(self._quota.stretch(self._api), 2),
            "blocked_until": blocked.isoformat() if blocked else None,
            "last_reset": reset.isoformat() if reset else None,
            "observed_at": snap.observed_at.isoformat() if snap else None,
            # Spent for the day: PRIM refuses until the quota is renewed.
            "exhausted": self._quota.daily_blocked(self._api),
        }

"""Demand: what the house says about each stop, turned into signals.

The collector (collector.py) decides; this module only watches Home
Assistant: the demand entities of each stop (schedules, toggles, binary
sensors, calendars, timers), its presence zone, the explicit requests
(update_entity, refresh, watch), the automations that read it, and the
habits learnt from all that (habits.py). Nothing here polls on its own: a
changed signal asks the coordinator to plan again, which polls only what
the new levels make due, and nothing in passive mode.

Privacy: only the number of people in a zone is read, never who nor where;
it is neither stored nor logged. The habits stay in a local store and never
enter the diagnostics.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any, Final

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .collector import Interest, StopSignals
from .const import (
    CONF_COLLECTION,
    CONF_DEFAULT_PRESENCE_ZONE,
    CONF_DEMAND_ENTITIES,
    CONF_LEARNING,
    CONF_PRESENCE_ZONE,
    DEFAULT_LEARNING,
    DOMAIN,
    ISSUE_COLLECTOR_MIGRATION,
    MIGRATION_MIN_DAYS,
    MIGRATION_MIN_EXPLICIT,
    SUBENTRY_STOP,
)
from .coordinator import DeparturesCoordinator, IdfMobiliteConfigEntry, StopConfig
from .habits import HabitModel

_LOGGER = logging.getLogger(__name__)

_HABITS_VERSION: Final = 1
_HABITS_SAVE_DELAY: Final = 300
# Habit peaks are looked for this far ahead.
HABIT_HORIZON: Final = timedelta(hours=3)
# Automations reading a stop are looked up again after this (and when they
# are reloaded).
_AUTOMATION_TTL: Final = timedelta(minutes=10)
_ACTIVE_STATES: Final = {"timer": "active"}
_INACTIVE: Final = {STATE_UNKNOWN, STATE_UNAVAILABLE}


def collection_settings(
    data: Any, default_zone: str | None
) -> tuple[list[str], str | None]:
    """Return the demand entities and presence zone of a stop subentry.

    A subentry without the section (added before it existed) has no demand
    entity and the entry's default zone.
    """
    section = data.get(CONF_COLLECTION) if isinstance(data, dict) else None
    if not isinstance(section, dict):
        return [], default_zone
    entities = [
        str(entity_id)
        for entity_id in section.get(CONF_DEMAND_ENTITIES) or []
        if isinstance(entity_id, str) and entity_id
    ]
    zone = section.get(CONF_PRESENCE_ZONE)
    return entities, zone if isinstance(zone, str) and zone else None


def is_active(hass: HomeAssistant, entity_id: str) -> bool:
    """Return True when a demand entity asks for the stop.

    An entity missing, unknown or unavailable never does: a broken one must
    not keep a stop hot.
    """
    state = hass.states.get(entity_id)
    if state is None or state.state in _INACTIVE:
        return False
    return state.state == _ACTIVE_STATES.get(state.domain, "on")


class DemandTracker:
    """The signals of the stops of one entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IdfMobiliteConfigEntry,
        coordinator: DeparturesCoordinator,
    ) -> None:
        """Attach to the coordinator; async_start starts the watching."""
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.learning = bool(entry.options.get(CONF_LEARNING, DEFAULT_LEARNING))
        zone = entry.options.get(CONF_DEFAULT_PRESENCE_ZONE, "")
        self.default_zone: str | None = zone if isinstance(zone, str) and zone else None
        self._store: Store[dict[str, Any]] = Store(
            hass, _HABITS_VERSION, f"{DOMAIN}.{entry.entry_id}.habits"
        )
        self.habits: dict[str, HabitModel] = {}
        self._explicit: dict[str, datetime] = {}
        self._watch: dict[str, datetime] = {}
        self._zone_counts: dict[str, int | None] = {}
        self._automation_stops: set[str] = set()
        self._automation_checked: datetime | None = None
        coordinator.signals_provider = self.signals
        coordinator.explicit_listener = self.note_explicit

    def settings(self) -> dict[str, tuple[list[str], str | None]]:
        """Return the demand entities and zone of every stop."""
        return {
            subentry.subentry_id: collection_settings(
                dict(subentry.data), self.default_zone
            )
            for subentry in self.entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_STOP
        }

    async def async_start(self) -> None:
        """Load the habits and follow the entities; before the first poll."""
        if self.learning:
            self._load(await self._store.async_load())
        else:
            # Learning turned off: what was learnt goes.
            await self._store.async_remove()
        settings = self.settings()
        self.habits = {
            sid: model for sid, model in self.habits.items() if sid in settings
        }
        watched = sorted(
            {
                entity_id
                for entities, zone in settings.values()
                for entity_id in [*entities, *([zone] if zone else [])]
            }
        )
        for _entities, zone in settings.values():
            if zone:
                self._zone_counts[zone] = self._zone_count(zone)
        if watched:
            self.entry.async_on_unload(
                async_track_state_change_event(
                    self.hass, watched, self._async_state_changed
                )
            )
        self.entry.async_on_unload(
            self.hass.bus.async_listen("automation_reloaded", self._async_automations)
        )
        # The delayed save would otherwise outlive the entry: a removed entry
        # or turned-off learning would get its habits file back.
        self.entry.async_on_unload(self._async_flush)
        if self.coordinator.collector.passive:
            return
        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)

    @callback
    def async_entities_ready(self) -> None:
        """Look for automations again once the entities are registered.

        The first plan runs before the platforms: no entity of the entry
        existed to be found in an automation, and the answer is cached.
        """
        self._automation_checked = None
        if self._automation_floor(dt_util.utcnow()):
            self.entry.async_create_background_task(
                self.hass,
                self.coordinator.async_replan(),
                "idf_mobilite automation floor",
            )

    @property
    def issue_id(self) -> str:
        """Return the id of the migration issue of the entry."""
        return f"{ISSUE_COLLECTOR_MIGRATION}_{self.entry.entry_id}"

    def _load(self, data: Any) -> None:
        """Read the stored habits; anything unreadable is dropped."""
        stops = data.get("stops") if isinstance(data, dict) else None
        if not isinstance(stops, dict):
            return
        self.habits = {
            sid: HabitModel.from_dict(raw)
            for sid, raw in stops.items()
            if isinstance(sid, str)
        }

    async def _async_flush(self) -> None:
        """Write the habits now (unload), cancelling the delayed save."""
        if self.learning:
            await self._store.async_save(self._dump())

    def _dump(self) -> dict[str, Any]:
        """Return the habits as stored."""
        return {"stops": {sid: model.as_dict() for sid, model in self.habits.items()}}

    def _record(self, subentry_ids: set[str], now: datetime) -> None:
        """Count a signal of interest in the habits of some stops."""
        if not self.learning or not subentry_ids:
            return
        local = dt_util.as_local(now)
        for sid in subentry_ids:
            model = self.habits.get(sid)
            if model is None:
                model = self.habits[sid] = HabitModel(started=local.date())
            model.record(local)
        self._store.async_delay_save(self._dump, _HABITS_SAVE_DELAY)

    @callback
    def note_explicit(self, subentry_ids: set[str], now: datetime) -> None:
        """Note an explicit request (update_entity, refresh with a device)."""
        for sid in subentry_ids:
            self._explicit[sid] = now
        self._record(subentry_ids, now)
        if self.coordinator.collector.passive:
            self._check_migration()

    async def async_watch(
        self, subentry_ids: set[str], minutes: int, until: datetime | None = None
    ) -> None:
        """Keep some stops hot for a while (idf_mobilite.watch); 0 cancels.

        A stop whose last poll is older than its hot interval is polled now,
        within the cooldown and the quota. A stop switched off is neither
        watched nor polled. In passive mode (polling disabled in the system
        options) nothing polls on a timer: the watch is one poll.
        """
        now = dt_util.utcnow()
        if minutes <= 0 and until is None:
            for sid in subentry_ids:
                self._watch.pop(sid, None)
            await self.coordinator.async_replan()
            return
        subentry_ids = subentry_ids - self.coordinator.polling_off
        if not subentry_ids or self.coordinator.sync_off:
            return
        if until is None:
            until = now + timedelta(minutes=minutes)
        for sid in subentry_ids:
            current = self._watch.get(sid)
            self._watch[sid] = max(until, current) if current else until
        self._record(subentry_ids, now)
        collector = self.coordinator.collector
        refs = [
            ref
            for stop in self.coordinator.stops()
            if stop.subentry_id in subentry_ids
            for ref in stop.monitoring_refs
        ]
        marked = collector.mark_due(
            refs, now, cooldown=max(collector.profile.hot, collector.cooldown())
        )
        if marked:
            await self.coordinator.async_request_stops_marked()
        else:
            await self.coordinator.async_replan()

    async def async_reset(self, subentry_ids: set[str] | None) -> None:
        """Forget the habits of some stops, of every stop when None."""
        if subentry_ids is None:
            self.habits.clear()
        else:
            for sid in subentry_ids:
                self.habits.pop(sid, None)
        if self.habits:
            await self._store.async_save(self._dump())
        else:
            await self._store.async_remove()

    def _check_migration(self) -> None:
        """Propose smart collection to a passive entry driven by automations."""
        requests, days, per_day = self.coordinator.collector.passive_usage()
        if requests < MIGRATION_MIN_EXPLICIT or days < MIGRATION_MIN_DAYS:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self.issue_id,
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_COLLECTOR_MIGRATION,
            translation_placeholders={"observed": str(per_day)},
            data={"entry_id": self.entry.entry_id},
            learn_more_url="https://fiveelements.github.io/ha-idf-mobilite/configuration/#collecte-intelligente",
        )

    def _zone_count(self, zone: str) -> int | None:
        """Return the people in a zone, None when unknown.

        Unknown too when no person is tracked at all: such an instance has
        every zone at 0, which must not make every stop cold.
        """
        state = self.hass.states.get(zone)
        if state is None:
            return None
        try:
            count = int(state.state)
        except ValueError:
            return None
        tracked = any(
            person.state not in _INACTIVE
            for person in self.hass.states.async_all("person")
        )
        return count if tracked else None

    @callback
    def _async_state_changed(self, event: Event[EventStateChangedData]) -> None:
        """Learn from a demand entity or a zone, then plan again."""
        entity_id = event.data["entity_id"]
        now = dt_util.utcnow()
        settings = self.settings()
        if entity_id.startswith("zone."):
            before = self._zone_counts.get(entity_id)
            after = self._zone_count(entity_id)
            self._zone_counts[entity_id] = after
            if before and after == 0:
                # Everyone left: the stops of that zone are about to be used.
                self._record(
                    {sid for sid, (_e, zone) in settings.items() if zone == entity_id},
                    now,
                )
        else:
            old = event.data["old_state"]
            was_active = old is not None and is_active_state(old.domain, old.state)
            if is_active(self.hass, entity_id) and not was_active:
                self._record(
                    {
                        sid
                        for sid, (entities, _zone) in settings.items()
                        if entity_id in entities
                    },
                    now,
                )
        self.entry.async_create_background_task(
            self.hass, self.coordinator.async_replan(), f"{DOMAIN} replan"
        )

    @callback
    def _async_automations(self, event: Event[Any]) -> None:
        """Look the automations up again at the next plan."""
        self._automation_checked = None

    def _automation_floor(self, now: datetime) -> set[str]:
        """Return the stops an enabled automation reads (cached)."""
        if (
            self._automation_checked is not None
            and now - self._automation_checked < _AUTOMATION_TTL
        ):
            return self._automation_stops
        self._automation_checked = now
        self._automation_stops = set()
        if "automation" not in self.hass.config.components:
            return self._automation_stops
        # Imported here: the automation integration may not be set up.
        from homeassistant.components.automation import (
            automations_with_device,
            automations_with_entity,
        )

        devices = dr.async_get(self.hass)
        entities = er.async_get(self.hass)
        for sid in self.settings():
            device = devices.async_get_device_by_identifier(
                (DOMAIN, sid), self.entry.entry_id
            )
            found: set[str] = set()
            if device is not None:
                found.update(automations_with_device(self.hass, device.id))
                for entry in er.async_entries_for_device(entities, device.id):
                    found.update(automations_with_entity(self.hass, entry.entity_id))
            if any(
                (state := self.hass.states.get(automation)) is not None
                and state.state == "on"
                for automation in found
            ):
                self._automation_stops.add(sid)
        return self._automation_stops

    def signals(self, stops: list[StopConfig], now: datetime) -> dict[str, StopSignals]:
        """Return the signals of every stop now."""
        settings = self.settings()
        local = dt_util.as_local(now)
        floor = self._automation_floor(now)
        data = self.coordinator.data or {}
        result: dict[str, StopSignals] = {}
        for stop in stops:
            sid = stop.subentry_id
            entities, zone = settings.get(sid, ([], self.default_zone))
            presence = self._zone_count(zone) if zone else None
            model = self.habits.get(sid) if self.learning else None
            mature = model is not None and model.mature(local.date())
            stop_data = data.get(sid)
            walk = stop_data.walk if stop_data else None
            reachable = stop_data.reachable if stop_data else None
            leave_at = (
                dt_util.parse_datetime(str(reachable.get("leave_at") or ""))
                if reachable
                else None
            )
            minutes = walk.get("minutes") if walk else None
            watch = self._watch.get(sid)
            if watch is not None and watch <= now:
                self._watch.pop(sid, None)
                watch = None
            result[sid] = StopSignals(
                gate="switch" if sid in self.coordinator.polling_off else "open",
                configured=bool(entities) or presence is not None,
                window=any(is_active(self.hass, entity) for entity in entities),
                watch_until=watch,
                presence=presence,
                explicit_at=self._explicit.get(sid),
                habit_now=model.score(local) if model is not None and mature else 0.0,
                habit_next=model.next_peak(local, HABIT_HORIZON)
                if model is not None and mature
                else None,
                automation_floor=sid in floor,
                walk=timedelta(minutes=minutes) if isinstance(minutes, int) else None,
                margin=timedelta(minutes=stop.walk.margin),
                warn_before=timedelta(minutes=stop.walk.warn_before),
                leave_at=leave_at,
            )
        return result

    def diagnostics(self) -> dict[str, Any]:
        """Return the signals in a form fit for a bug report.

        Booleans and counts only: never the habits histogram, the number of
        people, nor the state of a demand entity beyond "window".
        """
        now = dt_util.utcnow()
        today = dt_util.now().date()
        signals = self.signals(self.coordinator.stops(), now)
        return {
            "learning": self.learning,
            "default_presence_zone": self.default_zone,
            "stops": {
                sid: {
                    "gate": sig.gate,
                    "configured": sig.configured,
                    "window": sig.window,
                    "watch_until": sig.watch_until.isoformat()
                    if sig.watch_until
                    else None,
                    "present": bool(sig.presence) if sig.presence is not None else None,
                    "explicit_at": sig.explicit_at.isoformat()
                    if sig.explicit_at
                    else None,
                    "automation_floor": sig.automation_floor,
                    "habit_mature": sid in self.habits
                    and self.habits[sid].mature(today),
                }
                for sid, sig in signals.items()
            },
            "habits": {sid: model.summary(today) for sid, model in self.habits.items()},
            "hot_stops": sorted(
                sid
                for sid, decision in self.coordinator.collector.decisions.items()
                if decision.interest is Interest.HOT
            ),
        }


def is_active_state(domain: str, state: str) -> bool:
    """Return True for the active state of a demand entity's domain."""
    return state == _ACTIVE_STATES.get(domain, "on")

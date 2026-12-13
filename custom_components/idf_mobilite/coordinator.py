"""Coordinators: departures (adaptive, per quay) and traffic messages.

The departures coordinator polls each quay when it is due: every scan
interval while a departure is near, less often while the next one is far
away. Its entities are re-rendered every minute from the cache, with no
request, so the minutes left keep up with the clock between two polls.

The messages coordinator reads the network-wide traffic feed shared by
every entry (feed.py) and falls back on Navitia, one request per line,
only when that feed has been unavailable for a while.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import math
import re
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_utc_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    OpenDataClient,
    PrimAuthError,
    PrimClient,
    PrimError,
    PrimNotFoundError,
    PrimRateLimitError,
    QuotaTracker,
)
from .board import first_running, is_gone, is_running, traffic_status
from .collector import (
    EXPLICIT_COOLDOWN,
    REACH_MAX,
    WAKE_MIN,
    Collector,
    Fetch,
    Interest,
    Mode,
    Outcome,
    Reason,
    StopDecision,
    StopSignals,
    freshness,
)
from .const import (
    CONF_ADAPTIVE_POLLING,
    CONF_ALERT_LINES,
    CONF_COLLECTION_MODE,
    CONF_COMMUNE,
    CONF_DELAY_THRESHOLD,
    CONF_DETOUR,
    CONF_LINES,
    CONF_MARGIN,
    CONF_MAX_DEPARTURES,
    CONF_MESSAGE_INTERVAL,
    CONF_MONITORING_REFS,
    CONF_ORIGIN,
    CONF_QUAY_COORDS,
    CONF_SCAN_INTERVAL,
    CONF_STOP_LINES,
    CONF_STOP_NAME,
    CONF_WALK,
    CONF_WALK_ENABLED,
    CONF_WALK_MINUTES,
    CONF_WALK_MODE,
    CONF_WALK_SPEED,
    CONF_WARN_BEFORE,
    DEFAULT_ADAPTIVE_POLLING,
    DEFAULT_COLLECTION_MODE,
    DEFAULT_DELAY_THRESHOLD,
    DEFAULT_DETOUR,
    DEFAULT_MARGIN,
    DEFAULT_MAX_DEPARTURES,
    DEFAULT_MESSAGE_INTERVAL,
    DEFAULT_ORIGIN,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_WALK_SPEED,
    DEFAULT_WARN_BEFORE,
    DOMAIN,
    SUBENTRY_STOP,
    SYNC_OFF,
    SYNC_ON,
    WALK_MODE_MANUAL,
)
from .events import EventDetector
from .feed import BULK_MAX_AGE, BulkSnapshot, DisruptionFeed
from .parser import (
    BULK_MODES,
    CATEGORY_ORDER,
    bulk_messages,
    bulk_stop_ids,
    parse_datetime,
    parse_navitia_line_reports,
    parse_stop_monitoring,
    sort_and_dedupe_departures,
    stop_id_from_monitoring_ref,
)
from .walk import (
    Coords,
    Walk,
    coords_from_stored,
    estimate,
    floor_minute,
    haversine,
    leave_at,
    leave_in,
    manual,
    next_reachable,
    rounded_distance,
    valid_coords,
)

if TYPE_CHECKING:
    from .demand import DemandTracker
    from .sync import SyncController

_LOGGER = logging.getLogger(__name__)

_KNOWN_MODES = frozenset({"rail", "metro", "tram", "bus", "funicular", "cableway"})
_LINE_INFO_TTL = timedelta(hours=24)
# Open data down: retry later rather than at every poll, each of which could
# otherwise wait for the 20 s timeout before the board updates.
_LINE_INFO_RETRY = timedelta(minutes=15)
# Quays still without coordinates are looked up again once a day.
_COORDS_RETRY_ABSENT = timedelta(hours=24)
_STORE_VERSION = 1
# The line reference data and the quay positions found in open data, kept
# across reloads and restarts: with the sync off no request may refill them,
# and without them the lines show their ids in grey and the walk is unknown.
_REFERENCE_STORE_VERSION = 1
# How long the departures of a failing quay stay on the board after its last
# good answer. Beyond that the times are guesses, not a timetable.
STALE_DEPARTURES_MAX_AGE = timedelta(minutes=30)
_DEFAULT_COLOR = "#6E6E6E"
_DEFAULT_TEXT_COLOR = "#FFFFFF"
# The contract promises "#RRGGBB": open data is not trusted to give 6 hex
# digits without a "#".
_HEX_COLOR = re.compile(r"[0-9A-Fa-f]{6}")

# Version of the collector's store (boards, counters), apart from the
# store of the polling switches.
_COLLECTOR_STORE_VERSION = 1
# The collector's store is written at most this often.
_COLLECTOR_SAVE_DELAY = 120
# What the event detectors announced (disruptions, cancellations, the leave
# alerts of the next hours), kept across restarts: Home Assistant restarted
# while the sync is off must still announce at 7:15 a disruption that
# started overnight, and not again one announced yesterday.
_EVENTS_STORE_VERSION = 1
_EVENTS_SAVE_DELAY = 30
_CATEGORY_RANK = {category: rank for rank, category in enumerate(CATEGORY_ORDER)}

type IdfMobiliteConfigEntry = ConfigEntry[IdfMobiliteRuntime]
type EventListener = Callable[[str, dict[str, Any]], None]
type SignalsProvider = Callable[[list[StopConfig], datetime], dict[str, StopSignals]]
type ExplicitListener = Callable[[set[str], datetime], None]


def line_attributes(info: dict[str, Any], line_id: str | None) -> dict[str, Any]:
    """Return the display data of a line (name, mode, colours)."""
    mode = str(info.get("transportmode") or "").lower()
    group = info.get("shortname_groupoflines") or ""
    name = info.get("shortname_line") or info.get("name_line") or line_id or "?"
    color = info.get("colourweb_hexa")
    text_color = info.get("textcolourweb_hexa")
    return {
        "line_name": name,
        # Rail lines read "RER C" or "Transilien L" on signage.
        "line_label": group if mode == "rail" and group else name,
        "mode": mode if mode in _KNOWN_MODES else "bus",
        "network": info.get("networkname") or "",
        "operator": info.get("operatorname") or "",
        "color": _color(color, _DEFAULT_COLOR),
        "text_color": _color(text_color, _DEFAULT_TEXT_COLOR),
    }


def _color(value: Any, default: str) -> str:
    """Return a colour of the reference data as #RRGGBB, else the default."""
    text = str(value or "").strip().removeprefix("#")
    return f"#{text}" if _HEX_COLOR.fullmatch(text) else default


def _describe(err: BaseException) -> str:
    """Return an error message that is never empty."""
    return str(err) or type(err).__name__


def _int(value: Any, default: int) -> int:
    """Return an int setting, the default when unusable."""
    try:
        return int(value)
    except TypeError, ValueError:
        return default


def _float(value: Any, default: float) -> float:
    """Return a float setting, the default when unusable."""
    try:
        number = float(value)
    except TypeError, ValueError:
        return default
    return number if math.isfinite(number) and number > 0 else default


@dataclass(slots=True)
class WalkSettings:
    """How to walk to a stop (section walk of its subentry).

    A subentry without one walks with the defaults: stops added before
    this setting existed get the walking entities without reconfiguration.
    """

    enabled: bool = True
    origin: str = DEFAULT_ORIGIN
    mode: str = "estimate"
    walk_minutes: int | None = None
    speed: float = DEFAULT_WALK_SPEED
    detour: float = DEFAULT_DETOUR
    margin: int = DEFAULT_MARGIN
    warn_before: int = DEFAULT_WARN_BEFORE
    alert_lines: list[str] = field(default_factory=list)

    @classmethod
    def from_data(cls, data: Any) -> WalkSettings:
        """Read the settings of a subentry, defaults for what is missing."""
        if not isinstance(data, dict):
            return cls()
        minutes = _int(data.get(CONF_WALK_MINUTES), 0)
        return cls(
            enabled=bool(data.get(CONF_WALK_ENABLED, True)),
            origin=str(data.get(CONF_ORIGIN) or DEFAULT_ORIGIN),
            mode=str(data.get(CONF_WALK_MODE) or "estimate"),
            walk_minutes=minutes if minutes > 0 else None,
            speed=_float(data.get(CONF_WALK_SPEED), DEFAULT_WALK_SPEED),
            detour=_float(data.get(CONF_DETOUR), DEFAULT_DETOUR),
            margin=max(_int(data.get(CONF_MARGIN), DEFAULT_MARGIN), 0),
            warn_before=max(_int(data.get(CONF_WARN_BEFORE), DEFAULT_WARN_BEFORE), 0),
            alert_lines=[str(line) for line in data.get(CONF_ALERT_LINES) or []],
        )


@dataclass(slots=True)
class StopConfig:
    """A monitored stop, read from its subentry."""

    subentry_id: str
    name: str
    commune: str
    monitoring_refs: list[str]
    lines: list[str]
    stop_lines: list[str]
    max_departures: int
    walk: WalkSettings = field(default_factory=WalkSettings)
    # Never logged nor published: a stop near home says where home is.
    quay_coords: dict[str, Coords] = field(default_factory=dict, repr=False)

    @property
    def watched_lines(self) -> list[str]:
        """Lines whose traffic messages are followed."""
        return self.lines or self.stop_lines


@dataclass(slots=True)
class StopData:
    """What the entities of one stop publish."""

    departures: list[dict[str, Any]] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    lines: list[dict[str, Any]] = field(default_factory=list)
    last_update: datetime | None = None
    errors: list[str] = field(default_factory=list)
    # None until the stop has a board: "ok" would claim a traffic checked.
    traffic_status: str | None = "ok"
    next_poll: datetime | None = None
    # False when the stop's polling switch is off.
    polling: bool = True
    # Walk summary (minutes, rounded distance, settings), None when off.
    walk: dict[str, Any] | None = None
    # The departure one can still walk to, with its leave_at.
    reachable: dict[str, Any] | None = None
    # The messages could not be refreshed: a missing one may still run.
    messages_failed: bool = False
    # Smart collection: level, why, interval (s), freshness, age (s).
    interest: str = Interest.HOT.value
    interest_reason: str = Reason.DEFAULT.value
    poll_interval: int | None = None
    freshness: str = "none"
    data_age: int | None = None
    # Situational sync of the entry (contract additions): off, on or timed,
    # and its end in timed mode.
    sync_mode: str = SYNC_ON
    sync_until: datetime | None = None
    # Every departure of the board before the display cut (max_departures):
    # the leave alerts look past it. Not published.
    all_departures: list[dict[str, Any]] = field(default_factory=list, repr=False)


@dataclass(slots=True)
class _QuayBoard:
    """The departures of one quay at its last good answer."""

    fetched: datetime
    departures: list[dict[str, Any]]


@dataclass(slots=True)
class _QuayState:
    """The last board of one quay and its error; the collector schedules it."""

    board: _QuayBoard | None = None
    error: str | None = None


@dataclass(slots=True)
class MessagesState:
    """What the messages coordinator knows."""

    snapshot: BulkSnapshot | None = None
    # Navitia fallback, per line.
    by_line: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    feed_error: str | None = None


@dataclass(slots=True)
class IdfMobiliteRuntime:
    """What an entry holds while loaded."""

    departures: DeparturesCoordinator
    messages: MessagesCoordinator
    quota: QuotaTracker
    feed: DisruptionFeed
    # Set right after the coordinators (demand.py hooks into them).
    demand: DemandTracker = field(init=False)
    # Loaded before the first refresh: a sync off costs no request at start.
    sync: SyncController = field(init=False)


class DeparturesCoordinator(DataUpdateCoordinator[dict[str, StopData]]):
    """Poll the quays of every stop of an entry, each when it is due."""

    config_entry: IdfMobiliteConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IdfMobiliteConfigEntry,
        client: PrimClient,
        opendata: OpenDataClient,
        messages: MessagesCoordinator,
    ) -> None:
        """Create the coordinator with the entry's polling options."""
        self.base_interval = timedelta(
            seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} departures",
            update_interval=self.base_interval,
        )
        self.client = client
        self.opendata = opendata
        self.messages = messages
        self.adaptive = bool(
            entry.options.get(CONF_ADAPTIVE_POLLING, DEFAULT_ADAPTIVE_POLLING)
        )
        self.line_info: dict[str, dict[str, Any]] = {}
        self._line_info_fetched: datetime | None = None
        self._line_info_retry_at: datetime | None = None
        # Lines the reference data does not know: asked once per daily refresh.
        self._line_info_absent: set[str] = set()
        self._quays: dict[str, _QuayState] = {}
        self._failing_refs: set[str] = set()
        # A refresh asked for (idf_mobilite.refresh, the switch turned on)
        # polls every quay of the stops polled; the timer polls the due ones,
        # update_entity the quays of its stop.
        self._poll_all = False
        # Polling disabled in the system options: the collector is passive,
        # polls only on request, and every request polls every quay.
        mode = str(entry.options.get(CONF_COLLECTION_MODE, DEFAULT_COLLECTION_MODE))
        self.collector = Collector(
            Mode(mode) if mode in Mode.__members__.values() else Mode.BALANCED,
            self.base_interval,
            passive=entry.pref_disable_polling,
            adaptive=self.adaptive,
        )
        # Set by the demand tracker (demand.py): the signals of every stop,
        # and the hook of an explicit request.
        self.signals_provider: SignalsProvider | None = None
        self.explicit_listener: ExplicitListener | None = None
        self._collector_store: Store[dict[str, Any]] = Store(
            hass, _COLLECTOR_STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.collector"
        )
        self._first_useful_cache: dict[str, dict[str, timedelta | None]] = {}
        self.seen_lines: set[str] = set()
        # When a poll last ran (idf_mobilite.refresh keeps a cooldown).
        self.last_poll: datetime | None = None
        # Stops whose polling switch is off. Read from the store before the
        # first poll, so a stop switched off costs no request at start.
        self.polling_off: set[str] = set()
        self._store: Store[dict[str, list[str]]] = Store(
            hass, _STORE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        # Quay coordinates looked up in open data for stops that have none.
        self._quay_coords: dict[str, Coords] = {}
        self._coords_retry_at: datetime | None = None
        # Both caches above, read back before the first refresh.
        self._reference_store: Store[dict[str, Any]] = Store(
            hass, _REFERENCE_STORE_VERSION, reference_store_key(entry.entry_id)
        )
        self.reference_saved_at: datetime | None = None
        self._detectors: dict[str, EventDetector] = {}
        self._events_store: Store[dict[str, Any]] = Store(
            hass, _EVENTS_STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.events"
        )
        # Saved detectors not started yet (the sync is still off).
        self._stored_events: dict[str, dict[str, Any]] = {}
        self._event_listeners: dict[str, list[EventListener]] = {}
        self.delay_threshold = int(
            entry.options.get(CONF_DELAY_THRESHOLD, DEFAULT_DELAY_THRESHOLD)
        )
        # Situational sync (sync.py sets it before the first refresh).
        self.sync_mode = SYNC_ON
        self.sync_until: datetime | None = None
        # The sync just came back on: the events wait for a fresh poll and
        # fresh messages, so what happened meanwhile fires once, from data
        # that is not hours old.
        self._events_resume_at: datetime | None = None
        # The quays that failed in the last poll ("ref: error").
        self.last_poll_errors: list[str] = []

    @property
    def sync_off(self) -> bool:
        """Return True while the entry's sync is off: no request at all."""
        return self.sync_mode == SYNC_OFF

    def apply_sync(self, mode: str, until: datetime | None) -> None:
        """Follow the situational sync of the entry (no request here)."""
        self.sync_mode = mode
        self.sync_until = until
        self.collector.sync_off = mode == SYNC_OFF
        self.collector.sync_until = until
        self.messages.sync_off = mode == SYNC_OFF
        if mode == SYNC_OFF:
            self.update_interval = None
            self.messages.set_factor(None)

    async def async_sync_resumed(self) -> None:
        """Poll the stops switched on now that the sync is back on.

        Paced like any other wake-up (at most a few quays at once), and
        a quay polled seconds ago is not polled again.
        """
        now = dt_util.utcnow()
        if self._events_resume_at is None:
            self.events_resume(now)
        self.update_interval = self.base_interval
        stops = self.stops()
        self.collector.sync_refs({s.subentry_id: s.monitoring_refs for s in stops})
        self.collector.mark_due(
            sorted(
                {ref for stop in self.active_stops() for ref in stop.monitoring_refs}
            ),
            now,
            cooldown=EXPLICIT_COOLDOWN,
            reason=Reason.SYNC,
        )
        await DataUpdateCoordinator.async_request_refresh(self)

    def events_resume(self, now: datetime) -> None:
        """Hold the events back until a poll and the messages after now.

        Set by the sync before it asks for the messages again: whatever the
        debouncer does, no event fires from data older than the resumption.
        """
        self._events_resume_at = now

    @property
    def polling(self) -> bool:
        """Return False when the user turned automatic polling off."""
        return not self.config_entry.pref_disable_polling

    def published_polling(self, data: StopData | None) -> bool:
        """Return the polling flag of the contract, for every publisher.

        False when the entry's system options disable polling, or when the
        stop is not polled: the sensor and get_departures must agree.
        """
        return self.polling and (data.polling if data else True)

    def stops(self) -> list[StopConfig]:
        """Return the configured stops."""
        return [
            StopConfig(
                subentry_id=subentry.subentry_id,
                name=subentry.data.get(CONF_STOP_NAME, subentry.title),
                commune=subentry.data.get(CONF_COMMUNE, ""),
                monitoring_refs=list(subentry.data.get(CONF_MONITORING_REFS, [])),
                lines=list(subentry.data.get(CONF_LINES, [])),
                stop_lines=list(subentry.data.get(CONF_STOP_LINES, [])),
                max_departures=int(
                    subentry.data.get(CONF_MAX_DEPARTURES, DEFAULT_MAX_DEPARTURES)
                ),
                walk=WalkSettings.from_data(subentry.data.get(CONF_WALK)),
                quay_coords=_stored_coords(subentry.data.get(CONF_QUAY_COORDS)),
            )
            for subentry in self.config_entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_STOP
        ]

    def active_stops(self) -> list[StopConfig]:
        """Return the stops whose polling switch is on."""
        return [
            stop for stop in self.stops() if stop.subentry_id not in self.polling_off
        ]

    async def async_set_polling(self, subentry_id: str, on: bool) -> None:
        """Switch the polling of a stop on or off, and remember it.

        Switched back on, the stop alone is polled at once (its board may
        have drained meanwhile), unless polled seconds ago; nothing while
        the entry's sync is off.
        """
        if on:
            self.polling_off.discard(subentry_id)
        else:
            self.polling_off.add(subentry_id)
        self._detectors.pop(subentry_id, None)
        if self._stored_events.pop(subentry_id, None) is not None or not on:
            self._events_store.async_delay_save(self._events_dump, _EVENTS_SAVE_DELAY)
        await self._store.async_save({"polling_off": sorted(self.polling_off)})
        if on and not self.sync_off:
            refs = [
                ref
                for stop in self.stops()
                if stop.subentry_id == subentry_id
                for ref in stop.monitoring_refs
            ]
            self.collector.mark_due(refs, dt_util.utcnow(), cooldown=EXPLICIT_COOLDOWN)
            await DataUpdateCoordinator.async_request_refresh(self)
        elif self.data is not None:
            self._async_minute_tick(dt_util.utcnow())

    @callback
    def async_subscribe_events(
        self, subentry_id: str, listener: EventListener
    ) -> Callable[[], None]:
        """Call back with the events of a stop; return the unsubscribe."""
        listeners = self._event_listeners.setdefault(subentry_id, [])
        listeners.append(listener)

        @callback
        def remove() -> None:
            if listener in listeners:
                listeners.remove(listener)

        return remove

    def walk_origin(self, origin: str) -> Coords | None:
        """Return the position of the zone the walk starts from.

        Home falls back on the configured location while zone.home is not
        set up yet (at start).
        """
        state = self.hass.states.get(origin)
        if state is not None:
            return valid_coords(
                state.attributes.get("latitude"), state.attributes.get("longitude")
            )
        if origin == DEFAULT_ORIGIN:
            return valid_coords(self.hass.config.latitude, self.hass.config.longitude)
        return None

    def line_label(self, line_id: str) -> str:
        """Return the signage label of a line, its id when unknown."""
        return str(self._line_attributes(line_id)["line_label"])

    def message_lines(self) -> set[str]:
        """Return the lines whose messages are followed.

        A stop entered by id has no line list: it follows what it serves.
        """
        lines: set[str] = set()
        for stop in self.active_stops():
            lines |= set(stop.watched_lines)
            if not stop.lines:
                lines |= self._seen_by_stop(stop)
        return lines

    def _seen_by_stop(self, stop: StopConfig) -> set[str]:
        """Return the lines on the last boards of a stop."""
        return {
            dep["line_id"]
            for ref in stop.monitoring_refs
            if (state := self._quays.get(ref)) and state.board
            for dep in state.board.departures
            if dep["line_id"]
        }

    def next_due(self, ref: str) -> datetime | None:
        """Return when a quay is next polled, None when not scheduled."""
        quay = self.collector.quays().get(ref)
        return quay.next_due if quay else None

    def decision(self, subentry_id: str) -> StopDecision | None:
        """Return the collection level of a stop, None before the first plan."""
        return self.collector.decisions.get(subentry_id)

    async def async_refresh(self) -> None:
        """Refresh now, every quay of every stop polled."""
        self._poll_all = True
        await super().async_refresh()

    async def async_request_refresh(self) -> None:
        """Ask for a refresh of every quay of the stops polled."""
        self._poll_all = True
        await super().async_request_refresh()

    async def async_replan(self) -> None:
        """Plan again now: a signal changed (a window opened, a watch).

        Polls only what the new levels make due; nothing in passive mode,
        where polling waits for a request.
        """
        if self.collector.passive or self.data is None:
            return
        await DataUpdateCoordinator.async_request_refresh(self)

    async def async_request_stops_marked(self) -> None:
        """Poll the quays already marked due (a watch)."""
        await DataUpdateCoordinator.async_request_refresh(self)

    async def async_request_stops(
        self, subentry_ids: set[str], *, wait: bool = False
    ) -> None:
        """Poll the quays of some stops, asked for (update_entity, refresh).

        The stops get hot for a while. In passive mode (polling disabled in
        the system options) every quay of the entry is polled, as before
        smart collection, and the traffic messages too once older than
        their interval. A quay polled less than the cooldown ago is not
        polled again: an automation calling every second costs nothing.
        A stop switched off is not polled, and nothing is while the sync
        of the entry is off. wait: poll now rather than through the
        debouncer, so the caller can report a failure.
        """
        if self.sync_off:
            _LOGGER.debug("Sync off: request for %s ignored", sorted(subentry_ids))
            return
        subentry_ids = subentry_ids - self.polling_off
        if not subentry_ids:
            return
        now = dt_util.utcnow()
        stops = self.stops()
        if self.collector.passive:
            refs = [ref for stop in self.active_stops() for ref in stop.monitoring_refs]
        else:
            refs = [
                ref
                for stop in stops
                if stop.subentry_id in subentry_ids
                for ref in stop.monitoring_refs
            ]
        self.collector.sync_refs({s.subentry_id: s.monitoring_refs for s in stops})
        marked = self.collector.mark_due(
            sorted(set(refs)), now, cooldown=self.collector.cooldown()
        )
        # Counted first: the listener checks the passive usage (migration).
        if self.collector.passive:
            self.collector.note_passive_request(dt_util.now().date(), len(marked))
        if self.explicit_listener is not None:
            self.explicit_listener(subentry_ids, now)
        if self.collector.passive and self.messages.due(now):
            # No timer refreshes the messages in passive mode: a request
            # for the departures is the only chance a new disruption has.
            self.config_entry.async_create_background_task(
                self.hass,
                self.messages.async_request_refresh(),
                f"{DOMAIN} messages on request",
            )
        if wait:
            await DataUpdateCoordinator.async_refresh(self)
        elif marked or not self.collector.passive:
            await DataUpdateCoordinator.async_request_refresh(self)

    async def _async_setup(self) -> None:
        """Read the switched-off stops, then follow the clock and the messages.

        Called before the first poll: a stop switched off is never polled.
        """
        stored = await self._store.async_load()
        known = set(self.config_entry.subentries)
        if isinstance(stored, dict) and isinstance(stored.get("polling_off"), list):
            self.polling_off = {
                sid
                for sid in stored["polling_off"]
                if isinstance(sid, str) and sid in known
            }
        self._restore_reference(await self._reference_store.async_load())
        stored_events = await self._events_store.async_load()
        stops_events = (
            stored_events.get("stops") if isinstance(stored_events, dict) else None
        )
        if isinstance(stops_events, dict):
            self._stored_events = {
                sid: raw
                for sid, raw in stops_events.items()
                if sid in known and isinstance(raw, dict)
            }
        # Boards of before the restart: shown at once, polled on their own
        # schedule rather than all together.
        self.collector.sync_refs(
            {stop.subentry_id: stop.monitoring_refs for stop in self.stops()}
        )
        now = dt_util.utcnow()
        restored = self.collector.load(
            await self._collector_store.async_load(), now, dt_util.now().date()
        )
        for ref, (fetched, departures) in restored.items():
            self._quay(ref).board = _QuayBoard(fetched, departures)
        if self.collector.passive:
            _LOGGER.info(
                "Polling disabled in the entry's system options: polling only on"
                " request"
            )
        self.config_entry.async_on_unload(self._async_save_collector)
        self.config_entry.async_on_unload(self._async_save_events)
        self.config_entry.async_on_unload(
            async_track_utc_time_change(self.hass, self._async_minute_tick, second=0)
        )
        self.config_entry.async_on_unload(
            self.messages.async_add_listener(self._async_messages_updated)
        )

    @callback
    def async_rerender(self) -> None:
        """Re-render every stop from the cache now: no request."""
        self._async_minute_tick(dt_util.utcnow())

    @callback
    def _async_minute_tick(self, now: datetime) -> None:
        """Re-render every stop from the cache: no request."""
        if self.data is None:
            return
        now = dt_util.utcnow()
        # The daily counters follow the clock, not the polls: in passive
        # mode or with the sync off, no poll may come before noon.
        self.collector.counters.roll(dt_util.now().date(), self.client.quota.sent())
        self.collector.accrue_baseline(now)
        self.data = self._build_all(now)
        self.async_update_listeners()

    @callback
    def _async_detect_events(
        self, stop: StopConfig, data: StopData, now: datetime
    ) -> None:
        """Compare a stop with its last evaluation and fire what changed.

        A stop switched off fires nothing; switched back on, it takes a new
        reference first. With the sync off the detectors are frozen, not
        dropped: once it is back on and the data fresh again, a disruption
        that started meanwhile fires its disruption_started.
        """
        if stop.subentry_id in self.polling_off:
            self._detectors.pop(stop.subentry_id, None)
            return
        if self.messages.data is None:
            # The messages are read right after the first poll: compared
            # before, every disruption running would look new a minute
            # later (or, for a detector restored, ended at once).
            return
        detector = self._detectors.get(stop.subentry_id)
        if self.sync_off:
            # Frozen, but an alert already warned still gets its
            # time_to_leave, from the cache while it is fresh: no request.
            if detector is not None:
                self._fire(
                    stop,
                    detector.owed_leaves(
                        self._leave_targets(data, now, stop.walk.alert_lines), now
                    ),
                )
                self._save_events_if_changed()
            return
        if self._events_resume_at is not None:
            resumed = self._events_resume_at
            if (
                self.last_poll is None
                or self.last_poll < resumed
                or self.messages.refreshed_at is None
                or self.messages.refreshed_at < resumed
            ):
                return
            self._events_resume_at = None
        if detector is None:
            # From what it announced before a restart when it was saved:
            # what started meanwhile fires, what was announced does not.
            detector = self._detectors[stop.subentry_id] = EventDetector.restore(
                self._stored_events.pop(stop.subentry_id, None),
                now,
                delay_threshold=self.delay_threshold,
            ) or EventDetector(delay_threshold=self.delay_threshold)
        events = detector.evaluate(
            data.departures,
            data.messages,
            now,
            messages_failed=data.messages_failed,
            leaves=self._leave_targets(data, now, stop.walk.alert_lines),
        )
        self._fire(stop, events)
        self._save_events_if_changed()

    @callback
    def _fire(self, stop: StopConfig, events: list[tuple[str, dict[str, Any]]]) -> None:
        """Hand the events of a stop to its listeners."""
        for event_type, event_data in events:
            for listener in list(self._event_listeners.get(stop.subentry_id, [])):
                listener(event_type, event_data)

    def _save_events_if_changed(self) -> None:
        """Save what the detectors announced, when something changed."""
        if any(detector.changed for detector in self._detectors.values()):
            self._events_store.async_delay_save(self._events_dump, _EVENTS_SAVE_DELAY)

    def _events_dump(self) -> dict[str, Any]:
        """Return the events store: every detector, and those not started."""
        now = dt_util.utcnow()
        return {
            "stops": {
                **self._stored_events,
                **{
                    sid: detector.dump(now)
                    for sid, detector in self._detectors.items()
                    if sid not in self.polling_off
                },
            }
        }

    async def _async_save_events(self) -> None:
        """Write the events store now (unload)."""
        await self._events_store.async_save(self._events_dump())

    @staticmethod
    def _leave_targets(
        data: StopData, now: datetime, alert_lines: Collection[str]
    ) -> list[dict[str, Any]]:
        """Return every departure one can still walk to, for the leave events.

        Not only the next reachable one: an alert filtered on a line or a
        destination would never fire while another bus leaves first. Same
        rules as next_reachable (running, on the alert lines when chosen,
        leave_at not past), earliest first, over the whole board and not
        only what max_departures shows. A departure whose leaving time went
        by but which has not left is passed as late: it gets the
        time_to_leave owed after its leave_soon (it was announced earlier).
        """
        walk = data.walk
        if walk is None:
            return []
        floor = floor_minute(now)
        targets: list[tuple[datetime, dict[str, Any]]] = []
        for dep in data.all_departures or data.departures:
            if dep.get("running") is False or dep.get("status") == "cancelled":
                continue
            if alert_lines and dep.get("line_id") not in alert_lines:
                continue
            when = parse_datetime(dep.get("leave_at") or "")
            expected = parse_datetime(dep.get("expected") or "")
            if when is None or expected is None or expected <= now:
                continue
            late = when < floor
            targets.append(
                (
                    expected,
                    {
                        **dep,
                        "late": late,
                        "leave_in": 0 if late else leave_in(when, now),
                        "warn_before": walk["warn_before"],
                        "walk_time": walk["minutes"],
                        "departure_time": dt_util.as_local(expected).strftime("%H:%M"),
                    },
                )
            )
        targets.sort(key=lambda item: item[0])
        return [target for _expected, target in targets]

    @callback
    def _async_messages_updated(self) -> None:
        """Attach the new messages to the boards."""
        self._async_minute_tick(dt_util.utcnow())

    def _collector_dump(self) -> dict[str, Any]:
        """Return the collector's store: boards, counters, passive usage."""
        boards = {
            ref: state.board.departures
            for ref, state in self._quays.items()
            if state.board is not None
        }
        return self.collector.dump(boards, dt_util.utcnow())

    async def _async_save_collector(self) -> None:
        """Write the collector's store now (unload)."""
        await self._collector_store.async_save(self._collector_dump())

    def _signals(
        self, stops: list[StopConfig], now: datetime
    ) -> dict[str, StopSignals]:
        """Return the signals of every stop; the switch alone without demand."""
        if self.signals_provider is not None:
            return self.signals_provider(stops, now)
        return {
            stop.subentry_id: StopSignals(
                gate="switch" if stop.subentry_id in self.polling_off else "open"
            )
            for stop in stops
        }

    def _first_useful(
        self, stops: list[StopConfig], now: datetime
    ) -> dict[str, dict[str, timedelta | None]]:
        """Return, per stop and quay, the wait until a departure one can reach.

        A departure closer than the walk (and its margin) cannot be caught
        from home: it asks for no close polling.
        """
        result: dict[str, dict[str, timedelta | None]] = {}
        for stop in stops:
            walks = self._walks(stop, []) or {}
            margin = timedelta(minutes=stop.walk.margin)
            lines = set(stop.lines)
            per_quay: dict[str, timedelta | None] = {}
            for ref in stop.monitoring_refs:
                board = self._usable_board(ref, now)
                walk = walks.get(ref)
                reach = (
                    timedelta(seconds=walk.seconds) + margin
                    if walk and timedelta(seconds=walk.seconds) <= REACH_MAX
                    else timedelta()
                )
                per_quay[ref] = (
                    self._first_in(board, lines, now, reach) if board else None
                )
            result[stop.subentry_id] = per_quay
        self._first_useful_cache = result
        return result

    async def _async_update_data(self) -> dict[str, StopData]:
        """Plan, poll the quays that are due, then rebuild every stop."""
        now = dt_util.utcnow()
        all_stops = self.stops()
        refs_by_stop = {stop.subentry_id: stop.monitoring_refs for stop in all_stops}
        self.collector.sync_refs(refs_by_stop)
        known = {ref for refs in refs_by_stop.values() for ref in refs}
        for ref in list(self._quays):
            if ref not in known:
                del self._quays[ref]
        if self._poll_all:
            self._poll_all = False
            # A stop switched off is not polled; its board drains from the
            # cache. A quay shared with a stop still on is polled for it.
            self.collector.mark_due(
                sorted(
                    {
                        ref
                        for stop in self.active_stops()
                        for ref in stop.monitoring_refs
                    }
                ),
                now,
                cooldown=timedelta(),
            )
        plan = self.collector.plan(
            now,
            self._signals(all_stops, now),
            self._first_useful(all_stops, now),
            lambda planned: self.client.quota.stretch("stop_monitoring", planned),
        )
        if plan.fetches:
            self.last_poll = now
        self.last_poll_errors = []
        await self._async_poll_quays(plan.fetches, all_stops, now)

        live = {fetch.ref for fetch in plan.fetches} | {
            ref
            for sid, decision in plan.decisions.items()
            if decision.interest is not Interest.SUSPENDED
            for ref in refs_by_stop.get(sid, [])
        }
        usable = {ref for ref in live if self._usable_board(ref, now) is not None}
        if live and not usable:
            # Nothing to show: no answer, and no recent one to fall back on.
            error = next(
                (state.error for state in self._quays.values() if state.error),
                "no answer",
            )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": error},
            )

        self.seen_lines = {
            dep["line_id"]
            for state in self._quays.values()
            if state.board
            for dep in state.board.departures
            if dep["line_id"]
        }
        if not self.sync_off:
            # Open data costs no PRIM quota, but "off" means no request at
            # all: the line colours and quay positions wait for the sync.
            await self._async_update_line_info(
                self.seen_lines | self.message_lines(), now
            )
            await self._async_update_stop_coords(all_stops, now)
        first_useful = self._first_useful(all_stops, now)
        wake = self.collector.reschedule(
            now,
            first_useful,
            lambda planned: self.client.quota.stretch("stop_monitoring", planned),
        )
        if self.sync_off:
            # Nothing to plan: the minute tick re-renders from the cache.
            self.update_interval = None
            self.messages.set_factor(None)
        elif not self.collector.passive:
            self.update_interval = max(wake - now, WAKE_MIN)
            self.messages.set_factor(plan.message_factor)
        # What the polling plans per hour, for the daily quota projection.
        self.client.quota.plan(
            "stop_monitoring", self.collector.planned_per_hour(first_useful, now)
        )
        self.collector.counters.roll(dt_util.now().date(), self.client.quota.sent())
        self._collector_store.async_delay_save(
            self._collector_dump, _COLLECTOR_SAVE_DELAY
        )
        return self._build_all(now)

    async def _async_update_stop_coords(
        self, stops: list[StopConfig], now: datetime
    ) -> None:
        """Look up the quays that have no coordinates, in open data.

        Stops added before the coordinates were kept, or entered by id, have
        none. Open data needs no key and costs no PRIM quota; a failure is
        retried after _LINE_INFO_RETRY, a quay still unknown the next day.
        """
        missing = {
            stop_id: ref
            for stop in stops
            if stop.walk.enabled
            for ref in stop.monitoring_refs
            if ref not in stop.quay_coords
            and ref not in self._quay_coords
            and (stop_id := stop_id_from_monitoring_ref(ref))
        }
        if not missing or (
            self._coords_retry_at is not None and now < self._coords_retry_at
        ):
            return
        try:
            found = await self.opendata.stop_coordinates(sorted(missing))
        except PrimError as err:
            _LOGGER.debug("Stop coordinates unavailable: %s", err)
            self._coords_retry_at = now + _LINE_INFO_RETRY
            return
        for stop_id, coords in found.items():
            self._quay_coords[missing[stop_id]] = coords
        self._coords_retry_at = (
            now + _COORDS_RETRY_ABSENT if set(missing) - found.keys() else None
        )
        if found:
            # Saved once: a quay located is never asked again. The store, not
            # the subentry: changing a subentry reloads the entry.
            await self._async_save_reference()

    def _restore_reference(self, stored: Any) -> None:
        """Read back the line reference data and the quay positions.

        Before the first refresh: with the sync off, the cache is the only
        source of the line names, colours and walk. Anything malformed is
        dropped (asked again once the sync allows it).
        """
        if not isinstance(stored, dict):
            return
        now = dt_util.utcnow()
        lines = stored.get("lines")
        if isinstance(lines, dict):
            self.line_info = {
                line_id: info
                for line_id, raw in lines.items()
                if isinstance(line_id, str) and (info := _stored_line(raw)) is not None
            }
        absent = stored.get("absent")
        if isinstance(absent, list):
            self._line_info_absent = {
                line_id for line_id in absent if isinstance(line_id, str)
            }
        fetched = _stored_time(stored.get("lines_fetched"))
        # A date ahead of the clock would put the daily refresh off for good.
        self._line_info_fetched = (
            fetched if fetched is not None and fetched <= now else None
        )
        # Only the quays of a stop still configured that lacks them.
        wanted = {
            ref
            for stop in self.stops()
            for ref in stop.monitoring_refs
            if ref not in stop.quay_coords
        }
        self._quay_coords = {
            ref: coords
            for ref, coords in _stored_coords(stored.get("quay_coords")).items()
            if ref in wanted
        }
        self.reference_saved_at = _stored_time(stored.get("saved_at"))
        # Counts only: a position is never logged.
        _LOGGER.debug(
            "Reference cache read: %d lines, %d quay positions",
            len(self.line_info),
            len(self._quay_coords),
        )

    async def _async_save_reference(self) -> None:
        """Write the line reference data and the quay positions found."""
        now = dt_util.utcnow()
        self.reference_saved_at = now
        await self._reference_store.async_save(
            {
                "saved_at": now.isoformat(),
                "lines_fetched": self._line_info_fetched.isoformat()
                if self._line_info_fetched
                else None,
                "lines": self.line_info,
                "absent": sorted(self._line_info_absent),
                "quay_coords": {
                    ref: {"latitude": lat, "longitude": lon}
                    for ref, (lat, lon) in sorted(self._quay_coords.items())
                },
            }
        )

    def reference_diagnostics(self) -> dict[str, Any]:
        """Return what the reference cache holds: dates and counts, no place."""
        return {
            "saved_at": self.reference_saved_at.isoformat()
            if self.reference_saved_at
            else None,
            "lines_fetched": self._line_info_fetched.isoformat()
            if self._line_info_fetched
            else None,
            "lines": len(self.line_info),
            "absent": sorted(self._line_info_absent),
            "quays_located": len(self._quay_coords),
        }

    def _quay(self, ref: str) -> _QuayState:
        """Return the polling state of a quay, created on first use."""
        return self._quays.setdefault(ref, _QuayState())

    async def _async_poll_quays(
        self, fetches: tuple[Fetch, ...], stops: list[StopConfig], now: datetime
    ) -> None:
        """Poll some quays; the client spaces the requests."""
        results = await asyncio.gather(
            *(self.client.stop_monitoring(fetch.ref) for fetch in fetches),
            return_exceptions=True,
        )
        filters: dict[str, set[str] | None] = {}
        for stop in stops:
            for ref in stop.monitoring_refs:
                # A stop showing every line asks for every line of the quay.
                if not stop.lines or filters.get(ref, set()) is None:
                    filters[ref] = None
                else:
                    filters[ref] = (filters.get(ref) or set()) | set(stop.lines)
        for fetch, result in zip(fetches, results, strict=True):
            ref = fetch.ref
            state = self._quay(ref)
            if isinstance(result, PrimAuthError):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from result
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                self._quay_failed(fetch, state, result, now)
                continue
            if ref in self._failing_refs:
                _LOGGER.info("Departures of %s available again", ref)
                self._failing_refs.discard(ref)
            state.board = _QuayBoard(now, parse_stop_monitoring(result, now))
            state.error = None
            wanted = filters.get(ref)
            empty = (
                first_running(
                    (
                        dep
                        for dep in state.board.departures
                        if wanted is None or dep["line_id"] in wanted
                    ),
                    now,
                )
                is None
            )
            self.collector.record_result(fetch, now, Outcome(ok=True, empty=empty))

    def _quay_failed(
        self, fetch: Fetch, state: _QuayState, error: Exception, now: datetime
    ) -> None:
        """Note a failed poll; the collector says when to try again."""
        ref = fetch.ref
        if not isinstance(error, PrimError):
            _LOGGER.error("Unexpected error polling %s", ref, exc_info=error)
        state.error = _describe(error)
        self.last_poll_errors.append(f"{ref}: {state.error}")
        if isinstance(error, PrimRateLimitError):
            # The family is blocked for as long as PRIM asked; the quay
            # waits for it, and costs nothing meanwhile.
            outcome = Outcome(
                ok=False,
                error="rate_limited",
                retry_at=self.client.quota.blocked_until(error.api),
                sent=not error.local,
            )
        elif isinstance(error, PrimNotFoundError):
            outcome = Outcome(ok=False, error="not_found")
        else:
            outcome = Outcome(ok=False, error="other")
        self.collector.record_result(fetch, now, outcome)
        if ref not in self._failing_refs:
            _LOGGER.warning("Departures of %s unavailable: %s", ref, state.error)
            self._failing_refs.add(ref)

    @staticmethod
    def _first_in(
        board: _QuayBoard,
        lines: set[str],
        now: datetime,
        reach: timedelta = timedelta(),
    ) -> timedelta | None:
        """Return the time to the first departure of a quay one can take."""

        def reachable(dep: dict[str, Any]) -> bool:
            if lines and dep["line_id"] not in lines:
                return False
            when = parse_datetime(dep["expected"])
            return reach <= timedelta() or when is None or when >= now + reach

        first = first_running((dep for dep in board.departures if reachable(dep)), now)
        when = parse_datetime(first["expected"]) if first else None
        return max(when - now, timedelta()) if when else None

    def _usable_board(self, ref: str, now: datetime) -> _QuayBoard | None:
        """Return the last board of a quay, unless it is too old to show."""
        state = self._quays.get(ref)
        board = state.board if state else None
        if board is None or now - board.fetched > STALE_DEPARTURES_MAX_AGE:
            return None
        return board

    def _stop_departures(
        self, stop: StopConfig, now: datetime, walks: dict[str, Walk] | None = None
    ) -> tuple[list[dict[str, Any]], datetime | None, list[dict[str, Any]]]:
        """Merge the quays of a stop: the departures not yet gone.

        Returns the board cut to max_departures, the oldest answer shown,
        and the whole board (for the leave alerts).

        A quay that failed keeps the departures of its last good answer for
        STALE_DEPARTURES_MAX_AGE: one failed poll must not blank a board.
        last_update is the oldest answer shown. Each departure gets the
        leave_at of the quay it was polled from (copies: the boards are
        shared between polls).
        """
        merged: list[dict[str, Any]] = []
        fetched: list[datetime] = []
        margin = stop.walk.margin * 60
        for ref in stop.monitoring_refs:
            board = self._usable_board(ref, now)
            if board is None:
                continue
            fetched.append(board.fetched)
            walk = (walks or {}).get(ref)
            for dep in board.departures:
                if is_gone(dep, now):
                    continue
                expected = parse_datetime(dep["expected"])
                merged.append(
                    {
                        **dep,
                        # When its quay was polled: a departure from a poll of
                        # 12 min ago says so.
                        "observed_at": board.fetched.isoformat(),
                        "leave_at": leave_at(expected, walk.seconds, margin).isoformat()
                        if walk is not None and expected is not None
                        else None,
                    }
                )
        if stop.lines:
            merged = [dep for dep in merged if dep["line_id"] in stop.lines]
        everything = sort_and_dedupe_departures(merged)
        return (
            everything[: stop.max_departures],
            min(fetched, default=None),
            everything,
        )

    def _build_all(self, now: datetime) -> dict[str, StopData]:
        """Build what every stop publishes, from the caches only.

        Then compare each stop with its last evaluation: the events of a
        poll, of new messages and of the clock (time to leave) all come
        from here.
        """
        result: dict[str, StopData] = {}
        for stop in self.stops():
            data = result[stop.subentry_id] = self._build_stop_data(stop, now)
            self._async_detect_events(stop, data, now)
        return result

    def _walks(self, stop: StopConfig, errors: list[str]) -> dict[str, Walk] | None:
        """Return the walk to each quay of a stop, None when walking is off.

        The coordinates stay here: only minutes and a rounded distance leave
        this method, and no error names a zone or a position.
        """
        settings = stop.walk
        if not settings.enabled:
            return None
        origin = self.walk_origin(settings.origin)
        walks: dict[str, Walk] = {}
        for ref in stop.monitoring_refs:
            target = stop.quay_coords.get(ref) or self._quay_coords.get(ref)
            distance = (
                haversine(origin, target)
                if origin is not None and target is not None
                else None
            )
            if settings.mode == WALK_MODE_MANUAL and settings.walk_minutes:
                walks[ref] = manual(settings.walk_minutes, distance, settings.detour)
            elif distance is not None:
                walks[ref] = estimate(distance, settings.speed, settings.detour)
        if settings.mode != WALK_MODE_MANUAL or not settings.walk_minutes:
            if origin is None:
                errors.append("walk: origin unavailable")
            elif not walks:
                errors.append("walk: stop coordinates unknown")
        return walks

    @staticmethod
    def _walk_summary(
        stop: StopConfig, walks: dict[str, Walk] | None
    ) -> dict[str, Any] | None:
        """Return what is published of the walk: the nearest quay's."""
        if walks is None:
            return None
        nearest = min(walks.values(), key=lambda walk: walk.seconds, default=None)
        return {
            "minutes": math.ceil(nearest.seconds / 60) if nearest else None,
            "distance_m": rounded_distance(nearest.distance) if nearest else None,
            "margin": stop.walk.margin,
            "warn_before": stop.walk.warn_before,
            "source": nearest.source if nearest else None,
        }

    def _build_stop_data(self, stop: StopConfig, now: datetime) -> StopData:
        """Attach line data, messages and statuses to the board of a stop."""
        stop_errors = [
            f"{ref}: {state.error}"
            for ref in stop.monitoring_refs
            if (state := self._quays.get(ref)) and state.error
        ]
        walks = self._walks(stop, stop_errors)
        shown_departures, last_update, everything = self._stop_departures(
            stop, now, walks
        )
        all_departures = [
            {
                **dep,
                **self._line_attributes(dep["line_id"]),
                "running": is_running(dep),
            }
            for dep in everything
        ]
        departures = all_departures[: len(shown_departures)]
        line_ids = set(stop.watched_lines) | {
            dep["line_id"] for dep in departures if dep["line_id"]
        }
        messages, message_errors = self._stop_messages(stop, line_ids, now)
        stop_errors.extend(message_errors)
        walk = self._walk_summary(stop, walks)
        decision = self.collector.decisions.get(stop.subentry_id)
        # Not polled: switched off, asleep (nobody around) or held back by
        # the quota.
        polling = stop.subentry_id not in self.polling_off and (
            decision is None or decision.interest is not Interest.SUSPENDED
        )
        interval, next_poll = self.collector.stop_interval(
            stop.subentry_id,
            self._first_useful_cache or self._first_useful(self.stops(), now),
            now,
        )
        quays = self.collector.quays()
        shown = [
            ref
            for ref in stop.monitoring_refs
            if self._usable_board(ref, now) is not None
        ]
        data_age = now - last_update if last_update else None
        lines = sorted(
            (
                {
                    "line_id": line_id,
                    **self._line_attributes(line_id),
                    "traffic_status": traffic_status(
                        [msg for msg in messages if line_id in msg["lines"]]
                    )
                    if last_update is not None
                    else None,
                }
                for line_id in line_ids
            ),
            key=lambda line: str(line["line_label"]),
        )
        return StopData(
            departures=departures,
            messages=messages,
            lines=lines,
            last_update=last_update,
            errors=stop_errors,
            # Never polled (or every answer too old): unknown, not "ok".
            traffic_status=traffic_status(messages)
            if last_update is not None
            else None,
            next_poll=next_poll if self.polling and polling else None,
            polling=polling,
            walk=walk,
            # Past the display cut too: at a large interchange with a long
            # walk, the first ten departures are all out of reach.
            reachable=next_reachable(all_departures, now, stop.walk.alert_lines)
            if walk is not None
            else None,
            messages_failed=bool(message_errors),
            interest=decision.interest.value if decision else Interest.HOT.value,
            interest_reason=decision.reason.value if decision else Reason.DEFAULT.value,
            poll_interval=round(interval.total_seconds()) if interval else None,
            freshness=freshness(
                has_board=bool(shown),
                failing=any(
                    (state := self._quays.get(ref)) is not None and state.error
                    for ref in shown
                ),
                restored=any(
                    (quay := quays.get(ref)) is not None and quay.restored
                    for ref in shown
                ),
                data_age=data_age,
                interval=interval,
            ),
            data_age=max(round(data_age.total_seconds()), 0) if data_age else None,
            sync_mode=self.sync_mode,
            sync_until=self.sync_until,
            all_departures=all_departures,
        )

    def _stop_messages(
        self, stop: StopConfig, line_ids: set[str], now: datetime
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Return the current messages of a stop's lines, and the errors."""
        state = self.messages.data or MessagesState()
        errors: list[str] = []
        if state.feed_error:
            errors.append(state.feed_error)
        elif (
            not self.sync_off
            and state.snapshot is not None
            and now - state.snapshot.fetched > BULK_MAX_AGE
        ):
            # Not refreshed for long (polling disabled, nobody asking): a
            # disruption that started since would be missing unnoticed.
            errors.append("disruptions_bulk: stale")
        raw: list[dict[str, Any]]
        if state.snapshot is not None:
            raw = bulk_messages(
                state.snapshot.index,
                line_ids,
                bulk_stop_ids(stop.monitoring_refs),
                now,
            )
        else:
            raw = []
            for line_id in sorted(line_ids):
                if line_id in state.errors:
                    errors.append(f"{line_id}: {state.errors[line_id]}")
                raw.extend(state.by_line.get(line_id, []))
        seen: set[str] = set()
        messages: list[dict[str, Any]] = []
        for message in raw:
            # The cache outlives a failed refresh: drop what has expired.
            valid_until = parse_datetime(message["valid_until"])
            if message["id"] in seen or (valid_until and valid_until < now):
                continue
            seen.add(message["id"])
            messages.append(
                {
                    **message,
                    "line_names": [self.line_label(lid) for lid in message["lines"]],
                }
            )
        messages.sort(key=lambda msg: msg.get("updated_at") or "", reverse=True)
        messages.sort(
            key=lambda msg: (
                msg["severity"] != "perturbation",
                _CATEGORY_RANK.get(str(msg.get("category")), len(_CATEGORY_RANK)),
            )
        )
        return messages, errors

    def _line_attributes(self, line_id: str | None) -> dict[str, Any]:
        """Return the display data of a line (name, mode, colours).

        A line the reference data does not know keeps the short name and
        mode the traffic feed gives it, when it does.
        """
        info = self.line_info.get(line_id or "")
        if info is None and line_id:
            snapshot = self.messages.data.snapshot if self.messages.data else None
            named = snapshot.index.line_names.get(line_id) if snapshot else None
            if named:
                info = {
                    "shortname_line": named[0],
                    "transportmode": BULK_MODES.get(named[1], "bus"),
                }
        return line_attributes(info or {}, line_id)

    async def _async_update_line_info(self, line_ids: set[str], now: datetime) -> None:
        """Fetch missing line data, and refresh all of it once a day."""
        expired = (
            self._line_info_fetched is None
            or now - self._line_info_fetched > _LINE_INFO_TTL
        )
        missing = line_ids - self.line_info.keys() - self._line_info_absent
        if not line_ids or (not missing and not expired):
            return
        if self._line_info_retry_at is not None and now < self._line_info_retry_at:
            return
        wanted = line_ids if expired else missing
        try:
            found = await self.opendata.lines_info(sorted(wanted))
        except PrimError as err:
            # Colours are cosmetic: departures still show with grey badges.
            _LOGGER.debug("Line reference data unavailable: %s", err)
            self._line_info_retry_at = now + _LINE_INFO_RETRY
            return
        self._line_info_retry_at = None
        self.line_info.update(found)
        if expired:
            self._line_info_fetched = now
            self._line_info_absent = set(wanted) - found.keys()
        else:
            self._line_info_absent |= set(wanted) - found.keys()
        await self._async_save_reference()


class MessagesCoordinator(DataUpdateCoordinator[MessagesState]):
    """Traffic messages: the shared network feed, else Navitia per line."""

    config_entry: IdfMobiliteConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IdfMobiliteConfigEntry,
        client: PrimClient,
        feed: DisruptionFeed,
        lines: Callable[[], set[str]],
    ) -> None:
        """Create the coordinator at the entry's message interval."""
        self.interval = timedelta(
            seconds=entry.options.get(CONF_MESSAGE_INTERVAL, DEFAULT_MESSAGE_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} messages",
            update_interval=self.interval,
        )
        self.base_interval = self.interval
        self.client = client
        self.feed = feed
        self._lines = lines
        # Set by the departures coordinator: no request while the sync is off.
        self.sync_off = False
        # When the messages were last read (feed or Navitia), sync on.
        self.refreshed_at: datetime | None = None
        self._by_line: dict[str, list[dict[str, Any]]] = {}
        self._attempt: dict[str, datetime] = {}
        self._errors: dict[str, str] = {}

    def set_factor(self, factor: float | None) -> None:
        """Follow the collection level: slower when the stops are cold.

        None: no stop is polled, the messages are not refreshed (the last
        ones stay) until one is again.
        """
        interval = None if factor is None else self.base_interval * factor
        if interval == self.update_interval:
            return
        was_off = self.update_interval is None
        self.update_interval = interval
        self.feed.set_interval(self.config_entry.entry_id, interval)
        if interval is not None:
            self.interval = interval
            if was_off:
                self.config_entry.async_create_background_task(
                    self.hass,
                    self.async_request_refresh(),
                    f"{DOMAIN} messages resume",
                )

    async def async_resume(self) -> None:
        """Read the messages again now that the sync is back on."""
        self.set_factor(1.0)
        await self.async_request_refresh()

    def due(self, now: datetime) -> bool:
        """Return True when the messages are older than their interval."""
        return self.refreshed_at is None or now - self.refreshed_at >= self.interval

    async def _async_update_data(self) -> MessagesState:
        """Read the shared feed; fall back on Navitia when it is long gone.

        Messages are secondary: nothing here fails the entry, a rejected key
        included (PRIM can refuse one API alone). With the sync off, the
        last messages stay and nothing is asked.
        """
        if self.sync_off:
            return self.data or MessagesState()
        now = dt_util.utcnow()
        self.refreshed_at = now
        lines = self._lines()
        if not lines:
            # No stop, or nothing seen yet: no traffic to look up.
            return MessagesState()
        snapshot = await self.feed.async_snapshot(now)
        if snapshot is not None:
            self._by_line.clear()
            self._attempt.clear()
            self._errors.clear()
        elif self.feed.fallback_needed(now):
            await self._async_update_navitia(lines, now)
        feed_error = self.feed.last_error
        return MessagesState(
            snapshot=snapshot,
            by_line=dict(self._by_line),
            errors=dict(self._errors),
            feed_error=f"disruptions_bulk: {feed_error}"
            if feed_error and not feed_error.startswith("disruptions_bulk")
            else feed_error,
        )

    async def _async_update_navitia(self, line_ids: set[str], now: datetime) -> None:
        """Refresh the Navitia messages of each line that is due.

        Each line keeps its own last attempt, and the client spaces the
        requests (Navitia allows 5 per second): a restart never sends them
        in a burst.
        """
        due = sorted(
            line_id
            for line_id in line_ids
            if line_id not in self._attempt
            or now - self._attempt[line_id] >= self.interval
        )
        if not due:
            return
        results = await asyncio.gather(
            *(self._async_fetch_line(line_id, now) for line_id in due),
            return_exceptions=True,
        )
        for line_id, result in zip(due, results, strict=True):
            self._attempt[line_id] = now
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                _LOGGER.debug(
                    "Traffic messages for %s unavailable: %s", line_id, result
                )
                self._errors[line_id] = _describe(result)
                continue
            self._errors.pop(line_id, None)
            self._by_line[line_id] = result

    async def _async_fetch_line(
        self, line_id: str, now: datetime
    ) -> list[dict[str, Any]]:
        """Return the Navitia messages of a line; a 404 means none."""
        try:
            return parse_navitia_line_reports(
                await self.client.line_reports(line_id), now, line_id
            )
        except PrimNotFoundError:
            return []


def setup_runtime(
    hass: HomeAssistant,
    entry: IdfMobiliteConfigEntry,
    client: PrimClient,
    opendata: OpenDataClient,
    feed: DisruptionFeed,
) -> IdfMobiliteRuntime:
    """Create the two coordinators of an entry, wired together."""
    holder: list[DeparturesCoordinator] = []
    messages = MessagesCoordinator(
        hass, entry, client, feed, lambda: holder[0].message_lines()
    )
    departures = DeparturesCoordinator(hass, entry, client, opendata, messages)
    holder.append(departures)
    return IdfMobiliteRuntime(
        departures=departures, messages=messages, quota=client.quota, feed=feed
    )


def reference_store_key(entry_id: str) -> str:
    """Return the key of an entry's reference cache (lines, quay positions)."""
    return f"{DOMAIN}.{entry_id}.reference"


def _stored_time(value: Any) -> datetime | None:
    """Parse a stored date, None when unusable (no offset: unusable)."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt_util.as_utc(parsed) if parsed.tzinfo is not None else None


# The keys of the line reference data the integration reads.
_LINE_KEYS = frozenset(
    {
        "id_line",
        "name_line",
        "shortname_line",
        "shortname_groupoflines",
        "transportmode",
        "networkname",
        "operatorname",
        "colourweb_hexa",
        "textcolourweb_hexa",
    }
)


def _stored_line(value: Any) -> dict[str, str] | None:
    """Return a stored line of the reference data, None when malformed.

    Only the keys read here, each a string (or null, dropped): a store
    edited by hand or from another version must not put a list where a
    colour is expected.
    """
    if not isinstance(value, dict):
        return None
    line: dict[str, str] = {}
    for key, item in value.items():
        if key not in _LINE_KEYS or item is None:
            continue
        if not isinstance(item, str):
            return None
        line[key] = item
    return line


def _stored_coords(value: Any) -> dict[str, Coords]:
    """Return the quay coordinates stored in a subentry, the valid ones."""
    if not isinstance(value, dict):
        return {}
    return {
        ref: coords
        for ref, raw in value.items()
        if isinstance(ref, str) and (coords := coords_from_stored(raw)) is not None
    }

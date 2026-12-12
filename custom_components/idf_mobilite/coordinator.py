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
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import random
from typing import Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_utc_time_change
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
from .const import (
    CONF_ADAPTIVE_POLLING,
    CONF_COMMUNE,
    CONF_LINES,
    CONF_MAX_DEPARTURES,
    CONF_MESSAGE_INTERVAL,
    CONF_MONITORING_REFS,
    CONF_SCAN_INTERVAL,
    CONF_STOP_LINES,
    CONF_STOP_NAME,
    DEFAULT_ADAPTIVE_POLLING,
    DEFAULT_MAX_DEPARTURES,
    DEFAULT_MESSAGE_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SUBENTRY_STOP,
)
from .feed import BulkSnapshot, DisruptionFeed
from .parser import (
    BULK_MODES,
    CATEGORY_ORDER,
    bulk_messages,
    bulk_stop_ids,
    parse_datetime,
    parse_navitia_line_reports,
    parse_stop_monitoring,
    sort_and_dedupe_departures,
)

_LOGGER = logging.getLogger(__name__)

_KNOWN_MODES = frozenset({"rail", "metro", "tram", "bus", "funicular", "cableway"})
_LINE_INFO_TTL = timedelta(hours=24)
# Open data down: retry later rather than at every poll, each of which could
# otherwise wait for the 20 s timeout before the board updates.
_LINE_INFO_RETRY = timedelta(minutes=15)
# How long the departures of a failing quay stay on the board after its last
# good answer. Beyond that the times are guesses, not a timetable.
STALE_DEPARTURES_MAX_AGE = timedelta(minutes=30)
_DEFAULT_COLOR = "#6E6E6E"
_DEFAULT_TEXT_COLOR = "#FFFFFF"

# Adaptive polling: a quay whose next departure is within NEAR_HORIZON is
# polled every scan interval; beyond, every MID_INTERVAL, and every
# FAR_INTERVAL beyond an hour or with nothing announced (night).
NEAR_HORIZON: Final = timedelta(minutes=20)
MID_INTERVAL: Final = timedelta(minutes=5)
FAR_INTERVAL: Final = timedelta(minutes=15)
# Quays due within this window are polled together, not in a string of
# refreshes seconds apart.
_DUE_SLACK = timedelta(seconds=5)
_MIN_REFRESH = timedelta(seconds=10)
# A failing quay waits 30 s, 60 s, 120 s… up to 10 min, with some jitter so
# that quays failing together do not retry together.
_QUAY_BACKOFF = timedelta(seconds=30)
_QUAY_BACKOFF_MAX = timedelta(minutes=10)
# The first polls after a start use the scan interval: nothing is known yet.
_WARMUP_POLLS = 2
_CATEGORY_RANK = {category: rank for rank, category in enumerate(CATEGORY_ORDER)}

type IdfMobiliteConfigEntry = ConfigEntry[IdfMobiliteRuntime]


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
        "color": f"#{color}" if color else _DEFAULT_COLOR,
        "text_color": f"#{text_color}" if text_color else _DEFAULT_TEXT_COLOR,
    }


def poll_delay(
    first_in: timedelta | None, base: timedelta, near: timedelta = NEAR_HORIZON
) -> timedelta:
    """Return how long a quay can wait before its next poll.

    The quay is back to the base interval by the time its next departure is
    near, so an announced delay is seen at least NEAR_HORIZON ahead.
    """
    if first_in is None:
        return max(base, FAR_INTERVAL)
    if first_in <= near:
        return base
    cap = MID_INTERVAL if first_in <= near + timedelta(minutes=40) else FAR_INTERVAL
    return max(base, min(cap, first_in - near))


def _describe(err: BaseException) -> str:
    """Return an error message that is never empty."""
    return str(err) or type(err).__name__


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
    traffic_status: str = "ok"
    next_poll: datetime | None = None


@dataclass(slots=True)
class _QuayBoard:
    """The departures of one quay at its last good answer."""

    fetched: datetime
    departures: list[dict[str, Any]]


@dataclass(slots=True)
class _QuayState:
    """Polling state of one quay."""

    board: _QuayBoard | None = None
    # None: due at the next refresh.
    next_due: datetime | None = None
    failures: int = 0
    polls: int = 0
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
        # A refresh asked for (homeassistant.update_entity, an automation)
        # polls every quay; only the timer polls the due ones.
        self._poll_all = False
        self.seen_lines: set[str] = set()

    @property
    def polling(self) -> bool:
        """Return False when the user turned automatic polling off."""
        return not self.config_entry.pref_disable_polling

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
            )
            for subentry in self.config_entry.subentries.values()
            if subentry.subentry_type == SUBENTRY_STOP
        ]

    def line_label(self, line_id: str) -> str:
        """Return the signage label of a line, its id when unknown."""
        return str(self._line_attributes(line_id)["line_label"])

    def message_lines(self) -> set[str]:
        """Return the lines whose messages are followed.

        A stop entered by id has no line list: it follows what it serves.
        """
        lines: set[str] = set()
        for stop in self.stops():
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
        """Return when a quay is next polled, None when it is due now."""
        state = self._quays.get(ref)
        return state.next_due if state else None

    async def async_refresh(self) -> None:
        """Refresh now, every quay of every stop."""
        self._poll_all = True
        await super().async_refresh()

    async def async_request_refresh(self) -> None:
        """Ask for a refresh of every quay (update_entity, automations)."""
        self._poll_all = True
        await super().async_request_refresh()

    async def _async_setup(self) -> None:
        """Re-render the entities every minute, and on new messages."""
        self.config_entry.async_on_unload(
            async_track_utc_time_change(self.hass, self._async_minute_tick, second=0)
        )
        self.config_entry.async_on_unload(
            self.messages.async_add_listener(self._async_messages_updated)
        )

    @callback
    def _async_minute_tick(self, now: datetime) -> None:
        """Re-render every stop from the cache: no request."""
        if self.data is None:
            return
        self.data = self._build_all(dt_util.utcnow())
        self.async_update_listeners()

    @callback
    def _async_messages_updated(self) -> None:
        """Attach the new messages to the boards."""
        self._async_minute_tick(dt_util.utcnow())

    async def _async_update_data(self) -> dict[str, StopData]:
        """Poll the quays that are due, then rebuild every stop."""
        now = dt_util.utcnow()
        poll_all, self._poll_all = self._poll_all, False
        stops = self.stops()
        refs = sorted({ref for stop in stops for ref in stop.monitoring_refs})
        for ref in list(self._quays):
            if ref not in refs:
                del self._quays[ref]
        due = [
            ref
            for ref in refs
            if poll_all
            or (next_due := self._quay(ref).next_due) is None
            or next_due <= now + _DUE_SLACK
        ]
        await self._async_poll_quays(due, stops, now)

        usable = {ref for ref in refs if self._usable_board(ref, now) is not None}
        if refs and not usable:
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
        await self._async_update_line_info(self.seen_lines | self.message_lines(), now)
        self._schedule_next(refs, now)
        return self._build_all(now)

    def _quay(self, ref: str) -> _QuayState:
        """Return the polling state of a quay, created on first use."""
        return self._quays.setdefault(ref, _QuayState())

    def _schedule_next(self, refs: list[str], now: datetime) -> None:
        """Set the refresh timer to the first quay due."""
        dues = [
            state.next_due
            for ref in refs
            if (state := self._quays.get(ref)) and state.next_due is not None
        ]
        wait = min((due - now for due in dues), default=self.base_interval)
        self.update_interval = min(max(wait, _MIN_REFRESH), FAR_INTERVAL)
        # What the polling plans per hour, for the daily quota projection.
        self.client.quota.plan(
            "stop_monitoring",
            len(refs) * 3600 / self.base_interval.total_seconds(),
        )

    async def _async_poll_quays(
        self, refs: list[str], stops: list[StopConfig], now: datetime
    ) -> None:
        """Poll some quays; the client spaces the requests."""
        results = await asyncio.gather(
            *(self.client.stop_monitoring(ref) for ref in refs),
            return_exceptions=True,
        )
        filters = {
            ref: set(stop.lines) for stop in stops for ref in stop.monitoring_refs
        }
        stretch = self.client.quota.stretch("stop_monitoring")
        for ref, result in zip(refs, results, strict=True):
            state = self._quay(ref)
            if isinstance(result, PrimAuthError):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from result
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                self._quay_failed(ref, state, result, now)
                continue
            if ref in self._failing_refs:
                _LOGGER.info("Departures of %s available again", ref)
                self._failing_refs.discard(ref)
            state.board = _QuayBoard(now, parse_stop_monitoring(result, now))
            state.failures = 0
            state.error = None
            state.polls += 1
            delay = self.base_interval
            if self.adaptive and state.polls > _WARMUP_POLLS:
                delay = poll_delay(
                    self._first_in(state.board, filters.get(ref, set()), now),
                    self.base_interval,
                )
            state.next_due = now + delay * stretch

    def _quay_failed(
        self, ref: str, state: _QuayState, error: Exception, now: datetime
    ) -> None:
        """Note a failed poll and when to try the quay again."""
        if not isinstance(error, PrimError):
            _LOGGER.error("Unexpected error polling %s", ref, exc_info=error)
        state.error = _describe(error)
        if isinstance(error, PrimRateLimitError):
            # The family is blocked for as long as PRIM asked; the quay
            # waits for it, and costs nothing meanwhile.
            state.next_due = self.client.quota.blocked_until(error.api) or (
                now + self.base_interval
            )
        else:
            state.failures += 1
            backoff = min(
                _QUAY_BACKOFF * 2 ** min(state.failures - 1, 10), _QUAY_BACKOFF_MAX
            )
            state.next_due = now + backoff * random.uniform(0.9, 1.1)
        if ref not in self._failing_refs:
            _LOGGER.warning("Departures of %s unavailable: %s", ref, state.error)
            self._failing_refs.add(ref)

    @staticmethod
    def _first_in(
        board: _QuayBoard, lines: set[str], now: datetime
    ) -> timedelta | None:
        """Return the time to the first departure of a quay that runs."""
        first = first_running(
            (dep for dep in board.departures if not lines or dep["line_id"] in lines),
            now,
        )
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
        self, stop: StopConfig, now: datetime
    ) -> tuple[list[dict[str, Any]], datetime | None]:
        """Merge the quays of a stop: the departures not yet gone.

        A quay that failed keeps the departures of its last good answer for
        STALE_DEPARTURES_MAX_AGE: one failed poll must not blank a board.
        last_update is the oldest answer shown.
        """
        merged: list[dict[str, Any]] = []
        fetched: list[datetime] = []
        for ref in stop.monitoring_refs:
            board = self._usable_board(ref, now)
            if board is None:
                continue
            fetched.append(board.fetched)
            merged.extend(dep for dep in board.departures if not is_gone(dep, now))
        if stop.lines:
            merged = [dep for dep in merged if dep["line_id"] in stop.lines]
        departures = sort_and_dedupe_departures(merged)[: stop.max_departures]
        return departures, min(fetched, default=None)

    def _build_all(self, now: datetime) -> dict[str, StopData]:
        """Build what every stop publishes, from the caches only."""
        return {
            stop.subentry_id: self._build_stop_data(stop, now) for stop in self.stops()
        }

    def _build_stop_data(self, stop: StopConfig, now: datetime) -> StopData:
        """Attach line data, messages and statuses to the board of a stop."""
        departures, last_update = self._stop_departures(stop, now)
        stop_errors = [
            f"{ref}: {state.error}"
            for ref in stop.monitoring_refs
            if (state := self._quays.get(ref)) and state.error
        ]
        departures = [
            {
                **dep,
                **self._line_attributes(dep["line_id"]),
                "running": is_running(dep),
            }
            for dep in departures
        ]
        line_ids = set(stop.watched_lines) | {
            dep["line_id"] for dep in departures if dep["line_id"]
        }
        messages, message_errors = self._stop_messages(stop, line_ids, now)
        stop_errors.extend(message_errors)
        lines = sorted(
            (
                {
                    "line_id": line_id,
                    **self._line_attributes(line_id),
                    "traffic_status": traffic_status(
                        [msg for msg in messages if line_id in msg["lines"]]
                    ),
                }
                for line_id in line_ids
            ),
            key=lambda line: str(line["line_label"]),
        )
        dues = [
            due
            for ref in stop.monitoring_refs
            if (due := self.next_due(ref)) is not None
        ]
        return StopData(
            departures=departures,
            messages=messages,
            lines=lines,
            last_update=last_update,
            errors=stop_errors,
            traffic_status=traffic_status(messages),
            next_poll=min(dues, default=None) if self.polling else None,
        )

    def _stop_messages(
        self, stop: StopConfig, line_ids: set[str], now: datetime
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Return the current messages of a stop's lines, and the errors."""
        state = self.messages.data or MessagesState()
        errors: list[str] = []
        if state.feed_error:
            errors.append(state.feed_error)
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
        self.client = client
        self.feed = feed
        self._lines = lines
        self._by_line: dict[str, list[dict[str, Any]]] = {}
        self._attempt: dict[str, datetime] = {}
        self._errors: dict[str, str] = {}

    async def _async_update_data(self) -> MessagesState:
        """Read the shared feed; fall back on Navitia when it is long gone.

        Messages are secondary: nothing here fails the entry, a rejected key
        included (PRIM can refuse one API alone).
        """
        now = dt_util.utcnow()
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

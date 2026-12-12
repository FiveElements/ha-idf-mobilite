"""Coordinator polling departures and traffic messages for every stop."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    OpenDataClient,
    PrimAuthError,
    PrimClient,
    PrimError,
    PrimNotFoundError,
    PrimRateLimitError,
)
from .const import (
    CONF_COMMUNE,
    CONF_LINES,
    CONF_MAX_DEPARTURES,
    CONF_MESSAGE_INTERVAL,
    CONF_MONITORING_REFS,
    CONF_SCAN_INTERVAL,
    CONF_STOP_LINES,
    CONF_STOP_NAME,
    DEFAULT_MAX_DEPARTURES,
    DEFAULT_MESSAGE_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SUBENTRY_STOP,
)
from .parser import (
    parse_datetime,
    parse_general_messages,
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
# PRIM answered 429: skip the polls of this window instead of hammering the
# quota that is already exhausted.
RATE_LIMIT_PAUSE = timedelta(minutes=2)
# PRIM throttles bursts; a handful of stops at once is plenty.
_MAX_CONCURRENT_REQUESTS = 4
_DEFAULT_COLOR = "#6E6E6E"
_DEFAULT_TEXT_COLOR = "#FFFFFF"

type IdfMobiliteConfigEntry = ConfigEntry[IdfMobiliteCoordinator]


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


@dataclass(slots=True)
class _QuayBoard:
    """The departures of one quay at its last good answer."""

    fetched: datetime
    departures: list[dict[str, Any]]


class IdfMobiliteCoordinator(DataUpdateCoordinator[dict[str, StopData]]):
    """Poll PRIM for every stop of a config entry."""

    config_entry: IdfMobiliteConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IdfMobiliteConfigEntry,
        client: PrimClient,
        opendata: OpenDataClient,
    ) -> None:
        """Create the coordinator with the entry's polling options."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )
        self.client = client
        self.opendata = opendata
        self.line_info: dict[str, dict[str, Any]] = {}
        self._line_info_fetched: datetime | None = None
        self._line_info_retry_at: datetime | None = None
        # Lines the reference data does not know: asked once per daily refresh.
        self._line_info_absent: set[str] = set()
        self._boards: dict[str, _QuayBoard] = {}
        self._failing_refs: set[str] = set()
        self._paused_until: datetime | None = None
        self._messages: dict[str, list[dict[str, Any]]] = {}
        self._messages_attempt: dict[str, datetime] = {}
        self._message_errors: dict[str, str] = {}
        self._message_interval = timedelta(
            seconds=entry.options.get(CONF_MESSAGE_INTERVAL, DEFAULT_MESSAGE_INTERVAL)
        )
        self._semaphore = asyncio.Semaphore(_MAX_CONCURRENT_REQUESTS)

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

    async def _limited[T](self, awaitable: Awaitable[T]) -> T:
        """Await under the concurrency limit."""
        async with self._semaphore:
            return await awaitable

    def _paused(self, now: datetime) -> bool:
        """Return True while PRIM's quota is left alone after a 429."""
        return self._paused_until is not None and now < self._paused_until

    def _pause(self, now: datetime) -> None:
        """Skip the polls of the next few minutes after a 429."""
        if not self._paused(now):
            _LOGGER.warning(
                "PRIM quota exhausted (HTTP 429): polling paused for %s",
                RATE_LIMIT_PAUSE,
            )
        self._paused_until = now + RATE_LIMIT_PAUSE

    async def _async_update_data(self) -> dict[str, StopData]:
        """Fetch departures, then line data and messages when due."""
        now = dt_util.utcnow()
        stops = self.stops()
        refs = sorted({ref for stop in stops for ref in stop.monitoring_refs})
        paused = self._paused(now)

        errors = await self._async_poll_quays(refs, now, paused)
        usable = {ref for ref in refs if self._usable_board(ref, now) is not None}
        if refs and not usable:
            # Nothing to show: no answer, and no recent one to fall back on.
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": next(iter(errors.values()))},
            )

        boards = {stop.subentry_id: self._stop_departures(stop, now) for stop in stops}
        message_lines: set[str] = set()
        seen_lines: set[str] = set()
        for stop in stops:
            seen = {
                dep["line_id"] for dep in boards[stop.subentry_id][0] if dep["line_id"]
            }
            seen_lines |= seen
            # A stop entered by id has no line list: follow what it serves.
            message_lines |= set(stop.lines) or set(stop.stop_lines) | seen
        if not self._paused(now):
            await self._async_update_line_info(
                seen_lines
                | message_lines
                | {line for stop in stops for line in stop.watched_lines},
                now,
            )
            await self._async_update_messages(message_lines, now)

        return {
            stop.subentry_id: self._build_stop_data(
                stop, *boards[stop.subentry_id], errors, now
            )
            for stop in stops
        }

    async def _async_poll_quays(
        self, refs: list[str], now: datetime, paused: bool
    ) -> dict[str, str]:
        """Poll every quay; return the error of each one that failed."""
        errors: dict[str, str] = {}
        if paused:
            return dict.fromkeys(refs, "stop-monitoring: HTTP 429 (pause)")
        results = await asyncio.gather(
            *(self._limited(self.client.stop_monitoring(ref)) for ref in refs),
            return_exceptions=True,
        )
        for ref, result in zip(refs, results, strict=True):
            if isinstance(result, PrimAuthError):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from result
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                if isinstance(result, PrimRateLimitError):
                    self._pause(now)
                if not isinstance(result, PrimError):
                    _LOGGER.error("Unexpected error polling %s", ref, exc_info=result)
                errors[ref] = _describe(result)
                if ref not in self._failing_refs:
                    _LOGGER.warning(
                        "Departures of %s unavailable: %s", ref, errors[ref]
                    )
                    self._failing_refs.add(ref)
                continue
            if ref in self._failing_refs:
                _LOGGER.info("Departures of %s available again", ref)
                self._failing_refs.discard(ref)
            self._boards[ref] = _QuayBoard(now, parse_stop_monitoring(result, now))
        return errors

    def _usable_board(self, ref: str, now: datetime) -> _QuayBoard | None:
        """Return the last board of a quay, unless it is too old to show."""
        board = self._boards.get(ref)
        if board is None or now - board.fetched > STALE_DEPARTURES_MAX_AGE:
            return None
        return board

    def _stop_departures(
        self, stop: StopConfig, now: datetime
    ) -> tuple[list[dict[str, Any]], datetime | None]:
        """Merge the quays of a stop: fresh answers, else recent ones.

        A quay that failed this poll keeps the departures of its last good
        answer that are still ahead, for STALE_DEPARTURES_MAX_AGE: one failed
        poll must not blank a board. last_update is the oldest answer shown.
        """
        merged: list[dict[str, Any]] = []
        fetched: list[datetime] = []
        for ref in stop.monitoring_refs:
            board = self._usable_board(ref, now)
            if board is None:
                continue
            fetched.append(board.fetched)
            merged.extend(
                dep
                for dep in board.departures
                if board.fetched == now
                or (parse_datetime(dep["expected"]) or now) >= now
            )
        if stop.lines:
            merged = [dep for dep in merged if dep["line_id"] in stop.lines]
        departures = sort_and_dedupe_departures(merged)[: stop.max_departures]
        return departures, min(fetched, default=None)

    def _build_stop_data(
        self,
        stop: StopConfig,
        departures: list[dict[str, Any]],
        last_update: datetime | None,
        errors: dict[str, str],
        now: datetime,
    ) -> StopData:
        """Attach line data and messages to the departures of a stop."""
        stop_errors = [
            f"{ref}: {errors[ref]}" for ref in stop.monitoring_refs if ref in errors
        ]
        departures = [
            {**dep, **self._line_attributes(dep["line_id"])} for dep in departures
        ]
        line_ids = set(stop.watched_lines) | {
            dep["line_id"] for dep in departures if dep["line_id"]
        }
        seen: set[str] = set()
        messages: list[dict[str, Any]] = []
        for line_id in sorted(line_ids):
            if line_id in self._message_errors:
                stop_errors.append(f"{line_id}: {self._message_errors[line_id]}")
            for message in self._messages.get(line_id, []):
                # The cache outlives a failed refresh: drop what has expired.
                valid_until = parse_datetime(message["valid_until"])
                if message["id"] in seen or (valid_until and valid_until < now):
                    continue
                seen.add(message["id"])
                messages.append(
                    {
                        **message,
                        "line_names": [
                            self.line_label(lid) for lid in message["lines"]
                        ],
                    }
                )
        messages.sort(key=lambda msg: msg["severity"] != "perturbation")

        lines = sorted(
            (
                {"line_id": line_id, **self._line_attributes(line_id)}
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
        )

    def _line_attributes(self, line_id: str | None) -> dict[str, Any]:
        """Return the display data of a line (name, mode, colours)."""
        return line_attributes(self.line_info.get(line_id or "", {}), line_id)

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

    async def _async_update_messages(self, line_ids: set[str], now: datetime) -> None:
        """Refresh the traffic messages of each line that is due.

        Each line keeps its own last attempt: a line that keeps failing, or
        a line that just appeared, does not make every other line refetch.
        """
        due = sorted(
            line_id
            for line_id in line_ids
            if line_id not in self._messages_attempt
            or now - self._messages_attempt[line_id] >= self._message_interval
        )
        if not due:
            return
        results = await asyncio.gather(
            *(self._limited(self._async_fetch_line_messages(i, now)) for i in due),
            return_exceptions=True,
        )
        for line_id, result in zip(due, results, strict=True):
            self._messages_attempt[line_id] = now
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                if isinstance(result, PrimRateLimitError):
                    self._pause(now)
                # Messages are secondary, a rejected key included (PRIM can
                # refuse general-message alone): keep the previous ones.
                _LOGGER.debug(
                    "Traffic messages for %s unavailable: %s", line_id, result
                )
                self._message_errors[line_id] = _describe(result)
                continue
            self._message_errors.pop(line_id, None)
            self._messages[line_id] = result

    async def _async_fetch_line_messages(
        self, line_id: str, now: datetime
    ) -> list[dict[str, Any]]:
        """Return SIRI messages, falling back to Navitia on a 404.

        PRIM has answered 404 to general-message for valid lines while
        Navitia still served the same disruptions, so a 404 is not "no
        message" until the fallback agrees.
        """
        try:
            payload = await self.client.general_message(line_id)
        except PrimNotFoundError:
            pass
        else:
            return parse_general_messages(payload, now, line_id)
        try:
            return parse_navitia_line_reports(
                await self.client.line_reports(line_id), now, line_id
            )
        except PrimNotFoundError:
            return []

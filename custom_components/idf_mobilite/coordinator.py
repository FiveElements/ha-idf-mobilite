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

from .api import OpenDataClient, PrimAuthError, PrimClient, PrimError, PrimNotFoundError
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
    parse_general_messages,
    parse_navitia_line_reports,
    parse_stop_monitoring,
    sort_and_dedupe_departures,
)

_LOGGER = logging.getLogger(__name__)

_KNOWN_MODES = frozenset({"rail", "metro", "tram", "bus", "funicular", "cableway"})
_LINE_INFO_TTL = timedelta(hours=24)
# PRIM throttles bursts; a handful of stops at once is plenty.
_MAX_CONCURRENT_REQUESTS = 4
_DEFAULT_COLOR = "#6E6E6E"
_DEFAULT_TEXT_COLOR = "#FFFFFF"

type IdfMobiliteConfigEntry = ConfigEntry[IdfMobiliteCoordinator]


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
        self._messages: dict[str, list[dict[str, Any]]] = {}
        self._messages_fetched: datetime | None = None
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

    async def _limited[T](self, awaitable: Awaitable[T]) -> T:
        """Await under the concurrency limit."""
        async with self._semaphore:
            return await awaitable

    async def _async_update_data(self) -> dict[str, StopData]:
        """Fetch departures, then line data and messages when due."""
        now = dt_util.utcnow()
        stops = self.stops()
        refs = sorted({ref for stop in stops for ref in stop.monitoring_refs})

        results = await asyncio.gather(
            *(self._limited(self.client.stop_monitoring(ref)) for ref in refs),
            return_exceptions=True,
        )
        by_ref: dict[str, list[dict[str, Any]]] = {}
        errors: dict[str, str] = {}
        for ref, result in zip(refs, results, strict=True):
            if isinstance(result, PrimAuthError):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from result
            if isinstance(result, BaseException):
                errors[ref] = str(result)
                continue
            by_ref[ref] = parse_stop_monitoring(result, now)

        if refs and not by_ref:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": next(iter(errors.values()))},
            )

        watched = {line for stop in stops for line in stop.watched_lines}
        seen_lines = {
            dep["line_id"] for deps in by_ref.values() for dep in deps if dep["line_id"]
        }
        await self._async_update_line_info(watched | seen_lines, now)
        await self._async_update_messages(watched, now)

        previous = self.data or {}
        return {
            stop.subentry_id: self._build_stop_data(
                stop, by_ref, errors, previous.get(stop.subentry_id), now
            )
            for stop in stops
        }

    def _build_stop_data(
        self,
        stop: StopConfig,
        by_ref: dict[str, list[dict[str, Any]]],
        errors: dict[str, str],
        previous: StopData | None,
        now: datetime,
    ) -> StopData:
        """Merge the quays of a stop and attach its line data and messages."""
        ok_refs = [ref for ref in stop.monitoring_refs if ref in by_ref]
        stop_errors = [errors[ref] for ref in stop.monitoring_refs if ref in errors]

        if not ok_refs and previous is not None:
            # One failed poll should not blank a departure board: keep the
            # departures of the last good poll that are still ahead.
            departures = [
                dep
                for dep in previous.departures
                if (dt_util.parse_datetime(dep["expected"]) or now) >= now
            ]
            last_update = previous.last_update
        else:
            merged = [dep for ref in ok_refs for dep in by_ref[ref]]
            if stop.lines:
                merged = [dep for dep in merged if dep["line_id"] in stop.lines]
            departures = [
                {**dep, **self._line_attributes(dep["line_id"])}
                for dep in sort_and_dedupe_departures(merged)[: stop.max_departures]
            ]
            last_update = now

        line_ids = set(stop.watched_lines) | {
            dep["line_id"] for dep in departures if dep["line_id"]
        }
        seen: set[str] = set()
        messages: list[dict[str, Any]] = []
        for line_id in sorted(line_ids):
            for message in self._messages.get(line_id, []):
                if message["id"] in seen:
                    continue
                seen.add(message["id"])
                messages.append(
                    {
                        **message,
                        "line_names": [
                            self._line_attributes(lid)["line_label"]
                            for lid in message["lines"]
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
        info = self.line_info.get(line_id or "", {})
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

    async def _async_update_line_info(self, line_ids: set[str], now: datetime) -> None:
        """Fetch missing line data, and refresh all of it once a day."""
        missing = line_ids - self.line_info.keys()
        expired = (
            self._line_info_fetched is None
            or now - self._line_info_fetched > _LINE_INFO_TTL
        )
        if not missing and not expired:
            return
        try:
            self.line_info.update(
                await self.opendata.lines_info(sorted(line_ids if expired else missing))
            )
        except PrimError as err:
            # Colours are cosmetic: departures still show with grey badges.
            _LOGGER.debug("Line reference data unavailable: %s", err)
            return
        self._line_info_fetched = now

    async def _async_update_messages(self, line_ids: set[str], now: datetime) -> None:
        """Refresh traffic messages when due or when a line is new."""
        if not line_ids:
            return
        due = (
            self._messages_fetched is None
            or now - self._messages_fetched >= self._message_interval
            or bool(line_ids - self._messages.keys())
        )
        if not due:
            return

        ids = sorted(line_ids)
        results = await asyncio.gather(
            *(self._limited(self._async_fetch_line_messages(i, now)) for i in ids),
            return_exceptions=True,
        )
        for line_id, result in zip(ids, results, strict=True):
            if isinstance(result, PrimAuthError):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from result
            if isinstance(result, BaseException):
                # Messages are secondary: keep the previous ones for this line.
                _LOGGER.debug(
                    "Traffic messages for %s unavailable: %s", line_id, result
                )
                continue
            self._messages[line_id] = result
        self._messages_fetched = now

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
            messages = parse_general_messages(payload, now)
            for message in messages:
                if not message["lines"]:
                    message["lines"] = [line_id]
            return messages
        try:
            return parse_navitia_line_reports(
                await self.client.line_reports(line_id), now, line_id
            )
        except PrimNotFoundError:
            return []

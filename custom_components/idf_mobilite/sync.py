"""Situational sync: PRIM is asked only while the user needs it.

One controller per entry (per API key: the quota, the traffic feed and the
promise of "no request" only make sense there). Three modes:

- off: no request at all, PRIM or open data, traffic feed included, not
  even at a restart or a reload; the boards drain from the cache and the
  events are frozen;
- on: the smart collection (collector.py), as before this existed;
- timed: every stop switched on is hot until a time, then off on its own.

The state lives in its own store, not in the entry's options: changing an
option reloads the entry, and a reload must neither turn the sync on nor
cost a request. The stop switches stay an exclusion per stop: a stop is
polled when the sync is on and its switch is on.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
import os
from typing import Any, Final

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    ACTIVATE_MAX_MINUTES,
    DEFAULT_SYNC_DURATION,
    DOMAIN,
    SYNC_DURATION_MAX,
    SYNC_DURATION_MIN,
    SYNC_MODES,
    SYNC_OFF,
    SYNC_ON,
    SYNC_TIMED,
)
from .coordinator import IdfMobiliteConfigEntry, IdfMobiliteRuntime

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION: Final = 1


def sync_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the store of an entry's sync (also used by the repair flow)."""
    return Store(hass, _STORE_VERSION, f"{DOMAIN}.{entry_id}.sync")


def _duration(value: Any) -> int:
    """Return a stored duration within bounds, the default when unusable."""
    if not isinstance(value, int) or isinstance(value, bool):
        return DEFAULT_SYNC_DURATION
    return min(max(value, SYNC_DURATION_MIN), SYNC_DURATION_MAX)


def _until(value: Any) -> datetime | None:
    """Parse a stored end, None when unusable.

    Unusable: no offset, or further than any activation can reach (a store
    edited by hand must not keep the sync on until 9999).
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    until = dt_util.as_utc(parsed)
    if until > dt_util.utcnow() + timedelta(minutes=ACTIVATE_MAX_MINUTES):
        return None
    return until


class SyncController:
    """The situational sync of one entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IdfMobiliteConfigEntry,
        runtime: IdfMobiliteRuntime,
    ) -> None:
        """Start on: an entry that never chose keeps polling as before."""
        self.hass = hass
        self.entry = entry
        self.runtime = runtime
        self._store = sync_store(hass, entry.entry_id)
        self.mode: str = SYNC_ON
        self.until: datetime | None = None
        self.duration: int = DEFAULT_SYNC_DURATION
        self._unsub_timer: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[], None]] = []

    @property
    def active(self) -> bool:
        """Return True unless the sync is off."""
        return self.mode != SYNC_OFF

    async def async_load(self) -> None:
        """Read the stored state; before the first refresh.

        No store at all: "on", as before this existed. A store present but
        unreadable (corrupt, from a newer version, a mode it does not know):
        "off", since it may well have said off and "off" costs nothing. An
        end already past (the sync ran out while Home Assistant was down) or
        unusable: "off" too. None of them sends a request here.
        """
        exists = await self.hass.async_add_executor_job(
            os.path.exists, self._store.path
        )
        try:
            data = await self._store.async_load()
        except HomeAssistantError:
            data = None
            exists = True
        if isinstance(data, dict) and data.get("mode") in SYNC_MODES:
            self.mode = data["mode"]
            self.until = _until(data.get("until")) if self.mode == SYNC_TIMED else None
            self.duration = _duration(data.get("duration"))
        elif data is not None or exists:
            # Never the content: it may be anything.
            _LOGGER.warning("Sync state unreadable: the sync starts off")
            self.mode = SYNC_OFF
            self.duration = _duration(
                data.get("duration") if isinstance(data, dict) else None
            )
        if self.mode == SYNC_TIMED and (
            self.until is None or self.until <= dt_util.utcnow()
        ):
            self.mode, self.until = SYNC_OFF, None
            await self._async_save()
        self.entry.async_on_unload(self._cancel_timer)
        self._arm_timer()
        self._apply()

    @callback
    def add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call back on every change of the sync; return the removal."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    async def async_set(
        self, mode: str, until: datetime | None = None, *, extend: bool = True
    ) -> None:
        """Change the sync, saved at once (an end must survive a crash).

        extend: a timed sync never shortens a later end and never turns
        "on" into "timed" (an automation calling activate for 90 min must
        not cut short what the user asked for). extend=False replaces.
        """
        if mode not in SYNC_MODES:
            raise ValueError(mode)
        if mode == SYNC_TIMED:
            if until is None or until <= dt_util.utcnow():
                raise ValueError(until)
            until = dt_util.as_utc(until)
            if extend and self.mode == SYNC_ON:
                return
            if (
                extend
                and self.mode == SYNC_TIMED
                and self.until
                and self.until >= until
            ):
                return
        else:
            until = None
        if mode == self.mode and until == self.until:
            return
        was_active = self.active
        try:
            # Saved first: a write that fails leaves the state as it was,
            # never "timed" without the timer that ends it.
            await self._async_save(mode, until)
            self.mode, self.until = mode, until
        finally:
            self._arm_timer()
            self._apply()
        _LOGGER.info(
            "PRIM sync %s%s",
            mode,
            f" until {until.isoformat(timespec='minutes')}" if until else "",
        )
        departures = self.runtime.departures
        if self.active and not was_active:
            self.runtime.feed.set_active(self.entry.entry_id, True)
            # Before the messages are asked for: the events wait for data
            # fetched after this instant, whenever the debouncer runs.
            departures.events_resume(dt_util.utcnow())
            await self.runtime.messages.async_resume()
            await departures.async_sync_resumed()
        elif self.active:
            # on <-> timed: the levels change, the next poll may come sooner.
            await departures.async_replan()
        # The boards carry sync_mode and sync_until: re-render them now from
        # the cache (no request), or the cards show the old mode until the
        # minute tick, the replan doing nothing in passive mode.
        departures.async_rerender()
        self._notify()

    async def async_set_duration(self, minutes: int) -> None:
        """Change the duration of the button and of the select's timed."""
        self.duration = _duration(int(minutes))
        await self._async_save()
        self._notify()

    def timed_until(self, minutes: int | None = None) -> datetime:
        """Return the end of a timed sync started now."""
        return dt_util.utcnow() + timedelta(minutes=minutes or self.duration)

    def _apply(self) -> None:
        """Push the state to the coordinators and the feed: no request."""
        runtime = self.runtime
        runtime.departures.apply_sync(self.mode, self.until)
        if not self.active:
            runtime.feed.set_active(self.entry.entry_id, False)

    async def _async_save(
        self, mode: str | None = None, until: datetime | None = None
    ) -> None:
        """Write the state now: the current one, or the one about to be."""
        if mode is None:
            mode, until = self.mode, self.until
        await self._store.async_save(
            {
                "mode": mode,
                "until": until.isoformat() if until else None,
                "duration": self.duration,
            }
        )

    @callback
    def _cancel_timer(self) -> None:
        """Drop the end timer (unload, or a new state)."""
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def _arm_timer(self) -> None:
        """Turn the sync off at the end of a timed sync."""
        self._cancel_timer()
        if self.mode == SYNC_TIMED and self.until is not None:
            self._unsub_timer = async_track_point_in_utc_time(
                self.hass, self._async_timer_fired, self.until
            )

    @callback
    def _async_timer_fired(self, now: datetime) -> None:
        """End of a timed sync: off."""
        self._unsub_timer = None
        self.entry.async_create_background_task(
            self.hass, self.async_set(SYNC_OFF), f"{DOMAIN} sync end"
        )

    @callback
    def _notify(self) -> None:
        """Tell the entities."""
        for listener in list(self._listeners):
            listener()

    def diagnostics(self) -> dict[str, Any]:
        """Return the state of the sync, for diagnostics."""
        return {
            "mode": self.mode,
            "until": self.until.isoformat() if self.until else None,
            "duration": self.duration,
            "timer_pending": self._unsub_timer is not None,
        }

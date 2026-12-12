"""The network-wide traffic feed, one for the whole Home Assistant instance.

PRIM's disruptions_bulk answers with every current disruption of the
network in one request (about 1 MB, 185 kB compressed): cheaper in quota
than one request per line, and the same whatever the number of stops,
lines or API keys. Every entry registers here; the feed downloads it once
per interval with the key of the first entry that PRIM accepts, decodes
it in an executor, and hands the same index to every entry.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from .api import PrimAuthError, PrimClient, PrimError, PrimRateLimitError
from .const import DOMAIN
from .parser import BulkIndex, parse_disruptions_bulk_bytes

_LOGGER = logging.getLogger(__name__)

DATA_FEED: HassKey[DisruptionFeed] = HassKey(f"{DOMAIN}_disruption_feed")

# Older than this, the feed is not shown, and the lines fall back on
# Navitia, one request each.
BULK_MAX_AGE: Final = timedelta(minutes=30)
# After a failure other than a quota refusal.
BULK_RETRY: Final = timedelta(minutes=2)
# Below this share of its daily quota left, the feed is fetched four times
# less often.
BULK_DAILY_FLOOR: Final = 0.05
# A key PRIM refuses the feed to is not asked again before this.
BULK_REFUSED_FOR: Final = timedelta(hours=24)
_API: Final = "disruptions_bulk"


@dataclass(slots=True)
class BulkSnapshot:
    """The feed as last downloaded."""

    index: BulkIndex
    fetched: datetime
    size: int


@dataclass(slots=True)
class _Member:
    """An entry sharing the feed."""

    client: PrimClient
    # None: the entry has no stop polled, it does not ask for the feed.
    interval: timedelta | None
    refused_until: datetime | None = None
    # False while the entry's sync is off: its key downloads nothing, not
    # even for another entry.
    active: bool = True


class DisruptionFeed:
    """Download the network-wide traffic feed once for every entry."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Start empty: entries register on setup."""
        self.hass = hass
        self._members: dict[str, _Member] = {}
        self._lock = asyncio.Lock()
        self._snapshot: BulkSnapshot | None = None
        self._retry_at: datetime | None = None
        self._failing_since: datetime | None = None
        self._last_error: str | None = None
        self._last_attempt: datetime | None = None

    def register(self, entry_id: str, client: PrimClient, interval: timedelta) -> None:
        """Share the feed with an entry, polled at its message interval."""
        self._members[entry_id] = _Member(client, interval)

    def set_interval(self, entry_id: str, interval: timedelta | None) -> None:
        """Follow the message interval of an entry (smart collection)."""
        member = self._members.get(entry_id)
        if member is not None:
            member.interval = interval

    def set_active(self, entry_id: str, active: bool) -> None:
        """Lend an entry's key to the feed or not (situational sync)."""
        member = self._members.get(entry_id)
        if member is not None:
            member.active = active

    def unregister(self, entry_id: str) -> bool:
        """Stop sharing with an entry; return True when none is left."""
        self._members.pop(entry_id, None)
        return not self._members

    @property
    def last_error(self) -> str | None:
        """Return why the last download failed, None after a success."""
        return self._last_error

    @property
    def snapshot(self) -> BulkSnapshot | None:
        """Return the last download, however old."""
        return self._snapshot

    def _usable(self, now: datetime) -> list[_Member]:
        """Return the active members whose key is not refused the feed."""
        return [
            member
            for member in self._members.values()
            if member.active
            and (member.refused_until is None or member.refused_until <= now)
        ]

    def interval(self, now: datetime) -> timedelta:
        """Return how often the feed is downloaded now."""
        intervals = [
            member.interval
            for member in self._members.values()
            if member.interval is not None and member.active
        ]
        if not intervals:
            return BULK_MAX_AGE
        interval = min(intervals)
        usable = self._usable(now)
        snap = usable[0].client.quota.snapshot(_API) if usable else None
        if (
            snap is not None
            and snap.limit_day
            and snap.remaining_day is not None
            and snap.remaining_day / snap.limit_day < BULK_DAILY_FLOOR
        ):
            return interval * 4
        return interval

    def _due(self, now: datetime) -> bool:
        """Return True when the feed should be downloaded again."""
        if self._retry_at is not None and now < self._retry_at:
            return False
        if self._snapshot is None or self._retry_at is not None:
            return True
        return now - self._snapshot.fetched >= self.interval(now)

    def fresh(self, now: datetime) -> BulkSnapshot | None:
        """Return the last download unless it is older than BULK_MAX_AGE."""
        if self._snapshot is None or now - self._snapshot.fetched > BULK_MAX_AGE:
            return None
        return self._snapshot

    def fallback_needed(self, now: datetime) -> bool:
        """Return True when the lines should fall back on Navitia.

        Only after BULK_MAX_AGE without the feed, or when every key is
        refused it: right after a restart, a feed that is merely late must
        not send one Navitia request per line in a burst.
        """
        if self.fresh(now) is not None or not any(
            member.active for member in self._members.values()
        ):
            return False
        if not self._usable(now):
            return True
        since = (
            self._snapshot.fetched
            if self._snapshot is not None
            else self._failing_since
        )
        return since is not None and now - since > BULK_MAX_AGE

    async def async_snapshot(self, now: datetime) -> BulkSnapshot | None:
        """Return a recent feed, downloading it when due.

        Single flight: an entry arriving during a download waits for it and
        gets the same snapshot.
        """
        async with self._lock:
            if self._due(now):
                await self._async_download(now)
            return self.fresh(now)

    def _failed(self, now: datetime, error: str, retry_at: datetime) -> None:
        """Note a failed download."""
        if self._last_error is None:
            _LOGGER.warning("Network traffic feed unavailable: %s", error)
        self._last_error = error
        self._retry_at = retry_at
        if self._failing_since is None:
            self._failing_since = now

    async def _async_download(self, now: datetime) -> None:
        """Download and index the feed with the first key accepted."""
        self._last_attempt = now
        for member in self._usable(now):
            try:
                body = await member.client.disruptions_bulk()
            except PrimAuthError as err:
                # The feed never starts a reauthentication: PRIM can refuse
                # one API alone, and messages are secondary.
                member.refused_until = now + BULK_REFUSED_FOR
                self._failed(now, str(err), now + BULK_RETRY)
                continue
            except PrimRateLimitError as err:
                until = member.client.quota.blocked_until(_API)
                self._failed(now, str(err), until or now + BULK_RETRY)
                return
            except PrimError as err:
                self._failed(now, str(err), now + BULK_RETRY)
                return
            # About 1 MB of JSON: never decoded in the event loop.
            index = await self.hass.async_add_executor_job(
                parse_disruptions_bulk_bytes, body
            )
            if self._last_error is not None:
                _LOGGER.info("Network traffic feed available again")
            self._snapshot = BulkSnapshot(index=index, fetched=now, size=len(body))
            self._last_error = None
            self._retry_at = None
            self._failing_since = None
            _LOGGER.debug(
                "Network traffic feed: %s bytes, %s disruptions",
                len(body),
                len(index.disruptions),
            )
            return
        if self._members:
            self._retry_at = now + BULK_RETRY

    def diagnostics(self) -> dict[str, Any]:
        """Return the state of the feed, for diagnostics: no key."""
        snap = self._snapshot
        now = self._last_attempt
        return {
            "entries": len(self._members),
            "active_entries": sum(1 for m in self._members.values() if m.active),
            "refused_entries": sum(
                1
                for member in self._members.values()
                if member.refused_until is not None
                and (now is None or member.refused_until > now)
            ),
            "last_attempt": now.isoformat() if now else None,
            "last_fetch": snap.fetched.isoformat() if snap else None,
            "last_updated_date": snap.index.last_updated.isoformat()
            if snap and snap.index.last_updated
            else None,
            "size": snap.size if snap else None,
            "disruptions": len(snap.index.disruptions) if snap else None,
            "lines": len(snap.index.by_line) if snap else None,
            "last_error": self._last_error,
            "retry_at": self._retry_at.isoformat() if self._retry_at else None,
        }

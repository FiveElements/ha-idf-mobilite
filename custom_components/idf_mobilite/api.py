"""HTTP clients: the PRIM API (key required) and IDFM open data (no key).

No Home Assistant import: the session is injected, so the fuzz harness and
the tests can load this module on its own.

PRIM meters each API family on its own (per day and per second) and says so
in the x-ratelimit-* headers of every answer, 404 and 429 included. The
QuotaTracker reads those headers, spaces the requests of each family with a
token bucket, and blocks a family that answered 429 without touching the
others: a burst on Navitia must never stop the departures.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import logging
import re
import time
from typing import Any, Final, Literal, cast

import aiohttp

from .const import OPENDATA_BASE_URL, PRIM_BASE_URL
from .parser import line_ref
from .walk import Coords, coords_from_row

_LOGGER = logging.getLogger(__name__)

_TIMEOUT = aiohttp.ClientTimeout(total=20)
# The network-wide traffic feed weighs about 1 MB uncompressed.
_BULK_TIMEOUT = aiohttp.ClientTimeout(total=45)
# Far above the measured size: the limit only protects memory from an
# aberrant answer.
_BULK_MAX_BYTES = 16 * 1024 * 1024
_BULK_PATH: Final = "disruptions_bulk/disruptions/v2"
# The open data API refuses more than 100 rows per page.
_OPENDATA_PAGE = 100
# A where clause with too many ids exceeds the query string limit.
_LINES_PER_QUERY = 50
# One row per (stop, line) pair: a large interchange alone fills a page, so a
# search reads a few pages, but no more than a form can show.
_SEARCH_PAGES = 5
# The only stop ids a coordinates query accepts: nothing else can enter the
# ODSQL literal.
_STOP_ID_RE: Final = re.compile(r"IDFM:(?:monomodalStopPlace:)?[0-9]+")

type ApiName = Literal[
    "stop_monitoring", "general_message", "navitia", "disruptions_bulk"
]
API_NAMES: Final[tuple[ApiName, ...]] = (
    "stop_monitoring",
    "general_message",
    "navitia",
    "disruptions_bulk",
)

# Rate (requests per second), burst and concurrency of each family. PRIM
# allows 100/s, 15/s, 5/s and 5/s; the key is shared with the user's other
# tools, so the defaults stay well below.
_BUCKETS: Final[dict[ApiName, tuple[float, float, int]]] = {
    "stop_monitoring": (20.0, 10.0, 4),
    "general_message": (8.0, 4.0, 3),
    "navitia": (3.0, 2.0, 2),
    "disruptions_bulk": (1.0, 1.0, 1),
}
# The only headers ever read: answers also carry cookies and CDN ids that
# have nothing to do in an attribute or a diagnostic.
_HEADER_LIMIT_DAY: Final = "x-ratelimit-limit-day"
_HEADER_REMAINING_DAY: Final = "x-ratelimit-remaining-day"
_HEADER_LIMIT_SECOND: Final = "x-ratelimit-limit-second"
_HEADER_REMAINING_SECOND: Final = "x-ratelimit-remaining-second"
_HEADER_RESET: Final = "ratelimit-reset"
_MAX_HEADER_VALUE = 10**9
# A per-second 429 blocks its family for what the server says, within these.
_SECOND_BLOCK_MIN = 1.0
_SECOND_BLOCK_MAX = 60.0
# A daily quota exhausted: probe again after these, longest last.
DAILY_BACKOFF: Final = (
    timedelta(minutes=15),
    timedelta(minutes=30),
    timedelta(hours=1),
    timedelta(hours=2),
)
# Share of the remaining daily quota planned polling may use; the rest is
# kept for the configuration flows and manual refreshes.
_STRETCH_SHARE = 0.95
_STRETCH_MAX = 10.0
_DAY = timedelta(hours=24)


def api_for_path(path: str) -> ApiName:
    """Return the quota family of a PRIM path."""
    if path.startswith("stop-monitoring"):
        return "stop_monitoring"
    if path.startswith("general-message"):
        return "general_message"
    if path.startswith("v2/navitia/"):
        return "navitia"
    if path.startswith("disruptions_bulk/"):
        return "disruptions_bulk"
    raise ValueError(f"Unknown PRIM path: {path}")


def _utcnow() -> datetime:
    """Return the current UTC time."""
    return datetime.now(UTC)


def _header_int(headers: Mapping[str, str], name: str) -> int | None:
    """Return a header as a non-negative int, None when absent or odd."""
    value = headers.get(name)
    if not isinstance(value, str):
        return None
    try:
        number = int(value.strip())
    except ValueError:
        return None
    return number if 0 <= number <= _MAX_HEADER_VALUE else None


@dataclass(frozen=True, slots=True)
class RateLimitSnapshot:
    """The quota headers of one PRIM answer."""

    api: ApiName
    limit_day: int | None
    remaining_day: int | None
    limit_second: int | None
    remaining_second: int | None
    reset_seconds: float | None
    observed_at: datetime
    status: int

    def as_dict(self) -> dict[str, Any]:
        """Return the snapshot with an ISO time, for diagnostics."""
        data = asdict(self)
        data["observed_at"] = self.observed_at.isoformat()
        return data


def parse_ratelimit_headers(
    headers: Mapping[str, str], api: ApiName, status: int, now: datetime
) -> RateLimitSnapshot:
    """Read the quota headers of an answer, and nothing else."""
    reset = _header_int(headers, _HEADER_RESET)
    return RateLimitSnapshot(
        api=api,
        limit_day=_header_int(headers, _HEADER_LIMIT_DAY),
        remaining_day=_header_int(headers, _HEADER_REMAINING_DAY),
        limit_second=_header_int(headers, _HEADER_LIMIT_SECOND),
        remaining_second=_header_int(headers, _HEADER_REMAINING_SECOND),
        reset_seconds=float(reset) if reset is not None else None,
        observed_at=now,
        status=status,
    )


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Return the seconds a Retry-After header asks for, within a day."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    seconds: float
    if text.isdigit():
        seconds = float(text)
    else:
        try:
            when = parsedate_to_datetime(text)
        except TypeError, ValueError, IndexError:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - now).total_seconds()
    return min(max(seconds, 0.0), _DAY.total_seconds())


class PrimError(Exception):
    """A PRIM or open data request failed."""


class PrimAuthError(PrimError):
    """PRIM rejected the API key (401/403)."""


class PrimRateLimitError(PrimError):
    """PRIM refused a request for quota (429), or the family is blocked.

    daily: the daily quota of the family is exhausted, not the per-second
    one. local: the request was never sent because the family is blocked
    here, so it cost nothing.
    """

    def __init__(
        self,
        message: str,
        *,
        api: ApiName,
        retry_after: float | None = None,
        daily: bool = False,
        local: bool = False,
    ) -> None:
        """Keep what the backoff needs."""
        super().__init__(message)
        self.api = api
        self.retry_after = retry_after
        self.daily = daily
        self.local = local


class PrimNotFoundError(PrimError):
    """PRIM answered 404 for this resource."""


@dataclass(slots=True)
class TokenBucket:
    """Space requests: at most rate per second, bursts of capacity."""

    rate: float
    capacity: float
    tokens: float
    updated: float
    # Nothing before this monotonic time: the server said the second is spent.
    not_before: float = 0.0

    async def acquire(
        self,
        monotonic: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
    ) -> float:
        """Wait for a token; return the time waited.

        The time slept is credited even when the clock did not move: a test
        clock frozen by freezegun must not make the wait endless.
        """
        waited = 0.0
        now = max(monotonic(), self.updated)
        while True:
            if now < self.not_before:
                pause = self.not_before - now
            else:
                self.tokens = min(
                    self.capacity, self.tokens + (now - self.updated) * self.rate
                )
                self.updated = now
                # A hair short of a token is a token: float rounding must not
                # turn into an endless series of nanosecond sleeps.
                if self.tokens >= 1 - 1e-6:
                    self.tokens = max(self.tokens - 1, 0.0)
                    return waited
                pause = (1 - self.tokens) / self.rate
            waited += pause
            await sleep(pause)
            now = max(monotonic(), now + pause)


@dataclass(slots=True)
class _ApiState:
    """What the tracker knows of one family."""

    bucket: TokenBucket
    semaphore: asyncio.Semaphore
    default_rate: float
    snapshot: RateLimitSnapshot | None = None
    blocked_until: datetime | None = None
    daily_blocked: bool = False
    daily_strikes: int = 0
    last_reset: datetime | None = None


class QuotaTracker:
    """The PRIM quotas of one API key, per family.

    Shared by the PRIM client of an entry and its coordinators; the sensors
    and repair issues listen to it.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = _utcnow,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Start with the default rates and no knowledge of the quotas."""
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        start = monotonic()
        self._apis: dict[ApiName, _ApiState] = {
            api: _ApiState(
                bucket=TokenBucket(rate, burst, burst, start),
                semaphore=asyncio.Semaphore(concurrency),
                default_rate=rate,
            )
            for api, (rate, burst, concurrency) in _BUCKETS.items()
        }
        self._planned: dict[ApiName, float] = {}
        # Requests sent per family since the start (counters of the day).
        self._sent: dict[ApiName, int] = {}
        self._listeners: list[Callable[[], None]] = []

    def now(self) -> datetime:
        """Return the tracker's clock."""
        return self._clock()

    def snapshot(self, api: ApiName) -> RateLimitSnapshot | None:
        """Return the quota headers of the last answer of a family."""
        return self._apis[api].snapshot

    def blocked_until(self, api: ApiName) -> datetime | None:
        """Return until when a family is blocked, None when it is not."""
        until = self._apis[api].blocked_until
        return until if until is not None and until > self._clock() else None

    def daily_blocked(self, api: ApiName) -> bool:
        """Return True while the daily quota of a family is exhausted."""
        return self._apis[api].daily_blocked

    def last_reset(self, api: ApiName) -> datetime | None:
        """Return when the daily quota of a family was last seen renewed."""
        return self._apis[api].last_reset

    def used_today(self, api: ApiName) -> int | None:
        """Return the requests of the current daily window."""
        snap = self._apis[api].snapshot
        if snap is None or snap.limit_day is None or snap.remaining_day is None:
            return None
        return max(snap.limit_day - snap.remaining_day, 0)

    def rate(self, api: ApiName) -> float:
        """Return the effective request rate of a family."""
        return self._apis[api].bucket.rate

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call back on every change; return the function that unsubscribes."""
        self._listeners.append(callback)

        def remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return remove

    def _notify(self) -> None:
        """Call every listener."""
        for callback in list(self._listeners):
            callback()

    def record(self, snapshot: RateLimitSnapshot) -> None:
        """Keep the quota headers of an answer and adapt the bucket to them."""
        state = self._apis[snapshot.api]
        previous = state.snapshot
        if (
            snapshot.limit_day is None
            and snapshot.remaining_day is None
            and snapshot.limit_second is None
            and snapshot.remaining_second is None
        ):
            # No quota header (a proxy error page): nothing to learn, and the
            # last known figures stay more useful than blanks.
            snapshot = RateLimitSnapshot(
                api=snapshot.api,
                limit_day=previous.limit_day if previous else None,
                remaining_day=previous.remaining_day if previous else None,
                limit_second=previous.limit_second if previous else None,
                remaining_second=None,
                reset_seconds=None,
                observed_at=snapshot.observed_at,
                status=snapshot.status,
            )
        state.snapshot = snapshot
        if (
            previous is not None
            and previous.remaining_day is not None
            and snapshot.remaining_day is not None
            and snapshot.limit_day
            and snapshot.remaining_day - previous.remaining_day
            > snapshot.limit_day * 0.01
        ):
            # The remaining count went up: the daily window was renewed. Its
            # reset time is in no header, so it is learnt here.
            state.last_reset = snapshot.observed_at
            self._unblock_daily(snapshot.api)
        if snapshot.status != 429 and state.daily_blocked:
            self._unblock_daily(snapshot.api)
        if snapshot.limit_second:
            state.bucket.rate = min(state.default_rate, 0.8 * snapshot.limit_second)
        if snapshot.remaining_second == 0:
            state.bucket.not_before = self._monotonic() + (
                snapshot.reset_seconds or 1.0
            )
        self._notify()

    def _unblock_daily(self, api: ApiName) -> None:
        """Lift the block of an exhausted daily quota."""
        state = self._apis[api]
        if state.daily_blocked:
            _LOGGER.info("PRIM daily quota of %s available again", api)
        state.daily_blocked = False
        state.daily_strikes = 0
        state.blocked_until = None

    def block(self, api: ApiName, until: datetime, *, daily: bool) -> None:
        """Send no request of a family before a time."""
        state = self._apis[api]
        state.blocked_until = until
        if daily and not state.daily_blocked:
            _LOGGER.warning(
                "PRIM daily quota of %s exhausted: its requests wait until %s",
                api,
                until.isoformat(timespec="minutes"),
            )
        state.daily_blocked = state.daily_blocked or daily
        self._notify()

    def rate_limited(self, error: PrimRateLimitError) -> None:
        """Block the family of a 429 for as long as the server asks."""
        if error.local:
            return
        now = self._clock()
        state = self._apis[error.api]
        if error.daily:
            if state.daily_blocked and self.blocked_until(error.api) is not None:
                # The other requests in flight when the quota ran out: one
                # exhausted quota is one step, not four at once.
                return
            step = DAILY_BACKOFF[min(state.daily_strikes, len(DAILY_BACKOFF) - 1)]
            state.daily_strikes += 1
            self.block(error.api, now + step, daily=True)
            return
        seconds = min(
            max(error.retry_after or _SECOND_BLOCK_MIN, _SECOND_BLOCK_MIN),
            _SECOND_BLOCK_MAX,
        )
        _LOGGER.debug("PRIM %s rate limited for %.0f s", error.api, seconds)
        until = now + timedelta(seconds=seconds)
        current = self.blocked_until(error.api)
        self.block(error.api, max(until, current) if current else until, daily=False)

    def plan(self, api: ApiName, per_hour: float) -> None:
        """Note how many requests per hour the polling of a family plans."""
        self._planned[api] = per_hour

    def sent(self) -> dict[str, int]:
        """Return the requests sent per family since the start."""
        return {str(api): count for api, count in self._sent.items()}

    def planned_per_hour(self, api: ApiName) -> float | None:
        """Return the planned requests per hour of a family."""
        return self._planned.get(api)

    def reset_horizon(self, api: ApiName) -> datetime:
        """Return when the daily quota can be counted on again.

        Whether PRIM renews it at midnight or over a sliding day is unknown:
        until a renewal has been seen, a sliding day is assumed, which never
        counts on the quota coming back earlier than it does.
        """
        now = self._clock()
        last = self._apis[api].last_reset
        if last is not None and last + _DAY > now:
            return last + _DAY
        return now + _DAY

    def stretch(self, api: ApiName, planned_per_hour: float | None = None) -> float:
        """Return the factor polling intervals need to last the day (1 to 10)."""
        snap = self._apis[api].snapshot
        planned = (
            planned_per_hour
            if planned_per_hour is not None
            else self._planned.get(api, 0.0)
        )
        if snap is None or snap.remaining_day is None or planned <= 0:
            return 1.0
        hours = max(
            (self.reset_horizon(api) - self._clock()).total_seconds() / 3600, 1 / 60
        )
        allowed = snap.remaining_day * _STRETCH_SHARE / hours
        if allowed <= 0:
            return _STRETCH_MAX
        return min(max(planned / allowed, 1.0), _STRETCH_MAX)

    @asynccontextmanager
    async def slot(self, api: ApiName, path: str) -> AsyncIterator[None]:
        """Hold a request slot of a family: concurrency, then rate."""
        if self.blocked_until(api) is not None:
            raise PrimRateLimitError(
                f"{path}: HTTP 429 (blocked)",
                api=api,
                daily=self._apis[api].daily_blocked,
                local=True,
            )
        state = self._apis[api]
        async with state.semaphore:
            await state.bucket.acquire(self._monotonic, self._sleep)
            # Checked again: a request queued behind the one that got the
            # 429 must not go out once the family is blocked.
            if self.blocked_until(api) is not None:
                raise PrimRateLimitError(
                    f"{path}: HTTP 429 (blocked)",
                    api=api,
                    daily=state.daily_blocked,
                    local=True,
                )
            self._sent[api] = self._sent.get(api, 0) + 1
            yield

    def as_dict(self) -> dict[str, Any]:
        """Return the quota state, for diagnostics: figures only."""
        result: dict[str, Any] = {}
        for api, state in self._apis.items():
            until = self.blocked_until(api)
            result[api] = {
                "snapshot": state.snapshot.as_dict() if state.snapshot else None,
                "blocked_until": until.isoformat() if until else None,
                "daily_blocked": state.daily_blocked,
                "last_reset": state.last_reset.isoformat()
                if state.last_reset
                else None,
                "rate": state.bucket.rate,
                "planned_per_hour": self._planned.get(api),
                "stretch": self.stretch(api),
            }
        return result


class PrimClient:
    """Minimal PRIM client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        api_key: str,
        quota: QuotaTracker | None = None,
    ) -> None:
        """Keep the injected session, the key and the quota tracker."""
        self._session = session
        self._api_key = api_key
        # A flow validating a key gets a private tracker: its few requests
        # need spacing, not the entry's sensors.
        self.quota = quota or QuotaTracker()

    async def _request(
        self, path: str, params: dict[str, str] | None = None, *, raw: bool = False
    ) -> Any:
        """GET a PRIM resource: its JSON, or its bytes when raw."""
        api = api_for_path(path)
        url = f"{PRIM_BASE_URL}/{path}"
        # The key travels in a header, never in the URL, so it cannot end up
        # in an exception message or a proxy log.
        headers = {"apikey": self._api_key, "Accept": "application/json"}
        try:
            async with (
                self.quota.slot(api, path),
                self._session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=_BULK_TIMEOUT if raw else _TIMEOUT,
                    allow_redirects=False,
                ) as resp,
            ):
                now = self.quota.now()
                snapshot = parse_ratelimit_headers(resp.headers, api, resp.status, now)
                # Before any raise: a 404 or a 429 costs quota too.
                self.quota.record(snapshot)
                if resp.status in (401, 403):
                    raise PrimAuthError(f"{path}: HTTP {resp.status}")
                if resp.status == 429:
                    error = PrimRateLimitError(
                        f"{path}: HTTP 429",
                        api=api,
                        retry_after=parse_retry_after(
                            resp.headers.get("Retry-After"), now
                        )
                        or snapshot.reset_seconds,
                        daily=snapshot.remaining_day == 0,
                    )
                    self.quota.rate_limited(error)
                    raise error
                if resp.status == 404:
                    raise PrimNotFoundError(f"{path}: HTTP 404")
                if resp.status >= 300:
                    raise PrimError(f"{path}: HTTP {resp.status}")
                if raw:
                    return await _read_bounded(resp, path)
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise PrimError(f"{path}: {type(err).__name__}") from err

    async def stop_monitoring(self, monitoring_ref: str) -> dict[str, Any]:
        """Return real-time departures at a stop (SIRI Lite)."""
        data = await self._request("stop-monitoring", {"MonitoringRef": monitoring_ref})
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}

    async def general_message(self, line_id: str) -> dict[str, Any]:
        """Return traffic messages of a line (SIRI Lite).

        No longer polled (PRIM answers 404 for every line tried); kept for a
        later return of the service.
        """
        data = await self._request("general-message", {"LineRef": line_ref(line_id)})
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}

    async def line_reports(self, line_id: str) -> dict[str, Any]:
        """Return disruptions of a line (Navitia)."""
        data = await self._request(
            f"v2/navitia/line_reports/lines/line:IDFM:{line_id}/line_reports"
        )
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}

    async def disruptions_bulk(self) -> bytes:
        """Return the raw network-wide disruption feed (decoded off the loop).

        aiohttp announces gzip and decompresses: about 185 kB travel for the
        1.1 MB of JSON.
        """
        return cast(bytes, await self._request(_BULK_PATH, raw=True))


async def _read_bounded(resp: aiohttp.ClientResponse, path: str) -> bytes:
    """Read a body, refusing one larger than _BULK_MAX_BYTES."""
    if resp.content_length is not None and resp.content_length > _BULK_MAX_BYTES:
        raise PrimError(f"{path}: response too large")
    chunks: list[bytes] = []
    size = 0
    async for chunk in resp.content.iter_chunked(65536):
        size += len(chunk)
        if size > _BULK_MAX_BYTES:
            raise PrimError(f"{path}: response too large")
        chunks.append(chunk)
    return b"".join(chunks)


class OpenDataClient:
    """IDFM open data client (reference datasets, no key)."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Keep the injected session."""
        self._session = session

    async def _records(
        self, dataset: str, params: dict[str, str]
    ) -> list[dict[str, Any]]:
        """Return the rows of an open data query."""
        url = f"{OPENDATA_BASE_URL}/{dataset}/records"
        try:
            async with self._session.get(
                url, params=params, timeout=_TIMEOUT, allow_redirects=False
            ) as resp:
                if resp.status >= 300:
                    raise PrimError(f"open data {dataset}: HTTP {resp.status}")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise PrimError(f"open data {dataset}: {type(err).__name__}") from err
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            return []
        return [row for row in data["results"] if isinstance(row, dict)]

    async def search_stops(self, query: str) -> list[dict[str, Any]]:
        """Search stops by name: one row per (stop, line) pair."""
        # The ODSQL string literal is double-quoted; dropping quotes and
        # backslashes keeps user input from closing it.
        cleaned = " ".join(query.replace('"', " ").replace("\\", " ").split())
        rows: list[dict[str, Any]] = []
        for page in range(_SEARCH_PAGES):
            batch = await self._records(
                "arrets-lignes",
                {
                    "where": f'search(stop_name, "{cleaned}")',
                    "limit": str(_OPENDATA_PAGE),
                    "offset": str(page * _OPENDATA_PAGE),
                    "order_by": "stop_name",
                },
            )
            rows.extend(batch)
            if len(batch) < _OPENDATA_PAGE:
                break
        return rows

    async def stop_coordinates(self, stop_ids: list[str]) -> dict[str, Coords]:
        """Return the position of stops, by open data stop id.

        Only IDFM:<digits> and IDFM:monomodalStopPlace:<digits> ids enter
        the ODSQL literal; anything else is dropped. A stop has one row per
        line: the first valid position wins.
        """
        result: dict[str, Coords] = {}
        ids = sorted({i for i in stop_ids if _STOP_ID_RE.fullmatch(i)})
        for start in range(0, len(ids), _LINES_PER_QUERY):
            quoted = ",".join(f'"{i}"' for i in ids[start : start + _LINES_PER_QUERY])
            rows = await self._records(
                "arrets-lignes",
                {
                    "where": f"stop_id in ({quoted})",
                    "select": "stop_id,stop_lat,stop_lon,pointgeo",
                    "limit": str(_OPENDATA_PAGE),
                },
            )
            for row in rows:
                stop_id = row.get("stop_id")
                if not isinstance(stop_id, str) or stop_id not in ids:
                    continue
                if stop_id not in result and (coords := coords_from_row(row)):
                    result[stop_id] = coords
        return result

    async def quays_of_zone(self, zone_id: str) -> list[dict[str, Any]]:
        """Return the quays (arrets rows) of a stop area, by its number."""
        if not (zone_id.isascii() and zone_id.isdigit()):
            return []
        return await self._records(
            "arrets",
            {
                "where": f'zdaid="{zone_id}"',
                "select": "arrid,arrname,arrtype,arrgeopoint",
                "limit": str(_OPENDATA_PAGE),
            },
        )

    async def lines_info(self, line_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Return the reference data (name, mode, colours) of lines."""
        result: dict[str, dict[str, Any]] = {}
        ids = sorted({i for i in line_ids if i.isalnum()})
        for start in range(0, len(ids), _LINES_PER_QUERY):
            quoted = ",".join(f'"{i}"' for i in ids[start : start + _LINES_PER_QUERY])
            rows = await self._records(
                "referentiel-des-lignes",
                {"where": f"id_line in ({quoted})", "limit": str(_OPENDATA_PAGE)},
            )
            for row in rows:
                if isinstance(row.get("id_line"), str):
                    result[row["id_line"]] = row
        return result

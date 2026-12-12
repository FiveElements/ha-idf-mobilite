"""Tests of the HTTP clients."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
import json
from typing import Any

import aiohttp
import pytest

from custom_components.idf_mobilite import api
from custom_components.idf_mobilite.api import (
    OpenDataClient,
    PrimAuthError,
    PrimClient,
    PrimError,
    PrimNotFoundError,
    PrimRateLimitError,
    QuotaTracker,
    TokenBucket,
    api_for_path,
    parse_ratelimit_headers,
    parse_retry_after,
)

from .conftest import API_KEY, FakeServers, FakeSession


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, PrimAuthError),
        (403, PrimAuthError),
        (429, PrimRateLimitError),
        (404, PrimNotFoundError),
        (500, PrimError),
        (302, PrimError),
    ],
)
async def test_prim_status_mapping(status: int, error: type[Exception]) -> None:
    servers = FakeServers()
    servers.set("stop-monitoring", (status, {}))
    client = PrimClient(FakeSession(servers), API_KEY)  # type: ignore[arg-type]
    with pytest.raises(error):
        await client.stop_monitoring("STIF:StopPoint:Q:1:")


@pytest.mark.parametrize(
    "exc", [aiohttp.ClientConnectionError("refused"), TimeoutError()]
)
async def test_prim_transport_errors(exc: Exception) -> None:
    servers = FakeServers()
    servers.set("general-message", exc)
    client = PrimClient(FakeSession(servers), API_KEY)  # type: ignore[arg-type]
    with pytest.raises(PrimError) as info:
        await client.general_message("C09001")
    # The message never carries the key or the URL.
    assert API_KEY not in str(info.value)


async def test_prim_key_in_header_only() -> None:
    servers = FakeServers()
    client = PrimClient(FakeSession(servers), API_KEY)  # type: ignore[arg-type]
    await client.stop_monitoring("STIF:StopPoint:Q:1:")
    [call] = servers.calls
    assert call.headers["apikey"] == API_KEY
    assert API_KEY not in str(call.url)
    assert call.params == {"MonitoringRef": "STIF:StopPoint:Q:1:"}


async def test_prim_wrong_key() -> None:
    client = PrimClient(FakeSession(FakeServers()), "other")  # type: ignore[arg-type]
    with pytest.raises(PrimAuthError):
        await client.line_reports("C09001")


async def test_prim_non_object_bodies() -> None:
    servers = FakeServers()
    client = PrimClient(FakeSession(servers), API_KEY)  # type: ignore[arg-type]
    servers.set("stop-monitoring", (200, [1, 2]))
    servers.set("general-message", (200, '"text"'))
    servers.set("line_reports", (200, None))
    assert await client.stop_monitoring("x") == {}
    assert await client.general_message("C09001") == {}
    assert await client.line_reports("C09001") == {}
    servers.set("stop-monitoring", (200, "{not json"))
    servers.overrides["stop-monitoring"] = lambda call: (200, "<html>")
    with pytest.raises(PrimError):
        await client.stop_monitoring("x")


async def test_search_stops_neutralises_quotes() -> None:
    servers = FakeServers()
    client = OpenDataClient(FakeSession(servers))  # type: ignore[arg-type]
    rows = await client.search_stops('Gare "de\\ Lyon')
    assert rows
    assert servers.calls[0].params["where"] == 'search(stop_name, "Gare de Lyon")'


async def test_search_stops_reads_several_pages() -> None:
    servers = FakeServers()
    client = OpenDataClient(FakeSession(servers))  # type: ignore[arg-type]

    def pages(call: Any) -> tuple[int, Any]:
        offset = int(call.params["offset"])
        size = 100 if offset < 200 else 7
        return 200, {
            "results": [{"stop_id": f"IDFM:{offset + i}"} for i in range(size)]
        }

    servers.set("arrets-lignes", pages)
    assert len(await client.search_stops("Gare")) == 207
    offsets = [c.params["offset"] for c in servers.calls_to("arrets-lignes")]
    assert offsets == ["0", "100", "200"]

    # Never more than a few pages, however many rows match.
    servers.calls.clear()
    servers.set(
        "arrets-lignes", lambda call: (200, {"results": [{"stop_id": "IDFM:1"}] * 100})
    )
    assert len(await client.search_stops("a")) == 500
    assert len(servers.calls_to("arrets-lignes")) == 5


async def test_opendata_errors_and_shapes() -> None:
    servers = FakeServers()
    client = OpenDataClient(FakeSession(servers))  # type: ignore[arg-type]
    servers.set("arrets-lignes", (500, {}))
    with pytest.raises(PrimError):
        await client.search_stops("x")
    servers.set("arrets-lignes", aiohttp.ClientConnectionError())
    with pytest.raises(PrimError):
        await client.search_stops("x")
    servers.set("arrets-lignes", (200, {"results": "x"}))
    assert await client.search_stops("x") == []
    servers.set("arrets-lignes", (200, {"results": [1, {"a": 1}]}))
    assert await client.search_stops("x") == [{"a": 1}]


async def test_lines_info_chunks_and_filters() -> None:
    servers = FakeServers()
    client = OpenDataClient(FakeSession(servers))  # type: ignore[arg-type]
    ids = [f"C{n:05d}" for n in range(9001, 9061)] + ['C1") or ("1']
    servers.set(
        "referentiel-des-lignes",
        lambda call: (200, {"results": [{"id_line": "C09001"}, {"id_line": 3}]}),
    )
    info = await client.lines_info(ids)
    assert list(info) == ["C09001"]
    calls = servers.calls_to("referentiel-des-lignes")
    assert len(calls) == 2
    assert all('or ("1' not in c.params["where"] for c in calls)


def _quota_headers(**values: str) -> dict[str, str]:
    return {
        "x-ratelimit-limit-day": "1000",
        "x-ratelimit-remaining-day": "900",
        "x-ratelimit-limit-second": "10",
        "x-ratelimit-remaining-second": "9",
        "ratelimit-reset": "1",
        "set-cookie": "secret=1",
        **values,
    }


class FakeClock:
    """A monotonic clock and a sleep that advances it."""

    def __init__(self) -> None:
        """Start at an arbitrary time."""
        self.now = 1000.0
        self.slept = 0.0

    def monotonic(self) -> float:
        """Return the fake time."""
        return self.now

    async def sleep(self, seconds: float) -> None:
        """Advance the fake time."""
        self.slept += seconds
        self.now += seconds


def _client(servers: FakeServers, quota: QuotaTracker | None = None) -> PrimClient:
    return PrimClient(FakeSession(servers), API_KEY, quota)  # type: ignore[arg-type]


def test_api_for_path() -> None:
    assert api_for_path("stop-monitoring") == "stop_monitoring"
    assert api_for_path("general-message") == "general_message"
    assert api_for_path("v2/navitia/line_reports/lines/x") == "navitia"
    assert api_for_path("disruptions_bulk/disruptions/v2") == "disruptions_bulk"
    with pytest.raises(ValueError):
        api_for_path("elsewhere")


@pytest.mark.parametrize("status", [200, 404])
async def test_ratelimit_headers_recorded(status: int) -> None:
    servers = FakeServers()
    servers.set("stop-monitoring", (status, {}, _quota_headers()))
    client = _client(servers)
    with contextlib.suppress(PrimNotFoundError):
        await client.stop_monitoring("STIF:StopPoint:Q:1:")
    snap = client.quota.snapshot("stop_monitoring")
    assert snap is not None
    assert (snap.limit_day, snap.remaining_day) == (1000, 900)
    assert (snap.limit_second, snap.remaining_second) == (10, 9)
    assert snap.reset_seconds == 1.0
    assert snap.status == status
    assert client.quota.used_today("stop_monitoring") == 100
    # The bucket never goes faster than 80 % of what PRIM allows.
    assert client.quota.rate("stop_monitoring") == 8.0


def test_ratelimit_headers_invalid_ignored() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    snap = parse_ratelimit_headers(
        {
            "x-ratelimit-limit-day": "abc",
            "x-ratelimit-remaining-day": "-1",
            "x-ratelimit-limit-second": " 7 ",
            "x-ratelimit-remaining-second": "99999999999",
        },
        "navitia",
        200,
        now,
    )
    assert snap.limit_day is None
    assert snap.remaining_day is None
    assert snap.limit_second == 7
    assert snap.remaining_second is None
    assert snap.reset_seconds is None


async def test_ratelimit_only_whitelisted_headers() -> None:
    servers = FakeServers()
    servers.set("stop-monitoring", (200, {}, _quota_headers()))
    client = _client(servers)
    await client.stop_monitoring("x")
    snap = client.quota.snapshot("stop_monitoring")
    dumped = json.dumps(client.quota.as_dict())
    assert "secret" not in dumped
    assert "secret" not in repr(snap)
    assert API_KEY not in dumped


async def test_answer_without_quota_headers_keeps_last_figures() -> None:
    servers = FakeServers()
    servers.set("stop-monitoring", (200, {}, _quota_headers()))
    client = _client(servers)
    await client.stop_monitoring("x")
    servers.set("stop-monitoring", (200, {}))
    servers.quota_headers["stop-monitoring"] = {
        name: "" for name in _quota_headers() if name != "set-cookie"
    }
    await client.stop_monitoring("x")
    snap = client.quota.snapshot("stop_monitoring")
    assert snap is not None
    assert snap.remaining_day == 900


@pytest.mark.parametrize(
    ("headers", "retry"),
    [
        ({"Retry-After": "7"}, 7.0),
        ({"Retry-After": "Sat, 12 Dec 2026 00:00:30 GMT"}, 30.0),
        ({"Retry-After": "soon", "ratelimit-reset": "3"}, 3.0),
        ({}, 1.0),
    ],
)
async def test_429_retry_after(headers: dict[str, str], retry: float) -> None:
    servers = FakeServers()
    servers.set("line_reports", (429, {}, _quota_headers(**headers)))
    quota = QuotaTracker(clock=lambda: datetime(2026, 12, 12, tzinfo=UTC))
    client = _client(servers, quota)
    with pytest.raises(PrimRateLimitError) as info:
        await client.line_reports("C09001")
    assert info.value.retry_after == retry
    assert info.value.daily is False
    assert info.value.api == "navitia"
    # A per-second refusal blocks that family only, briefly.
    until = quota.blocked_until("navitia")
    assert until is not None
    assert until - quota.now() == timedelta(seconds=max(retry, 1.0))
    assert quota.blocked_until("stop_monitoring") is None


def test_parse_retry_after_bounds() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    assert parse_retry_after(None, now) is None
    assert parse_retry_after("  ", now) is None
    assert parse_retry_after("999999", now) == 86400
    assert parse_retry_after("Fri, 11 Dec 2026 00:00:00 GMT", now) == 0
    assert parse_retry_after("2026-12-12T00:00:10", now) is None


async def test_429_daily_when_remaining_day_zero() -> None:
    servers = FakeServers()
    servers.set(
        "stop-monitoring",
        (429, {}, _quota_headers(**{"x-ratelimit-remaining-day": "0"})),
    )
    client = _client(servers)
    with pytest.raises(PrimRateLimitError) as info:
        await client.stop_monitoring("x")
    assert info.value.daily is True
    assert client.quota.daily_blocked("stop_monitoring")
    until = client.quota.blocked_until("stop_monitoring")
    assert until is not None
    assert until - client.quota.now() >= timedelta(minutes=14)


async def test_blocked_api_raises_without_request() -> None:
    servers = FakeServers()
    client = _client(servers)
    client.quota.block(
        "stop_monitoring", client.quota.now() + timedelta(minutes=1), daily=False
    )
    with pytest.raises(PrimRateLimitError) as info:
        await client.stop_monitoring("x")
    assert info.value.local is True
    assert API_KEY not in str(info.value)
    assert not servers.calls
    # A local refusal blocks nothing further.
    client.quota.rate_limited(info.value)
    # Other families are untouched.
    await client.line_reports("C09001")


def test_daily_backoff_grows_and_reset_lifts_it() -> None:
    clock = [datetime(2026, 12, 12, tzinfo=UTC)]
    quota = QuotaTracker(clock=lambda: clock[0])
    error = PrimRateLimitError("x", api="navitia", daily=True)
    steps = []
    for _ in range(5):
        quota.rate_limited(error)
        until = quota.blocked_until("navitia")
        assert until is not None
        steps.append(until - clock[0])
        # The requests in flight when the quota ran out answer 429 too:
        # still one step.
        quota.rate_limited(error)
        quota.rate_limited(error)
        assert quota.blocked_until("navitia") == until
        # The next 429 comes once the block is over.
        clock[0] = until
    now = clock[0]
    assert steps == [
        timedelta(minutes=15),
        timedelta(minutes=30),
        timedelta(hours=1),
        timedelta(hours=2),
        timedelta(hours=2),
    ]
    snap = parse_ratelimit_headers(_quota_headers(), "navitia", 200, now)
    quota.record(snap)
    assert not quota.daily_blocked("navitia")
    assert quota.blocked_until("navitia") is None


def test_reset_detected_when_remaining_rises() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    quota = QuotaTracker(clock=lambda: now)
    low = _quota_headers(**{"x-ratelimit-remaining-day": "10"})
    quota.record(parse_ratelimit_headers(low, "navitia", 200, now))
    assert quota.last_reset("navitia") is None
    # Before any renewal is seen, a sliding day is assumed.
    assert quota.reset_horizon("navitia") == now + timedelta(hours=24)
    quota.record(parse_ratelimit_headers(_quota_headers(), "navitia", 200, now))
    assert quota.last_reset("navitia") == now
    assert quota.reset_horizon("navitia") == now + timedelta(hours=24)


def test_stretch() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    quota = QuotaTracker(clock=lambda: now)
    assert quota.stretch("stop_monitoring", 100) == 1.0
    quota.record(parse_ratelimit_headers(_quota_headers(), "stop_monitoring", 200, now))
    # 900 left over 24 h, 95 % of it: about 35.6 per hour.
    assert quota.stretch("stop_monitoring", 10) == 1.0
    assert quota.stretch("stop_monitoring", 71.25) == pytest.approx(2.0)
    assert quota.stretch("stop_monitoring", 10_000) == 10.0
    quota.plan("stop_monitoring", 71.25)
    assert quota.planned_per_hour("stop_monitoring") == 71.25
    assert quota.stretch("stop_monitoring") == pytest.approx(2.0)
    empty = _quota_headers(**{"x-ratelimit-remaining-day": "0"})
    quota.record(parse_ratelimit_headers(empty, "stop_monitoring", 200, now))
    assert quota.stretch("stop_monitoring", 1) == 10.0


def test_listeners() -> None:
    quota = QuotaTracker()
    calls: list[int] = []
    remove = quota.add_listener(lambda: calls.append(1))
    now = quota.now()
    quota.record(parse_ratelimit_headers(_quota_headers(), "navitia", 200, now))
    remove()
    remove()
    quota.record(parse_ratelimit_headers(_quota_headers(), "navitia", 200, now))
    assert calls == [1]


async def test_token_bucket_spaces_requests() -> None:
    clock = FakeClock()
    quota = QuotaTracker(monotonic=clock.monotonic, sleep=clock.sleep)
    client = _client(FakeServers(), quota)
    for _ in range(10):
        await client.line_reports("C09001")
    # 3 per second with a burst of 2: eight requests had to wait.
    assert clock.slept >= 2.6


async def test_request_waiting_for_its_token_checks_the_block_again() -> None:
    clock = FakeClock()
    quotas: list[QuotaTracker] = []

    async def sleep(seconds: float) -> None:
        # The request ahead got a 429 meanwhile.
        await clock.sleep(seconds)
        quotas[0].block("navitia", quotas[0].now() + timedelta(minutes=1), daily=True)

    quota = QuotaTracker(monotonic=clock.monotonic, sleep=sleep)
    quotas.append(quota)
    servers = FakeServers()
    client = _client(servers, quota)
    await client.line_reports("C09001")
    await client.line_reports("C09001")
    with pytest.raises(PrimRateLimitError) as info:
        await client.line_reports("C09001")
    assert info.value.local is True
    assert info.value.daily is True
    assert len(servers.calls) == 2
    assert quota.sent() == {"navitia": 2}


def test_second_limit_never_shortens_a_block() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    quota = QuotaTracker(clock=lambda: now)
    quota.rate_limited(PrimRateLimitError("x", api="navitia", retry_after=50))
    quota.rate_limited(PrimRateLimitError("x", api="navitia", retry_after=2))
    assert quota.blocked_until("navitia") == now + timedelta(seconds=50)


async def test_bucket_rate_follows_limit_second() -> None:
    servers = FakeServers()
    servers.set(
        "line_reports", (200, {}, _quota_headers(**{"x-ratelimit-limit-second": "5"}))
    )
    client = _client(servers)
    await client.line_reports("C09001")
    assert client.quota.rate("navitia") == 3.0
    servers.set(
        "stop-monitoring",
        (200, {}, _quota_headers(**{"x-ratelimit-limit-second": "5"})),
    )
    await client.stop_monitoring("x")
    assert client.quota.rate("stop_monitoring") == 4.0


async def test_second_spent_waits_for_reset() -> None:
    clock = FakeClock()
    quota = QuotaTracker(monotonic=clock.monotonic, sleep=clock.sleep)
    servers = FakeServers()
    servers.set(
        "stop-monitoring",
        (
            200,
            {},
            _quota_headers(
                **{"x-ratelimit-remaining-second": "0", "ratelimit-reset": "2"}
            ),
        ),
    )
    client = _client(servers, quota)
    await client.stop_monitoring("x")
    await client.stop_monitoring("x")
    assert clock.slept == pytest.approx(2.0)


async def test_bucket_frozen_clock_does_not_hang() -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    bucket = TokenBucket(rate=2.0, capacity=1.0, tokens=0.0, updated=5.0)
    waited = await bucket.acquire(lambda: 5.0, sleep)
    assert waited == pytest.approx(0.5)
    assert slept == [pytest.approx(0.5)]


async def test_disruptions_bulk_request() -> None:
    servers = FakeServers()
    client = _client(servers)
    body = await client.disruptions_bulk()
    assert json.loads(body)["disruptions"] == []
    [call] = servers.calls
    assert call.headers["apikey"] == API_KEY
    assert "Accept-Encoding" not in call.headers
    assert API_KEY not in str(call.url)
    assert client.quota.snapshot("disruptions_bulk") is not None


async def test_disruptions_bulk_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    servers = FakeServers()
    client = _client(servers)
    original = FakeSession.get

    def announced(self: FakeSession, url: str, **kwargs: Any) -> Any:
        response = original(self, url, **kwargs)
        response.content_length = 17 * 1024 * 1024
        return response

    monkeypatch.setattr(FakeSession, "get", announced)
    with pytest.raises(PrimError, match="too large"):
        await client.disruptions_bulk()
    monkeypatch.setattr(FakeSession, "get", original)
    monkeypatch.setattr(api, "_BULK_MAX_BYTES", 10)
    with pytest.raises(PrimError, match="too large"):
        await client.disruptions_bulk()


async def test_general_message_kept_for_later() -> None:
    servers = FakeServers()
    client = _client(servers)
    assert await client.general_message("C09001")
    assert client.quota.snapshot("general_message") is not None


async def test_stop_coordinates_filters_and_batches() -> None:
    servers = FakeServers()
    rows = [
        {"stop_id": "IDFM:900001", "stop_lat": "", "stop_lon": ""},
        {"stop_id": "IDFM:900001", "pointgeo": {"lat": 0.1, "lon": 0.2}},
        {"stop_id": "IDFM:900001", "pointgeo": {"lat": 0.3, "lon": 0.4}},
        {
            "stop_id": "IDFM:monomodalStopPlace:900010",
            "stop_lat": "0.5",
            "stop_lon": "0.6",
        },
        {"stop_id": "IDFM:999999", "stop_lat": "0.5", "stop_lon": "0.6"},
        {"stop_id": 12},
    ]
    servers.set("arrets-lignes", (200, {"results": rows}))
    client = OpenDataClient(FakeSession(servers))  # type: ignore[arg-type]
    wanted = [f"IDFM:{n}" for n in range(800000, 800060)]
    found = await client.stop_coordinates(
        [
            "IDFM:900001",
            "IDFM:monomodalStopPlace:900010",
            'IDFM:1") or (1=1',
            "STIF:StopPoint:Q:900001:",
            *wanted,
        ]
    )
    assert found == {
        "IDFM:900001": (0.1, 0.2),
        "IDFM:monomodalStopPlace:900010": (0.5, 0.6),
    }
    calls = servers.calls_to("arrets-lignes")
    # 62 valid ids: two queries of at most 50.
    assert len(calls) == 2
    assert all("1=1" not in call.params["where"] for call in calls)
    assert calls[0].params["select"] == "stop_id,stop_lat,stop_lon,pointgeo"
    assert await client.stop_coordinates(["nope"]) == {}


async def test_quays_of_zone() -> None:
    servers = FakeServers()
    client = OpenDataClient(FakeSession(servers))  # type: ignore[arg-type]
    rows = await client.quays_of_zone("900010")
    assert rows
    [call] = servers.calls_to("/arrets/")
    assert call.params["where"] == 'zdaid="900010"'
    assert await client.quays_of_zone('1" or "1') == []
    assert await client.quays_of_zone("٣") == []

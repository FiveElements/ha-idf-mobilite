"""Tests of the HTTP clients."""

from __future__ import annotations

from typing import Any

import aiohttp
import pytest

from custom_components.idf_mobilite.api import (
    OpenDataClient,
    PrimAuthError,
    PrimClient,
    PrimError,
    PrimNotFoundError,
    PrimRateLimitError,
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

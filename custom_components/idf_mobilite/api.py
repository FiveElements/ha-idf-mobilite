"""HTTP clients: the PRIM API (key required) and IDFM open data (no key).

No Home Assistant import: the session is injected, so the fuzz harness and
the tests can load this module on its own.
"""

from __future__ import annotations

from typing import Any, cast

import aiohttp

from .const import OPENDATA_BASE_URL, PRIM_BASE_URL
from .parser import line_ref

_TIMEOUT = aiohttp.ClientTimeout(total=20)
# The open data API refuses more than 100 rows per page.
_OPENDATA_PAGE = 100
# A where clause with too many ids exceeds the query string limit.
_LINES_PER_QUERY = 50
# One row per (stop, line) pair: a large interchange alone fills a page, so a
# search reads a few pages, but no more than a form can show.
_SEARCH_PAGES = 5


class PrimError(Exception):
    """A PRIM or open data request failed."""


class PrimAuthError(PrimError):
    """PRIM rejected the API key (401/403)."""


class PrimRateLimitError(PrimError):
    """The PRIM quota is exhausted (429)."""


class PrimNotFoundError(PrimError):
    """PRIM answered 404 for this resource."""


class PrimClient:
    """Minimal PRIM client."""

    def __init__(self, session: aiohttp.ClientSession, api_key: str) -> None:
        """Keep the injected session and the key."""
        self._session = session
        self._api_key = api_key

    async def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        """GET a PRIM resource and decode its JSON body."""
        url = f"{PRIM_BASE_URL}/{path}"
        # The key travels in a header, never in the URL, so it cannot end up
        # in an exception message or a proxy log.
        headers = {"apikey": self._api_key, "Accept": "application/json"}
        try:
            async with self._session.get(
                url,
                params=params,
                headers=headers,
                timeout=_TIMEOUT,
                allow_redirects=False,
            ) as resp:
                if resp.status in (401, 403):
                    raise PrimAuthError(f"{path}: HTTP {resp.status}")
                if resp.status == 429:
                    raise PrimRateLimitError(f"{path}: HTTP 429")
                if resp.status == 404:
                    raise PrimNotFoundError(f"{path}: HTTP 404")
                if resp.status >= 300:
                    raise PrimError(f"{path}: HTTP {resp.status}")
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise PrimError(f"{path}: {type(err).__name__}") from err

    async def stop_monitoring(self, monitoring_ref: str) -> dict[str, Any]:
        """Return real-time departures at a stop (SIRI Lite)."""
        data = await self._get("stop-monitoring", {"MonitoringRef": monitoring_ref})
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}

    async def general_message(self, line_id: str) -> dict[str, Any]:
        """Return traffic messages of a line (SIRI Lite)."""
        data = await self._get("general-message", {"LineRef": line_ref(line_id)})
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}

    async def line_reports(self, line_id: str) -> dict[str, Any]:
        """Return disruptions of a line (Navitia)."""
        data = await self._get(
            f"v2/navitia/line_reports/lines/line:IDFM:{line_id}/line_reports"
        )
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}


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

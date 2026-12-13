"""Shared fixtures: fake PRIM and open data servers behind an injected session."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Generator, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
import json
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from multidict import CIMultiDict
import pytest
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from custom_components.idf_mobilite.api import QuotaTracker
from custom_components.idf_mobilite.const import (
    CONF_COMMUNE,
    CONF_LINES,
    CONF_MAX_DEPARTURES,
    CONF_MONITORING_REFS,
    CONF_QUAY_COORDS,
    CONF_STOP_LINES,
    CONF_STOP_NAME,
    DOMAIN,
    SUBENTRY_STOP,
)
from custom_components.idf_mobilite.parser import PARIS
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

API_KEY = "test-key"
# Synthetic stop data: public interchanges, never anyone's home stop.
QUAY_A = "STIF:StopPoint:Q:900001:"
QUAY_B = "STIF:StopPoint:Q:900002:"
LINE_TRAM = "C09001"
LINE_BUS = "C09002"
LINE_RER = "C09003"

LINES: dict[str, dict[str, Any]] = {
    LINE_TRAM: {
        "id_line": LINE_TRAM,
        "name_line": "T9",
        "shortname_line": "T9",
        "transportmode": "tram",
        "networkname": "Tramway",
        "operatorname": "Demo",
        "colourweb_hexa": "CF009E",
        "textcolourweb_hexa": "FFFFFF",
    },
    LINE_BUS: {
        "id_line": LINE_BUS,
        "name_line": "999",
        "shortname_line": "999",
        "transportmode": "bus",
        "colourweb_hexa": "82C8E6",
        "textcolourweb_hexa": "000000",
    },
    LINE_RER: {
        "id_line": LINE_RER,
        "name_line": "Z",
        "shortname_line": "Z",
        "transportmode": "rail",
        "networkname": "RER",
        "shortname_groupoflines": "RER Z",
        "colourweb_hexa": "FFBE00",
        "textcolourweb_hexa": "000000",
    },
}

STOP_ROWS: list[dict[str, Any]] = [
    {
        "id": f"IDFM:{LINE_TRAM}",
        "shortname": "T9",
        "stop_id": "IDFM:900001",
        "stop_name": "Gare Démo",
        "nom_commune": "Paris",
        "mode": "Tramway",
    },
    {
        "id": f"IDFM:{LINE_TRAM}",
        "shortname": "T9",
        "stop_id": "IDFM:900002",
        "stop_name": "Gare Démo",
        "nom_commune": "Paris",
        "mode": "Tramway",
        # Out of range: never stored.
        "stop_lat": "123.0",
        "stop_lon": "0.5",
    },
    {
        "id": f"IDFM:{LINE_BUS}",
        "route_long_name": "999",
        "stop_id": "IDFM:900001",
        "stop_name": "Gare Démo",
        "nom_commune": "Paris",
        "mode": "Bus",
    },
    {
        "id": f"IDFM:{LINE_RER}",
        "shortname": "Z",
        "stop_id": "IDFM:monomodalStopPlace:900010",
        "stop_name": "Gare Démo RER",
        "nom_commune": "Paris",
        "mode": "RapidTransit",
        # Synthetic coordinates, nowhere near anyone.
        "pointgeo": {"lat": 0.25, "lon": 0.5},
    },
]


# Quays of the stop area 900010 (open data "arrets"), synthetic.
ZONE_QUAYS: list[dict[str, Any]] = [
    {
        "arrid": "900011",
        "arrname": "Gare Démo",
        "arrtype": "metro",
        "arrgeopoint": {"lat": 0.003, "lon": 0.001},
    },
    {"arrid": "900012", "arrname": "Gare Démo", "arrtype": "metro"},
    {"arrid": 'IDFM:1") or (1=1', "arrname": "Malicious"},
]


def iso_in(minutes: float) -> str:
    """Return an ISO time this many minutes from now."""
    return (dt_util.utcnow() + timedelta(minutes=minutes)).isoformat()


def visit(
    line_id: str,
    destination: str,
    expected_in: float | None,
    *,
    aimed_in: float | None = None,
    **call: Any,
) -> dict[str, Any]:
    """Return one SIRI MonitoredStopVisit."""
    monitored: dict[str, Any] = {"DestinationDisplay": [{"value": destination}]}
    if expected_in is not None:
        monitored["ExpectedDepartureTime"] = iso_in(expected_in)
    monitored["AimedDepartureTime"] = iso_in(
        aimed_in if aimed_in is not None else (expected_in or 0)
    )
    monitored.update(call)
    return {
        "MonitoringRef": {"value": QUAY_A},
        "MonitoredVehicleJourney": {
            "LineRef": {"value": f"STIF:Line::{line_id}:"},
            "DirectionName": [{"value": destination}],
            "MonitoredCall": monitored,
        },
    }


def stop_monitoring(*visits: dict[str, Any]) -> dict[str, Any]:
    """Wrap visits into a SIRI stop-monitoring answer."""
    return {
        "Siri": {
            "ServiceDelivery": {
                "StopMonitoringDelivery": [{"MonitoredStopVisit": list(visits)}]
            }
        }
    }


def general_message(*infos: dict[str, Any]) -> dict[str, Any]:
    """Wrap info messages into a SIRI general-message answer."""
    return {
        "Siri": {
            "ServiceDelivery": {
                "GeneralMessageDelivery": [{"InfoMessage": list(infos)}]
            }
        }
    }


def info_message(
    identifier: str, line_id: str, text: str, channel: str = "Perturbation"
) -> dict[str, Any]:
    """Return one SIRI InfoMessage."""
    return {
        "InfoMessageIdentifier": {"value": identifier},
        "InfoChannelRef": {"value": channel},
        "ValidUntilTime": iso_in(120),
        "Content": {
            "LineRef": [{"value": f"STIF:Line::{line_id}:"}],
            "Message": [{"MessageText": {"value": text}}],
        },
    }


# Synthetic disruption ids.
BULK_ID_LINE = "00000000-0000-4000-8000-000000000001"
BULK_ID_STOP = "00000000-0000-4000-8000-000000000002"


def navitia_in(minutes: float) -> str:
    """Return a Navitia time (Paris, no offset) this many minutes from now."""
    when = dt_util.utcnow() + timedelta(minutes=minutes)
    return when.astimezone(PARIS).strftime("%Y%m%dT%H%M%S")


def bulk_period(
    begin_in: float | None = -60, end_in: float | None = 120
) -> dict[str, str]:
    """Return an application period relative to now, in minutes."""
    period: dict[str, str] = {}
    if begin_in is not None:
        period["begin"] = navitia_in(begin_in)
    if end_in is not None:
        period["end"] = navitia_in(end_in)
    return period


def bulk_disruption(
    identifier: str,
    *,
    severity: str = "PERTURBEE",
    cause: str = "PERTURBATION",
    title: str = "Trafic perturbé",
    message: str = "<p>Trafic perturbé entre Gare Démo et Porte Démo.</p>",
    periods: list[dict[str, str]] | None = None,
    sections: list[dict[str, Any]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Return one disruption of the network-wide feed."""
    return {
        "id": identifier,
        "applicationPeriods": [bulk_period()] if periods is None else periods,
        "lastUpdate": navitia_in(-30),
        "cause": cause,
        "severity": severity,
        "title": title,
        "message": message,
        **({"impactedSections": sections} if sections else {}),
        **extra,
    }


def bulk_line(
    line_id: str, *objects: tuple[str, str, list[str]], mode: str = "Tramway"
) -> dict[str, Any]:
    """Return a line of the feed with its impacted objects (type, id, ids)."""
    return {
        "id": f"line:IDFM:{line_id}",
        "name": line_id,
        "shortName": line_id,
        "mode": mode,
        "networkId": "network:IDFM:Demo",
        "impactedObjects": [
            {"type": kind, "id": object_id, "name": "Démo", "disruptionIds": ids}
            for kind, object_id, ids in objects
        ],
    }


def bulk(
    *,
    disruptions: Sequence[dict[str, Any]] = (),
    lines: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Wrap disruptions and lines into a disruptions_bulk answer."""
    return {
        "disruptions": list(disruptions),
        "lines": list(lines),
        "lastUpdatedDate": dt_util.utcnow().isoformat().replace("+00:00", "Z"),
    }


def line_disruption(
    line_id: str = LINE_TRAM, identifier: str = BULK_ID_LINE, **fields: Any
) -> dict[str, Any]:
    """Return a feed with one disruption on a whole line."""
    return bulk(
        disruptions=[bulk_disruption(identifier, **fields)],
        lines=[bulk_line(line_id, ("line", f"line:IDFM:{line_id}", [identifier]))],
    )


# Quota headers of every fake PRIM answer; the cookie proves that nothing
# but the quota headers is ever kept.
DEFAULT_QUOTA_HEADERS: dict[str, str] = {
    "x-ratelimit-limit-day": "100000",
    "x-ratelimit-remaining-day": "99000",
    "x-ratelimit-limit-second": "100",
    "x-ratelimit-remaining-second": "99",
    "ratelimit-reset": "1",
    "set-cookie": "secret=1",
}


@dataclass
class Call:
    """A request received by the fake servers."""

    url: URL
    params: dict[str, str]
    headers: dict[str, str]
    # Every other option of the GET (allow_redirects, timeout…).
    options: dict[str, Any] = field(default_factory=dict)


type Reply = tuple[int, Any] | tuple[int, Any, dict[str, str]]
type Answer = Reply | Exception | Callable[[Call], Reply]


@dataclass
class FakeServers:
    """In-memory PRIM and IDFM open data."""

    api_key: str = API_KEY
    # Other keys PRIM accepts, for tests with several entries.
    other_keys: set[str] = field(default_factory=set)
    departures: dict[str, Callable[[], dict[str, Any]]] = field(default_factory=dict)
    messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    overrides: dict[str, Answer] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)
    feed: dict[str, Any] = field(default_factory=bulk)
    quota_headers: dict[str, dict[str, str]] = field(default_factory=dict)

    def set(self, resource: str, answer: Answer) -> None:
        """Override a resource, named by the last part of its path."""
        self.overrides[resource] = answer

    def calls_to(self, resource: str) -> list[Call]:
        """Return the calls made to a resource."""
        return [c for c in self.calls if resource in c.url.path]

    def headers_for(self, call: Call) -> dict[str, str]:
        """Return the quota headers of an answer from PRIM."""
        if call.url.host != "prim.iledefrance-mobilites.fr":
            return {}
        resource = next(
            (name for name in self.quota_headers if name in call.url.path), None
        )
        return {**DEFAULT_QUOTA_HEADERS, **self.quota_headers.get(resource or "", {})}

    def handle(self, call: Call) -> Reply:
        """Answer one request."""
        path = call.url.path
        resource = next(
            (
                name
                for name in (
                    "disruptions_bulk",
                    "stop-monitoring",
                    "general-message",
                    "line_reports",
                    "arrets-lignes",
                    "arrets",
                    "referentiel-des-lignes",
                )
                if name in path
            ),
            None,
        )
        if resource is None:
            return 404, None
        if call.url.host == "prim.iledefrance-mobilites.fr" and (
            call.headers.get("apikey") not in {self.api_key, *self.other_keys}
        ):
            return 401, {"message": "Invalid key"}
        override = self.overrides.get(resource)
        if isinstance(override, Exception):
            raise override
        if callable(override):
            return override(call)
        if override is not None:
            return override
        if resource == "stop-monitoring":
            build = self.departures.get(call.params["MonitoringRef"])
            return 200, build() if build else stop_monitoring()
        if resource == "general-message":
            line_id = call.params["LineRef"].split("::")[1].rstrip(":")
            return 200, self.messages.get(line_id, general_message())
        if resource == "line_reports":
            return 200, {"disruptions": []}
        if resource == "disruptions_bulk":
            return 200, self.feed
        if resource == "arrets-lignes":
            return 200, {"results": STOP_ROWS}
        if resource == "arrets":
            return 200, {"results": ZONE_QUAYS}
        wanted = call.params["where"]
        return 200, {"results": [row for lid, row in LINES.items() if lid in wanted]}


class FakeContent:
    """Stand-in for aiohttp's StreamReader."""

    def __init__(self, raw: bytes) -> None:
        """Hold the encoded body."""
        self._raw = raw

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        """Yield the body in chunks."""
        for start in range(0, len(self._raw), size):
            yield self._raw[start : start + size]


class FakeResponse:
    """Stand-in for aiohttp's ClientResponse."""

    def __init__(
        self, status: int, body: Any, headers: dict[str, str] | None = None
    ) -> None:
        """Encode the body like a server would."""
        self.status = status
        self._raw = body if isinstance(body, str) else json.dumps(body)
        self.headers = CIMultiDict(headers or {})
        self.content = FakeContent(self._raw.encode())
        self.content_length: int | None = None

    async def json(self, content_type: str | None = None) -> Any:
        """Decode the body."""
        return json.loads(self._raw)

    async def text(self) -> str:
        """Return the body."""
        return self._raw

    async def __aenter__(self) -> FakeResponse:
        """Enter the context."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Leave the context."""


class FakeSession:
    """Route aiohttp GETs to the fake servers."""

    def __init__(self, servers: FakeServers) -> None:
        """Bind to the servers."""
        self.servers = servers

    def get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        **options: Any,
    ) -> FakeResponse:
        """Answer one GET."""
        call = Call(URL(url), dict(params or {}), dict(headers or {}), dict(options))
        self.servers.calls.append(call)
        reply = self.servers.handle(call)
        quota = self.servers.headers_for(call)
        if len(reply) == 3:
            return FakeResponse(reply[0], reply[1], {**quota, **reply[2]})
        return FakeResponse(reply[0], reply[1], quota)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: Any) -> None:
    """Make the custom component loadable in every test."""


async def no_sleep(seconds: float) -> None:
    """Return at once: the token bucket credits the time anyway.

    freezegun freezes the event loop clock too, so a real asyncio.sleep in
    a test with the freezer would never return.
    """


@pytest.fixture(autouse=True)
def instant_quota() -> Generator[None]:
    """Give every entry a quota tracker that never really sleeps."""
    with patch(
        "custom_components.idf_mobilite.QuotaTracker",
        lambda: QuotaTracker(sleep=no_sleep),
    ):
        yield


@pytest.fixture
def servers() -> Generator[FakeServers]:
    """Serve the fake APIs to every client the integration creates."""
    fake = FakeServers()
    fake.departures[QUAY_A] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Terminus Nord", 3),
        visit(LINE_TRAM, "Terminus Nord", 11, aimed_in=8),
        visit(LINE_BUS, "Porte Démo", 6, ArrivalPlatformName={"value": "B"}),
    )
    fake.departures[QUAY_B] = lambda: stop_monitoring(
        visit(LINE_TRAM, "Terminus Sud", 5),
    )
    session = FakeSession(fake)
    with (
        patch(
            "custom_components.idf_mobilite.async_get_clientsession",
            return_value=session,
        ),
        patch(
            "custom_components.idf_mobilite.config_flow.async_get_clientsession",
            return_value=session,
        ),
    ):
        yield fake


# Home of the synthetic tests: 444.78 m south of quay A as the crow flies,
# 578 m on foot (detour 1.3), 7 min 43 s at 4.5 km/h.
HOME = (0.0, 0.002)


async def set_home(hass: HomeAssistant) -> None:
    """Put Home at the synthetic origin."""
    await hass.config.async_update(latitude=HOME[0], longitude=HOME[1])


def stop_subentry(**data: Any) -> ConfigSubentryData:
    """Return the subentry of the synthetic stop."""
    return ConfigSubentryData(
        data={
            CONF_STOP_NAME: "Gare Démo",
            CONF_COMMUNE: "Paris",
            CONF_MONITORING_REFS: [QUAY_A, QUAY_B],
            CONF_STOP_LINES: [LINE_BUS, LINE_TRAM],
            CONF_LINES: [],
            CONF_MAX_DEPARTURES: 10,
            # Synthetic positions near (0, 0): nowhere anyone lives.
            CONF_QUAY_COORDS: {
                QUAY_A: {"latitude": 0.004, "longitude": 0.002},
                QUAY_B: {"latitude": 0.0, "longitude": 0.008},
            },
            **data,
        },
        subentry_type=SUBENTRY_STOP,
        title="Gare Démo",
        unique_id=f"{QUAY_A},{QUAY_B}",
    )


@pytest.fixture
def entry() -> MockConfigEntry:
    """Return an entry with one stop."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Île-de-France Mobilités",
        data={CONF_API_KEY: API_KEY},
        subentries_data=[stop_subentry()],
    )


# Where the clock of the tests that load the integration stands: a Monday
# morning in Paris, far from midnight in any time zone the tests use (UTC,
# Europe/Paris, US/Pacific is 02:00), so no daily counter rolls over and no
# minute tick of the real clock slips in.
FROZEN_NOW = "2026-12-14T10:00:00+00:00"


@pytest.fixture
async def loaded(
    hass: HomeAssistant,
    servers: FakeServers,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> AsyncIterator[MockConfigEntry]:
    """Set up the integration with the fake servers, the clock frozen."""
    freezer.move_to(FROZEN_NOW)
    await set_home(hass)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry

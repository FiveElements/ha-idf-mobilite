"""Shared fixtures: fake PRIM and open data servers behind an injected session."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Generator
from dataclasses import dataclass, field
from datetime import timedelta
import json
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from custom_components.idf_mobilite.const import (
    CONF_COMMUNE,
    CONF_LINES,
    CONF_MAX_DEPARTURES,
    CONF_MONITORING_REFS,
    CONF_STOP_LINES,
    CONF_STOP_NAME,
    DOMAIN,
    SUBENTRY_STOP,
)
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
    },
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


@dataclass
class Call:
    """A request received by the fake servers."""

    url: URL
    params: dict[str, str]
    headers: dict[str, str]


type Answer = tuple[int, Any] | Exception | Callable[[Call], tuple[int, Any]]


@dataclass
class FakeServers:
    """In-memory PRIM and IDFM open data."""

    api_key: str = API_KEY
    departures: dict[str, Callable[[], dict[str, Any]]] = field(default_factory=dict)
    messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    overrides: dict[str, Answer] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)

    def set(self, resource: str, answer: Answer) -> None:
        """Override a resource, named by the last part of its path."""
        self.overrides[resource] = answer

    def calls_to(self, resource: str) -> list[Call]:
        """Return the calls made to a resource."""
        return [c for c in self.calls if resource in c.url.path]

    def handle(self, call: Call) -> tuple[int, Any]:
        """Answer one request."""
        path = call.url.path
        resource = next(
            (
                name
                for name in (
                    "stop-monitoring",
                    "general-message",
                    "line_reports",
                    "arrets-lignes",
                    "referentiel-des-lignes",
                )
                if name in path
            ),
            None,
        )
        if resource is None:
            return 404, None
        if call.url.host == "prim.iledefrance-mobilites.fr" and (
            call.headers.get("apikey") != self.api_key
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
        if resource == "arrets-lignes":
            return 200, {"results": STOP_ROWS}
        wanted = call.params["where"]
        return 200, {"results": [row for lid, row in LINES.items() if lid in wanted]}


class FakeResponse:
    """Stand-in for aiohttp's ClientResponse."""

    def __init__(self, status: int, body: Any) -> None:
        """Encode the body like a server would."""
        self.status = status
        self._raw = body if isinstance(body, str) else json.dumps(body)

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
        call = Call(URL(url), dict(params or {}), dict(headers or {}))
        self.servers.calls.append(call)
        return FakeResponse(*self.servers.handle(call))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: Any) -> None:
    """Make the custom component loadable in every test."""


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


@pytest.fixture
async def loaded(
    hass: HomeAssistant, servers: FakeServers, entry: MockConfigEntry
) -> AsyncIterator[MockConfigEntry]:
    """Set up the integration with the fake servers."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry

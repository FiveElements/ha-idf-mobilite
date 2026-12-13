"""Config flow: the API key, then one subentry per monitored stop."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import logging
from typing import Any

import probatio

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util import dt as dt_util

from .api import OpenDataClient, PrimAuthError, PrimClient, PrimError
from .const import (
    COLLECTION_MODES,
    CONF_ADAPTIVE_POLLING,
    CONF_ALERT_LINES,
    CONF_COLLECTION,
    CONF_COLLECTION_MODE,
    CONF_COMMUNE,
    CONF_DEFAULT_PRESENCE_ZONE,
    CONF_DELAY_THRESHOLD,
    CONF_DEMAND_ENTITIES,
    CONF_DETOUR,
    CONF_LEARNING,
    CONF_LINES,
    CONF_MARGIN,
    CONF_MAX_DEPARTURES,
    CONF_MESSAGE_INTERVAL,
    CONF_MONITORING_REFS,
    CONF_ORIGIN,
    CONF_PRESENCE_ZONE,
    CONF_QUAY_COORDS,
    CONF_SCAN_INTERVAL,
    CONF_STOP_LINES,
    CONF_STOP_NAME,
    CONF_WALK,
    CONF_WALK_ENABLED,
    CONF_WALK_MINUTES,
    CONF_WALK_MODE,
    CONF_WALK_SPEED,
    CONF_WARN_BEFORE,
    DEFAULT_ADAPTIVE_POLLING,
    DEFAULT_COLLECTION_MODE,
    DEFAULT_DELAY_THRESHOLD,
    DEFAULT_DETOUR,
    DEFAULT_LEARNING,
    DEFAULT_MARGIN,
    DEFAULT_MAX_DEPARTURES,
    DEFAULT_MESSAGE_INTERVAL,
    DEFAULT_ORIGIN,
    DEFAULT_PRESENCE_ZONE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_WALK_SPEED,
    DEFAULT_WARN_BEFORE,
    DEMAND_DOMAINS,
    DOMAIN,
    MIN_MESSAGE_INTERVAL,
    MIN_SCAN_INTERVAL,
    SUBENTRY_STOP,
    VALIDATION_MONITORING_REF,
    WALK_MODE_MANUAL,
    WALK_MODES,
)
from .coordinator import IdfMobiliteRuntime, line_attributes
from .parser import (
    line_id_from_ref,
    monitoring_ref_from_stop_id,
    parse_stop_monitoring,
    stop_id_from_monitoring_ref,
)
from .walk import Coords, coords_from_row

_LOGGER = logging.getLogger(__name__)

CONF_QUERY = "query"
CONF_STOP = "stop"
CONF_NAME = "name"

_MODE_LABELS = {
    "Bus": "Bus",
    "Tramway": "Tram",
    "Metro": "Métro",
    "RapidTransit": "RER",
    "LocalTrain": "Train",
    "regionalRail": "Train",
    "RailShuttle": "Navette",
    "Funicular": "Funiculaire",
    "CableWay": "Câble",
}

API_KEY_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
)


async def _validate_api_key(hass: HomeAssistant, api_key: str) -> dict[str, str]:
    """Return form errors for a key, empty when PRIM accepts it."""
    client = PrimClient(async_get_clientsession(hass), api_key)
    try:
        await client.stop_monitoring(VALIDATION_MONITORING_REF)
    except PrimAuthError:
        return {"base": "invalid_auth"}
    except PrimError as err:
        _LOGGER.warning("Cannot validate the PRIM key: %s", err)
        return {"base": "cannot_connect"}
    return {}


async def _line_labels(
    hass: HomeAssistant, entry: ConfigEntry, line_ids: list[str], *, ask: bool = True
) -> dict[str, str]:
    """Return the signage label of each line, its id when none is known.

    From the running coordinator when it knows the line, else from the open
    data reference (unless ask is False: the sync is off); a failure there
    only costs the labels.
    """
    labels: dict[str, str] = {}
    runtime = getattr(entry, "runtime_data", None)
    if isinstance(runtime, IdfMobiliteRuntime):
        coordinator = runtime.departures
        labels = {
            line_id: coordinator.line_label(line_id)
            for line_id in line_ids
            if line_id in coordinator.line_info
        }
    missing = [line_id for line_id in line_ids if line_id not in labels]
    if missing and ask:
        try:
            rows = await OpenDataClient(async_get_clientsession(hass)).lines_info(
                missing
            )
        except PrimError as err:
            _LOGGER.debug("Line names unavailable: %s", err)
            rows = {}
        labels.update(
            {
                lid: str(line_attributes(row, lid)["line_label"])
                for lid, row in rows.items()
            }
        )
    return {line_id: labels.get(line_id, line_id) for line_id in line_ids}


class IdfMobiliteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add the integration with a PRIM API key."""

    VERSION = 1
    # 1.2: smart collection options (async_migrate_entry).
    MINOR_VERSION = 2

    def _key_used_elsewhere(self, api_key: str, entry: ConfigEntry) -> bool:
        """Return True when another entry already holds this key.

        Two entries on one key poll twice against the same PRIM quota.
        """
        return any(
            other.entry_id != entry.entry_id and other.data.get(CONF_API_KEY) == api_key
            for other in self._async_current_entries(include_ignore=False)
        )

    def _async_save_key(self, entry: ConfigEntry, api_key: str) -> ConfigFlowResult:
        """Store a new key and reload the entry exactly once.

        The update listener reloads a loaded entry whose data changed; an
        entry that failed setup has no listener, and an unchanged key fires
        none, so those reload here.
        """
        if api_key == entry.data.get(CONF_API_KEY) or not entry.update_listeners:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_update_and_abort(entry, data_updates={CONF_API_KEY: api_key})

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key and check it against PRIM."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            self._async_abort_entries_match({CONF_API_KEY: api_key})
            errors = await _validate_api_key(self.hass, api_key)
            if not errors:
                return self.async_create_entry(
                    title="Île-de-France Mobilités",
                    data={CONF_API_KEY: api_key},
                    options={
                        CONF_COLLECTION_MODE: DEFAULT_COLLECTION_MODE,
                        CONF_LEARNING: DEFAULT_LEARNING,
                        CONF_DEFAULT_PRESENCE_ZONE: DEFAULT_PRESENCE_ZONE,
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=API_KEY_SCHEMA,
            errors=errors,
            description_placeholders={"url": "https://prim.iledefrance-mobilites.fr"},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication after PRIM rejected the key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            entry = self._get_reauth_entry()
            if self._key_used_elsewhere(api_key, entry):
                return self.async_abort(reason="already_configured")
            errors = await _validate_api_key(self.hass, api_key)
            if not errors:
                return self._async_save_key(entry, api_key)
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=API_KEY_SCHEMA, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the API key without removing the stops."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            entry = self._get_reconfigure_entry()
            if self._key_used_elsewhere(api_key, entry):
                return self.async_abort(reason="already_configured")
            errors = await _validate_api_key(self.hass, api_key)
            if not errors:
                return self._async_save_key(entry, api_key)
        return self.async_show_form(
            step_id="reconfigure", data_schema=API_KEY_SCHEMA, errors=errors
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentry types: monitored stops."""
        return {SUBENTRY_STOP: StopSubentryFlow}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the polling options flow."""
        return IdfMobiliteOptionsFlow()


class IdfMobiliteOptionsFlow(OptionsFlow):
    """Polling intervals."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the polling intervals."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                    CONF_MESSAGE_INTERVAL: int(user_input[CONF_MESSAGE_INTERVAL]),
                    CONF_ADAPTIVE_POLLING: bool(
                        user_input.get(CONF_ADAPTIVE_POLLING, DEFAULT_ADAPTIVE_POLLING)
                    ),
                    CONF_DELAY_THRESHOLD: int(
                        user_input.get(CONF_DELAY_THRESHOLD, DEFAULT_DELAY_THRESHOLD)
                    ),
                    CONF_COLLECTION_MODE: str(
                        user_input.get(CONF_COLLECTION_MODE, DEFAULT_COLLECTION_MODE)
                    ),
                    CONF_LEARNING: bool(
                        user_input.get(CONF_LEARNING, DEFAULT_LEARNING)
                    ),
                    CONF_DEFAULT_PRESENCE_ZONE: str(
                        user_input.get(CONF_DEFAULT_PRESENCE_ZONE) or ""
                    ),
                }
            )
        options = self.config_entry.options
        zone = options.get(CONF_DEFAULT_PRESENCE_ZONE, "")
        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=900,
                        step=10,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                probatio.Required(
                    CONF_MESSAGE_INTERVAL,
                    default=options.get(
                        CONF_MESSAGE_INTERVAL, DEFAULT_MESSAGE_INTERVAL
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_MESSAGE_INTERVAL,
                        max=3600,
                        step=60,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                probatio.Required(
                    CONF_ADAPTIVE_POLLING,
                    default=options.get(
                        CONF_ADAPTIVE_POLLING, DEFAULT_ADAPTIVE_POLLING
                    ),
                ): BooleanSelector(),
                probatio.Required(
                    CONF_DELAY_THRESHOLD,
                    default=options.get(CONF_DELAY_THRESHOLD, DEFAULT_DELAY_THRESHOLD),
                ): _number(1, 30, 1, "min"),
                probatio.Required(
                    CONF_COLLECTION_MODE,
                    default=options.get(CONF_COLLECTION_MODE, DEFAULT_COLLECTION_MODE),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=list(COLLECTION_MODES),
                        translation_key="collection_mode",
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                probatio.Required(
                    CONF_LEARNING,
                    default=options.get(CONF_LEARNING, DEFAULT_LEARNING),
                ): BooleanSelector(),
                probatio.Optional(
                    CONF_DEFAULT_PRESENCE_ZONE,
                    description={"suggested_value": zone or None},
                ): EntitySelector(EntitySelectorConfig(domain="zone")),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)


# A stop area entered by id with no departure of its own (metro, tram, bus
# operators answer per quay) is replaced by its quays, at most this many.
_MAX_ZONE_QUAYS = 8


def _stored(coords: Coords) -> dict[str, float]:
    """Return coordinates as a subentry stores them."""
    return {"latitude": coords[0], "longitude": coords[1]}


def _walk_defaults(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return the walk settings of a subentry, defaults for what is missing."""
    walk = dict(data or {})
    return {
        CONF_WALK_ENABLED: bool(walk.get(CONF_WALK_ENABLED, True)),
        CONF_ORIGIN: walk.get(CONF_ORIGIN) or DEFAULT_ORIGIN,
        CONF_WALK_MODE: walk.get(CONF_WALK_MODE) or WALK_MODES[0],
        CONF_WALK_MINUTES: walk.get(CONF_WALK_MINUTES),
        CONF_WALK_SPEED: walk.get(CONF_WALK_SPEED, DEFAULT_WALK_SPEED),
        CONF_DETOUR: walk.get(CONF_DETOUR, DEFAULT_DETOUR),
        CONF_MARGIN: walk.get(CONF_MARGIN, DEFAULT_MARGIN),
        CONF_WARN_BEFORE: walk.get(CONF_WARN_BEFORE, DEFAULT_WARN_BEFORE),
        CONF_ALERT_LINES: list(walk.get(CONF_ALERT_LINES) or []),
    }


def _number(
    low: float, high: float, step: float, unit: str | None = None
) -> NumberSelector:
    """Return a number box."""
    config = NumberSelectorConfig(
        min=low, max=high, step=step, mode=NumberSelectorMode.BOX
    )
    if unit is not None:
        config["unit_of_measurement"] = unit
    return NumberSelector(config)


def _walk_section(
    defaults: dict[str, Any], line_options: list[SelectOptionDict]
) -> section:
    """Return the collapsed walk section of the stop forms."""
    schema: dict[Any, Any] = {
        probatio.Required(
            CONF_WALK_ENABLED, default=defaults[CONF_WALK_ENABLED]
        ): BooleanSelector(),
        probatio.Required(CONF_ORIGIN, default=defaults[CONF_ORIGIN]): EntitySelector(
            EntitySelectorConfig(domain="zone")
        ),
        probatio.Required(
            CONF_WALK_MODE, default=defaults[CONF_WALK_MODE]
        ): SelectSelector(
            SelectSelectorConfig(
                options=list(WALK_MODES),
                translation_key="walk_mode",
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
    }
    minutes_key = (
        probatio.Optional(
            CONF_WALK_MINUTES,
            description={"suggested_value": defaults[CONF_WALK_MINUTES]},
        )
        if defaults[CONF_WALK_MINUTES]
        else probatio.Optional(CONF_WALK_MINUTES)
    )
    schema[minutes_key] = _number(1, 120, 1, "min")
    schema[probatio.Required(CONF_WALK_SPEED, default=defaults[CONF_WALK_SPEED])] = (
        _number(2, 8, 0.1, "km/h")
    )
    schema[probatio.Required(CONF_DETOUR, default=defaults[CONF_DETOUR])] = _number(
        1, 2, 0.05
    )
    schema[probatio.Required(CONF_MARGIN, default=defaults[CONF_MARGIN])] = _number(
        0, 30, 1, "min"
    )
    schema[probatio.Required(CONF_WARN_BEFORE, default=defaults[CONF_WARN_BEFORE])] = (
        _number(0, 30, 1, "min")
    )
    if line_options:
        known = {option["value"] for option in line_options}
        schema[
            probatio.Optional(
                CONF_ALERT_LINES,
                default=[line for line in defaults[CONF_ALERT_LINES] if line in known],
            )
        ] = SelectSelector(SelectSelectorConfig(options=line_options, multiple=True))
    return section(probatio.Schema(schema), {"collapsed": True})


def _walk_data(
    hass: HomeAssistant, walk_input: Mapping[str, Any] | None
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return the walk settings to store, and the form errors."""
    walk = _walk_defaults(walk_input)
    errors: dict[str, str] = {}
    if walk[CONF_WALK_ENABLED]:
        if (
            walk[CONF_ORIGIN] != DEFAULT_ORIGIN
            and hass.states.get(walk[CONF_ORIGIN]) is None
        ):
            errors["base"] = "origin_not_found"
        elif walk[CONF_WALK_MODE] == WALK_MODE_MANUAL and not walk[CONF_WALK_MINUTES]:
            errors["base"] = "walk_minutes_required"
    data: dict[str, Any] = {
        CONF_WALK_ENABLED: walk[CONF_WALK_ENABLED],
        CONF_ORIGIN: str(walk[CONF_ORIGIN]),
        CONF_WALK_MODE: str(walk[CONF_WALK_MODE]),
        CONF_WALK_SPEED: float(walk[CONF_WALK_SPEED]),
        CONF_DETOUR: float(walk[CONF_DETOUR]),
        CONF_MARGIN: int(walk[CONF_MARGIN]),
        CONF_WARN_BEFORE: int(walk[CONF_WARN_BEFORE]),
        CONF_ALERT_LINES: [str(line) for line in walk[CONF_ALERT_LINES]],
    }
    if walk[CONF_WALK_MINUTES]:
        data[CONF_WALK_MINUTES] = int(walk[CONF_WALK_MINUTES])
    return data, errors


def _collection_defaults(
    data: Mapping[str, Any] | None, presence_zone: str | None
) -> dict[str, Any]:
    """Return the collection settings of a subentry, defaults for what is missing."""
    section = dict(data or {})
    zone = section.get(CONF_PRESENCE_ZONE, presence_zone)
    return {
        CONF_DEMAND_ENTITIES: [str(e) for e in section.get(CONF_DEMAND_ENTITIES) or []],
        CONF_PRESENCE_ZONE: zone or None,
    }


def _collection_section(defaults: dict[str, Any]) -> section:
    """Return the collapsed smart collection section of the stop forms."""
    return section(
        probatio.Schema(
            {
                probatio.Optional(
                    CONF_DEMAND_ENTITIES, default=defaults[CONF_DEMAND_ENTITIES]
                ): EntitySelector(
                    EntitySelectorConfig(domain=list(DEMAND_DOMAINS), multiple=True)
                ),
                probatio.Optional(
                    CONF_PRESENCE_ZONE,
                    description={"suggested_value": defaults[CONF_PRESENCE_ZONE]},
                ): EntitySelector(EntitySelectorConfig(domain="zone")),
            }
        ),
        {"collapsed": True},
    )


def _collection_data(user_input: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return the collection settings to store."""
    section_input = dict(user_input or {})
    zone = section_input.get(CONF_PRESENCE_ZONE)
    return {
        CONF_DEMAND_ENTITIES: [
            str(entity_id)
            for entity_id in section_input.get(CONF_DEMAND_ENTITIES) or []
        ],
        CONF_PRESENCE_ZONE: str(zone) if zone else None,
    }


def _presence_default(entry: ConfigEntry, walk: Mapping[str, Any] | None) -> str | None:
    """Return the presence zone a new stop gets.

    The walk's origin, else the entry's default zone (none for an entry
    migrated from before 1.2).
    """
    walk_data = dict(walk or {})
    if walk_data.get(CONF_WALK_ENABLED, True) and walk_data.get(CONF_ORIGIN):
        return str(walk_data[CONF_ORIGIN])
    zone = entry.options.get(CONF_DEFAULT_PRESENCE_ZONE, "")
    return str(zone) if zone else None


async def _async_quay_coords(
    hass: HomeAssistant, refs: list[str]
) -> dict[str, dict[str, float]]:
    """Look up the coordinates of quays in open data; none on failure."""
    by_stop_id = {
        stop_id: ref for ref in refs if (stop_id := stop_id_from_monitoring_ref(ref))
    }
    if not by_stop_id:
        return {}
    try:
        found = await OpenDataClient(async_get_clientsession(hass)).stop_coordinates(
            sorted(by_stop_id)
        )
    except PrimError as err:
        _LOGGER.debug("Stop coordinates unavailable: %s", err)
        return {}
    return {by_stop_id[stop_id]: _stored(coords) for stop_id, coords in found.items()}


def _group_stops(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Group open data rows by stop (name and town).

    Stop ids that do not convert to a SIRI reference are dropped here, and a
    stop left with none is not offered: picking it would lead to a form
    with nothing to correct.
    """
    groups: dict[str, dict[str, Any]] = {}
    for record in records:
        name = record.get("stop_name") or "?"
        commune = record.get("nom_commune") or ""
        key = f"{name}|{commune}"
        group = groups.setdefault(
            key,
            {
                "name": name,
                "commune": commune,
                "refs": {},
                "lines": {},
                "modes": set(),
                "coords": {},
            },
        )
        stop_id = record.get("stop_id")
        if isinstance(stop_id, str):
            try:
                ref = monitoring_ref_from_stop_id(stop_id)
            except ValueError:
                _LOGGER.debug("Skipping unrecognised stop id %s", stop_id)
            else:
                group["refs"][stop_id] = ref
                if (coords := coords_from_row(record)) is not None:
                    group["coords"].setdefault(ref, _stored(coords))
        line_id = line_id_from_ref(record.get("id"))
        if line_id:
            group["lines"][line_id] = (
                record.get("shortname") or record.get("route_long_name") or line_id
            )
        if record.get("mode"):
            group["modes"].add(_MODE_LABELS.get(record["mode"], record["mode"]))
    return {key: group for key, group in groups.items() if group["refs"]}


@dataclass(slots=True)
class _ZoneQuay:
    """A quay of a stop area entered by id."""

    label: str
    ref: str
    name: str
    coords: Coords | None
    departures: list[dict[str, Any]] = field(default_factory=list)


class StopSubentryFlow(ConfigSubentryFlow):
    """Add or edit a monitored stop."""

    def __init__(self) -> None:
        """Start with no search result."""
        self._groups: dict[str, dict[str, Any]] = {}
        self._selected: dict[str, Any] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Search a stop by name, or take an IDFM / SIRI identifier."""
        errors: dict[str, str] = {}
        if user_input is not None:
            query = user_input[CONF_QUERY].strip()
            if query.upper().startswith(("STIF:", "IDFM:")):
                try:
                    ref = monitoring_ref_from_stop_id(query)
                except ValueError:
                    errors[CONF_QUERY] = "invalid_stop_id"
                else:
                    self._selected = await self._async_select_by_id(query, ref)
                    return await self.async_step_configure()
            else:
                client = OpenDataClient(async_get_clientsession(self.hass))
                try:
                    self._groups = _group_stops(await client.search_stops(query))
                except PrimError:
                    errors["base"] = "cannot_connect"
                else:
                    if not self._groups:
                        errors[CONF_QUERY] = "no_stop_found"
                    else:
                        return await self.async_step_select()

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_QUERY): TextSelector()}
            ),
            errors=errors,
        )

    def _sync_off(self) -> bool:
        """Return True while the entry's sync is off: no request to send.

        Then the flow sends only the open data search by name the user
        types (documented): no stop-monitoring probe, no lookup of lines,
        quays or coordinates. The coordinator fills those in once the sync
        is back on.
        """
        runtime = getattr(self._get_entry(), "runtime_data", None)
        return isinstance(runtime, IdfMobiliteRuntime) and not runtime.sync.active

    def _client(self) -> PrimClient:
        """Return a PRIM client with the entry's key.

        With the entry's quota tracker when it is loaded: a 429 in progress
        holds the probes back, and they count in the quota sensors.
        """
        entry = self._get_entry()
        runtime = getattr(entry, "runtime_data", None)
        quota = runtime.quota if isinstance(runtime, IdfMobiliteRuntime) else None
        return PrimClient(
            async_get_clientsession(self.hass), entry.data[CONF_API_KEY], quota
        )

    async def _async_probe(
        self, client: PrimClient, ref: str
    ) -> list[dict[str, Any]] | None:
        """Return the departures at a reference now, None when PRIM fails."""
        try:
            payload = await client.stop_monitoring(ref)
        except PrimError as err:
            _LOGGER.debug("Cannot list the departures of %s: %s", ref, err)
            return None
        return parse_stop_monitoring(payload, dt_util.utcnow())

    async def _async_select_by_id(self, query: str, ref: str) -> dict[str, Any]:
        """Describe a stop entered by id: its lines, quays and coordinates.

        No open data row describes such a stop: one stop-monitoring call
        gives the line filter something to offer and the messages lines to
        follow. A stop area that answers nothing (metro, tram and bus
        operators answer per quay) is replaced by its quays when one of them
        has departures; at night nothing is replaced. A failure only leaves
        the lists empty; the coordinator then follows the lines it sees.
        With the sync off nothing is asked: the stop is saved as entered.
        """
        if self._sync_off():
            return {
                "name": query,
                "commune": "",
                "refs": {ref: ref},
                "lines": {},
                "modes": set(),
                "coords": {},
            }
        client = self._client()
        departures = await self._async_probe(client, ref) or []
        refs: dict[str, str] = {ref: ref}
        coords: dict[str, dict[str, float]] = {}
        name = query
        zone = ref.split(":")[3] if ref.startswith("STIF:StopArea:SP:") else None
        if not departures and zone is not None:
            quays = await self._async_zone_quays(client, zone)
            if quays:
                refs = {quay.label: quay.ref for quay in quays}
                coords = {q.ref: _stored(q.coords) for q in quays if q.coords}
                departures = [dep for quay in quays for dep in quay.departures]
                name = quays[0].name or query
        if not coords:
            coords = await _async_quay_coords(self.hass, list(refs.values()))
        line_ids = sorted({dep["line_id"] for dep in departures if dep["line_id"]})
        return {
            "name": name,
            "commune": "",
            "refs": refs,
            "lines": await _line_labels(self.hass, self._get_entry(), line_ids),
            "modes": set(),
            "coords": coords,
        }

    async def _async_zone_quays(self, client: PrimClient, zone: str) -> list[_ZoneQuay]:
        """Return the quays of a stop area that have departures now.

        Empty when open data fails or no quay answers.
        """
        try:
            rows = await OpenDataClient(
                async_get_clientsession(self.hass)
            ).quays_of_zone(zone)
        except PrimError as err:
            _LOGGER.debug("Quays of stop area %s unavailable: %s", zone, err)
            return []
        quays: dict[str, _ZoneQuay] = {}
        for row in rows:
            quay_id = str(row.get("arrid") or "")
            if not (quay_id.isascii() and quay_id.isdigit()):
                continue
            name = str(row.get("arrname") or "")
            label = f"{quay_id} — {name or quay_id}"
            if row.get("arrtype"):
                label += f" ({row['arrtype']})"
            quays.setdefault(
                quay_id,
                _ZoneQuay(
                    label, f"STIF:StopPoint:Q:{quay_id}:", name, coords_from_row(row)
                ),
            )
        wanted = list(quays.values())[:_MAX_ZONE_QUAYS]
        answers = await asyncio.gather(
            *(self._async_probe(client, quay.ref) for quay in wanted)
        )
        for quay, departures in zip(wanted, answers, strict=True):
            quay.departures = departures or []
        return [quay for quay in wanted if quay.departures]

    async def async_step_select(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick the stop among the results."""
        if user_input is not None:
            self._selected = self._groups[user_input[CONF_STOP]]
            return await self.async_step_configure()

        options = [
            SelectOptionDict(
                value=key,
                label=(
                    f"{group['name']} — {group['commune']} · "
                    f"{', '.join(sorted(group['modes']))} "
                    f"{', '.join(sorted(group['lines'].values()))}"
                ),
            )
            for key, group in sorted(self._groups.items())
        ]
        return self.async_show_form(
            step_id="select",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_STOP): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.LIST
                        )
                    )
                }
            ),
        )

    async def async_step_configure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose quays, lines, name and number of departures."""
        selected = self._selected
        if selected is None:
            return self.async_abort(reason="unknown")
        refs_by_id: dict[str, str] = selected["refs"]
        quay_options = [
            SelectOptionDict(value=stop_id, label=stop_id)
            for stop_id in sorted(refs_by_id)
        ]
        line_options = [
            SelectOptionDict(value=line_id, label=label)
            for line_id, label in sorted(
                selected["lines"].items(), key=lambda kv: kv[1]
            )
        ]

        errors: dict[str, str] = {}
        walk: dict[str, Any] = {}
        if user_input is not None:
            walk, errors = _walk_data(self.hass, user_input.get(CONF_WALK))
        if user_input is not None and not errors:
            quays = [
                quay
                for quay in user_input.get(CONF_MONITORING_REFS) or []
                if quay in refs_by_id
            ] or list(refs_by_id)
            refs = sorted({refs_by_id[quay] for quay in quays})
            # One quay shared with a stop already monitored is a duplicate:
            # it would be polled twice and shown on two devices.
            for subentry in self._get_entry().subentries.values():
                if subentry.subentry_type == SUBENTRY_STOP and set(refs) & set(
                    subentry.data.get(CONF_MONITORING_REFS, [])
                ):
                    return self.async_abort(reason="already_configured")
            name = user_input[CONF_NAME].strip() or selected["name"]
            return self.async_create_entry(
                title=name,
                unique_id=",".join(refs),
                data={
                    CONF_STOP_NAME: selected["name"],
                    CONF_COMMUNE: selected["commune"],
                    CONF_MONITORING_REFS: refs,
                    CONF_STOP_LINES: sorted(selected["lines"]),
                    CONF_LINES: user_input.get(CONF_LINES, []),
                    CONF_MAX_DEPARTURES: int(user_input[CONF_MAX_DEPARTURES]),
                    # For the walking time; never published.
                    CONF_QUAY_COORDS: {
                        ref: coords
                        for ref, coords in selected.get("coords", {}).items()
                        if ref in refs
                    },
                    CONF_WALK: walk,
                    CONF_COLLECTION: _collection_data(user_input.get(CONF_COLLECTION)),
                },
            )

        schema: dict[Any, Any] = {
            probatio.Required(CONF_NAME, default=selected["name"]): TextSelector(),
        }
        if len(quay_options) > 1:
            schema[
                probatio.Optional(
                    CONF_MONITORING_REFS, default=[o["value"] for o in quay_options]
                )
            ] = SelectSelector(
                SelectSelectorConfig(options=quay_options, multiple=True)
            )
        if line_options:
            schema[probatio.Optional(CONF_LINES, default=[])] = SelectSelector(
                SelectSelectorConfig(options=line_options, multiple=True)
            )
        schema[
            probatio.Required(CONF_MAX_DEPARTURES, default=DEFAULT_MAX_DEPARTURES)
        ] = NumberSelector(
            NumberSelectorConfig(min=1, max=30, step=1, mode=NumberSelectorMode.BOX)
        )
        schema[probatio.Required(CONF_WALK, default={})] = _walk_section(
            _walk_defaults(walk or (user_input or {}).get(CONF_WALK)), line_options
        )
        schema[probatio.Required(CONF_COLLECTION, default={})] = _collection_section(
            _collection_defaults(
                (user_input or {}).get(CONF_COLLECTION),
                # The walk typed in, else the entry's default zone (none for
                # an entry migrated from 1.1: it must poll as before).
                _presence_default(self._get_entry(), (user_input or {}).get(CONF_WALK)),
            )
        )
        return self.async_show_form(
            step_id="configure",
            data_schema=probatio.Schema(schema),
            errors=errors,
            description_placeholders={
                "stop": f"{selected['name']} ({selected['commune']})"
                if selected["commune"]
                else selected["name"]
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit the line filter, name and number of departures of a stop."""
        subentry = self._get_reconfigure_subentry()
        data = subentry.data
        errors: dict[str, str] = {}
        if user_input is not None:
            walk, errors = _walk_data(self.hass, user_input.get(CONF_WALK))
            if not errors:
                coords = dict(data.get(CONF_QUAY_COORDS) or {})
                refs = list(data.get(CONF_MONITORING_REFS, []))
                if not self._sync_off() and (
                    missing := [ref for ref in refs if ref not in coords]
                ):
                    # Stops added before the coordinates were kept, or by id:
                    # saved now, with the reload the reconfiguration does.
                    coords.update(await _async_quay_coords(self.hass, missing))
                return self.async_update_and_abort(
                    self._get_entry(),
                    subentry,
                    title=user_input[CONF_NAME].strip() or subentry.title,
                    data={
                        **data,
                        CONF_LINES: user_input.get(CONF_LINES, []),
                        CONF_MAX_DEPARTURES: int(user_input[CONF_MAX_DEPARTURES]),
                        CONF_QUAY_COORDS: coords,
                        CONF_WALK: walk,
                        CONF_COLLECTION: _collection_data(
                            user_input.get(CONF_COLLECTION)
                        ),
                    },
                )

        line_ids = sorted({*data.get(CONF_STOP_LINES, []), *data.get(CONF_LINES, [])})
        labels = await _line_labels(
            self.hass, self._get_entry(), line_ids, ask=not self._sync_off()
        )
        line_options = [
            SelectOptionDict(value=line_id, label=labels[line_id])
            for line_id in sorted(line_ids, key=lambda lid: labels[lid])
        ]
        schema: dict[Any, Any] = {
            probatio.Required(CONF_NAME, default=subentry.title): TextSelector(),
        }
        if line_options:
            schema[probatio.Optional(CONF_LINES, default=data.get(CONF_LINES, []))] = (
                SelectSelector(
                    SelectSelectorConfig(options=line_options, multiple=True)
                )
            )
        schema[
            probatio.Required(
                CONF_MAX_DEPARTURES,
                default=data.get(CONF_MAX_DEPARTURES, DEFAULT_MAX_DEPARTURES),
            )
        ] = NumberSelector(
            NumberSelectorConfig(min=1, max=30, step=1, mode=NumberSelectorMode.BOX)
        )
        schema[probatio.Required(CONF_WALK, default={})] = _walk_section(
            _walk_defaults((user_input or {}).get(CONF_WALK) or data.get(CONF_WALK)),
            line_options,
        )
        stored = data.get(CONF_COLLECTION)
        schema[probatio.Required(CONF_COLLECTION, default={})] = _collection_section(
            _collection_defaults(
                (user_input or {}).get(CONF_COLLECTION) or stored,
                None
                if isinstance(stored, dict)
                else _presence_default(self._get_entry(), {}),
            )
        )
        return self.async_show_form(
            step_id="reconfigure", data_schema=probatio.Schema(schema), errors=errors
        )

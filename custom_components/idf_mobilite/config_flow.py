"""Config flow: the API key, then one subentry per monitored stop."""

from __future__ import annotations

from collections.abc import Mapping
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
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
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
    CONF_ADAPTIVE_POLLING,
    CONF_COMMUNE,
    CONF_LINES,
    CONF_MAX_DEPARTURES,
    CONF_MESSAGE_INTERVAL,
    CONF_MONITORING_REFS,
    CONF_QUAY_COORDS,
    CONF_SCAN_INTERVAL,
    CONF_STOP_LINES,
    CONF_STOP_NAME,
    DEFAULT_ADAPTIVE_POLLING,
    DEFAULT_MAX_DEPARTURES,
    DEFAULT_MESSAGE_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_MESSAGE_INTERVAL,
    MIN_SCAN_INTERVAL,
    SUBENTRY_STOP,
    VALIDATION_MONITORING_REF,
)
from .coordinator import IdfMobiliteRuntime, line_attributes
from .parser import line_id_from_ref, monitoring_ref_from_stop_id, parse_stop_monitoring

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
    hass: HomeAssistant, entry: ConfigEntry, line_ids: list[str]
) -> dict[str, str]:
    """Return the signage label of each line, its id when none is known.

    From the running coordinator when it knows the line, else from the open
    data reference; a failure there only costs the labels.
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
    if missing:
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
                    title="Île-de-France Mobilités", data={CONF_API_KEY: api_key}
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
                }
            )
        options = self.config_entry.options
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
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)


def _coordinate(value: Any, bound: float) -> float | None:
    """Return a coordinate within its bound, None when unusable."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if -bound <= number <= bound else None


def _coordinates(record: dict[str, Any]) -> dict[str, float] | None:
    """Return the position of a quay from an open data row.

    pointgeo ({"lat", "lon"}) first, else stop_lat / stop_lon.
    """
    point = record.get("pointgeo")
    point = point if isinstance(point, dict) else {}
    latitude = _coordinate(point.get("lat", record.get("stop_lat")), 90)
    longitude = _coordinate(point.get("lon", record.get("stop_lon")), 180)
    if latitude is None or longitude is None:
        return None
    return {"latitude": latitude, "longitude": longitude}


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
                if (coords := _coordinates(record)) is not None:
                    group["coords"].setdefault(ref, coords)
        line_id = line_id_from_ref(record.get("id"))
        if line_id:
            group["lines"][line_id] = (
                record.get("shortname") or record.get("route_long_name") or line_id
            )
        if record.get("mode"):
            group["modes"].add(_MODE_LABELS.get(record["mode"], record["mode"]))
    return {key: group for key, group in groups.items() if group["refs"]}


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
                    self._selected = {
                        "name": query,
                        "commune": "",
                        "refs": {ref: ref},
                        "lines": await self._async_discover_lines(ref),
                        "modes": set(),
                    }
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

    async def _async_discover_lines(self, ref: str) -> dict[str, str]:
        """Return the lines seen at a stop entered by id, with their labels.

        No open data row describes such a stop: one stop-monitoring call
        gives the line filter something to offer and the messages lines to
        follow. A failure only leaves the list empty; the coordinator then
        follows the lines it sees in the departures.
        """
        entry = self._get_entry()
        client = PrimClient(
            async_get_clientsession(self.hass), entry.data[CONF_API_KEY]
        )
        try:
            payload = await client.stop_monitoring(ref)
        except PrimError as err:
            _LOGGER.debug("Cannot list the lines of %s: %s", ref, err)
            return {}
        line_ids = sorted(
            {
                dep["line_id"]
                for dep in parse_stop_monitoring(payload, dt_util.utcnow())
                if dep["line_id"]
            }
        )
        return await _line_labels(self.hass, entry, line_ids)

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

        if user_input is not None:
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
                    # Kept for the walking time to come; never published.
                    CONF_QUAY_COORDS: {
                        ref: coords
                        for ref, coords in selected.get("coords", {}).items()
                        if ref in refs
                    },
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
        return self.async_show_form(
            step_id="configure",
            data_schema=probatio.Schema(schema),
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
        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                title=user_input[CONF_NAME].strip() or subentry.title,
                data={
                    **data,
                    CONF_LINES: user_input.get(CONF_LINES, []),
                    CONF_MAX_DEPARTURES: int(user_input[CONF_MAX_DEPARTURES]),
                },
            )

        line_ids = sorted({*data.get(CONF_STOP_LINES, []), *data.get(CONF_LINES, [])})
        labels = await _line_labels(self.hass, self._get_entry(), line_ids)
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
        return self.async_show_form(
            step_id="reconfigure", data_schema=probatio.Schema(schema)
        )

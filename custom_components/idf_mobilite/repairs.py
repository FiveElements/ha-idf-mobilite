"""Repair flow: from polling driven by automations to the sync or smart collection."""

from __future__ import annotations

from typing import Any

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    COLLECTION_MODES,
    CONF_COLLECTION_MODE,
    CONF_DEFAULT_PRESENCE_ZONE,
    DEFAULT_COLLECTION_MODE,
    DEFAULT_PRESENCE_ZONE,
    DEFAULT_SYNC_DURATION,
    SYNC_OFF,
)
from .coordinator import IdfMobiliteRuntime
from .sync import sync_store


class CollectorMigrationFlow(RepairsFlow):
    """Turn periodic polling back on, asleep until asked or smart.

    Two ways out of polling disabled plus an automation calling
    update_entity: the situational sync (off until an automation, a button
    or an action turns it on, for good or for a while), or the smart
    collection. The user's automation is never touched: the forms ask the
    user to turn it off.
    """

    def __init__(self, entry: ConfigEntry | None) -> None:
        """Remember the entry to migrate."""
        self._entry = entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Offer the situational sync or the smart collection."""
        if self._entry is None:
            return self.async_abort(reason="entry_not_found")
        return self.async_show_menu(step_id="init", menu_options=["sync", "smart"])

    async def async_step_sync(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Sync off, then polling on: the reload starts asleep, no request."""
        entry = self._entry
        if entry is None:
            return self.async_abort(reason="entry_not_found")
        if user_input is not None:
            # The order matters: the store says "off" before the update
            # reloads the entry, so the reload asks PRIM nothing.
            runtime = getattr(entry, "runtime_data", None)
            if entry.state is ConfigEntryState.LOADED and isinstance(
                runtime, IdfMobiliteRuntime
            ):
                await runtime.sync.async_set(SYNC_OFF)
            else:
                store = sync_store(self.hass, entry.entry_id)
                stored = await store.async_load()
                duration = stored.get("duration") if isinstance(stored, dict) else None
                await store.async_save(
                    {
                        "mode": SYNC_OFF,
                        "until": None,
                        "duration": duration
                        if isinstance(duration, int)
                        else DEFAULT_SYNC_DURATION,
                    }
                )
            self.hass.config_entries.async_update_entry(
                entry, pref_disable_polling=False
            )
            return self.async_create_entry(data={})
        return self.async_show_form(step_id="sync", data_schema=probatio.Schema({}))

    async def async_step_smart(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Ask for the mode and the presence zone, then enable polling."""
        entry = self._entry
        if entry is None:
            return self.async_abort(reason="entry_not_found")
        if user_input is not None:
            zone = user_input.get(CONF_DEFAULT_PRESENCE_ZONE) or ""
            # One update, one reload (the update listener).
            self.hass.config_entries.async_update_entry(
                entry,
                pref_disable_polling=False,
                options={
                    **entry.options,
                    CONF_COLLECTION_MODE: str(user_input[CONF_COLLECTION_MODE]),
                    CONF_DEFAULT_PRESENCE_ZONE: str(zone),
                },
            )
            return self.async_create_entry(data={})
        tracked = bool(self.hass.states.async_all("person"))
        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_COLLECTION_MODE, default=DEFAULT_COLLECTION_MODE
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=list(COLLECTION_MODES),
                        translation_key="collection_mode",
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                probatio.Optional(
                    CONF_DEFAULT_PRESENCE_ZONE,
                    description={
                        "suggested_value": DEFAULT_PRESENCE_ZONE if tracked else None
                    },
                ): EntitySelector(EntitySelectorConfig(domain="zone")),
            }
        )
        return self.async_show_form(step_id="smart", data_schema=schema)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the flow of a repair issue."""
    entry_id = str((data or {}).get("entry_id") or "")
    return CollectorMigrationFlow(hass.config_entries.async_get_entry(entry_id))

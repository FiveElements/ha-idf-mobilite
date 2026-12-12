"""Repair flow: from polling driven by automations to smart collection."""

from __future__ import annotations

from typing import Any

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntry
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
)


class CollectorMigrationFlow(RepairsFlow):
    """Turn periodic polling back on, with a collection mode.

    The user's automation is never touched: the form asks the user to turn
    it off. Left on, its update_entity calls only keep their stop hot.
    """

    def __init__(self, entry: ConfigEntry | None) -> None:
        """Remember the entry to migrate."""
        self._entry = entry

    async def async_step_init(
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
        return self.async_show_form(step_id="init", data_schema=schema)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the flow of a repair issue."""
    entry_id = str((data or {}).get("entry_id") or "")
    return CollectorMigrationFlow(hass.config_entries.async_get_entry(entry_id))

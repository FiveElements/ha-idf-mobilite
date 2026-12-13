"""Repair issues: a PRIM quota running low (exhausted for the day included).

An exhausted quota calls for the same action as a low one (fewer quays or
lines, wider intervals): one issue, quota_low, whose remaining count says
0, and a warning in the log. A repair issue that asks nothing of the user
would only be noise.
"""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .api import API_NAMES, ApiName, QuotaTracker
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Raised below LOW_SHARE of the daily quota, lifted above CLEAR_SHARE: the
# gap keeps an issue from blinking at each request around the threshold.
LOW_SHARE: Final = 0.10
CLEAR_SHARE: Final = 0.20
# How the families read in the issue text.
API_LABELS: Final[dict[ApiName, str]] = {
    "stop_monitoring": "stop-monitoring",
    "general_message": "general-message",
    "navitia": "Navitia",
    "disruptions_bulk": "disruptions_bulk",
}


class QuotaIssues:
    """Raise and lift the quota issues of one entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str, quota: QuotaTracker) -> None:
        """Watch a tracker."""
        self.hass = hass
        self.entry_id = entry_id
        self.quota = quota
        self._raised: set[str] = set()
        # What each raised issue says: raised again when it changes.
        self._placeholders: dict[str, dict[str, str]] = {}
        self._exhausted: set[ApiName] = set()

    def issue_id(self, kind: str, api: ApiName) -> str:
        """Return the id of an issue of this entry."""
        return f"{kind}_{api}_{self.entry_id}"

    @callback
    def async_start(self) -> Callable[[], None]:
        """Follow the tracker; return what stops and clears everything."""
        remove = self.quota.add_listener(self._async_check)

        def stop() -> None:
            remove()
            for issue_id in self._raised:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            self._raised.clear()
            self._placeholders.clear()

        return stop

    @callback
    def _async_check(self) -> None:
        """Compare each family with the thresholds."""
        for api in API_NAMES:
            snap = self.quota.snapshot(api)
            if snap is None:
                continue
            stretch = self.quota.stretch(api)
            share = (
                snap.remaining_day / snap.limit_day
                if snap.limit_day and snap.remaining_day is not None
                else None
            )
            low_id = self.issue_id("quota_low", api)
            exhausted = self.quota.daily_blocked(api)
            low = (share is not None and share < LOW_SHARE) or stretch > 1 or exhausted
            cleared = (
                (share is None or share > CLEAR_SHARE)
                and stretch <= 1
                and not exhausted
            )
            placeholders = {
                "api": API_LABELS[api],
                "remaining": str(
                    snap.remaining_day if snap.remaining_day is not None else "?"
                ),
                "limit": str(snap.limit_day if snap.limit_day is not None else "?"),
                "until": dt_util.as_local(self.quota.reset_horizon(api)).strftime(
                    "%H:%M"
                ),
            }
            if exhausted and api not in self._exhausted:
                _LOGGER.warning(
                    "PRIM daily quota of %s exhausted: retried later on its own",
                    API_LABELS[api],
                )
            if exhausted:
                self._exhausted.add(api)
            else:
                self._exhausted.discard(api)
            if low and (
                low_id not in self._raised
                or self._placeholders.get(low_id) != placeholders
            ):
                # Raised again when its figures or its end change: "until"
                # must not keep the hour of the first time.
                self._raise(low_id, "quota_low", ir.IssueSeverity.WARNING, placeholders)
            elif cleared and low_id in self._raised:
                self._lift(low_id)

    def _raise(
        self,
        issue_id: str,
        key: str,
        severity: ir.IssueSeverity,
        placeholders: dict[str, str],
    ) -> None:
        """Create an issue."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=severity,
            translation_key=key,
            translation_placeholders=placeholders,
        )
        self._raised.add(issue_id)
        self._placeholders[issue_id] = placeholders

    def _lift(self, issue_id: str) -> None:
        """Delete an issue."""
        ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._raised.discard(issue_id)
        self._placeholders.pop(issue_id, None)

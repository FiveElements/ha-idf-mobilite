"""Constants for the Île-de-France Mobilités (PRIM) integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "idf_mobilite"

PRIM_BASE_URL: Final = "https://prim.iledefrance-mobilites.fr/marketplace"
OPENDATA_BASE_URL: Final = (
    "https://data.iledefrance-mobilites.fr/api/explore/v2.1/catalog/datasets"
)

ATTRIBUTION: Final = "Données Île-de-France Mobilités (PRIM)"
MANUFACTURER: Final = "Île-de-France Mobilités"

# One subentry per monitored stop.
SUBENTRY_STOP: Final = "stop"

CONF_STOP_NAME: Final = "stop_name"
CONF_COMMUNE: Final = "commune"
CONF_MONITORING_REFS: Final = "monitoring_refs"
CONF_STOP_LINES: Final = "stop_lines"
CONF_LINES: Final = "lines"
CONF_MAX_DEPARTURES: Final = "max_departures"

CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_MESSAGE_INTERVAL: Final = "message_interval"

DEFAULT_SCAN_INTERVAL: Final = 60
DEFAULT_MESSAGE_INTERVAL: Final = 300
DEFAULT_MAX_DEPARTURES: Final = 10
MIN_SCAN_INTERVAL: Final = 30
MIN_MESSAGE_INTERVAL: Final = 120

# A large interchange that always has departures: validating a key there
# cannot fail for want of traffic at some quiet suburban stop.
VALIDATION_MONITORING_REF: Final = "STIF:StopArea:SP:45102:"

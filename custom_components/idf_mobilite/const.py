"""Constants for the Île-de-France Mobilités (PRIM) integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "idf_mobilite"

PRIM_BASE_URL: Final = "https://prim.iledefrance-mobilites.fr/marketplace"
OPENDATA_BASE_URL: Final = (
    "https://data.iledefrance-mobilites.fr/api/explore/v2.1/catalog/datasets"
)

PRIM_PORTAL_URL: Final = "https://prim.iledefrance-mobilites.fr"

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

# Coordinates of each monitored quay, for the walking time
# ({monitoring_ref: {"latitude": float, "longitude": float}}). Redacted in
# diagnostics and never published: a stop near home says where home is.
CONF_QUAY_COORDS: Final = "quay_coords"

# Walk from a zone to the stop (section "walk" of the stop subentry).
CONF_WALK: Final = "walk"
CONF_WALK_ENABLED: Final = "enabled"
CONF_ORIGIN: Final = "origin"
CONF_WALK_MODE: Final = "mode"
CONF_WALK_MINUTES: Final = "walk_minutes"
CONF_WALK_SPEED: Final = "speed"
CONF_DETOUR: Final = "detour"
CONF_MARGIN: Final = "margin"
CONF_WARN_BEFORE: Final = "warn_before"
CONF_ALERT_LINES: Final = "alert_lines"

WALK_MODE_ESTIMATE: Final = "estimate"
WALK_MODE_MANUAL: Final = "manual"
WALK_MODES: Final = [WALK_MODE_ESTIMATE, WALK_MODE_MANUAL]

DEFAULT_ORIGIN: Final = "zone.home"
DEFAULT_WALK_SPEED: Final = 4.5  # km/h
DEFAULT_DETOUR: Final = 1.3
DEFAULT_MARGIN: Final = 2  # min: reaching the platform, a ticket
DEFAULT_WARN_BEFORE: Final = 5  # min

# Entry option: delay from which a departure_delayed event fires.
CONF_DELAY_THRESHOLD: Final = "delay_threshold"
DEFAULT_DELAY_THRESHOLD: Final = 5

# idf_mobilite.refresh refuses to poll again this soon after a poll: an
# automation calling it in a loop cannot burn the quota.
REFRESH_COOLDOWN_SECONDS: Final = 20

# Fired on the bus with every event of a stop's event entity, with the
# device id: a blueprint picks a stop by device, not by entity id.
BUS_EVENT: Final = "idf_mobilite_event"

CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_MESSAGE_INTERVAL: Final = "message_interval"
CONF_ADAPTIVE_POLLING: Final = "adaptive_polling"

DEFAULT_SCAN_INTERVAL: Final = 60
DEFAULT_MESSAGE_INTERVAL: Final = 300
DEFAULT_MAX_DEPARTURES: Final = 10
MIN_SCAN_INTERVAL: Final = 30
MIN_MESSAGE_INTERVAL: Final = 120
DEFAULT_ADAPTIVE_POLLING: Final = True

# Version of the attribute contract of the next_departure sensor with the
# Lovelace cards. Raised only if a key ever had to go or change type; adding
# a key leaves it at 1.
CONTRACT_VERSION: Final = 1

# A large interchange that always has departures: validating a key there
# cannot fail for want of traffic at some quiet suburban stop.
VALIDATION_MONITORING_REF: Final = "STIF:StopArea:SP:45102:"

"""Constants for the Falcon Home Assistant integration."""

from __future__ import annotations

DOMAIN = "falcon"

# Auth flow is built and unit-tested, gated behind this constant for v1 until firmware ships auth.
AUTH_ENABLED = False

CONF_HOST = "host"
CONF_PORT = "port"
CONF_MAC = "mac"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"

DEFAULT_WS_PORT = 80
DEFAULT_WS_PATH = "/rpc"
MDNS_SERVICE_TYPE = "_falcon._tcp.local."
MDNS_BROWSE_TIMEOUT_SECONDS = 5.0

WATCHDOG_INTERVAL_SECONDS = 300.0  # 5-minute Falcon.GetStatus watchdog
DISCONNECT_GRACE_SECONDS = 10.0
RECONNECT_BACKOFF_SECONDS: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0, 60.0)

PLATFORMS: tuple[str, ...] = ("binary_sensor", "cover", "sensor")

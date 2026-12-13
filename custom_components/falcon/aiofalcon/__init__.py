"""Async WebSocket JSON-RPC 2.0 client library for Falcon devices (zero HA imports)."""

from .device import FalconDevice
from .discovery import (
    FALCON_ID_PREFIX,
    SUPPORTED_API_VERSIONS,
    DiscoveredFalcon,
    format_device_id,
    name_from_config,
    normalize_mac,
    parse_mdns_properties,
    unique_id_from_device_id,
    unique_id_from_device_info,
    validate_device_info,
)
from .exceptions import (
    FalconAuthError,
    FalconConnectionError,
    FalconError,
    FalconIdentityError,
    FalconRpcError,
    FalconTimeoutError,
    FalconUnsupportedApiError,
)
from .http_rpc import http_rpc_call, probe_device
from .ws_rpc import WsRPC

__all__ = [
    "FALCON_ID_PREFIX",
    "SUPPORTED_API_VERSIONS",
    "DiscoveredFalcon",
    "FalconAuthError",
    "FalconConnectionError",
    "FalconDevice",
    "FalconError",
    "FalconIdentityError",
    "FalconRpcError",
    "FalconTimeoutError",
    "FalconUnsupportedApiError",
    "WsRPC",
    "http_rpc_call",
    "probe_device",
    "format_device_id",
    "name_from_config",
    "normalize_mac",
    "parse_mdns_properties",
    "unique_id_from_device_id",
    "unique_id_from_device_info",
    "validate_device_info",
]

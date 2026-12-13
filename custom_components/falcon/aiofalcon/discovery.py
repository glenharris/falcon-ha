"""mDNS / zeroconf discovery helpers for Falcon (_falcon._tcp.local.)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .exceptions import FalconIdentityError, FalconUnsupportedApiError

# Falcon.GetDeviceInfo: `id` is `falcon-<mac12 lowercase>`.
FALCON_ID_PREFIX = "falcon-"

# `api` is the major version and a client refuses one it does not know.
SUPPORTED_API_VERSIONS: frozenset[int] = frozenset({1})


@dataclass(frozen=True, slots=True)
class DiscoveredFalcon:
    """Parsed metadata from a _falcon._tcp mDNS record."""

    mac: str
    host: str
    port: int = 80
    name: str | None = None
    fw: str | None = None
    gen: int | None = None
    model: str | None = None
    rpc: str | None = None

    @property
    def unique_id(self) -> str:
        """Canonical lowercase colon-stripped 12-hex-char MAC used as HA unique_id."""
        return normalize_mac(self.mac)

    @property
    def device_id(self) -> str:
        """The device id this record implies (`falcon-<mac12>`); there is no TXT `id`."""
        return format_device_id(self.mac)


def normalize_mac(mac: str) -> str:
    """Normalize a MAC string to 12 lowercase hex characters without separators."""
    cleaned = mac.strip().lower().replace(":", "").replace("-", "")
    if len(cleaned) != 12 or any(ch not in "0123456789abcdef" for ch in cleaned):
        raise ValueError(f"Invalid MAC address: {mac!r}")
    return cleaned


def format_device_id(mac: str) -> str:
    """`falcon-<mac12 lowercase>`, the spec device id for a MAC."""
    return f"{FALCON_ID_PREFIX}{normalize_mac(mac)}"


def unique_id_from_device_id(device_id: str) -> str:
    """HA unique_id (bare lowercase mac12) from a device id.

    Accepts the spec form `falcon-<mac12>` (prefix in any case) and, for tolerance, a bare
    MAC with or without separators. Raises ValueError for anything else.
    """
    raw = device_id.strip()
    if raw.lower().startswith(FALCON_ID_PREFIX):
        raw = raw[len(FALCON_ID_PREFIX) :]
    return normalize_mac(raw)


def unique_id_from_device_info(info: Mapping[str, Any]) -> str:
    """HA unique_id from a `Falcon.GetDeviceInfo` result.

    `id` (`falcon-<mac12>`) is authoritative; `mac` is the fallback when `id` is missing or
    malformed. Raises ValueError when neither parses, or when both parse and disagree.
    """
    from_id: str | None = None
    raw_id = info.get("id")
    if isinstance(raw_id, str):
        try:
            from_id = unique_id_from_device_id(raw_id)
        except ValueError:
            from_id = None
    from_mac: str | None = None
    raw_mac = info.get("mac")
    if isinstance(raw_mac, str):
        try:
            from_mac = normalize_mac(raw_mac)
        except ValueError:
            from_mac = None
    if from_id and from_mac and from_id != from_mac:
        raise ValueError(f"Device id {raw_id!r} does not match mac {raw_mac!r}")
    unique_id = from_id or from_mac
    if unique_id is None:
        raise ValueError("Falcon.GetDeviceInfo has no valid id or mac")
    return unique_id


def validate_device_info(info: Mapping[str, Any], expected_unique_id: str | None = None) -> str:
    """Check a `Falcon.GetDeviceInfo` result before anything from the device is used.

    Setup order: GetDeviceInfo first, the MAC matches, and `api` is
    supported. Returns the bare lowercase mac12. Raises FalconIdentityError when the identity
    does not parse (including an `id`/`mac` conflict) or is not `expected_unique_id` (bare
    mac12 or `falcon-<mac12>`), FalconUnsupportedApiError for a missing or unknown `api`, and
    FalconIdentityError for a missing `model` (malformed GetDeviceInfo; every api 1 firmware
    sends it). An unknown `model` is accepted: `api` is the only
    compatibility gate, and the model is used for display.
    """
    try:
        unique_id = unique_id_from_device_info(info)
    except ValueError as err:
        raise FalconIdentityError(str(err)) from err
    if expected_unique_id is not None:
        try:
            expected = unique_id_from_device_id(expected_unique_id)
        except ValueError:
            expected = expected_unique_id.strip().lower()
        if unique_id != expected:
            raise FalconIdentityError(
                f"Device is {format_device_id(unique_id)}, expected {FALCON_ID_PREFIX}{expected}"
            )
    api = info.get("api")
    if isinstance(api, bool) or not isinstance(api, int) or api not in SUPPORTED_API_VERSIONS:
        raise FalconUnsupportedApiError(api)
    model = info.get("model")
    if not isinstance(model, str) or not model.strip():
        raise FalconIdentityError("Falcon.GetDeviceInfo has no model")
    return unique_id


def name_from_config(config: Mapping[str, Any]) -> str | None:
    """The device name from a `Falcon.GetConfig` result (`sys.name`), or None when unset."""
    sys_cfg = config.get("sys")
    if isinstance(sys_cfg, Mapping):
        name = sys_cfg.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def _decode_txt_value(val: str | bytes | None) -> str | None:
    if val is None:
        return None
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").strip()
    return str(val).strip()


def parse_mdns_properties(
    host: str,
    port: int,
    properties: Mapping[str | bytes, str | bytes | None],
    *,
    name: str | None = None,
) -> DiscoveredFalcon:
    """Parse _falcon._tcp TXT record properties (mac, fw, gen, model, rpc)."""
    norm: dict[str, str] = {}
    for raw_k, raw_v in properties.items():
        key = (
            raw_k.decode("utf-8", errors="replace").strip().lower()
            if isinstance(raw_k, bytes)
            else str(raw_k).strip().lower()
        )
        decoded = _decode_txt_value(raw_v)
        if decoded is not None:
            norm[key] = decoded

    raw_mac = norm.get("mac")
    if not raw_mac:
        raise ValueError("Missing required 'mac' TXT property in _falcon._tcp record")

    gen_val: int | None = None
    if "gen" in norm:
        try:
            gen_val = int(norm["gen"])
        except ValueError:
            gen_val = None

    return DiscoveredFalcon(
        mac=normalize_mac(raw_mac),
        host=host,
        port=int(port),
        name=name,
        fw=norm.get("fw"),
        gen=gen_val,
        model=norm.get("model") or None,
        rpc=norm.get("rpc"),
    )

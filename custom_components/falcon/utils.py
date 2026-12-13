"""Pure helper utilities for host normalization, unique IDs, discovery summary, and redaction."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from .aiofalcon.discovery import DiscoveredFalcon, format_device_id, normalize_mac

_LOGGER = logging.getLogger(__name__)

KNOWN_COVER_KINDS: dict[str, str] = {
    "window": "window",
    "garage": "garage",
    "gate": "gate",
    "shade": "shade",
}

REDACTED = "**REDACTED**"
_SENSITIVE_KEY_TOKENS = frozenset(
    {
        "password",
        "passphrase",
        "pass",
        "passwd",
        "psk",
        "token",
        "secret",
        "auth",
        "authorization",
        "wifipass",
        "appass",
        "privkey",
        "username",
        "user",
        "ssid",
        "bssid",
        "pin",
        "key",
        "pw",
        "otp",
        "cert",
        "session",
    }
)

# Single-word / run-together secret fragments matched against the whole key with separators
# stripped and lowercased (catches `apikey`, `passcode`, `pincode`, `pwd`, `jwt`, ...).
_SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "passphrase",
    "passcode",
    "pwd",
    "psk",
    "secret",
    "token",
    "credential",
    "cookie",
    "jwt",
    "apikey",
    "authkey",
    "accesskey",
    "privatekey",
    "secretkey",
    "sharedkey",
    "sessionkey",
    "signingkey",
    "encryptionkey",
    "pincode",
    "bearer",
    "authorization",
    "wifipass",
    "appass",
    "privkey",
)

_NON_SENSITIVE_FLAG_KEYS = frozenset({"auth_en", "authen", "authenabled"})
_KEY_TOKEN_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[0-9]+")


def _is_sensitive_key(key: str, value: Any) -> bool:
    if isinstance(value, bool) and key.lower().replace("-", "_") in _NON_SENSITIVE_FLAG_KEYS:
        return False
    tokens = [tok.lower() for tok in _KEY_TOKEN_RE.findall(key)]
    if any(tok in _SENSITIVE_KEY_TOKENS for tok in tokens):
        return True
    squashed = re.sub(r"[^a-z0-9]", "", key.lower())
    return any(frag in squashed for frag in _SENSITIVE_KEY_FRAGMENTS)


@dataclass(frozen=True, slots=True)
class DiscoverySummary:
    """Categorized view of discovered vs already-configured Falcon devices."""

    new: tuple[DiscoveredFalcon, ...]
    added: tuple[DiscoveredFalcon, ...]
    removed_macs: tuple[str, ...]

    @property
    def all_discovered(self) -> tuple[tuple[DiscoveredFalcon, str], ...]:
        """All discovered devices paired with their display tag ('new' or 'added')."""
        rows: list[tuple[DiscoveredFalcon, str]] = []
        for dev in self.new:
            rows.append((dev, "new"))
        for dev in self.added:
            rows.append((dev, "added"))
        return tuple(rows)


def normalize_host(host: str) -> str:
    """Strip whitespace, URL scheme, and trailing slash from a user-entered host/IP."""
    cleaned = host.strip()
    for prefix in ("http://", "https://", "ws://", "wss://"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    return cleaned.split("/", 1)[0].strip()


def entry_unique_id(mac: str) -> str:
    """The config-entry unique_id for a device MAC: `falcon-<mac12 lowercase>`.

    The config-entry unique_id is the device id derived from the MAC, the same string as the
    default Home Assistant MQTT device id (no migration, as there are no existing entries).
    Entity unique_ids and device identifiers keep the upper-case MAC.
    Existing entries are still matched by MAC whatever form they hold, so a bare-mac12 entry
    cannot get a duplicate.
    """
    return format_device_id(mac)


def format_unique_id(mac: str, component_key: str, sub_key: str | None = None) -> str:
    """Build canonical entity unique_id: `<MAC_UPPER>-<component:id>[-<sub_key>]`."""
    canonical = normalize_mac(mac).upper()
    if sub_key:
        return f"{canonical}-{component_key}-{sub_key}"
    return f"{canonical}-{component_key}"


def cover_name(config: Mapping[str, Any], cover_id: int, multi_cover: bool) -> str | None:
    """Cover label: configured name, else "Cover N" on multi-cover devices, else None."""
    cfg_name = config.get("name")
    if isinstance(cfg_name, str) and cfg_name.strip():
        return cfg_name.strip()
    return f"Cover {cover_id}" if multi_cover else None


def map_cover_kind_to_device_class(kind: str | None) -> str:
    """Map Falcon openable `kind` config string to HA CoverDeviceClass string."""
    if not kind:
        return "window"
    normalized = kind.strip().lower()
    if normalized in KNOWN_COVER_KINDS:
        return KNOWN_COVER_KINDS[normalized]
    _LOGGER.warning("Unknown Falcon cover kind %r; falling back to 'window'", kind)
    return "window"


def classify_discovered_devices(
    discovered: Sequence[DiscoveredFalcon],
    configured_macs: Sequence[str],
) -> DiscoverySummary:
    """Classify discovered Falcons into new, added, and advisory-only removed MACs."""
    configured_set = {normalize_mac(m) for m in configured_macs}
    seen_macs: set[str] = set()
    new_devs: list[DiscoveredFalcon] = []
    added_devs: list[DiscoveredFalcon] = []

    for dev in discovered:
        mac = dev.unique_id
        if mac in seen_macs:
            continue
        seen_macs.add(mac)
        if mac in configured_set:
            added_devs.append(dev)
        else:
            new_devs.append(dev)

    removed = tuple(sorted(configured_set - seen_macs))
    return DiscoverySummary(
        new=tuple(new_devs),
        added=tuple(added_devs),
        removed_macs=removed,
    )


def format_discovery_table_markdown(
    summary: DiscoverySummary,
    configured_names: Mapping[str, str] | None = None,
) -> str:
    """Render a compact markdown table for the All Discovered Devices config flow step."""
    lines = ["| Device | Host | Firmware | MAC | Status |", "| --- | --- | --- | --- | --- |"]
    for dev, tag in summary.all_discovered:
        label = dev.name or f"Falcon {dev.unique_id[-6:]}"
        fw = dev.fw or "—"
        lines.append(f"| {label} | `{dev.host}` | {fw} | `{dev.unique_id[-6:]}` | **{tag}** |")
    for mac in summary.removed_macs:
        label = (configured_names or {}).get(mac, f"Falcon {mac[-6:]}")
        lines.append(f"| {label} | — | — | `{mac[-6:]}` | **removed** |")
    return "\n".join(lines)


def format_rpc_error_message(code: int, message: str) -> str:
    """Map Falcon JSON-RPC error codes to user-friendly Home Assistant error text."""
    if code == -109:
        return (
            "Device precondition failed "
            f"(cover may not be calibrated or fault is latched): {message}"
        )
    if code == -103:
        return f"Invalid parameter sent to Falcon device: {message}"
    if code == -114:
        return f"Falcon component is currently unavailable: {message}"
    if code == 401:
        return "Authentication failed for Falcon device"
    return f"Falcon RPC error ({code}): {message}"


def redact_diagnostics(data: Any) -> Any:
    """Recursively redact sensitive keys and Wi-Fi credentials from diagnostics payloads."""
    if isinstance(data, Mapping):
        out: dict[str, Any] = {}
        for k, v in data.items():
            is_sensitive_obj = isinstance(v, Mapping) and v.get("sensitive") is True
            if _is_sensitive_key(str(k), v) or is_sensitive_obj:
                out[k] = REDACTED
            else:
                out[k] = redact_diagnostics(v)
        return out
    if isinstance(data, list):
        return [redact_diagnostics(item) for item in data]
    return deepcopy(data)

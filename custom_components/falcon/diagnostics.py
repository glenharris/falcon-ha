"""Redacted diagnostics download for Falcon config entries."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .coordinator import FalconCoordinator
from .utils import redact_diagnostics


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return redacted device info, config, status, methods, and coordinator state."""
    coordinator: FalconCoordinator = entry.runtime_data
    payload = {
        "entry": {
            "entry_id": entry.entry_id,
            "unique_id": entry.unique_id,
            "title": entry.title,
            "data": dict(entry.data),
        },
        "device_info": coordinator.device.device_info,
        "config": coordinator.device.config,
        "status": coordinator.device.status,
        "methods": list(coordinator.device.methods),
        "coordinator": {
            "available": coordinator.available,
            "connected": coordinator.device.connected,
        },
    }
    return redact_diagnostics(payload)

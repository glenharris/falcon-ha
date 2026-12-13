"""Falcon Home Assistant custom integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .const import (
    AUTH_ENABLED,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    DEFAULT_WS_PORT,
    DOMAIN,
    PLATFORMS,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .coordinator import FalconCoordinator

    type FalconConfigEntry = ConfigEntry[FalconCoordinator]

__all__ = [
    "AUTH_ENABLED",
    "DOMAIN",
    "async_setup_entry",
    "async_unload_entry",
]


async def async_setup_entry(hass: HomeAssistant, entry: FalconConfigEntry) -> bool:
    """Set up a Falcon device from a config entry."""
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from .aiofalcon import FalconDevice
    from .coordinator import FalconCoordinator

    session = async_get_clientsession(hass)
    password = entry.data.get(CONF_PASSWORD) if AUTH_ENABLED else None
    device = FalconDevice(
        entry.data[CONF_HOST],
        port=int(entry.data.get(CONF_PORT, DEFAULT_WS_PORT)),
        session=session,
        password=password,
    )
    coordinator = FalconCoordinator(hass, entry, device)
    device._on_update = coordinator.handle_device_update  # noqa: SLF001

    await coordinator.async_start()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FalconConfigEntry) -> bool:
    """Unload a Falcon config entry and close its WebSocket."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_shutdown_device()
    return unload_ok

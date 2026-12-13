"""Helpers shared by the Home Assistant component tests."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.falcon.const import CONF_HOST, CONF_MAC, CONF_PORT, DOMAIN
from tests.fake_falcon import FakeFalconServer

MAC = "489d31e5d5cc"
MAC_UPPER = MAC.upper()
# The config-entry unique_id is the device id, falcon-<mac12>.
ENTRY_UID = f"falcon-{MAC}"
COVER_UID = f"{MAC_UPPER}-cover:0"
TEMP_UID = f"{MAC_UPPER}-temperature:0-tC"
HUMIDITY_UID = f"{MAC_UPPER}-humidity:0-rh"
CALIBRATED_UID = f"{MAC_UPPER}-cover:0-posControl"


def make_entry(
    server: FakeFalconServer | None = None,
    *,
    host: str = "127.0.0.1",
    port: int | None = None,
    extra: dict[str, Any] | None = None,
) -> MockConfigEntry:
    data: dict[str, Any] = {
        CONF_HOST: server.host if server else host,
        CONF_PORT: server.port if server else (port or 80),
        CONF_MAC: MAC,
    }
    data.update(extra or {})
    return MockConfigEntry(domain=DOMAIN, unique_id=ENTRY_UID, title="Kitchen Window", data=data)


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    entry.add_to_hass(hass)
    result = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return result


def entity_id_for(hass: HomeAssistant, platform: str, unique_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)


def enable_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """Flip the v1 AUTH_ENABLED gate on everywhere it is imported."""
    for module in (
        "custom_components.falcon",
        "custom_components.falcon.coordinator",
        "custom_components.falcon.config_flow",
    ):
        monkeypatch.setattr(f"{module}.AUTH_ENABLED", True)

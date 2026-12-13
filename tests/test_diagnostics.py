"""HA component tests for redacted config entry diagnostics."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from pytest_homeassistant_custom_component.components.diagnostics import (  # noqa: E402
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator  # noqa: E402

from custom_components.falcon.utils import REDACTED  # noqa: E402
from tests.fake_falcon import FakeFalconServer  # noqa: E402
from tests.ha_helpers import ENTRY_UID, MAC, make_entry, setup_entry  # noqa: E402

SECRET_VALUES = (
    "sta-secret",
    "ap-secret",
    "ap-pin-1234",
    "dev-pin-9876",
    "camel-api",
    "camel-token",
    "camel-pin",
    "camel-wifi",
    "camel-private",
    "camel-phrase",
    "lower-apikey",
    "lower-passcode",
    "lower-pincode",
    "lower-pwd",
    "lower-credentials",
    "lower-cookie",
    "lower-jwt",
    "HomeNet",
)


async def test_diagnostics_redacts_secrets_and_keeps_metadata(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_server: FakeFalconServer,
) -> None:
    fake_server.device_info["pin"] = "dev-pin-9876"
    fake_server.config["wifi"] = {
        "sta": {"enable": True, "ssid": "HomeNet", "key": "sta-secret"},
        "ap": {"enable": False, "ap_password": "ap-secret", "pin": "ap-pin-1234"},
    }
    fake_server.config["cloud"] = {
        "apiKey": "camel-api",
        "authToken": "camel-token",
        "pinCode": "camel-pin",
        "wifiPassword": "camel-wifi",
        "privateKey": "camel-private",
        "passphrase": "camel-phrase",
        "server": "cloud.example.invalid",
    }
    fake_server.config["legacy"] = {
        "apikey": "lower-apikey",
        "passcode": "lower-passcode",
        "pincode": "lower-pincode",
        "pwd": "lower-pwd",
        "credentials": "lower-credentials",
        "cookie": "lower-cookie",
        "jwt": "lower-jwt",
    }

    assert await async_setup_component(hass, "diagnostics", {})
    entry = make_entry(fake_server)
    assert await setup_entry(hass, entry)

    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    dumped = json.dumps(diag)
    for secret in SECRET_VALUES:
        assert secret not in dumped, secret

    cfg = diag["config"]
    assert cfg["wifi"]["sta"]["key"] == REDACTED
    assert cfg["wifi"]["sta"]["ssid"] == REDACTED
    assert cfg["wifi"]["sta"]["enable"] is True
    assert cfg["wifi"]["ap"]["ap_password"] == REDACTED
    assert cfg["wifi"]["ap"]["pin"] == REDACTED
    assert diag["device_info"]["pin"] == REDACTED
    for key in ("apiKey", "authToken", "pinCode", "wifiPassword", "privateKey", "passphrase"):
        assert cfg["cloud"][key] == REDACTED
    assert cfg["cloud"]["server"] == "cloud.example.invalid"
    for key in fake_server.config["legacy"]:
        assert cfg["legacy"][key] == REDACTED

    # Device metadata and state survive.
    info = diag["device_info"]
    assert info["authEn"] is False
    assert info["id"] == f"falcon-{MAC}"
    assert info["mac"] == MAC.upper()
    assert info["name"] == "Kitchen Window"
    assert info["model"] == "falcon-1"
    assert info["ver"] == "0.9.0"
    assert info["fwId"] == "0.9.0-3-g736dcb8"
    assert info["uiVer"] == "0.3.0"
    assert info["app"] == "falcon"
    assert info["gen"] == 1
    assert info["api"] == 1
    assert diag["entry"]["data"]["host"] == fake_server.host
    assert diag["entry"]["data"]["port"] == fake_server.port
    assert diag["entry"]["unique_id"] == ENTRY_UID
    assert diag["entry"]["title"] == "Kitchen Window"
    assert cfg["cover:0"] == {"id": 0, "name": "Left Window", "kind": "window"}
    cover = diag["status"]["cover:0"]
    assert cover["currentPos"] == 0
    assert cover["targetPos"] == 0
    assert cover["posControl"] is True
    assert cover["state"] == "closed"
    assert diag["status"]["wifi"]["rssi"] == -54
    assert diag["status"]["sys"]["uptime"] == 1234
    assert "Cover.GoToPosition" in diag["methods"]
    assert diag["coordinator"] == {"available": True, "connected": True}

    assert await hass.config_entries.async_unload(entry.entry_id)

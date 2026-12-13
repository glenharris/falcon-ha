"""Unit tests for Falcon pure helpers: unique IDs, cover kind, discovery summary, redaction."""

from __future__ import annotations

import pytest

from custom_components.falcon.aiofalcon import DiscoveredFalcon
from custom_components.falcon.utils import (
    REDACTED,
    classify_discovered_devices,
    entry_unique_id,
    format_discovery_table_markdown,
    format_rpc_error_message,
    format_unique_id,
    map_cover_kind_to_device_class,
    normalize_host,
    redact_diagnostics,
)


def test_normalize_host_and_unique_id() -> None:
    assert normalize_host("  http://192.168.1.42/rpc ") == "192.168.1.42"
    assert normalize_host("ws://window-elf-e5d5cc.local/") == "window-elf-e5d5cc.local"
    assert format_unique_id("48:9d:31:e5:d5:cc", "temperature:0", "tC") == (
        "489D31E5D5CC-temperature:0-tC"
    )
    assert format_unique_id("489d31e5d5cc", "cover:0") == "489D31E5D5CC-cover:0"


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("window", "window"),
        ("garage", "garage"),
        ("gate", "gate"),
        ("shade", "shade"),
        ("SHADE", "shade"),
        (None, "window"),
        ("skylight-custom", "window"),
    ],
)
def test_cover_kind_mapping(kind: str | None, expected: str) -> None:
    assert map_cover_kind_to_device_class(kind) == expected


def test_classify_discovered_devices_and_markdown_table() -> None:
    discovered = [
        DiscoveredFalcon(mac="aabbccddeeff", host="192.168.1.10", name="Kitchen", fw="0.9.0"),
        DiscoveredFalcon(mac="112233445566", host="192.168.1.11", name="Lounge", fw="0.9.0"),
    ]
    configured = ["11:22:33:44:55:66", "99:88:77:66:55:44"]

    summary = classify_discovered_devices(discovered, configured)
    assert [d.unique_id for d in summary.new] == ["aabbccddeeff"]
    assert [d.unique_id for d in summary.added] == ["112233445566"]
    assert summary.removed_macs == ("998877665544",)

    md = format_discovery_table_markdown(summary, {"998877665544": "Garage"})
    assert "**new**" in md
    assert "**added**" in md
    assert "**removed**" in md
    assert "Garage" in md


def test_rpc_error_formatting_and_diagnostics_redaction() -> None:
    assert "calibrated" in format_rpc_error_message(-109, "uncalibrated")
    assert "Invalid parameter" in format_rpc_error_message(-103, "bad pos")
    assert "unavailable" in format_rpc_error_message(-114, "sensor fault")
    assert "Authentication failed" in format_rpc_error_message(401, "unauthorized")

    raw = {
        "entry": {"data": {"host": "192.168.1.10", "password": "secret", "username": "admin"}},
        "device_info": {"model": "FLCN-001", "pin": "9876", "auth_en": False},
        "camel": {
            "apiKey": "k1",
            "authToken": "t1",
            "pinCode": "1234",
            "wifiPassword": "wp",
            "privateKey": "pk",
            "passphrase": "pp",
        },
        "config": {
            "wifi": {
                "ssid": "HomeNet",
                "psk": "wifi-pass",
                "sta": {"ssid": "HomeNet", "key": "sta-secret"},
                "ap": {"ap_password": "ap-secret", "pin": "1234"},
            },
            "mqtt": {"pass": {"sensitive": True}},
            "cover:0": {"kind": "window"},
        },
    }
    redacted = redact_diagnostics(raw)
    assert redacted["entry"]["data"]["host"] == "192.168.1.10"
    assert redacted["entry"]["data"]["password"] == REDACTED
    assert redacted["entry"]["data"]["username"] == REDACTED
    assert redacted["config"]["wifi"]["ssid"] == REDACTED
    assert redacted["config"]["wifi"]["psk"] == REDACTED
    assert redacted["config"]["mqtt"]["pass"] == REDACTED
    assert redacted["config"]["cover:0"]["kind"] == "window"
    assert redacted["config"]["wifi"]["sta"]["key"] == REDACTED
    assert redacted["config"]["wifi"]["ap"]["ap_password"] == REDACTED
    assert redacted["config"]["wifi"]["ap"]["pin"] == REDACTED
    assert redacted["device_info"]["pin"] == REDACTED
    assert redacted["device_info"]["model"] == "FLCN-001"
    assert redacted["device_info"]["auth_en"] is False
    for field in ("apiKey", "authToken", "pinCode", "wifiPassword", "privateKey", "passphrase"):
        assert redacted["camel"][field] == REDACTED


@pytest.mark.parametrize(
    "key",
    [
        "apikey",
        "passcode",
        "pincode",
        "pwd",
        "passwd",
        "credentials",
        "credential",
        "cookie",
        "jwt",
        "secretkey",
        "accesstoken",
        "refreshtoken",
        "privatekey",
        "authkey",
        "APIKEY",
        "x-api-key",
        "mqtt_pwd",
        "sessionCookie",
    ],
)
def test_redacts_single_word_lowercase_secret_keys(key: str) -> None:
    assert redact_diagnostics({key: "s"}) == {key: REDACTED}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("model", "FLCN-001"),
        ("mac", "489d31e5d5cc"),
        ("kind", "window"),
        ("id", 0),
        ("name", "Kitchen Window"),
        ("state", "closed"),
        ("currentPos", 0),
        ("targetPos", 0),
        ("posControl", True),
        ("errors", []),
        ("ver", "0.9.0"),
        ("fw_id", "20261124-000000/0.9.0"),
        ("fwId", "0.9.0-3-g736dcb8"),
        ("uiVer", "0.3.0"),
        ("id", "falcon-489d31e5d5cc"),
        ("app", "FalconWindow"),
        ("gen", 2),
        ("uptime", 1234),
        ("rssi", -54),
        ("status", "got ip"),
        ("host", "192.168.1.10"),
        ("port", 80),
        ("available", True),
        ("connected", True),
        ("entry_id", "abc"),
        ("unique_id", "489d31e5d5cc"),
        ("title", "Kitchen Window"),
        ("methods", ["Cover.Open"]),
        ("auth_en", False),
        ("authEn", False),
        ("authEnabled", True),
        ("calibrating", False),
    ],
)
def test_keeps_non_secret_fields(key: str, value: object) -> None:
    assert redact_diagnostics({key: value}) == {key: value}


@pytest.mark.parametrize(
    "secret_key",
    ["wifipass", "appass", "pw", "privkey", "otp", "cert", "sessionId"],
)
def test_redact_rare_secret_keys(secret_key: str) -> None:
    redacted = redact_diagnostics({secret_key: "top-secret"})
    assert redacted[secret_key] == REDACTED


def test_entry_unique_id_is_the_spec_device_id() -> None:
    # The config-entry unique_id is the device id, falcon-<mac12 lowercase>.
    assert entry_unique_id("489D31E5D5CC") == "falcon-489d31e5d5cc"
    assert entry_unique_id("48:9d:31:e5:d5:cc") == "falcon-489d31e5d5cc"
    with pytest.raises(ValueError):
        entry_unique_id("not-a-mac")

"""HA component tests for the Falcon config flow (zeroconf, mDNS summary, manual, auth)."""

from __future__ import annotations

from collections.abc import Generator
from ipaddress import ip_address
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType, InvalidData  # noqa: E402
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.falcon.aiofalcon import DiscoveredFalcon  # noqa: E402
from custom_components.falcon.config_flow import (  # noqa: E402
    ACTION_ALL_DISCOVERED,
    ACTION_BACK,
    ACTION_MANUAL,
    ACTION_RESCAN,
    _routable_address,
)
from custom_components.falcon.const import (  # noqa: E402
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    DOMAIN,
)
from tests.fake_falcon import FakeFalconServer  # noqa: E402
from tests.ha_helpers import ENTRY_UID, MAC, enable_auth  # noqa: E402


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Keep config-flow tests focused on the flow, not on entry setup."""
    with patch("custom_components.falcon.async_setup_entry", return_value=True) as mock:
        yield mock


@pytest.fixture
def mock_scan() -> Generator[AsyncMock]:
    with patch(
        "custom_components.falcon.config_flow.FalconConfigFlow._async_scan_mdns",
        return_value=[],
    ) as mock:
        yield mock


@pytest.fixture
async def auth_server() -> FakeFalconServer:
    server = FakeFalconServer(password="s3cret")
    await server.start()
    yield server
    await server.stop()


def _zeroconf_info(
    server: FakeFalconServer, mac: str = "48:9D:31:E5:D5:CC", model: str | None = "falcon-1"
) -> ZeroconfServiceInfo:
    properties = {"mac": mac, "fw": "0.9.0", "gen": "1", "rpc": "/rpc"}
    if model is not None:
        properties["model"] = model
    return ZeroconfServiceInfo(
        ip_address=ip_address(server.host),
        ip_addresses=[ip_address(server.host)],
        hostname="falcon-e5d5cc.local.",
        name="Falcon e5d5cc._falcon._tcp.local.",
        port=server.port,
        type="_falcon._tcp.local.",
        properties=properties,
    )


async def _closed_port() -> int:
    server = FakeFalconServer()
    await server.start()
    port = server.port
    await server.stop()
    return port


# --- user-flow mDNS scan address ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("addresses", "expected"),
    [
        (["fe80::4a9d:31ff:fee5:d750", "192.168.15.242"], "192.168.15.242"),
        (["192.168.15.242", "2001:db8::5"], "192.168.15.242"),
        (["fe80::1", "2001:db8::5"], "2001:db8::5"),
        (["0.0.0.0", "::", "192.168.15.242"], "192.168.15.242"),
        (["fe80::1"], None),
        ([], None),
    ],
)
def test_scan_skips_link_local_and_prefers_ipv4(addresses: list[str], expected: str | None) -> None:
    assert _routable_address(addresses) == expected


# --- zeroconf -------------------------------------------------------------------------------


async def test_zeroconf_discovery_and_confirm(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_setup_entry: AsyncMock
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info(fake_server)
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert result["description_placeholders"] == {
        "name": "Falcon e5d5cc",
        "host": fake_server.host,
    }
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["title_placeholders"] == {"name": "Falcon e5d5cc"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Title prefers the configured device name over the mDNS instance name.
    assert result["title"] == "Kitchen Window"
    assert result["data"] == {
        CONF_HOST: fake_server.host,
        CONF_PORT: fake_server.port,
        CONF_MAC: MAC,
    }
    assert result["result"].unique_id == ENTRY_UID
    assert len(mock_setup_entry.mock_calls) == 1


async def test_zeroconf_invalid_record_aborts(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_zeroconf_info(fake_server, mac="not-a-mac"),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_discovery_info"


async def test_zeroconf_already_configured_updates_host_and_reloads(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_setup_entry: AsyncMock
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ENTRY_UID,
        title="Kitchen Window",
        data={CONF_HOST: "192.168.1.99", CONF_PORT: 80, CONF_MAC: MAC},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info(fake_server)
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == fake_server.host
    assert entry.data[CONF_PORT] == fake_server.port
    mock_reload.assert_called_once_with(entry.entry_id)


# --- manual ---------------------------------------------------------------------------------


async def _start_manual(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "summary"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"selection": ACTION_MANUAL}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    return result


async def test_manual_add(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_scan: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: f"  http://{fake_server.host}/rpc ", CONF_PORT: fake_server.port},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kitchen Window"
    assert result["data"][CONF_HOST] == fake_server.host
    assert result["data"][CONF_PORT] == fake_server.port
    # Manual probe goes over HTTP POST /rpc, not a second WebSocket.
    assert fake_server.client_count == 0


async def test_manual_add_already_configured(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_scan: AsyncMock
) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=ENTRY_UID, data={CONF_HOST: "x"}).add_to_hass(hass)
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_manual_add_uses_device_id_and_sys_name(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_scan: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    # GetDeviceInfo id is authoritative; the name comes from GetConfig sys.name
    # when GetDeviceInfo has none.
    fake_server.device_info.pop("mac")
    fake_server.device_info.pop("name")
    fake_server.config["sys"]["name"] = "Patio Door"
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Patio Door"
    assert result["result"].unique_id == ENTRY_UID
    assert result["data"][CONF_MAC] == MAC


async def test_manual_add_falls_back_to_mac6_without_any_name(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_scan: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    fake_server.device_info.pop("name")
    fake_server.config["sys"] = {}
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Falcon e5d5cc"


async def test_manual_add_id_and_mac_mismatch_is_invalid_device_info(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_scan: AsyncMock
) -> None:
    fake_server.device_info["mac"] = "112233445566"
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_device_info"}


async def test_summary_counts_an_entry_whose_unique_id_has_the_falcon_prefix_as_added(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_scan: AsyncMock
) -> None:
    # The user-step mDNS summary treats a falcon-<mac12> unique_id as the same device as TXT mac.
    MockConfigEntry(
        domain=DOMAIN, unique_id=f"falcon-{MAC}", title="Kitchen", data={CONF_HOST: "x"}
    ).add_to_hass(hass)
    mock_scan.return_value = [
        DiscoveredFalcon(mac=MAC, host=fake_server.host, port=fake_server.port, name="Kitchen")
    ]
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "summary"
    assert result["description_placeholders"]["new_count"] == "0"
    assert result["description_placeholders"]["added_count"] == "1"


@pytest.mark.parametrize("stored_unique_id", [ENTRY_UID, f"FALCON-{MAC.upper()}", MAC])
async def test_zeroconf_matches_an_entry_in_either_unique_id_form(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_setup_entry: AsyncMock,
    stored_unique_id: str,
) -> None:
    # async_step_zeroconf itself must match a falcon-<mac12> entry, not only
    # the user-step summary, so there is no duplicate discovery or second entry.
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=stored_unique_id,
        title="Kitchen Window",
        data={CONF_HOST: "192.168.1.99", CONF_PORT: 80, CONF_MAC: MAC},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info(fake_server)
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == fake_server.host
    assert entry.data[CONF_PORT] == fake_server.port
    mock_reload.assert_called_once_with(entry.entry_id)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    # Same host again: nothing changed, so no second reload.
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info(fake_server)
        )
    assert result["reason"] == "already_configured"
    mock_reload.assert_not_called()


@pytest.mark.parametrize("stored_unique_id", [ENTRY_UID, f"FALCON-{MAC.upper()}", MAC])
async def test_manual_add_matches_an_entry_in_either_unique_id_form(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_scan: AsyncMock,
    stored_unique_id: str,
) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=stored_unique_id, data={CONF_HOST: "x"}).add_to_hass(
        hass
    )
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_title_uses_sys_name_before_device_info_name(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_scan: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    # The title follows the same order as the device name (sys.name first).
    fake_server.device_info["name"] = "Info Name"
    fake_server.config["sys"]["name"] = "Patio Door"
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Patio Door"


async def test_title_falls_back_to_device_info_name_without_sys_name(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_scan: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    fake_server.device_info["name"] = "Info Name"
    fake_server.config["sys"] = {}
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["title"] == "Info Name"


@pytest.mark.parametrize("api", [2, None])
async def test_manual_add_unsupported_api_is_refused(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_scan: AsyncMock, api: int | None
) -> None:
    if api is None:
        fake_server.device_info.pop("api")
    else:
        fake_server.device_info["api"] = api
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unsupported_api"}
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_zeroconf_confirm_unsupported_api_aborts(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    fake_server.device_info["api"] = 2
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info(fake_server)
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_api"


async def test_manual_add_accepts_an_unknown_model_on_a_supported_api(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_scan: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    # api is the only compatibility gate, not model.
    fake_server.device_info["model"] = "falcon-2"
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ENTRY_UID


async def test_manual_add_without_device_info_model_is_invalid_device_info(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_scan: AsyncMock
) -> None:
    fake_server.device_info.pop("model")
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_device_info"}
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("txt_model", ["falcon-2", None])
async def test_zeroconf_accepts_any_or_no_txt_model(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_setup_entry: AsyncMock,
    txt_model: str | None,
) -> None:
    # TXT model (newer firmware) is informational; a record without it is older firmware.
    fake_server.device_info["model"] = txt_model or "falcon-1"
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_zeroconf_info(fake_server, model=txt_model),
    )
    assert result["step_id"] == "zeroconf_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ENTRY_UID


async def test_zeroconf_unknown_txt_model_still_updates_a_configured_entry_host(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_setup_entry: AsyncMock
) -> None:
    # No model check may run before the configured-entry match.
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ENTRY_UID,
        title="Kitchen Window",
        data={CONF_HOST: "192.168.1.99", CONF_PORT: 80, CONF_MAC: MAC},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_zeroconf_info(fake_server, model="falcon-2"),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == fake_server.host
    assert entry.data[CONF_PORT] == fake_server.port


async def test_manual_cannot_connect(
    hass: HomeAssistant, mock_scan: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    port = await _closed_port()
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1", CONF_PORT: port}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {"base": "cannot_connect"}
    assert f"Falcon probe of 127.0.0.1:{port} failed: HTTP probe failed for" in caplog.text


@pytest.mark.parametrize("port", [0, 70000, -1])
async def test_manual_invalid_port_rejected(
    hass: HomeAssistant, mock_scan: AsyncMock, port: int
) -> None:
    result = await _start_manual(hass)
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "127.0.0.1", CONF_PORT: port}
        )


async def test_manual_invalid_auth_with_auth_disabled(
    hass: HomeAssistant, auth_server: FakeFalconServer, mock_scan: AsyncMock
) -> None:
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: auth_server.host, CONF_PORT: auth_server.port}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_manual_credentials_step_with_auth_enabled(
    hass: HomeAssistant,
    auth_server: FakeFalconServer,
    mock_scan: AsyncMock,
    mock_setup_entry: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enable_auth(monkeypatch)
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: auth_server.host, CONF_PORT: auth_server.port}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["description_placeholders"] == {"host": auth_server.host}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "wrong"}
    )
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "s3cret"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_USERNAME] == "admin"
    assert result["data"][CONF_PASSWORD] == "s3cret"


async def test_no_credentials_stored_when_auth_disabled(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    mock_scan: AsyncMock,
    mock_setup_entry: AsyncMock,
) -> None:
    result = await _start_manual(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: fake_server.host, CONF_PORT: fake_server.port}
    )
    assert CONF_PASSWORD not in result["data"]
    assert CONF_USERNAME not in result["data"]


# --- mDNS user flow summary -----------------------------------------------------------------


async def test_user_flow_mdns_summary_rescan_and_all_discovered(
    hass: HomeAssistant, fake_server: FakeFalconServer, mock_setup_entry: AsyncMock
) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="falcon-112233445566",
        title="Lounge",
        data={CONF_HOST: "10.0.0.11"},
    ).add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="falcon-998877665544",
        title="Garage",
        data={CONF_HOST: "10.0.0.12"},
    ).add_to_hass(hass)

    new_dev = DiscoveredFalcon(
        mac=MAC, host=fake_server.host, port=fake_server.port, name="Kitchen", fw="0.9.0"
    )
    added_dev = DiscoveredFalcon(mac="112233445566", host="10.0.0.11", name="Lounge", fw="0.9.0")

    scan = AsyncMock(side_effect=[[added_dev], [new_dev, added_dev], [new_dev, added_dev]])
    with patch("custom_components.falcon.config_flow.FalconConfigFlow._async_scan_mdns", scan):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        assert result["step_id"] == "summary"
        assert result["description_placeholders"] == {
            "new_count": "0",
            "added_count": "1",
            "removed_count": "1",
        }

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selection": ACTION_RESCAN}
        )
        assert scan.await_count == 2
        assert result["step_id"] == "summary"
        assert result["description_placeholders"]["new_count"] == "1"
        options = result["data_schema"].schema["selection"].container
        assert options[MAC] == f"Kitchen ({fake_server.host}) [new]"
        assert "112233445566" not in options  # already-added devices aren't offered here

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selection": ACTION_ALL_DISCOVERED}
        )
        assert result["step_id"] == "all_discovered"
        table = result["description_placeholders"]["table"]
        assert "**new**" in table
        assert "**added**" in table
        assert "**removed**" in table
        assert "Garage" in table
        options = result["data_schema"].schema["selection"].container
        assert options["112233445566"] == "Lounge (10.0.0.11) [added]"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selection": ACTION_RESCAN}
        )
        assert scan.await_count == 3
        assert result["step_id"] == "all_discovered"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selection": ACTION_BACK}
        )
        assert result["step_id"] == "summary"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selection": MAC}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kitchen Window"
    assert result["data"][CONF_PORT] == fake_server.port


# --- reauth ---------------------------------------------------------------------------------


def _auth_entry(server: FakeFalconServer) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=ENTRY_UID,
        title="Kitchen Window",
        data={
            CONF_HOST: server.host,
            CONF_PORT: server.port,
            CONF_MAC: MAC,
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "old",
        },
    )


async def test_reauth_aborts_when_auth_disabled(
    hass: HomeAssistant, auth_server: FakeFalconServer
) -> None:
    entry = _auth_entry(auth_server)
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "auth_disabled"


async def test_reauth_cannot_connect_logs_host_and_port(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    enable_auth(monkeypatch)
    server = FakeFalconServer()
    await server.start()
    entry = _auth_entry(server)
    await server.stop()
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "new"}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    assert f"Falcon probe of {server.host}:{server.port} failed:" in caplog.text


async def test_reauth_flow(
    hass: HomeAssistant,
    auth_server: FakeFalconServer,
    mock_setup_entry: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enable_auth(monkeypatch)
    entry = _auth_entry(auth_server)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["host"] == auth_server.host

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "still-wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: "admin", CONF_PASSWORD: "s3cret"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "s3cret"

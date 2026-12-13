"""HA component tests: config entry setup, unload, and setup-failure handling."""

from __future__ import annotations

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import device_registry as dr  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.falcon.const import CONF_PASSWORD, DOMAIN  # noqa: E402
from tests.conftest import wait_for  # noqa: E402
from tests.fake_falcon import FakeFalconServer  # noqa: E402
from tests.ha_helpers import (  # noqa: E402
    COVER_UID,
    HUMIDITY_UID,
    MAC,
    TEMP_UID,
    enable_auth,
    entity_id_for,
    make_entry,
    setup_entry,
)


async def test_setup_and_unload(hass: HomeAssistant, fake_server: FakeFalconServer) -> None:
    entry = make_entry(fake_server)
    assert await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert fake_server.client_count == 1

    cover_id = entity_id_for(hass, "cover", COVER_UID)
    assert cover_id is not None
    assert hass.states.get(cover_id).state == "closed"
    assert entity_id_for(hass, "sensor", TEMP_UID) is not None
    assert entity_id_for(hass, "sensor", HUMIDITY_UID) is not None

    coordinator = entry.runtime_data
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert coordinator.device.connected is False
    assert coordinator._grace_task is None  # noqa: SLF001
    assert coordinator._reconnect_task is None  # noqa: SLF001
    await wait_for(lambda: fake_server.client_count == 0)
    assert hass.states.get(cover_id).state == "unavailable"


async def test_offline_device_on_startup_is_setup_retry(hass: HomeAssistant) -> None:
    # Grab a free loopback port, then stop the server so nothing listens there.
    server = FakeFalconServer()
    await server.start()
    port = server.port
    await server.stop()

    entry = make_entry(port=port)
    assert not await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_partial_connect_startup_rpc_error_disconnects_and_retries(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    fake_server.fail_methods["Falcon.GetConfig"] = (-114, "config store busy")
    entry = make_entry(fake_server)
    assert not await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    # The WebSocket opened (GetDeviceInfo was answered) but must be closed again.
    assert ("Falcon.GetDeviceInfo", {}) in fake_server.received_calls
    await wait_for(lambda: fake_server.client_count == 0)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_device_with_another_id_at_the_entry_host_is_setup_retry(
    hass: HomeAssistant,
) -> None:
    # At setup, GetDeviceInfo id must match the entry.
    server = FakeFalconServer(mac="112233445566")
    await server.start()
    try:
        entry = make_entry(server)
        assert not await setup_entry(hass, entry)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        await wait_for(lambda: server.client_count == 0)
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await server.stop()


@pytest.mark.parametrize(
    "bad_identity",
    [
        pytest.param({"id": "garbage", "mac": "not-a-mac"}, id="unparseable"),
        pytest.param({"mac": "112233445566"}, id="id_and_mac_conflict"),
    ],
)
async def test_device_with_unparseable_identity_is_setup_retry(
    hass: HomeAssistant, fake_server: FakeFalconServer, bad_identity: dict
) -> None:
    # An identity that does not parse fails closed.
    fake_server.device_info.update(bad_identity)
    entry = make_entry(fake_server)
    assert not await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await wait_for(lambda: fake_server.client_count == 0)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("api", [2, None])
async def test_device_with_unsupported_api_is_setup_error(
    hass: HomeAssistant, fake_server: FakeFalconServer, api: int | None
) -> None:
    # At setup, `api` must be supported; an unknown api is refused.
    if api is None:
        fake_server.device_info.pop("api")
    else:
        fake_server.device_info["api"] = api
    entry = make_entry(fake_server)
    assert not await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "supports api 1" in (entry.reason or "")
    await wait_for(lambda: fake_server.client_count == 0)
    # Nothing past GetDeviceInfo was called.
    assert [m for m, _ in fake_server.received_calls] == ["Falcon.GetDeviceInfo"]


async def test_unknown_model_on_a_supported_api_sets_up_and_is_the_device_model(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    # api is the only compatibility gate; model is the HA device model.
    fake_server.device_info["model"] = "falcon-2"
    entry = make_entry(fake_server)
    assert await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, MAC.upper())})
    assert device is not None
    assert device.model == "falcon-2"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_device_without_model_is_setup_retry(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    # A missing GetDeviceInfo model is malformed: refused before anything is adopted.
    fake_server.device_info.pop("model")
    entry = make_entry(fake_server)
    assert not await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "no model" in (entry.reason or "")
    await wait_for(lambda: fake_server.client_count == 0)
    assert [m for m, _ in fake_server.received_calls] == ["Falcon.GetDeviceInfo"]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("stored_unique_id", [f"falcon-{MAC}", f"FALCON-{MAC.upper()}", MAC])
async def test_entry_unique_id_in_either_form_sets_up(
    hass: HomeAssistant, fake_server: FakeFalconServer, stored_unique_id: str
) -> None:
    # falcon-<mac12> (the device id) is the stored form; a bare mac12 is still tolerated.
    entry = make_entry(fake_server)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=stored_unique_id, title="Kitchen Window", data=dict(entry.data)
    )
    assert await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entity_id_for(hass, "cover", COVER_UID) is not None
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, MAC.upper())})
    assert device is not None
    assert device.name == "Kitchen Window"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_auth_failure_starts_reauth_when_auth_enabled(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_auth(monkeypatch)
    server = FakeFalconServer(password="correct-horse")
    await server.start()
    try:
        entry = make_entry(server, extra={CONF_PASSWORD: "wrong"})
        assert not await setup_entry(hass, entry)
        assert entry.state is ConfigEntryState.SETUP_ERROR
        flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]
        assert server.client_count == 0
    finally:
        await server.stop()


async def test_auth_rejected_without_auth_enabled_is_setup_retry(hass: HomeAssistant) -> None:
    server = FakeFalconServer(password="device-has-auth")
    await server.start()
    try:
        entry = make_entry(server)
        assert not await setup_entry(hass, entry)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await server.stop()

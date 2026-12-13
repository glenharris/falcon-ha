"""HA component tests for the Falcon cover, sensor and binary sensor entities."""

from __future__ import annotations

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.components.cover import CoverEntityFeature  # noqa: E402
from homeassistant.const import ATTR_ENTITY_ID, EntityCategory  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

from custom_components.falcon import coordinator as coordinator_mod  # noqa: E402
from tests.conftest import wait_for  # noqa: E402
from tests.fake_falcon import FakeFalconServer  # noqa: E402
from tests.ha_helpers import (  # noqa: E402
    CALIBRATED_UID,
    COVER_UID,
    HUMIDITY_UID,
    MAC_UPPER,
    TEMP_UID,
    entity_id_for,
    make_entry,
    setup_entry,
)


async def _setup(hass: HomeAssistant, server: FakeFalconServer):
    entry = make_entry(server)
    assert await setup_entry(hass, entry)
    return entry, entity_id_for(hass, "cover", COVER_UID)


async def _cover_service(hass: HomeAssistant, service: str, entity_id: str, **data) -> None:
    await hass.services.async_call(
        "cover", service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )


async def test_cover_commands_with_position_control(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry, cover = await _setup(hass, fake_server)
    state = hass.states.get(cover)
    assert state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION
    assert state.attributes["device_class"] == "window"
    assert "calibration_status" not in state.attributes

    await _cover_service(hass, "open_cover", cover)
    assert ("Cover.Open", {"id": 0}) in fake_server.received_calls
    assert hass.states.get(cover).state == "opening"  # optimistic until the device reports

    await _cover_service(hass, "stop_cover", cover)
    assert ("Cover.Stop", {"id": 0}) in fake_server.received_calls

    await _cover_service(hass, "close_cover", cover)
    assert ("Cover.Close", {"id": 0}) in fake_server.received_calls
    assert hass.states.get(cover).state == "closing"

    await _cover_service(hass, "set_cover_position", cover, position=65)
    assert ("Cover.GoToPosition", {"id": 0, "pos": 65}) in fake_server.received_calls

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cover_without_position_control_is_uncalibrated(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    fake_server.status["cover:0"]["posControl"] = False
    entry, cover = await _setup(hass, fake_server)
    state = hass.states.get(cover)
    assert not state.attributes["supported_features"] & CoverEntityFeature.SET_POSITION
    assert state.attributes["supported_features"] & CoverEntityFeature.OPEN
    assert state.attributes["calibration_status"] == "not calibrated, use the Falcon web UI"

    with pytest.raises(HomeAssistantError):
        await _cover_service(hass, "set_cover_position", cover, position=50)
    assert not any(m == "Cover.GoToPosition" for m, _ in fake_server.received_calls)

    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("kind", "device_class"),
    [
        ("window", "window"),
        ("garage", "garage"),
        ("gate", "gate"),
        ("shade", "shade"),
        ("skylight-custom", "window"),
    ],
)
async def test_cover_kind_maps_to_device_class(
    hass: HomeAssistant, fake_server: FakeFalconServer, kind: str, device_class: str
) -> None:
    fake_server.config["cover:0"]["kind"] = kind
    entry, cover = await _setup(hass, fake_server)
    assert hass.states.get(cover).attributes["device_class"] == device_class
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("pos", "expected"), [(0, "closed"), (40, "open")])
async def test_is_closed_when_stopped(
    hass: HomeAssistant, fake_server: FakeFalconServer, pos: int, expected: str
) -> None:
    fake_server.status["cover:0"].update({"state": "stopped", "currentPos": pos})
    entry, cover = await _setup(hass, fake_server)
    state = hass.states.get(cover)
    assert state.state == expected
    assert state.attributes["current_position"] == pos
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_optimistic_state_cleared_on_notification(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry, cover = await _setup(hass, fake_server)
    await _cover_service(hass, "open_cover", cover)
    assert hass.states.get(cover).state == "opening"

    # Device reports it never moved (e.g. obstruction): optimistic "opening" must clear.
    await fake_server.push_notification(
        "NotifyStatus", {"cover:0": {"state": "stopped", "currentPos": 0}}
    )
    await wait_for(lambda: hass.states.get(cover).state == "closed")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_optimistic_state_cleared_on_rpc_error(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry, cover = await _setup(hass, fake_server)
    fake_server.fail_methods["Cover.Open"] = (-109, "uncalibrated")
    with pytest.raises(HomeAssistantError, match="calibrated"):
        await _cover_service(hass, "open_cover", cover)
    assert hass.states.get(cover).state == "closed"

    fake_server.fail_methods["Cover.GoToPosition"] = (-103, "bad pos")
    with pytest.raises(HomeAssistantError, match="Invalid parameter"):
        await _cover_service(hass, "set_cover_position", cover, position=10)
    assert hass.states.get(cover).state == "closed"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cover_command_during_disconnect_grace_window(
    hass: HomeAssistant, fake_server: FakeFalconServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(coordinator_mod, "DISCONNECT_GRACE_SECONDS", 30.0)
    monkeypatch.setattr(coordinator_mod, "RECONNECT_BACKOFF_SECONDS", (30.0,))
    entry, cover = await _setup(hass, fake_server)
    coordinator = entry.runtime_data

    await fake_server.drop_clients()
    await wait_for(lambda: not coordinator.device.connected)
    # Within the grace window the cover is still shown as available...
    assert hass.states.get(cover).state == "closed"

    # ...but commands fail with a HomeAssistantError, not a raw FalconConnectionError.
    with pytest.raises(HomeAssistantError, match="unavailable"):
        await _cover_service(hass, "close_cover", cover)
    assert hass.states.get(cover).state == "closed"  # not stuck in optimistic "closing"
    with pytest.raises(HomeAssistantError):
        await _cover_service(hass, "open_cover", cover)
    assert hass.states.get(cover).state == "closed"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_driver_fault_and_errors_attributes(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    fake_server.status["cover:0"].update(
        {"errors": ["driverFault"], "posControl": False, "targetPos": 30}
    )
    entry, cover = await _setup(hass, fake_server)
    attrs = hass.states.get(cover).attributes
    assert attrs["driver_fault"] is True
    assert attrs["errors"] == ["driverFault"]
    assert attrs["target_position"] == 30
    assert attrs["calibration_status"] == "not calibrated, use the Falcon web UI"

    await fake_server.push_notification("NotifyStatus", {"cover:0": {"errors": []}})
    await wait_for(lambda: "driver_fault" not in hass.states.get(cover).attributes)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_sensors_created_when_reported(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry, _ = await _setup(hass, fake_server)
    temp = hass.states.get(entity_id_for(hass, "sensor", TEMP_UID))
    humidity = hass.states.get(entity_id_for(hass, "sensor", HUMIDITY_UID))
    assert temp.state == "23.4"
    assert temp.attributes["device_class"] == "temperature"
    assert temp.attributes["unit_of_measurement"] == "°C"
    assert humidity.state == "51.2"
    assert humidity.attributes["device_class"] == "humidity"
    assert humidity.attributes["unit_of_measurement"] == "%"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_sensors_not_created_when_not_reported(hass: HomeAssistant) -> None:
    server = FakeFalconServer(include_sensors=False)
    await server.start()
    try:
        entry, cover = await _setup(hass, server)
        assert cover is not None
        assert entity_id_for(hass, "sensor", TEMP_UID) is None
        assert entity_id_for(hass, "sensor", HUMIDITY_UID) is None
        assert hass.states.async_entity_ids("sensor") == []
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await server.stop()


async def test_sensor_read_error_isolated(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry, cover = await _setup(hass, fake_server)
    temp = entity_id_for(hass, "sensor", TEMP_UID)
    humidity = entity_id_for(hass, "sensor", HUMIDITY_UID)

    await fake_server.push_notification(
        "NotifyStatus", {"temperature:0": {"errors": ["read"], "tC": None}}
    )
    await wait_for(lambda: hass.states.get(temp).state == "unavailable")
    assert hass.states.get(humidity).state == "51.2"
    assert hass.states.get(cover).state == "closed"

    await fake_server.push_notification(
        "NotifyStatus", {"temperature:0": {"errors": [], "tC": 22.0}}
    )
    await wait_for(lambda: hass.states.get(temp).state == "22.0")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_calibrated_binary_sensor_tracks_pos_control(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry, _ = await _setup(hass, fake_server)
    calibrated = entity_id_for(hass, "binary_sensor", CALIBRATED_UID)
    state = hass.states.get(calibrated)
    assert state.state == "on"
    assert state.attributes["friendly_name"] == "Kitchen Window Calibrated"
    assert "device_class" not in state.attributes
    assert er.async_get(hass).async_get(calibrated).entity_category is EntityCategory.DIAGNOSTIC

    await fake_server.push_notification("NotifyStatus", {"cover:0": {"posControl": False}})
    await wait_for(lambda: hass.states.get(calibrated).state == "off")

    await fake_server.push_notification("NotifyStatus", {"cover:0": {"posControl": None}})
    await wait_for(lambda: hass.states.get(calibrated).state == "unknown")

    await fake_server.push_notification("NotifyStatus", {"cover:0": {"posControl": True}})
    await wait_for(lambda: hass.states.get(calibrated).state == "on")
    await fake_server.push_notification("NotifyStatus", {"cover:0": {"posControl": "yes"}})
    await wait_for(lambda: hass.states.get(calibrated).state == "unknown")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_calibrated_binary_sensor_off_when_uncalibrated(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    fake_server.status["cover:0"]["posControl"] = False
    entry, _ = await _setup(hass, fake_server)
    assert hass.states.get(entity_id_for(hass, "binary_sensor", CALIBRATED_UID)).state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_calibrated_binary_sensor_not_created_without_pos_control(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    del fake_server.status["cover:0"]["posControl"]
    entry, cover = await _setup(hass, fake_server)
    assert cover is not None
    assert hass.states.async_entity_ids("binary_sensor") == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_calibrated_binary_sensor_per_cover(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    fake_server.config["cover:1"] = {"id": 1, "name": "Right Window", "kind": "window"}
    fake_server.status["cover:1"] = {**fake_server.status["cover:0"], "id": 1, "posControl": False}
    del fake_server.config["cover:1"]["name"]
    entry, _ = await _setup(hass, fake_server)
    cover0 = hass.states.get(entity_id_for(hass, "binary_sensor", CALIBRATED_UID))
    cover1 = hass.states.get(
        entity_id_for(hass, "binary_sensor", f"{MAC_UPPER}-cover:1-posControl")
    )
    assert (cover0.state, cover0.attributes["friendly_name"]) == (
        "on",
        "Kitchen Window Left Window calibrated",
    )
    assert (cover1.state, cover1.attributes["friendly_name"]) == (
        "off",
        "Kitchen Window Cover 1 calibrated",
    )
    assert await hass.config_entries.async_unload(entry.entry_id)

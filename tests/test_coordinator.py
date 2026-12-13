"""HA component tests for FalconCoordinator: push updates, configChanged, watchdog, reconnect."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import issue_registry as ir  # noqa: E402

from custom_components.falcon import coordinator as coordinator_mod  # noqa: E402
from custom_components.falcon.const import DOMAIN  # noqa: E402
from tests.conftest import wait_for  # noqa: E402
from tests.fake_falcon import FakeFalconServer  # noqa: E402
from tests.ha_helpers import (  # noqa: E402
    COVER_UID,
    MAC,
    MAC_UPPER,
    TEMP_UID,
    entity_id_for,
    make_entry,
    setup_entry,
)


@pytest.fixture
def fast_timers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shrink the 10 s grace window and reconnect backoff so tests run in real time."""
    monkeypatch.setattr(coordinator_mod, "DISCONNECT_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(coordinator_mod, "RECONNECT_BACKOFF_SECONDS", (0.6,))


async def _setup(hass: HomeAssistant, server: FakeFalconServer):
    entry = make_entry(server)
    assert await setup_entry(hass, entry)
    return entry


async def test_notify_status_deep_merges(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry = await _setup(hass, fake_server)
    cover = entity_id_for(hass, "cover", COVER_UID)

    await fake_server.push_notification(
        "NotifyStatus", {"ts": 1.0, "cover:0": {"state": "opening", "currentPos": 40}}
    )
    await wait_for(lambda: hass.states.get(cover).state == "opening")
    state = hass.states.get(cover)
    assert state.attributes["current_position"] == 40
    status = entry.runtime_data.device.status
    # Untouched sibling fields survive the partial update.
    assert status["cover:0"]["posControl"] is True
    assert status["cover:0"]["targetPos"] == 0
    assert status["temperature:0"]["tC"] == 23.4
    assert "ts" not in status

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_notify_full_status_replaces(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry = await _setup(hass, fake_server)
    cover = entity_id_for(hass, "cover", COVER_UID)
    temp = entity_id_for(hass, "sensor", TEMP_UID)
    assert hass.states.get(temp).state == "23.4"

    await fake_server.push_notification(
        "NotifyFullStatus",
        {
            "ts": 2.0,
            "cover:0": {"id": 0, "state": "open", "currentPos": 100, "posControl": True},
        },
    )
    await wait_for(lambda: hass.states.get(cover).state == "open")
    status = entry.runtime_data.device.status
    assert set(status) == {"cover:0"}
    assert hass.states.get(temp).state == "unavailable"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_config_changed_reloads_when_components_change(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry = await _setup(hass, fake_server)
    old_coordinator = entry.runtime_data

    fake_server.config["cover:1"] = {"id": 1, "name": "Right Window", "kind": "window"}
    await fake_server.push_notification(
        "NotifyEvent", {"events": [{"component": "sys", "event": "configChanged"}]}
    )
    await wait_for(
        lambda: entry.state is ConfigEntryState.LOADED and entry.runtime_data is not old_coordinator
    )
    await hass.async_block_till_done()
    assert entity_id_for(hass, "cover", f"{MAC_UPPER}-cover:1") is not None
    assert "cover:1" in entry.runtime_data.device.config
    assert old_coordinator.device.connected is False

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_config_changed_updates_data_when_components_unchanged(
    hass: HomeAssistant, fake_server: FakeFalconServer
) -> None:
    entry = await _setup(hass, fake_server)
    coordinator = entry.runtime_data
    cover = entity_id_for(hass, "cover", COVER_UID)
    assert hass.states.get(cover).attributes["friendly_name"] == "Kitchen Window Left Window"

    fake_server.config["cover:0"]["name"] = "Patio Window"
    await fake_server.push_notification(
        "NotifyEvent", {"events": [{"component": "cover:0", "event": "configChanged"}]}
    )
    await wait_for(
        lambda: hass.states.get(cover).attributes["friendly_name"] == "Kitchen Window Patio Window"
    )
    assert entry.runtime_data is coordinator

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_watchdog_timeout_closes_hung_socket_grace_then_recovers(
    hass: HomeAssistant, fake_server: FakeFalconServer, fast_timers: None
) -> None:
    entry = await _setup(hass, fake_server)
    coordinator = entry.runtime_data
    coordinator.device._rpc._call_timeout = 0.1  # noqa: SLF001
    cover = entity_id_for(hass, "cover", COVER_UID)

    # Socket stays open but GetStatus never answers: the 5-min watchdog must notice.
    fake_server.hang_methods.add("Falcon.GetStatus")
    await coordinator.async_refresh()
    assert coordinator.device.connected is False
    await wait_for(lambda: fake_server.client_count == 0)
    # Still available during the grace window...
    assert hass.states.get(cover).state != "unavailable"
    # ...then unavailable once the grace window elapses without a successful reconnect.
    await wait_for(lambda: hass.states.get(cover).state == "unavailable")
    first_grace = coordinator._grace_task  # noqa: SLF001

    # Repeated watchdog triggers while down must not spawn extra grace/reconnect tasks.
    reconnect = coordinator._reconnect_task  # noqa: SLF001
    await coordinator.async_refresh()
    assert coordinator._reconnect_task is reconnect  # noqa: SLF001

    fake_server.hang_methods.clear()
    await wait_for(lambda: hass.states.get(cover).state == "closed")
    assert coordinator.available is True
    assert coordinator.device.connected is True
    assert first_grace is None or first_grace.done()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await wait_for(lambda: fake_server.client_count == 0)


async def test_partial_reconnect_failure_closes_socket_and_recovers(
    hass: HomeAssistant, fake_server: FakeFalconServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(coordinator_mod, "DISCONNECT_GRACE_SECONDS", 0.3)
    monkeypatch.setattr(coordinator_mod, "RECONNECT_BACKOFF_SECONDS", (0.05,))
    entry = await _setup(hass, fake_server)
    coordinator = entry.runtime_data
    cover = entity_id_for(hass, "cover", COVER_UID)

    # WS reconnects fine but a later startup RPC fails on every attempt.
    fake_server.fail_methods["Falcon.GetConfig"] = (-114, "config store busy")
    fake_server.received_calls.clear()
    await fake_server.drop_clients()

    await wait_for(lambda: sum(m == "Falcon.GetConfig" for m, _ in fake_server.received_calls) >= 3)
    # Each failed attempt closes its half-open socket; the loop keeps retrying.
    await wait_for(lambda: fake_server.client_count == 0)
    assert not coordinator._reconnect_task.done()  # noqa: SLF001
    # The momentary socket opens never count as "back": grace still marks it unavailable.
    await wait_for(lambda: hass.states.get(cover).state == "unavailable")

    fake_server.fail_methods.clear()
    await wait_for(lambda: hass.states.get(cover).state == "closed")
    assert coordinator.device.connected is True
    assert fake_server.client_count == 1

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_partial_reconnect_ignores_push_and_watchdog_until_ready(
    hass: HomeAssistant, fake_server: FakeFalconServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Push NotifyStatus and watchdog refreshes during a stalled reconnect must not cancel grace."""
    monkeypatch.setattr(coordinator_mod, "DISCONNECT_GRACE_SECONDS", 0.25)
    monkeypatch.setattr(coordinator_mod, "RECONNECT_BACKOFF_SECONDS", (0.05,))
    entry = await _setup(hass, fake_server)
    coordinator = entry.runtime_data
    cover = entity_id_for(hass, "cover", COVER_UID)

    # Hang Falcon.GetConfig on reconnect so WS opens but initialize() stalls (_ready stays False).
    fake_server.hang_methods.add("Falcon.GetConfig")
    await fake_server.drop_clients()
    await wait_for(lambda: fake_server.client_count == 1)
    assert coordinator._ready is False  # noqa: SLF001

    # Server pushes NotifyStatus and watchdog fires while initialize() is still stalled.
    await fake_server.push_notification(
        "NotifyStatus", {"cover:0": {"state": "open", "currentPos": 50}}
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    # Grace timer was not cancelled, so the cover still transitions to unavailable.
    await wait_for(lambda: hass.states.get(cover).state == "unavailable")
    assert coordinator.available is False

    # Unblock startup and drop the stalled socket so the next reconnect completes cleanly.
    fake_server.hang_methods.clear()
    await fake_server.drop_clients()
    await wait_for(lambda: hass.states.get(cover).state == "closed")
    assert coordinator._ready is True  # noqa: SLF001
    assert coordinator.available is True

    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "other_identity",
    [
        pytest.param({"id": "falcon-112233445566", "mac": "112233445566"}, id="another_falcon"),
        pytest.param({"id": "garbage", "mac": "not-a-mac"}, id="unparseable_identity"),
        pytest.param({"api": 2}, id="unsupported_api"),
        pytest.param({"model": None}, id="missing_model"),
    ],
)
async def test_reconnect_to_another_device_keeps_state_and_retries(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    other_identity: dict,
) -> None:
    """A reconnect that finds another Falcon must never show that device's data."""
    monkeypatch.setattr(coordinator_mod, "DISCONNECT_GRACE_SECONDS", 0.4)
    monkeypatch.setattr(coordinator_mod, "RECONNECT_BACKOFF_SECONDS", (0.05,))
    entry = await _setup(hass, fake_server)
    coordinator = entry.runtime_data
    cover = entity_id_for(hass, "cover", COVER_UID)
    assert hass.states.get(cover).attributes["current_position"] == 0
    own_info = dict(fake_server.device_info)
    own_status = {k: dict(v) for k, v in fake_server.status.items()}

    # The host now answers as a different device, with its cover open at 7.
    fake_server.device_info.update(other_identity)
    fake_server.status["cover:0"].update({"state": "open", "currentPos": 7, "targetPos": 7})
    fake_server.config["sys"]["name"] = "Someone Else"
    fake_server.received_calls.clear()
    caplog.clear()
    await fake_server.drop_clients()

    def device_info_calls() -> int:
        return sum(m == "Falcon.GetDeviceInfo" for m, _ in fake_server.received_calls)

    # Several refused attempts, inside the grace window; each closes its socket.
    await wait_for(lambda: device_info_calls() >= 3)
    # A watchdog refresh and a push during grace still publish only our previous state.
    await coordinator.async_refresh()
    await fake_server.push_notification("NotifyStatus", {"cover:0": {"currentPos": 7}})
    await hass.async_block_till_done()
    state = hass.states.get(cover)
    assert state.attributes.get("current_position") != 7
    assert state.state != "open"
    assert coordinator.mac == MAC_UPPER
    assert coordinator.device.unique_id == MAC
    assert coordinator.device.name == "Kitchen Window"
    assert coordinator.data["cover:0"]["currentPos"] == 0
    # Refused right after GetDeviceInfo: the other device's status is never even fetched.
    assert not any(m == "Falcon.GetStatus" for m, _ in fake_server.received_calls)

    # After grace the entity is unavailable, and the loop is still retrying.
    await wait_for(lambda: hass.states.get(cover).state == "unavailable")
    await wait_for(lambda: fake_server.client_count == 0)
    assert not coordinator._reconnect_task.done()  # noqa: SLF001
    assert coordinator.data["cover:0"]["currentPos"] == 0

    # One warning per episode (not one per attempt) and a repair issue.
    warnings = [r for r in caplog.records if r.levelname == "WARNING" and "Falcon at" in r.message]
    assert len(warnings) == 1
    issue_id = f"wrong_device_{entry.entry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    # The right device comes back: recovered, and the repair issue is cleared.
    fake_server.device_info.clear()
    fake_server.device_info.update(own_info)
    fake_server.status.update(own_status)
    fake_server.config["sys"]["name"] = "Kitchen Window"
    await wait_for(lambda: hass.states.get(cover).state == "closed")
    assert hass.states.get(cover).attributes["current_position"] == 0
    assert coordinator.available is True
    assert fake_server.client_count == 1
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reconnect_to_an_unknown_model_recovers_with_no_issue(
    hass: HomeAssistant, fake_server: FakeFalconServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unknown model on a supported api is accepted on reconnect too."""
    monkeypatch.setattr(coordinator_mod, "DISCONNECT_GRACE_SECONDS", 5.0)
    monkeypatch.setattr(coordinator_mod, "RECONNECT_BACKOFF_SECONDS", (0.05,))
    entry = await _setup(hass, fake_server)
    coordinator = entry.runtime_data
    assert coordinator.device_info["model"] == "falcon-1"

    fake_server.device_info["model"] = "falcon-2"
    fake_server.received_calls.clear()
    await fake_server.drop_clients()
    await wait_for(lambda: any(m == "Falcon.GetStatus" for m, _ in fake_server.received_calls))
    await wait_for(lambda: coordinator._ready)  # noqa: SLF001
    assert coordinator.available is True
    assert coordinator.device_info["model"] == "falcon-2"
    assert not ir.async_get(hass).issues

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_wrong_device_warns_once_per_episode_and_clears_on_unload(
    hass: HomeAssistant,
    fake_server: FakeFalconServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One warning per episode (again for a new one); unload clears."""
    monkeypatch.setattr(coordinator_mod, "DISCONNECT_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(coordinator_mod, "RECONNECT_BACKOFF_SECONDS", (0.05,))
    entry = await _setup(hass, fake_server)
    issue_id = f"wrong_device_{entry.entry_id}"
    issues = ir.async_get(hass)
    own = dict(fake_server.device_info)

    def warnings() -> int:
        return sum(
            r.levelname == "WARNING" and "keeping it unavailable" in r.message
            for r in caplog.records
        )

    def device_info_calls() -> int:
        return sum(m == "Falcon.GetDeviceInfo" for m, _ in fake_server.received_calls)

    async def wrong_episode() -> None:
        fake_server.device_info.update(id="falcon-112233445566", mac="112233445566")
        fake_server.received_calls.clear()
        await fake_server.drop_clients()
        await wait_for(lambda: device_info_calls() >= 4)
        assert issues.async_get_issue(DOMAIN, issue_id) is not None

    caplog.clear()
    await wrong_episode()
    assert warnings() == 1

    # Recovery clears the episode; a new episode warns again, still only once.
    fake_server.device_info.clear()
    fake_server.device_info.update(own)
    await wait_for(lambda: entry.runtime_data._ready)  # noqa: SLF001
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    await wrong_episode()
    assert warnings() == 2

    # Unloading while the issue is raised removes it.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id) is None


def test_device_info_brackets_an_ipv6_configuration_url() -> None:
    # HA's device registry rejects `http://fd00::1` and then creates no entities.
    stub = SimpleNamespace(
        mac="489D31E5D750", device=SimpleNamespace(host="fd00::1", name="Falcon", device_info={})
    )
    info = coordinator_mod.FalconCoordinator.device_info.fget(stub)
    assert info["configuration_url"] == "http://[fd00::1]"

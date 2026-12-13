"""Async tests for aiofalcon WsRPC, FalconDevice, and _falcon._tcp discovery parsing."""

from __future__ import annotations

import asyncio

import aiohttp
import pytest

from custom_components.falcon.aiofalcon import (
    FalconAuthError,
    FalconConnectionError,
    FalconDevice,
    FalconIdentityError,
    FalconRpcError,
    FalconUnsupportedApiError,
    format_device_id,
    name_from_config,
    normalize_mac,
    parse_mdns_properties,
    probe_device,
    unique_id_from_device_id,
    unique_id_from_device_info,
    validate_device_info,
)
from custom_components.falcon.aiofalcon.ws_rpc import WsRPC
from tests.conftest import wait_for
from tests.fake_falcon import FakeFalconServer


def test_normalize_mac_and_parse_mdns_properties() -> None:
    assert normalize_mac("48:9D:31:E5:D5:CC") == "489d31e5d5cc"
    assert normalize_mac("48-9d-31-e5-d5-cc") == "489d31e5d5cc"

    with pytest.raises(ValueError):
        normalize_mac("not-a-mac")

    # Matches the firmware TXT fields: mac, fw, gen, model, rpc (no id)
    disc = parse_mdns_properties(
        "192.168.1.42",
        80,
        {
            b"mac": b"489D31E5D5CC",
            b"fw": b"0.9.0",
            b"gen": b"1",
            b"model": b"falcon-1",
            b"rpc": b"/rpc",
        },
        name="Window Elf e5d5cc",
    )
    assert disc.unique_id == "489d31e5d5cc"
    assert disc.device_id == "falcon-489d31e5d5cc"
    assert disc.host == "192.168.1.42"
    assert disc.port == 80
    assert disc.fw == "0.9.0"
    assert disc.gen == 1
    assert disc.model == "falcon-1"
    assert disc.rpc == "/rpc"
    # Older firmware sends no model.
    assert parse_mdns_properties("h", 80, {"mac": "489D31E5D5CC"}).model is None


def test_unique_id_from_device_id_strips_prefix_and_tolerates_bare_mac() -> None:
    assert unique_id_from_device_id("falcon-489d31e5d5cc") == "489d31e5d5cc"
    assert unique_id_from_device_id("Falcon-489D31E5D5CC") == "489d31e5d5cc"
    assert unique_id_from_device_id("  falcon-489d31e5d5cc ") == "489d31e5d5cc"
    assert unique_id_from_device_id("489D31E5D5CC") == "489d31e5d5cc"
    assert unique_id_from_device_id("48:9d:31:e5:d5:cc") == "489d31e5d5cc"
    assert format_device_id("48:9D:31:E5:D5:CC") == "falcon-489d31e5d5cc"
    for bad in ("falcon-", "falcon-e5d5cc", "falcon-489d31e5d5cg", "opener-489d31e5d5cc", ""):
        with pytest.raises(ValueError):
            unique_id_from_device_id(bad)


def test_unique_id_from_device_info_prefers_id_and_rejects_a_mismatch() -> None:
    spec = {"id": "falcon-489d31e5d5cc", "mac": "489D31E5D5CC"}
    assert unique_id_from_device_info(spec) == "489d31e5d5cc"
    # id alone, mac alone, and a malformed id with a good mac.
    assert unique_id_from_device_info({"id": "falcon-489d31e5d5cc"}) == "489d31e5d5cc"
    assert unique_id_from_device_info({"mac": "48:9D:31:E5:D5:CC"}) == "489d31e5d5cc"
    assert unique_id_from_device_info({"id": "falcon-e5d5cc", "mac": "489D31E5D5CC"}) == (
        "489d31e5d5cc"
    )
    with pytest.raises(ValueError):
        unique_id_from_device_info({"id": "falcon-489d31e5d5cc", "mac": "112233445566"})
    with pytest.raises(ValueError):
        unique_id_from_device_info({"id": 7, "mac": None})
    with pytest.raises(ValueError):
        unique_id_from_device_info({})


def test_name_from_config_reads_sys_name() -> None:
    assert name_from_config({"sys": {"name": "  Garage  "}}) == "Garage"
    assert name_from_config({"sys": {"name": ""}}) is None
    assert name_from_config({"sys": {"name": None}}) is None
    assert name_from_config({"sys": "x"}) is None
    assert name_from_config({}) is None
    # The pre-spec shape is not read.
    assert name_from_config({"sys": {"device": {"name": "Old"}}}) is None


async def test_device_initialize_capabilities_and_commands() -> None:
    server = FakeFalconServer(include_sensors=True)
    await server.start()
    device = FalconDevice(server.host, port=server.port)
    try:
        await device.initialize()
        assert device.connected is True
        assert device.mac == "489d31e5d5cc"
        assert device.unique_id == "489d31e5d5cc"
        assert device.device_id == "falcon-489d31e5d5cc"
        assert device.name == "Kitchen Window"
        assert device.cover_ids == [0]
        assert device.temperature_ids == [0]
        assert device.humidity_ids == [0]
        assert device.cover_config(0)["kind"] == "window"

        await device.cover_go_to_position(0, 65)
        await device.cover_stop(0)
        assert ("Cover.GoToPosition", {"id": 0, "pos": 65}) in server.received_calls
        assert ("Cover.Stop", {"id": 0}) in server.received_calls
    finally:
        await device.shutdown()
        await server.stop()


async def test_device_without_optional_sensors() -> None:
    server = FakeFalconServer(include_sensors=False)
    await server.start()
    device = FalconDevice(server.host, port=server.port)
    try:
        await device.initialize()
        assert device.cover_ids == [0]
        assert device.temperature_ids == []
        assert device.humidity_ids == []
    finally:
        await device.shutdown()
        await server.stop()


async def test_push_notifications_merge_and_replace_status() -> None:
    server = FakeFalconServer(include_sensors=True)
    await server.start()

    updates: list[str] = []
    got_update = asyncio.Event()

    def on_update(_dev: FalconDevice, update_type: str) -> None:
        updates.append(update_type)
        got_update.set()

    device = FalconDevice(server.host, port=server.port, on_update=on_update)
    try:
        await device.initialize()

        got_update.clear()
        await server.push_notification(
            "NotifyStatus",
            {"ts": 100.0, "cover:0": {"currentPos": 42, "state": "open"}},
        )
        await asyncio.wait_for(got_update.wait(), timeout=2.0)
        assert device.cover_status(0)["currentPos"] == 42
        assert device.cover_status(0)["state"] == "open"
        # Deep merge preserved untouched fields
        assert device.cover_status(0)["posControl"] is True

        got_update.clear()
        await server.push_notification(
            "NotifyEvent",
            {"ts": 101.0, "events": [{"component": "cover:0", "event": "obstacle"}]},
        )
        await asyncio.wait_for(got_update.wait(), timeout=2.0)
        assert device.last_events == [{"component": "cover:0", "event": "obstacle"}]
    finally:
        await device.shutdown()
        await server.stop()


async def test_rpc_error_and_auth_rejection_and_disconnect_callback() -> None:
    server = FakeFalconServer(password="secret-pw")
    await server.start()

    bad_dev = FalconDevice(server.host, port=server.port, password="wrong")
    try:
        with pytest.raises(FalconAuthError):
            await bad_dev.initialize()
    finally:
        await bad_dev.shutdown()

    disconnected = asyncio.Event()

    def on_update(_dev: FalconDevice, update_type: str) -> None:
        if update_type == "disconnected":
            disconnected.set()

    good_dev = FalconDevice(
        server.host, port=server.port, password="secret-pw", on_update=on_update
    )
    try:
        await good_dev.initialize()
        with pytest.raises(FalconRpcError) as exc_info:
            await good_dev.call_rpc("Falcon.DoesNotExist")
        assert exc_info.value.code == 404

        await server.drop_clients()
        await asyncio.wait_for(disconnected.wait(), timeout=2.0)
    finally:
        await good_dev.shutdown()
        await server.stop()


async def test_http_probe_without_opening_second_ws() -> None:
    server = FakeFalconServer(password="secret-pw")
    await server.start()
    try:
        with pytest.raises(FalconAuthError):
            await probe_device(server.host, port=server.port, password="bad")

        info = await probe_device(server.host, port=server.port, password="secret-pw")
        assert info["id"] == f"falcon-{server.mac}"
        assert info["mac"] == server.mac.upper()
        assert info["model"] == "falcon-1"
    finally:
        await server.stop()


@pytest.mark.parametrize(
    ("host", "url_host"),
    [
        ("192.168.15.242", "192.168.15.242"),
        ("falcon.local", "falcon.local"),
        ("2001:db8::1", "[2001:db8::1]"),
        ("[2001:db8::1]", "[2001:db8::1]"),
    ],
)
def test_ws_url_brackets_an_ipv6_host_once(host: str, url_host: str) -> None:
    assert WsRPC(host).url == f"ws://{url_host}:80/rpc"


async def test_http_probe_brackets_an_ipv6_host() -> None:
    class _RefusingSession:
        def post(self, url: str, **_kwargs: object) -> None:
            raise aiohttp.ClientConnectionError(f"refused {url}")

    # Unbracketed, `http://2001:db8::1:80/rpc` is an invalid URL and never connects.
    with pytest.raises(FalconConnectionError, match=r"http://\[2001:db8::1\]:80/rpc"):
        await probe_device("2001:db8::1", session=_RefusingSession())  # type: ignore[arg-type]


async def test_malformed_frames_and_bad_error_codes_keep_reader_alive() -> None:
    server = FakeFalconServer()
    await server.start()

    def raising_callback(_dev: FalconDevice, update_type: str) -> None:
        if update_type == "status":
            raise RuntimeError("boom in callback")

    device = FalconDevice(server.host, port=server.port, on_update=raising_callback)
    try:
        await device.initialize()

        # 1. Invalid JSON, unhashable id, unknown id
        await server.push_raw("not valid json {{{")
        await server.push_raw('{"jsonrpc":"2.0","id":[1,2],"result":{}}')
        await server.push_raw('{"jsonrpc":"2.0","id":999999,"result":{}}')

        # 2. Raising notification callback does not kill the reader loop
        await server.push_notification("NotifyStatus", {"cover:0": {"currentPos": 55}})

        # 3. Error replies with null / non-numeric string code do not kill the reader loop
        with pytest.raises(FalconRpcError) as null_err:
            await device.call_rpc("Test.NullErrorCode")
        assert null_err.value.code == -1

        with pytest.raises(FalconRpcError) as str_err:
            await device.call_rpc("Test.StringErrorCode")
        assert str_err.value.code == -1

        # 4. Connection is still healthy and subsequent calls succeed
        assert device.connected is True
        info = await device.call_rpc("Falcon.GetDeviceInfo")
        assert info["mac"] == server.mac.upper()
    finally:
        await device.shutdown()
        await server.stop()


async def test_timeout_cancel_disconnect_mid_call_and_reconnect() -> None:
    from custom_components.falcon.aiofalcon import FalconConnectionError, FalconTimeoutError

    server = FakeFalconServer()
    await server.start()
    device = FalconDevice(server.host, port=server.port)
    try:
        await device.initialize()

        # Timeout cleans up pending entry
        with pytest.raises(FalconTimeoutError):
            await device._rpc.call("Test.Hang", timeout=0.05)  # noqa: SLF001
        assert device._rpc._pending == {}  # noqa: SLF001

        # Cancelled call cleans up pending entry
        task = asyncio.create_task(device._rpc.call("Test.Hang", timeout=5.0))  # noqa: SLF001
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert device._rpc._pending == {}  # noqa: SLF001

        # Disconnect mid-call fails pending call and flips connected -> False
        in_flight = asyncio.create_task(device._rpc.call("Test.Hang", timeout=5.0))  # noqa: SLF001
        await asyncio.sleep(0.02)
        await server.drop_clients()
        with pytest.raises(FalconConnectionError):
            await in_flight
        await asyncio.sleep(0.02)
        assert device.connected is False

        # Can cleanly reconnect after server drop
        await device.initialize()
        assert device.connected is True
    finally:
        await device.shutdown()
        await server.stop()


async def test_http_probe_non_json_200_raises_connection_error() -> None:
    from aiohttp import web

    async def plain_html(_req: web.Request) -> web.Response:
        return web.Response(status=200, text="<html>not json</html>", content_type="text/html")

    app = web.Application()
    app.router.add_post("/rpc", plain_html)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    assert site._server is not None
    port = site._server.sockets[0].getsockname()[1]
    try:
        with pytest.raises(FalconConnectionError):
            await probe_device("127.0.0.1", port=port)
    finally:
        await runner.cleanup()


async def test_device_name_falls_back_from_sys_name_to_device_info_to_mac6() -> None:
    server = FakeFalconServer(name="Garage")
    await server.start()
    device = FalconDevice(server.host, port=server.port)
    try:
        await device.initialize()
        assert device.name == "Garage"
        device.config["sys"] = {"name": "Renamed"}
        assert device.name == "Renamed"
        device.config["sys"] = {}
        assert device.name == "Garage"
        device.device_info.pop("name")
        assert device.name == "Falcon e5d5cc"
    finally:
        await device.shutdown()
        await server.stop()


# --- identity and api check at setup ---------------------------------------------------

_INFO = {"id": "falcon-489d31e5d5cc", "mac": "489D31E5D5CC", "api": 1, "model": "falcon-1"}


def test_validate_device_info_checks_identity_then_api() -> None:
    assert validate_device_info(_INFO) == "489d31e5d5cc"
    assert validate_device_info(_INFO, "489d31e5d5cc") == "489d31e5d5cc"
    assert validate_device_info(_INFO, "falcon-489D31E5D5CC") == "489d31e5d5cc"
    with pytest.raises(FalconIdentityError):
        validate_device_info(_INFO, "112233445566")
    # Unparseable identity fails closed, with or without an expected id.
    for bad in ({"id": "garbage", "api": 1}, {"api": 1}, {**_INFO, "mac": "112233445566"}):
        with pytest.raises(FalconIdentityError):
            validate_device_info(bad)
        with pytest.raises(FalconIdentityError):
            validate_device_info(bad, "489d31e5d5cc")
    # A client refuses an api it does not know.
    for api in (2, 0, None, "1", True):
        info = {**_INFO, "api": api}
        if api is None:
            info.pop("api")
        with pytest.raises(FalconUnsupportedApiError):
            validate_device_info(info)
    # `api` is the only compatibility gate, so an unknown board
    # model (a two-cover falcon-2 on api 1) is accepted; the model is used for display.
    for model in ("falcon-2", "Falcon-1", "falcon-9x"):
        assert validate_device_info({**_INFO, "model": model}) == "489d31e5d5cc"
    # A missing model is malformed GetDeviceInfo (every api 1 firmware sends it).
    for model in ("", "  ", None, 1):
        info = {**_INFO, "model": model}
        if model is None:
            info.pop("model")
        with pytest.raises(FalconIdentityError, match="no model"):
            validate_device_info(info)
    # Checked after identity and api, so a wrong device is still reported as one.
    with pytest.raises(FalconIdentityError, match="expected"):
        validate_device_info({**_INFO, "model": None}, "112233445566")
    with pytest.raises(FalconUnsupportedApiError):
        validate_device_info({**_INFO, "api": 2, "model": None})


@pytest.mark.parametrize(
    ("device_info", "expected", "error"),
    [
        ({"id": "falcon-112233445566", "mac": "112233445566"}, "489d31e5d5cc", FalconIdentityError),
        ({"id": "garbage", "mac": None}, "489d31e5d5cc", FalconIdentityError),
        ({"api": 2}, "489d31e5d5cc", FalconUnsupportedApiError),
        ({"model": None}, "489d31e5d5cc", FalconIdentityError),
    ],
)
async def test_initialize_refuses_before_adopting_anything(
    device_info: dict, expected: str, error: type[Exception]
) -> None:
    server = FakeFalconServer()
    await server.start()
    device = FalconDevice(server.host, port=server.port)
    try:
        await device.initialize(expected)
        before = (
            dict(device.device_info),
            list(device.methods),
            dict(device.config),
            dict(device.status),
        )

        # Another Falcon (or one with an unknown api) now answers at this host.
        await device.shutdown()
        server.device_info.update(device_info)
        server.status["cover:0"]["currentPos"] = 7
        server.config["sys"]["name"] = "Someone Else"
        server.received_calls.clear()
        with pytest.raises(error):
            await device.initialize(expected)
        # Checked right after GetDeviceInfo: nothing else is fetched, nothing is adopted.
        assert [m for m, _ in server.received_calls] == ["Falcon.GetDeviceInfo"]
        after = (device.device_info, device.methods, device.config, device.status)
        assert after == before
        assert device.unique_id == "489d31e5d5cc"
        assert device.name == "Kitchen Window"

        # Pushes from the unverified socket never reach the stored status.
        await server.push_notification("NotifyStatus", {"cover:0": {"currentPos": 7}})
        await server.push_notification("NotifyFullStatus", dict(server.status))
        await asyncio.sleep(0.05)
        assert device.status["cover:0"]["currentPos"] == 0
    finally:
        await device.shutdown()
        await server.stop()


async def test_initialize_failure_after_identity_keeps_previous_state() -> None:
    server = FakeFalconServer()
    await server.start()
    device = FalconDevice(server.host, port=server.port)
    try:
        await device.initialize("489d31e5d5cc")
        await device.shutdown()
        server.status["cover:0"]["currentPos"] = 7
        server.config["sys"]["name"] = "Renamed"
        server.fail_methods["Falcon.GetStatus"] = (-114, "busy")
        with pytest.raises(FalconRpcError):
            await device.initialize("489d31e5d5cc")
        # GetConfig succeeded on this attempt but is not adopted without GetStatus.
        assert device.name == "Kitchen Window"
        assert device.status["cover:0"]["currentPos"] == 0

        # The right device's pushes still apply once it is verified.
        server.fail_methods.clear()
        await device.shutdown()
        await device.initialize("489d31e5d5cc")
        assert device.status["cover:0"]["currentPos"] == 7
        await server.push_notification("NotifyStatus", {"cover:0": {"currentPos": 9}})
        await wait_for(lambda: device.status["cover:0"]["currentPos"] == 9)
    finally:
        await device.shutdown()
        await server.stop()

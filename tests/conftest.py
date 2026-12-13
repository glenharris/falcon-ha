"""Shared fixtures for Falcon tests.

Pure aiofalcon/utils tests run with plain pytest + pytest-asyncio. Home Assistant component
tests (test_init, test_coordinator, test_entities, test_config_flow, test_diagnostics) need
`pytest-homeassistant-custom-component` and are skipped when it is not installed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from typing import Any

import pytest

from tests.fake_falcon import FakeFalconServer

try:
    import pytest_homeassistant_custom_component  # noqa: F401

    HAS_HA = True
except ImportError:  # pragma: no cover - depends on the installed test extras
    HAS_HA = False


async def wait_for(predicate: Callable[[], Any], timeout: float = 5.0) -> None:
    """Poll `predicate` on the event loop until it is truthy or fail after `timeout`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("Timed out waiting for condition")
        await asyncio.sleep(0.01)


@pytest.fixture
async def fake_server() -> AsyncGenerator[FakeFalconServer]:
    """A running FakeFalconServer with cover + temperature/humidity sensors."""
    server = FakeFalconServer(include_sensors=True)
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


if HAS_HA:

    @pytest.fixture(autouse=True)
    def _falcon_test_env(request: pytest.FixtureRequest, socket_enabled: None) -> None:
        """Allow loopback sockets for FakeFalconServer; enable custom_components for HA tests.

        pytest-homeassistant-custom-component disables sockets and keeps the host allowlist at
        127.0.0.1, so re-enabling sockets here still keeps tests off the real network.
        Zeroconf is mocked because `falcon` declares a manifest dependency on it.
        """
        if "hass" in request.fixturenames:
            request.getfixturevalue("enable_custom_integrations")
            request.getfixturevalue("mock_async_zeroconf")

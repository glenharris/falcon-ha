"""High-level Falcon device model built on WsRPC."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from typing import Any

import aiohttp

from .discovery import (
    format_device_id,
    name_from_config,
    normalize_mac,
    unique_id_from_device_info,
    validate_device_info,
)
from .ws_rpc import WsRPC

UpdateCallback = Callable[["FalconDevice", str], Awaitable[None] | None]


def _deep_merge(target: dict[str, Any], delta: dict[str, Any]) -> None:
    """Recursively merge `delta` into `target` in place."""
    for key, val in delta.items():
        if isinstance(val, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], val)
        else:
            target[key] = deepcopy(val)


class FalconDevice:
    """Represents a single Falcon device with live WebSocket state and capabilities."""

    def __init__(
        self,
        host: str,
        *,
        port: int = 80,
        path: str = "/rpc",
        session: aiohttp.ClientSession | None = None,
        password: str | None = None,
        on_update: UpdateCallback | None = None,
    ) -> None:
        self._host = host
        self._port = int(port)
        self._on_update = on_update
        self._rpc = WsRPC(
            host,
            port=port,
            path=path,
            session=session,
            password=password,
            on_notification=self._handle_notification,
            on_connection_change=self._handle_connection_change,
        )

        self.device_info: dict[str, Any] = {}
        self.config: dict[str, Any] = {}
        self.status: dict[str, Any] = {}
        self.methods: list[str] = []
        self.last_events: list[dict[str, Any]] = []
        # Notifications are applied only once this socket's GetDeviceInfo has been validated,
        # so a different device at the same host can never write into our state.
        self._verified: bool = False

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    @property
    def connected(self) -> bool:
        return self._rpc.connected

    @property
    def unique_id(self) -> str | None:
        """Bare lowercase mac12 from GetDeviceInfo `id` (`falcon-<mac12>`), else its `mac`."""
        try:
            return unique_id_from_device_info(self.device_info)
        except ValueError:
            return None

    @property
    def device_id(self) -> str | None:
        """The spec device id, `falcon-<mac12>`."""
        unique_id = self.unique_id
        return format_device_id(unique_id) if unique_id else None

    @property
    def mac(self) -> str | None:
        """Lowercase mac12. Same value as `unique_id`; `id` wins over a disagreeing `mac`."""
        if self.unique_id is not None:
            return self.unique_id
        raw = self.device_info.get("mac")
        if not isinstance(raw, str):
            return None
        try:
            return normalize_mac(raw)
        except ValueError:
            return raw.lower()

    @property
    def name(self) -> str:
        """GetConfig `sys.name`, else GetDeviceInfo `name`, else `Falcon <mac6>`."""
        configured = name_from_config(self.config)
        if configured:
            return configured
        if isinstance(self.device_info.get("name"), str) and self.device_info["name"].strip():
            return self.device_info["name"].strip()
        return f"Falcon {self.mac[-6:]}" if self.mac else f"Falcon {self._host}"

    def _component_ids(self, prefix: str) -> list[int]:
        ids: set[int] = set()
        for source in (self.status, self.config):
            for key in source:
                if key.startswith(f"{prefix}:"):
                    suffix = key.split(":", 1)[1]
                    if suffix.isdigit():
                        ids.add(int(suffix))
        return sorted(ids)

    @property
    def cover_ids(self) -> list[int]:
        return self._component_ids("cover")

    @property
    def temperature_ids(self) -> list[int]:
        return self._component_ids("temperature")

    @property
    def humidity_ids(self) -> list[int]:
        return self._component_ids("humidity")

    def cover_status(self, cover_id: int) -> dict[str, Any]:
        val = self.status.get(f"cover:{cover_id}")
        return val if isinstance(val, dict) else {}

    def cover_config(self, cover_id: int) -> dict[str, Any]:
        val = self.config.get(f"cover:{cover_id}")
        return val if isinstance(val, dict) else {}

    async def initialize(self, expected_unique_id: str | None = None) -> None:
        """Connect, validate GetDeviceInfo, then fetch config, status, and methods.

        Setup order: `Falcon.GetDeviceInfo` comes first and must
        identify the expected device (`expected_unique_id`, bare mac12 or `falcon-<mac12>`)
        with a supported `api`. Nothing is adopted until every startup call has succeeded, so
        on any error (FalconIdentityError, FalconUnsupportedApiError, a failed RPC) the
        previous `device_info`, `methods`, `config`, and `status` stay as they were. The
        socket is left open on error; the caller closes it with `shutdown()`.
        """
        self._verified = False
        await self._rpc.connect()
        device_info = await self._rpc.call("Falcon.GetDeviceInfo")
        validate_device_info(device_info, expected_unique_id)
        self._verified = True
        methods_res = await self._rpc.call("Falcon.ListMethods")
        raw_methods = methods_res.get("methods", [])
        methods = [m for m in raw_methods if isinstance(m, str)]
        config = await self._rpc.call("Falcon.GetConfig")
        status = await self._rpc.call("Falcon.GetStatus")
        self.device_info = device_info
        self.methods = methods
        self.config = config
        self.status = status

    async def shutdown(self) -> None:
        """Close the WebSocket connection."""
        await self._rpc.disconnect()

    async def call_rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Direct JSON-RPC call passthrough."""
        return await self._rpc.call(method, params)

    async def cover_open(self, cover_id: int = 0) -> dict[str, Any]:
        return await self._rpc.call("Cover.Open", {"id": cover_id})

    async def cover_close(self, cover_id: int = 0) -> dict[str, Any]:
        return await self._rpc.call("Cover.Close", {"id": cover_id})

    async def cover_stop(self, cover_id: int = 0) -> dict[str, Any]:
        return await self._rpc.call("Cover.Stop", {"id": cover_id})

    async def cover_go_to_position(self, cover_id: int, pos: int) -> dict[str, Any]:
        clamped = max(0, min(100, int(pos)))
        return await self._rpc.call("Cover.GoToPosition", {"id": cover_id, "pos": clamped})

    async def reboot(self) -> dict[str, Any]:
        return await self._rpc.call("Falcon.Reboot")

    async def _handle_notification(self, method: str, params: dict[str, Any]) -> None:
        if not self._verified:
            return
        if method == "NotifyStatus":
            _deep_merge(self.status, {k: v for k, v in params.items() if k != "ts"})
            await self._emit_update("status")
        elif method == "NotifyFullStatus":
            self.status = deepcopy({k: v for k, v in params.items() if k != "ts"})
            await self._emit_update("full_status")
        elif method == "NotifyEvent":
            events = params.get("events")
            if isinstance(events, list):
                self.last_events = [e for e in events if isinstance(e, dict)]
            await self._emit_update("event")

    async def _handle_connection_change(self, connected: bool) -> None:
        if not connected:
            self._verified = False
        await self._emit_update("connected" if connected else "disconnected")

    async def _emit_update(self, update_type: str) -> None:
        if self._on_update is not None:
            res = self._on_update(self, update_type)
            if asyncio.iscoroutine(res):
                await res

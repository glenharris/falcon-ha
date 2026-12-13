"""Async WebSocket JSON-RPC 2.0 transport for Falcon devices."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from .exceptions import (
    FalconAuthError,
    FalconConnectionError,
    FalconRpcError,
    FalconTimeoutError,
)

_LOGGER = logging.getLogger(__name__)

NotificationCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]
StateCallback = Callable[[bool], Awaitable[None] | None]


def url_host(host: str) -> str:
    """Host as written in a URL: an IPv6 literal goes in brackets (`2001:db8::1` -> `[...]`)."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def parse_error_code(raw: Any) -> int:
    if isinstance(raw, bool):
        return -1
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            return -1
    return -1


class WsRPC:
    """JSON-RPC 2.0 client over WebSocket with request correlation and push dispatch."""

    def __init__(
        self,
        host: str,
        *,
        port: int = 80,
        path: str = "/rpc",
        session: aiohttp.ClientSession | None = None,
        on_notification: NotificationCallback | None = None,
        on_connection_change: StateCallback | None = None,
        password: str | None = None,
        heartbeat: float = 55.0,
        call_timeout: float = 10.0,
        connect_timeout: float = 10.0,
    ) -> None:
        self._host = host
        self._port = int(port)
        self._path = path if path.startswith("/") else f"/{path}"
        self._external_session = session
        self._owned_session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._on_notification = on_notification
        self._on_connection_change = on_connection_change
        self._password = password
        self._heartbeat = float(heartbeat)
        self._call_timeout = float(call_timeout)
        self._connect_timeout = float(connect_timeout)

        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._rx_task: asyncio.Task[None] | None = None
        self._closing = False

    @property
    def url(self) -> str:
        return f"ws://{url_host(self._host)}:{self._port}{self._path}"

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def _ensure_session(self) -> tuple[aiohttp.ClientSession, bool]:
        if self._external_session is not None:
            return self._external_session, False
        if self._owned_session is None or self._owned_session.closed:
            self._owned_session = aiohttp.ClientSession()
            return self._owned_session, True
        return self._owned_session, False

    async def connect(self) -> None:
        """Open the WebSocket and start the receive loop."""
        if self.connected:
            return
        self._closing = False
        session, created_session = await self._ensure_session()
        headers: dict[str, str] = {}
        if self._password:
            headers["Authorization"] = f"Bearer {self._password}"
        try:
            self._ws = await asyncio.wait_for(
                session.ws_connect(
                    self.url,
                    heartbeat=self._heartbeat,
                    headers=headers or None,
                ),
                timeout=self._connect_timeout,
            )
        except TimeoutError as err:
            await self._cleanup_failed_session(created_session)
            raise FalconConnectionError(f"Timed out connecting to {self.url}") from err
        except aiohttp.ClientResponseError as err:
            await self._cleanup_failed_session(created_session)
            if err.status == 401:
                raise FalconAuthError("Authentication rejected by Falcon device") from err
            raise FalconConnectionError(f"Failed to connect to {self.url}: {err}") from err
        except (aiohttp.ClientError, OSError) as err:
            await self._cleanup_failed_session(created_session)
            raise FalconConnectionError(f"Failed to connect to {self.url}: {err}") from err

        self._rx_task = asyncio.create_task(self._receive_loop(), name=f"aiofalcon-rx-{self._host}")
        await self._emit_connection_change(True)

    async def _cleanup_failed_session(self, created_session: bool) -> None:
        if created_session and self._owned_session is not None and not self._owned_session.closed:
            await self._owned_session.close()
            self._owned_session = None

    async def disconnect(self) -> None:
        """Close the WebSocket and fail any pending calls."""
        self._closing = True
        rx_task = self._rx_task
        self._rx_task = None
        try:
            if rx_task is not None and not rx_task.done():
                rx_task.cancel()
                try:
                    await rx_task
                except asyncio.CancelledError:
                    # Re-raise if our own caller was cancelled, not just rx_task.
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
        finally:
            ws = self._ws
            self._ws = None
            if ws is not None and not ws.closed:
                await ws.close()
            self._fail_all_pending(FalconConnectionError("Disconnected"))

            if self._owned_session is not None and not self._owned_session.closed:
                await self._owned_session.close()
                self._owned_session = None

    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a JSON-RPC 2.0 request and await its result."""
        if not self.connected or self._ws is None:
            raise FalconConnectionError("Not connected")

        req_id = self._next_id
        self._next_id += 1

        frame: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": req_id,
            "src": "ha-falcon",
            "method": method,
        }
        if params is not None:
            frame["params"] = params

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut

        try:
            try:
                await self._ws.send_str(json.dumps(frame))
            except Exception as err:
                raise FalconConnectionError(f"Send failed for {method}: {err}") from err

            try:
                return await asyncio.wait_for(
                    fut, timeout=timeout if timeout is not None else self._call_timeout
                )
            except TimeoutError as err:
                raise FalconTimeoutError(f"RPC call {method} timed out") from err
        finally:
            self._pending.pop(req_id, None)

    async def _receive_loop(self) -> None:
        ws = self._ws
        assert ws is not None
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        await self._handle_text(msg.data)
                    except asyncio.CancelledError:
                        raise
                    except Exception as err:
                        _LOGGER.debug("Error handling WS frame from %s: %s", self.url, err)
                elif msg.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.ERROR,
                ):
                    break
        except asyncio.CancelledError:
            raise
        except Exception as err:  # pragma: no cover - defensive
            _LOGGER.debug("WsRPC receive error on %s: %s", self.url, err)
        finally:
            if not ws.closed:
                await ws.close()
            if self._ws is ws:
                self._ws = None
            self._fail_all_pending(FalconConnectionError("WebSocket closed"))
            if not self._closing:
                await self._emit_connection_change(False)

    async def _handle_text(self, raw: str) -> None:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            _LOGGER.debug("Ignoring invalid JSON frame from %s", self.url)
            return

        if not isinstance(payload, dict):
            return

        # Response to an in-flight RPC call (guard against unhashable/non-int ids)
        if "id" in payload:
            req_id = payload["id"]
            if isinstance(req_id, int) and not isinstance(req_id, bool) and req_id in self._pending:
                fut = self._pending.pop(req_id)
                if fut.done():
                    return
                if "error" in payload and payload["error"] is not None:
                    err = payload["error"]
                    code = parse_error_code(err.get("code")) if isinstance(err, dict) else -1
                    message = (
                        str(err.get("message", "Unknown error"))
                        if isinstance(err, dict)
                        else str(err)
                    )
                    data = err.get("data") if isinstance(err, dict) else None
                    if code == 401:
                        fut.set_exception(FalconAuthError(message))
                    else:
                        fut.set_exception(FalconRpcError(code, message, data))
                else:
                    result = payload.get("result")
                    fut.set_result(result if isinstance(result, dict) else {"value": result})
                return

        # Unsolicited notification (NotifyStatus / NotifyFullStatus / NotifyEvent)
        method = payload.get("method")
        if isinstance(method, str) and self._on_notification is not None:
            params = payload.get("params")
            try:
                res = self._on_notification(method, params if isinstance(params, dict) else {})
                if asyncio.iscoroutine(res):
                    await res
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOGGER.warning("Notification callback failed for %s: %s", method, err)

    def _fail_all_pending(self, exc: Exception) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()

    async def _emit_connection_change(self, connected: bool) -> None:
        if self._on_connection_change is not None:
            try:
                res = self._on_connection_change(connected)
                if asyncio.iscoroutine(res):
                    await res
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOGGER.warning("Connection-state callback failed: %s", err)

"""HTTP POST /rpc fallback and single-shot probe helper (avoids opening a 2nd WebSocket)."""

from __future__ import annotations

import json
from typing import Any

import aiohttp

from .exceptions import FalconAuthError, FalconConnectionError, FalconRpcError
from .ws_rpc import parse_error_code, url_host


async def http_rpc_call(
    host: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    port: int = 80,
    path: str = "/rpc",
    session: aiohttp.ClientSession | None = None,
    password: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Perform a single JSON-RPC 2.0 request over HTTP POST /rpc."""
    clean_path = path if path.startswith("/") else f"/{path}"
    url = f"http://{url_host(host)}:{int(port)}{clean_path}"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if password:
        headers["Authorization"] = f"Bearer {password}"

    frame: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": 1,
        "src": "ha-falcon-probe",
        "method": method,
    }
    if params is not None:
        frame["params"] = params

    owned = session is None
    client = session if session is not None else aiohttp.ClientSession()
    try:
        async with client.post(
            url,
            json=frame,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            if resp.status == 401:
                raise FalconAuthError("Authentication required")
            if resp.status >= 400:
                raise FalconConnectionError(f"HTTP {resp.status} from {url}")
            try:
                payload = await resp.json(content_type=None)
            except (json.JSONDecodeError, aiohttp.ContentTypeError, ValueError) as err:
                raise FalconConnectionError(f"Non-JSON response from {url}: {err}") from err
    except (aiohttp.ClientError, TimeoutError, OSError) as err:
        raise FalconConnectionError(f"HTTP probe failed for {url}: {err}") from err
    finally:
        if owned:
            await client.close()

    if not isinstance(payload, dict):
        raise FalconConnectionError(f"Invalid JSON-RPC response from {url}")
    if "error" in payload and payload["error"] is not None:
        err = payload["error"]
        code = parse_error_code(err.get("code")) if isinstance(err, dict) else -1
        msg = str(err.get("message", "Unknown error")) if isinstance(err, dict) else str(err)
        if code == 401:
            raise FalconAuthError(msg)
        raise FalconRpcError(code, msg, err.get("data") if isinstance(err, dict) else None)

    result = payload.get("result")
    return result if isinstance(result, dict) else {"value": result}


async def probe_device(
    host: str,
    *,
    port: int = 80,
    path: str = "/rpc",
    session: aiohttp.ClientSession | None = None,
    password: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Probe a Falcon device over HTTP POST /rpc using Falcon.GetDeviceInfo."""
    return await http_rpc_call(
        host,
        "Falcon.GetDeviceInfo",
        port=port,
        path=path,
        session=session,
        password=password,
        timeout=timeout,
    )

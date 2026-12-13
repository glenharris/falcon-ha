"""Fake Falcon WebSocket JSON-RPC 2.0 server for tests and local development."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from aiohttp import WSMsgType, web


class FakeFalconServer:
    """In-process aiohttp WebSocket server speaking Falcon's JSON-RPC 2.0 protocol."""

    def __init__(
        self,
        *,
        mac: str = "489d31e5d5cc",
        name: str = "Kitchen Window",
        include_sensors: bool = True,
        password: str | None = None,
    ) -> None:
        self.mac = mac
        self.password = password
        # Falcon.GetDeviceInfo: id is falcon-<mac12 lowercase>, mac is upper case.
        self.device_info: dict[str, Any] = {
            "id": f"falcon-{mac.lower()}",
            "mac": mac.upper(),
            "name": name,
            "app": "falcon",
            "model": "falcon-1",
            "gen": 1,
            "api": 1,
            "ver": "0.9.0",
            "fwId": "0.9.0-3-g736dcb8",
            "uiVer": "0.3.0",
            "authEn": password is not None,
            "authDomain": None,
        }
        # The device name is config sys.name.
        self.config: dict[str, Any] = {
            "sys": {"name": name},
            "cover:0": {"id": 0, "name": "Left Window", "kind": "window"},
        }
        self.status: dict[str, Any] = {
            "sys": {"uptime": 1234},
            "wifi": {"status": "got ip", "rssi": -54},
            "cover:0": {
                "id": 0,
                "state": "closed",
                "currentPos": 0,
                "targetPos": 0,
                "posControl": True,
                "calibrating": False,
                "errors": [],
            },
        }
        if include_sensors:
            self.config["temperature:0"] = {"id": 0, "name": "Room Temp"}
            self.config["humidity:0"] = {"id": 0, "name": "Room Humidity"}
            self.status["temperature:0"] = {"id": 0, "tC": 23.4, "tF": 74.1}
            self.status["humidity:0"] = {"id": 0, "rh": 51.2}

        self.received_calls: list[tuple[str, dict[str, Any]]] = []
        # Fault injection: methods that never answer, and methods that return an error.
        self.hang_methods: set[str] = set()
        self.fail_methods: dict[str, tuple[int, str]] = {}
        self._clients: set[web.WebSocketResponse] = set()
        self._runner: web.AppRunner | None = None
        self.host: str = "127.0.0.1"
        self.port: int = 0

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/rpc", self._handle_ws)
        app.router.add_post("/rpc", self._handle_http_rpc)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, 0)
        await site.start()
        assert site._server is not None
        sockets = site._server.sockets
        assert sockets
        self.port = sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for ws in list(self._clients):
            await ws.close()
        self._clients.clear()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    @property
    def client_count(self) -> int:
        """Number of currently open WebSocket clients."""
        return sum(1 for ws in self._clients if not ws.closed)

    async def drop_clients(self) -> None:
        """Force-close all active WebSocket clients to test disconnect handling."""
        for ws in list(self._clients):
            await ws.close()
        self._clients.clear()

    async def push_raw(self, text: str) -> None:
        for ws in list(self._clients):
            if not ws.closed:
                await ws.send_str(text)

    async def push_notification(self, method: str, params: dict[str, Any]) -> None:
        frame = json.dumps(
            {"jsonrpc": "2.0", "src": self.device_info["id"], "method": method, "params": params}
        )
        for ws in list(self._clients):
            if not ws.closed:
                await ws.send_str(frame)

    async def _handle_http_rpc(self, request: web.Request) -> web.StreamResponse:
        if self.password is not None:
            auth = request.headers.get("Authorization", "")
            if auth != f"Bearer {self.password}":
                return web.Response(status=401, text="Unauthorized")
        req = await request.json()
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        self.received_calls.append((method, deepcopy(params)))
        resp = self._dispatch(req_id, method, params) or {"id": req_id, "result": None}
        resp.setdefault("jsonrpc", "2.0")
        return web.json_response(resp)

    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        if self.password is not None:
            auth = request.headers.get("Authorization", "")
            if auth != f"Bearer {self.password}":
                return web.Response(status=401, text="Unauthorized")

        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._clients.add(ws)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                req = json.loads(msg.data)
                req_id = req.get("id")
                method = req.get("method", "")
                params = req.get("params") or {}
                self.received_calls.append((method, deepcopy(params)))

                resp = self._dispatch(req_id, method, params)
                if resp is not None:
                    resp.setdefault("jsonrpc", "2.0")
                    await ws.send_str(json.dumps(resp))
        finally:
            self._clients.discard(ws)
        return ws

    def _dispatch(self, req_id: Any, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if method in self.hang_methods:
            return None
        if method in self.fail_methods:
            code, message = self.fail_methods[method]
            return {"id": req_id, "error": {"code": code, "message": message}}
        if method == "Falcon.GetDeviceInfo":
            return {"id": req_id, "result": deepcopy(self.device_info)}
        if method == "Falcon.ListMethods":
            return {
                "id": req_id,
                "result": {
                    "methods": [
                        "Falcon.GetDeviceInfo",
                        "Falcon.ListMethods",
                        "Falcon.GetConfig",
                        "Falcon.GetStatus",
                        "Falcon.Reboot",
                        "Cover.Open",
                        "Cover.Close",
                        "Cover.Stop",
                        "Cover.GoToPosition",
                    ]
                },
            }
        if method == "Falcon.GetConfig":
            return {"id": req_id, "result": deepcopy(self.config)}
        if method == "Falcon.GetStatus":
            return {"id": req_id, "result": deepcopy(self.status)}
        if method == "Falcon.Reboot":
            return {"id": req_id, "result": None}
        if method == "Cover.Open":
            cid = params.get("id", 0)
            self.status[f"cover:{cid}"]["state"] = "opening"
            return {"id": req_id, "result": None}
        if method == "Cover.Close":
            cid = params.get("id", 0)
            self.status[f"cover:{cid}"]["state"] = "closing"
            return {"id": req_id, "result": None}
        if method == "Cover.Stop":
            cid = params.get("id", 0)
            self.status[f"cover:{cid}"]["state"] = "stopped"
            return {"id": req_id, "result": None}
        if method == "Cover.GoToPosition":
            cid = params.get("id", 0)
            pos = int(params["pos"])
            self.status[f"cover:{cid}"]["currentPos"] = pos
            self.status[f"cover:{cid}"]["targetPos"] = pos
            self.status[f"cover:{cid}"]["state"] = "open" if pos > 0 else "closed"
            return {"id": req_id, "result": None}
        if method == "Cover.Calibrate":
            cid = params.get("id", 0)
            self.status[f"cover:{cid}"]["calibrating"] = True
            return {"id": req_id, "result": None}
        if method == "Test.NullErrorCode":
            return {"id": req_id, "error": {"code": None, "message": "null code"}}
        if method == "Test.StringErrorCode":
            return {"id": req_id, "error": {"code": "bad", "message": "string code"}}
        if method == "Test.Hang":
            return None
        return {
            "id": req_id,
            "error": {"code": 404, "message": f"Method {method} not found"},
        }

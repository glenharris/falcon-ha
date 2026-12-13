"""Exceptions raised by aiofalcon."""

from __future__ import annotations


class FalconError(Exception):
    """Base exception for aiofalcon."""


class FalconConnectionError(FalconError):
    """Raised when the WebSocket connection cannot be established or drops."""


class FalconTimeoutError(FalconError):
    """Raised when an RPC call times out."""


class FalconAuthError(FalconError):
    """Raised when the device rejects credentials (JSON-RPC 401)."""


class FalconIdentityError(FalconError):
    """Raised when GetDeviceInfo has no usable identity, or is not the expected device."""


class FalconUnsupportedApiError(FalconError):
    """Raised when GetDeviceInfo `api` is a major version this client does not know."""

    def __init__(self, api: object) -> None:
        super().__init__(f"Unsupported Falcon api version {api!r}")
        self.api = api


class FalconRpcError(FalconError):
    """Raised when the device returns a JSON-RPC error object."""

    def __init__(self, code: int, message: str, data: object = None) -> None:
        super().__init__(f"RPC error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data

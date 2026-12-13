"""DataUpdateCoordinator for a single Falcon device (push-first, 1 WS per device)."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .aiofalcon import (
    SUPPORTED_API_VERSIONS,
    FalconAuthError,
    FalconConnectionError,
    FalconDevice,
    FalconError,
    FalconIdentityError,
    FalconTimeoutError,
    FalconUnsupportedApiError,
    format_device_id,
    unique_id_from_device_id,
)
from .aiofalcon.ws_rpc import url_host
from .const import (
    AUTH_ENABLED,
    DISCONNECT_GRACE_SECONDS,
    DOMAIN,
    RECONNECT_BACKOFF_SECONDS,
    WATCHDOG_INTERVAL_SECONDS,
)

_LOGGER = logging.getLogger(__name__)


class FalconCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinates push updates, watchdog polls, and reconnects for one Falcon device."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        device: FalconDevice,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.unique_id or device.host}",
            update_interval=timedelta(seconds=WATCHDOG_INTERVAL_SECONDS),
        )
        self.device = device
        self.available: bool = False
        self._component_keys: frozenset[str] = frozenset()
        self._grace_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        self._shutting_down: bool = False
        # True only after a full initialize() (connect + startup RPCs) has succeeded.
        self._ready: bool = False
        # A reconnect found a different (or unidentifiable) device, or an unknown `api`, at
        # this host: warned once and raised as a repair issue until the right device is back.
        self._wrong_device: bool = False

    @property
    def mac(self) -> str:
        return (self.device.mac or self._entry_unique_id or "").upper()

    @property
    def _entry_unique_id(self) -> str | None:
        """The entry's bare mac12 (a `falcon-<mac12>` unique_id is tolerated)."""
        raw = self.config_entry.unique_id
        if not raw:
            return None
        try:
            return unique_id_from_device_id(raw)
        except ValueError:
            return raw.lower()

    @property
    def _issue_id(self) -> str:
        return f"wrong_device_{self.config_entry.entry_id}"

    def _report_wrong_device(self, err: FalconError) -> None:
        """Warn once per episode and raise a repair issue; later attempts log at debug."""
        if self._wrong_device:
            _LOGGER.debug(
                "Falcon at %s is still not this entry's device: %s", self.device.host, err
            )
            return
        self._wrong_device = True
        expected = self._entry_unique_id
        _LOGGER.warning(
            "Falcon at %s is not %s (%s); keeping it unavailable and retrying",
            self.device.host,
            format_device_id(expected) if expected else self.config_entry.title,
            err,
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="wrong_device",
            translation_placeholders={
                "title": self.config_entry.title,
                "host": self.device.host,
                "error": str(err),
            },
        )

    def _clear_wrong_device(self) -> None:
        if self._wrong_device:
            self._wrong_device = False
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)

    @property
    def device_info(self) -> DeviceInfo:
        mac = self.mac
        connections = {(CONNECTION_NETWORK_MAC, mac.lower())} if mac else set()
        return DeviceInfo(
            identifiers={(DOMAIN, mac)} if mac else {(DOMAIN, self.device.host)},
            connections=connections,
            manufacturer="Falcon",
            name=self.device.name,
            model=str(self.device.device_info.get("model") or "Falcon"),
            sw_version=str(self.device.device_info.get("ver") or ""),
            configuration_url=f"http://{url_host(self.device.host)}",
        )

    def _current_component_keys(self) -> frozenset[str]:
        keys = set(self.device.status.keys()) | set(self.device.config.keys())
        return frozenset(k for k in keys if ":" in k)

    async def async_start(self) -> None:
        """Connect to the Falcon device and fetch initial state."""
        self._shutting_down = False
        try:
            # Setup: GetDeviceInfo must be this entry's device
            # with a supported `api`, checked before anything from it is adopted.
            await self.device.initialize(self._entry_unique_id)
        except FalconUnsupportedApiError as err:
            await self.async_shutdown_device()
            supported = ", ".join(str(v) for v in sorted(SUPPORTED_API_VERSIONS))
            raise ConfigEntryError(
                f"Falcon {self.device.host} reports api {err.api!r}; this integration "
                f"supports api {supported}. Update the integration."
            ) from err
        except FalconIdentityError as err:
            await self.async_shutdown_device()
            raise ConfigEntryNotReady(f"Falcon at {self.device.host}: {err}") from err
        except FalconAuthError as err:
            await self.async_shutdown_device()
            if AUTH_ENABLED:
                raise ConfigEntryAuthFailed("Falcon authentication failed") from err
            raise ConfigEntryNotReady(f"Falcon auth rejected on {self.device.host}: {err}") from err
        except FalconError as err:
            await self.async_shutdown_device()
            raise ConfigEntryNotReady(
                f"Could not connect to Falcon {self.device.host}: {err}"
            ) from err
        self._ready = True
        self.available = True
        self._component_keys = self._current_component_keys()
        self.async_set_updated_data(self.device.status)

    async def async_shutdown_device(self) -> None:
        """Cancel background tasks and close the WebSocket cleanly."""
        self._shutting_down = True
        self._ready = False
        self._cancel_task(self._grace_task)
        self._cancel_task(self._reconnect_task)
        self._grace_task = None
        self._reconnect_task = None
        self._clear_wrong_device()
        await self.device.shutdown()

    async def _async_update_data(self) -> dict[str, Any]:
        """5-minute watchdog Falcon.GetStatus to detect silent sockets."""
        if not self.device.connected or not self._ready:
            self._schedule_reconnect()
            return self.device.status
        try:
            status = await self.device.call_rpc("Falcon.GetStatus")
            self.device.status = status
            self.available = True
            return status
        except FalconAuthError as err:
            if AUTH_ENABLED:
                raise ConfigEntryAuthFailed("Falcon authentication failed") from err
            raise
        except (FalconConnectionError, FalconTimeoutError):
            await self.device.shutdown()
            self._handle_disconnect()
            return self.device.status

    @callback
    def handle_device_update(self, _device: FalconDevice, update_type: str) -> None:
        """Callback invoked by FalconDevice on push notifications or connection changes."""
        if self._shutting_down:
            return
        if update_type in ("status", "full_status"):
            if not self._ready:
                return
            self.available = True
            self._cancel_task(self._grace_task)
            self._grace_task = None
            self.async_set_updated_data(self.device.status)
        elif update_type == "event":
            if not self._ready:
                return
            for evt in self.device.last_events:
                if evt.get("event") == "configChanged":
                    self.config_entry.async_create_background_task(
                        self.hass,
                        self._async_handle_config_changed(),
                        name=f"{DOMAIN}_config_changed_{self.device.host}",
                    )
                    break
        elif update_type == "disconnected":
            self._handle_disconnect()
        # "connected" is intentionally ignored: the socket opening is not proof the device
        # is usable. Availability is restored only once initialize() fully succeeds
        # (async_start / _async_reconnect_loop), so a partial reconnect stays in grace.

    async def _async_handle_config_changed(self) -> None:
        try:
            self.device.config = await self.device.call_rpc("Falcon.GetConfig")
        except Exception as err:  # pragma: no cover - defensive
            _LOGGER.debug("Failed to refresh config after configChanged: %s", err)
            return
        new_keys = self._current_component_keys()
        if new_keys != self._component_keys:
            self._component_keys = new_keys
            # Schedule (don't await) the reload: this runs as an entry background task, and
            # unloading cancels/awaits those tasks, so awaiting async_reload here deadlocks.
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        else:
            self.async_set_updated_data(self.device.status)

    def _handle_disconnect(self) -> None:
        if self._shutting_down:
            return
        self._ready = False
        if self._grace_task is None or self._grace_task.done():
            self._grace_task = self.config_entry.async_create_background_task(
                self.hass,
                self._async_disconnect_grace(),
                name=f"{DOMAIN}_disconnect_grace_{self.device.host}",
            )
        self._schedule_reconnect()

    async def _async_disconnect_grace(self) -> None:
        await asyncio.sleep(DISCONNECT_GRACE_SECONDS)
        if not self._shutting_down and not self._ready:
            self.available = False
            self.async_set_updated_data(self.device.status)

    def _schedule_reconnect(self) -> None:
        if self._shutting_down:
            return
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = self.config_entry.async_create_background_task(
                self.hass,
                self._async_reconnect_loop(),
                name=f"{DOMAIN}_reconnect_{self.device.host}",
            )

    async def _async_reconnect_loop(self) -> None:
        attempt = 0
        while not self._shutting_down and not self.device.connected:
            delay = RECONNECT_BACKOFF_SECONDS[min(attempt, len(RECONNECT_BACKOFF_SECONDS) - 1)]
            attempt += 1
            await asyncio.sleep(delay)
            if self._shutting_down:
                return
            try:
                # Identity and `api` are checked right after GetDeviceInfo; on failure the
                # previous device state is kept, so another Falcon's data is never shown.
                await self.device.initialize(self._entry_unique_id)
                self._clear_wrong_device()
                self._ready = True
                self.available = True
                self._cancel_task(self._grace_task)
                self._grace_task = None
                self.async_set_updated_data(self.device.status)
                return
            except (FalconIdentityError, FalconUnsupportedApiError) as err:
                # Another Falcon (e.g. the IP moved) or an unknown api: close and keep
                # retrying with backoff; grace marks the entities unavailable.
                await self.device.shutdown()
                self._report_wrong_device(err)
            except FalconAuthError:
                await self.device.shutdown()
                if AUTH_ENABLED:
                    self.config_entry.async_start_reauth(self.hass)
                return
            except Exception as err:
                # Partial reconnect (WS opened, later startup RPC failed/timed out): close the
                # half-open socket so the loop keeps retrying instead of exiting with
                # device.connected == True and stale state.
                await self.device.shutdown()
                _LOGGER.debug("Falcon reconnect attempt %d failed: %s", attempt, err)

    @staticmethod
    def _cancel_task(task: asyncio.Task[Any] | None) -> None:
        if task is not None and not task.done():
            task.cancel()

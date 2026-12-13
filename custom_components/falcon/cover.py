"""Cover platform for Falcon motorized openers (cover:N)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .aiofalcon import FalconError, FalconRpcError
from .coordinator import FalconCoordinator
from .utils import (
    cover_name,
    format_rpc_error_message,
    format_unique_id,
    map_cover_kind_to_device_class,
)

_DEVICE_CLASS_MAP: dict[str, CoverDeviceClass] = {
    "window": CoverDeviceClass.WINDOW,
    "garage": CoverDeviceClass.GARAGE,
    "gate": CoverDeviceClass.GATE,
    "shade": CoverDeviceClass.SHADE,
}


def _to_ha_error(err: FalconError) -> HomeAssistantError:
    if isinstance(err, FalconRpcError):
        return HomeAssistantError(format_rpc_error_message(err.code, err.message))
    return HomeAssistantError(f"Falcon device unavailable: {err}")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Falcon cover entities from reported cover:N status keys."""
    coordinator: FalconCoordinator = entry.runtime_data
    entities = [FalconCover(coordinator, cover_id) for cover_id in coordinator.device.cover_ids]
    async_add_entities(entities)


class FalconCover(CoordinatorEntity[FalconCoordinator], CoverEntity):
    """Represents one Falcon cover:N component."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: FalconCoordinator, cover_id: int) -> None:
        super().__init__(coordinator)
        self._cover_id = cover_id
        self._component_key = f"cover:{cover_id}"
        self._attr_unique_id = format_unique_id(
            coordinator.mac or coordinator.device.host,
            self._component_key,
        )
        self._attr_device_info = coordinator.device_info
        self._optimistic_state: str | None = None

    @property
    def _status(self) -> dict[str, Any]:
        return self.coordinator.device.cover_status(self._cover_id)

    @property
    def _config(self) -> dict[str, Any]:
        return self.coordinator.device.cover_config(self._cover_id)

    @property
    def name(self) -> str | None:
        multi_cover = len(self.coordinator.device.cover_ids) > 1
        return cover_name(self._config, self._cover_id, multi_cover)

    @property
    def device_class(self) -> CoverDeviceClass:
        kind = self._config.get("kind")
        mapped = map_cover_kind_to_device_class(kind if isinstance(kind, str) else None)
        return _DEVICE_CLASS_MAP.get(mapped, CoverDeviceClass.WINDOW)

    @property
    def available(self) -> bool:
        return self.coordinator.available and bool(self._status)

    @property
    def supported_features(self) -> CoverEntityFeature:
        features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        if self._status.get("posControl") is True:
            features |= CoverEntityFeature.SET_POSITION
        return features

    def _handle_coordinator_update(self) -> None:
        # Clear optimistic state as soon as a real device update arrives.
        self._optimistic_state = None
        super()._handle_coordinator_update()

    @property
    def _effective_state(self) -> str:
        if self._optimistic_state is not None:
            return self._optimistic_state
        return str(self._status.get("state") or "")

    @property
    def is_opening(self) -> bool:
        return self._effective_state == "opening"

    @property
    def is_closing(self) -> bool:
        return self._effective_state == "closing"

    @property
    def is_closed(self) -> bool | None:
        state = self._effective_state
        if state == "closed":
            return True
        if state in ("open", "opening", "closing"):
            return False
        pos = self.current_cover_position
        if state == "stopped":
            return (pos == 0) if pos is not None else False
        return (pos == 0) if pos is not None else None

    @property
    def current_cover_position(self) -> int | None:
        raw = self._status.get("currentPos")
        if isinstance(raw, (int, float)):
            return max(0, min(100, int(round(raw))))
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {}
        pos_control = self._status.get("posControl")
        if pos_control is False:
            attrs["calibration_status"] = "not calibrated, use the Falcon web UI"
        errors = self._status.get("errors")
        if isinstance(errors, list) and errors:
            attrs["errors"] = list(errors)
            if "driverFault" in errors:
                attrs["driver_fault"] = True
        if "targetPos" in self._status:
            attrs["target_position"] = self._status["targetPos"]
        return attrs

    async def async_open_cover(self, **kwargs: Any) -> None:
        self._optimistic_state = "opening"
        self.async_write_ha_state()
        try:
            await self.coordinator.device.cover_open(self._cover_id)
        except FalconError as err:
            self._optimistic_state = None
            self.async_write_ha_state()
            raise _to_ha_error(err) from err

    async def async_close_cover(self, **kwargs: Any) -> None:
        self._optimistic_state = "closing"
        self.async_write_ha_state()
        try:
            await self.coordinator.device.cover_close(self._cover_id)
        except FalconError as err:
            self._optimistic_state = None
            self.async_write_ha_state()
            raise _to_ha_error(err) from err

    async def async_stop_cover(self, **kwargs: Any) -> None:
        try:
            await self.coordinator.device.cover_stop(self._cover_id)
        except FalconError as err:
            self._optimistic_state = None
            self.async_write_ha_state()
            raise _to_ha_error(err) from err

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        pos = int(kwargs[ATTR_POSITION])
        try:
            await self.coordinator.device.cover_go_to_position(self._cover_id, pos)
        except FalconError as err:
            self._optimistic_state = None
            self.async_write_ha_state()
            raise _to_ha_error(err) from err

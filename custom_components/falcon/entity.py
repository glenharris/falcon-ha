"""Base entity and description-driven entity setup helpers for Falcon."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import FalconCoordinator
from .utils import format_unique_id


@dataclass(frozen=True, kw_only=True)
class FalconEntityDescription(EntityDescription):
    """Describes a Falcon capability entity keyed by (component_type, sub_key)."""

    key: str  # component type, e.g. "temperature"
    sub_key: str  # status field, e.g. "tC"
    value: Callable[[Any], Any] | None = None
    available: Callable[[dict[str, Any]], bool] | None = None
    requires_method: str | None = None


class FalconAttributeEntity(CoordinatorEntity[FalconCoordinator]):
    """Base entity bound to one Falcon component key (e.g. 'temperature:0') and sub_key."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FalconCoordinator,
        component_key: str,
        description: FalconEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.component_key = component_key
        self.entity_description = description
        self._attr_unique_id = format_unique_id(
            coordinator.mac or coordinator.device.host,
            component_key,
            description.sub_key,
        )
        self._attr_device_info = coordinator.device_info

    @property
    def component_status(self) -> dict[str, Any]:
        val = self.coordinator.device.status.get(self.component_key)
        return val if isinstance(val, dict) else {}

    @property
    def component_config(self) -> dict[str, Any]:
        val = self.coordinator.device.config.get(self.component_key)
        return val if isinstance(val, dict) else {}

    @property
    def available(self) -> bool:
        if not self.coordinator.available:
            return False
        status = self.component_status
        if not status:
            return False
        if self.entity_description.available is not None:
            return self.entity_description.available(status)
        return True

    @property
    def attribute_value(self) -> Any:
        raw = self.component_status.get(self.entity_description.sub_key)
        if self.entity_description.value is not None and raw is not None:
            return self.entity_description.value(raw)
        return raw


def iter_matching_component_descriptions(
    coordinator: FalconCoordinator,
    descriptions: Mapping[tuple[str, str], FalconEntityDescription],
) -> list[tuple[str, FalconEntityDescription]]:
    """Walk device status keys and return (component_key, description) pairs that match."""
    matches: list[tuple[str, FalconEntityDescription]] = []
    methods = set(coordinator.device.methods)
    for comp_key, comp_status in sorted(coordinator.device.status.items()):
        if ":" not in comp_key or not isinstance(comp_status, dict):
            continue
        comp_type = comp_key.split(":", 1)[0]
        for (desc_type, sub_key), desc in descriptions.items():
            if desc_type != comp_type:
                continue
            if sub_key not in comp_status:
                continue
            if desc.requires_method and desc.requires_method not in methods:
                continue
            matches.append((comp_key, desc))
    return matches

"""Description-driven binary sensor platform for Falcon diagnostics."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import FalconCoordinator
from .entity import (
    FalconAttributeEntity,
    FalconEntityDescription,
    iter_matching_component_descriptions,
)
from .utils import cover_name


@dataclass(frozen=True, kw_only=True)
class FalconBinarySensorDescription(FalconEntityDescription, BinarySensorEntityDescription):
    """Describes one Falcon binary sensor capability."""


BINARY_SENSORS: dict[tuple[str, str], FalconBinarySensorDescription] = {
    ("cover", "posControl"): FalconBinarySensorDescription(
        key="cover",
        sub_key="posControl",
        name="Calibrated",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda raw: raw if isinstance(raw, bool) else None,
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Falcon binary sensor entities from the description registry."""
    coordinator: FalconCoordinator = entry.runtime_data
    async_add_entities(
        FalconBinarySensor(coordinator, comp_key, desc)
        for comp_key, desc in iter_matching_component_descriptions(coordinator, BINARY_SENSORS)
        if isinstance(desc, FalconBinarySensorDescription)
    )


class FalconBinarySensor(FalconAttributeEntity, BinarySensorEntity):
    """Represents one Falcon boolean status field (e.g. cover:0 posControl)."""

    entity_description: FalconBinarySensorDescription

    @property
    def name(self) -> str | None:
        # Every description is cover-scoped; prefix the cover label so multi-cover names differ.
        if len(self.coordinator.device.cover_ids) < 2:
            return super().name
        cover_id = int(self.component_key.split(":", 1)[1])
        return f"{cover_name(self.component_config, cover_id, True)} calibrated"

    @property
    def is_on(self) -> bool | None:
        return self.attribute_value

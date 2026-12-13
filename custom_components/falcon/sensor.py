"""Description-driven sensor platform for Falcon temperature and humidity sensors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import FalconCoordinator
from .entity import (
    FalconAttributeEntity,
    FalconEntityDescription,
    iter_matching_component_descriptions,
)


def _sensor_available(status: dict[str, Any], field: str) -> bool:
    errors = status.get("errors")
    if isinstance(errors, list) and "read" in errors:
        return False
    return status.get(field) is not None


@dataclass(frozen=True, kw_only=True)
class FalconSensorDescription(FalconEntityDescription, SensorEntityDescription):
    """Describes one Falcon sensor capability."""


SENSORS: dict[tuple[str, str], FalconSensorDescription] = {
    ("temperature", "tC"): FalconSensorDescription(
        key="temperature",
        sub_key="tC",
        name="Temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        available=lambda status: _sensor_available(status, "tC"),
    ),
    ("humidity", "rh"): FalconSensorDescription(
        key="humidity",
        sub_key="rh",
        name="Humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        available=lambda status: _sensor_available(status, "rh"),
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Falcon sensor entities from the description registry."""
    coordinator: FalconCoordinator = entry.runtime_data
    entities = [
        FalconSensor(coordinator, comp_key, desc)
        for comp_key, desc in iter_matching_component_descriptions(coordinator, SENSORS)
        if isinstance(desc, FalconSensorDescription)
    ]
    async_add_entities(entities)


class FalconSensor(FalconAttributeEntity, SensorEntity):
    """Represents one Falcon sensor reading (e.g. temperature:0 tC or humidity:0 rh)."""

    entity_description: FalconSensorDescription

    @property
    def native_value(self) -> Any:
        return self.attribute_value

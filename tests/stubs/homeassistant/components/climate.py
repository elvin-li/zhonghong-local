from __future__ import annotations

from enum import IntFlag, StrEnum
from typing import Any

from homeassistant.helpers.entity import Entity


class HVACMode(StrEnum):
    OFF = "off"
    HEAT = "heat"
    COOL = "cool"
    HEAT_COOL = "heat_cool"
    AUTO = "auto"
    DRY = "dry"
    FAN_ONLY = "fan_only"


class ClimateEntityFeature(IntFlag):
    TARGET_TEMPERATURE = 1
    TARGET_TEMPERATURE_RANGE = 2
    TARGET_HUMIDITY = 4
    FAN_MODE = 8
    PRESET_MODE = 16
    SWING_MODE = 32
    TURN_OFF = 128
    TURN_ON = 256


class ClimateEntity(Entity):
    _attr_native_temperature_unit: Any = None
    native_current_temperature: float | None = None
    native_target_temperature: float | None = None

    @property
    def temperature_unit(self) -> Any:
        return getattr(
            self,
            "_attr_native_temperature_unit",
            getattr(self, "_attr_temperature_unit", None),
        )

    @property
    def min_temp(self) -> float:
        return float(
            getattr(self, "_attr_native_min_temp", getattr(self, "_attr_min_temp", 7.0))
        )

    @property
    def max_temp(self) -> float:
        return float(
            getattr(self, "_attr_native_max_temp", getattr(self, "_attr_max_temp", 35.0))
        )

    @property
    def current_temperature(self) -> float | None:
        return self.native_current_temperature

    @property
    def target_temperature(self) -> float | None:
        return self.native_target_temperature

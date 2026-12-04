from __future__ import annotations

from enum import StrEnum

from homeassistant.helpers.entity import Entity


class SensorStateClass(StrEnum):
    MEASUREMENT = "measurement"
    TOTAL = "total"
    TOTAL_INCREASING = "total_increasing"


class SensorEntity(Entity):
    pass

from __future__ import annotations

from enum import StrEnum

ATTR_TEMPERATURE = "temperature"
STATE_OFF = "off"
STATE_ON = "on"
STATE_UNKNOWN = "unknown"
STATE_UNAVAILABLE = "unavailable"


class UnitOfTemperature(StrEnum):
    CELSIUS = "°C"
    FAHRENHEIT = "°F"


class EntityCategory(StrEnum):
    CONFIG = "config"
    DIAGNOSTIC = "diagnostic"

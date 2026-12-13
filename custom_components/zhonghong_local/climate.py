"""Climate platform for ZhongHong Local VRF indoor units."""
from __future__ import annotations

import contextlib
import math
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    CLIMATE_TRANSLATION_KEY,
    FAN_MODE_TO_RAW,
    FAN_MODES,
    RAW_TO_FAN_MODE,
)
from .core import (
    ZhongHongConfigEntry,
    ZhongHongHub,
    ZhongHongUnitEntity,
    async_setup_unit_entities,
    get_hub,
)
from .transport import protocol as P

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .core import UnitState

ATTR_HVAC_MODE = "hvac_mode"

RAW_TO_HVAC_MODE: dict[int, HVACMode] = {
    P.MODE_AUTO: HVACMode.AUTO,
    P.MODE_COOL: HVACMode.COOL,
    P.MODE_DRY: HVACMode.DRY,
    P.MODE_FAN_ONLY: HVACMode.FAN_ONLY,
    P.MODE_HEAT: HVACMode.HEAT,
}

HVAC_MODE_TO_RAW: dict[HVACMode, int] = {
    hvac: raw for raw, hvac in RAW_TO_HVAC_MODE.items()
}

_HVAC_MODES: list[HVACMode] = [
    HVACMode.OFF,
    HVACMode.COOL,
    HVACMode.HEAT,
    HVACMode.DRY,
    HVACMode.FAN_ONLY,
    HVACMode.AUTO,
]
_VALID_HVAC_BY_VALUE: dict[str, HVACMode] = {mode.value: mode for mode in _HVAC_MODES}


def _try_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    with contextlib.suppress(TypeError, ValueError):
        parsed = float(val)
        return parsed if math.isfinite(parsed) else None
    return None


def _resolve_hvac_write(hvac_mode: HVACMode) -> tuple[bool, int | None]:
    if hvac_mode == HVACMode.OFF:
        return False, None
    raw_mode = HVAC_MODE_TO_RAW.get(hvac_mode)
    if raw_mode is None:
        raise HomeAssistantError(f"Unsupported HVAC mode: {hvac_mode}")
    return True, raw_mode


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZhongHongConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ZhongHong VRF climate entities and subscribe to live unit discovery."""
    hub = get_hub(entry)
    if hub is None:
        return
    async_setup_unit_entities(hub, entry, async_add_entities, ZhongHongClimateEntity)


class ZhongHongClimateEntity(ZhongHongUnitEntity, ClimateEntity, RestoreEntity):
    """Climate entity for a ZhongHong VRF indoor unit."""

    _attr_name = None
    _attr_translation_key = CLIMATE_TRANSLATION_KEY
    _attr_target_temperature_step = 1.0
    _attr_hvac_modes = _HVAC_MODES
    _attr_fan_modes = FAN_MODES
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_min_temp = float(P.TEMP_MIN)
    _attr_native_max_temp = float(P.TEMP_MAX)
    _unrecorded_attributes = frozenset({"outdoor_addr", "indoor_addr", "unit_address"})

    def __init__(self, hub: ZhongHongHub, outdoor: int, indoor: int) -> None:
        super().__init__(hub, outdoor, indoor)

        unit = self._unit
        self._ok_attrs: Mapping[str, Any] = MappingProxyType(
            {
                "outdoor_addr": outdoor,
                "indoor_addr": indoor,
                "unit_address": unit.addr_str if unit is not None else f"{outdoor}-{indoor}",
                "fault_code": 0,
            }
        )
        self._restored_hvac_mode: HVACMode | None = None
        self._restored_target_temp: float | None = None
        self._restored_current_temp: float | None = None
        self._restored_fan_mode: str | None = None

    async def async_added_to_hass(self) -> None:
        """Register hub update listener and restore cached state when live status is absent."""
        await super().async_added_to_hass()

        unit = self._unit
        if unit is not None and unit.has_status:
            return

        last_state = await self.async_get_last_state()
        unit = self._unit
        if (unit is not None and unit.has_status) or last_state is None or last_state.state in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            return

        restored_mode = _VALID_HVAC_BY_VALUE.get(last_state.state)
        if restored_mode is not None:
            self._restored_hvac_mode = restored_mode

        attrs = last_state.attributes or {}
        if (target := _try_float(attrs.get(ATTR_TEMPERATURE))) is not None:
            self._restored_target_temp = target
        if (current := _try_float(attrs.get("current_temperature"))) is not None:
            self._restored_current_temp = current
        raw_fan_name = attrs.get("fan_mode")
        if isinstance(raw_fan_name, str) and (
            raw_fan := FAN_MODE_TO_RAW.get(raw_fan_name)
        ) is not None:
            self._restored_fan_mode = RAW_TO_FAN_MODE[raw_fan]

    def _hvac_mode_for(self, unit: UnitState | None) -> HVACMode | None:
        if unit is None:
            return None
        on = unit.effective_on
        if on is False:
            return HVACMode.OFF
        restored = self._restored_hvac_mode
        if on is True:
            mode = RAW_TO_HVAC_MODE.get(unit.effective_mode)  # type: ignore[arg-type]
            if mode is not None:
                return mode
            return restored if restored not in (None, HVACMode.OFF) else HVACMode.COOL
        return restored

    def _target_temp_for(self, unit: UnitState | None) -> float | None:
        if unit is not None and (target := unit.effective_target_temp) is not None:
            return float(target)
        return self._restored_target_temp

    def _current_temp_for(self, unit: UnitState | None) -> float | None:
        if unit is not None and (room := unit.room_temp) is not None:
            return float(room)
        return self._restored_current_temp

    def _fan_mode_for(self, unit: UnitState | None) -> str | None:
        if unit is not None and (fan := unit.effective_fan) is not None:
            return RAW_TO_FAN_MODE.get(fan)
        return self._restored_fan_mode

    @property
    def hvac_mode(self) -> HVACMode | None:
        return self._hvac_mode_for(self._unit)

    @property
    def native_target_temperature(self) -> float | None:
        return self._target_temp_for(self._unit)

    @property
    def native_current_temperature(self) -> float | None:
        return self._current_temp_for(self._unit)

    @property
    def fan_mode(self) -> str | None:
        return self._fan_mode_for(self._unit)

    @property
    def extra_state_attributes(self) -> Mapping[str, Any]:
        unit = self._unit
        code = unit.error_code if unit is not None else 0
        if code == 0:
            return self._ok_attrs
        return {**self._ok_attrs, "fault_code": code}

    def _state_signature(self, unit: UnitState | None) -> tuple[Any, ...]:
        if unit is None:
            return (
                False,
                None,
                self._restored_target_temp,
                self._restored_current_temp,
                self._restored_fan_mode,
                0,
            )
        return (
            unit.online,
            self._hvac_mode_for(unit),
            self._target_temp_for(unit),
            self._current_temp_for(unit),
            self._fan_mode_for(unit),
            unit.error_code,
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set target HVAC mode, toggling power accordingly."""
        on, raw_mode = _resolve_hvac_write(hvac_mode)
        await self._hub.async_write_unit(self._outdoor, self._indoor, on=on, mode=raw_mode)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set target temperature and optional HVAC mode in one hub write."""
        hvac_mode: HVACMode | None = kwargs.get(ATTR_HVAC_MODE)
        temp = kwargs.get(ATTR_TEMPERATURE)
        on: bool | None = None
        raw_mode: int | None = None

        if hvac_mode is not None:
            on, raw_mode = _resolve_hvac_write(hvac_mode)

        target_temp: float | None = None
        if temp is not None:
            target_temp = _try_float(temp)
            if target_temp is None:
                raise HomeAssistantError(f"Invalid target temperature: {temp!r}")
        if hvac_mode is None and target_temp is None:
            return

        await self._hub.async_write_unit(
            self._outdoor,
            self._indoor,
            on=on,
            mode=raw_mode,
            target_temp=target_temp,
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set target fan speed mode."""
        raw_fan = FAN_MODE_TO_RAW.get(fan_mode)
        if raw_fan is None:
            raise HomeAssistantError(f"Unsupported fan mode: {fan_mode!r}")
        await self._hub.async_write_unit(self._outdoor, self._indoor, fan=raw_fan)

    async def async_turn_on(self) -> None:
        """Turn indoor unit on."""
        await self._hub.async_write_unit(self._outdoor, self._indoor, on=True)

    async def async_turn_off(self) -> None:
        """Turn indoor unit off."""
        await self._hub.async_write_unit(self._outdoor, self._indoor, on=False)

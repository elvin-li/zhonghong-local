"""Climate platform for ZhongHong Local VRF indoor units."""
from __future__ import annotations

from collections.abc import Mapping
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
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    CLIMATE_TRANSLATION_KEY,
    FAN_MODES,
    FAN_MODE_TO_RAW,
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
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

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


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZhongHongConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ZhongHong VRF climate entities and subscribe to live unit discovery."""
    hub = get_hub(entry)
    assert hub is not None
    async_setup_unit_entities(
        hub, entry, async_add_entities, lambda h, o, i: ZhongHongClimateEntity(h, o, i)
    )


class ZhongHongClimateEntity(ZhongHongUnitEntity, ClimateEntity, RestoreEntity):
    """Representation of a ZhongHong VRF indoor air-conditioning unit."""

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
        self._last_written_sig: tuple[Any, ...] | None = None
        self._restored_hvac_mode: HVACMode | None = None
        self._restored_target_temp: float | None = None
        self._restored_current_temp: float | None = None
        self._restored_fan_mode: str | None = None

    async def async_added_to_hass(self) -> None:
        """Subscribe to push updates and restore last state until first live frame."""
        await super().async_added_to_hass()

        unit = self._unit
        if unit is not None and unit.has_status:
            return

        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return

        restored_mode = _VALID_HVAC_BY_VALUE.get(last_state.state)
        if restored_mode is not None:
            self._restored_hvac_mode = restored_mode

        attrs = last_state.attributes or {}
        if attrs.get(ATTR_TEMPERATURE) is not None:
            try:
                self._restored_target_temp = float(attrs[ATTR_TEMPERATURE])
            except (TypeError, ValueError):
                pass
        if attrs.get("current_temperature") is not None:
            try:
                self._restored_current_temp = float(attrs["current_temperature"])
            except (TypeError, ValueError):
                pass
        raw_fan_name = attrs.get("fan_mode")
        if isinstance(raw_fan_name, str) and raw_fan_name in FAN_MODE_TO_RAW:
            self._restored_fan_mode = RAW_TO_FAN_MODE[FAN_MODE_TO_RAW[raw_fan_name]]

    @property
    def hvac_mode(self) -> HVACMode | None:
        unit = self._unit
        if unit is None:
            return None
        on = unit.effective_on
        if on is False:
            return HVACMode.OFF
        mode_byte = unit.effective_mode
        if on is True:
            if mode_byte is not None and mode_byte in RAW_TO_HVAC_MODE:
                return RAW_TO_HVAC_MODE[mode_byte]
            if self._restored_hvac_mode not in (None, HVACMode.OFF):
                return self._restored_hvac_mode
            return HVACMode.COOL
        return self._restored_hvac_mode

    @property
    def native_target_temperature(self) -> float | None:
        unit = self._unit
        if unit is not None and unit.effective_target_temp is not None:
            return float(unit.effective_target_temp)
        return self._restored_target_temp

    @property
    def native_current_temperature(self) -> float | None:
        unit = self._unit
        if unit is not None and unit.room_temp is not None:
            return float(unit.room_temp)
        return self._restored_current_temp

    @property
    def fan_mode(self) -> str | None:
        unit = self._unit
        if unit is not None and unit.effective_fan is not None:
            return RAW_TO_FAN_MODE.get(unit.effective_fan)
        return self._restored_fan_mode

    @property
    def extra_state_attributes(self) -> Mapping[str, Any]:
        unit = self._unit
        code = unit.error_code if unit is not None else 0
        if code == 0:
            return self._ok_attrs
        return {**self._ok_attrs, "fault_code": code}

    @callback
    def _handle_hub_update(self) -> None:
        unit = self._unit
        sig = (
            self.available,
            self.hvac_mode,
            self.native_target_temperature,
            self.native_current_temperature,
            self.fan_mode,
            unit.error_code if unit is not None else 0,
        )
        if sig == self._last_written_sig:
            return
        self._last_written_sig = sig
        self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target HVAC mode (OFF turns power off; active modes turn power on)."""
        if hvac_mode == HVACMode.OFF:
            await self._hub.async_write_unit(self._outdoor, self._indoor, on=False)
            return
        raw_mode = HVAC_MODE_TO_RAW.get(hvac_mode)
        if raw_mode is None:
            raise HomeAssistantError(f"Unsupported HVAC mode: {hvac_mode}")
        await self._hub.async_write_unit(
            self._outdoor, self._indoor, on=True, mode=raw_mode
        )

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature (and optional hvac_mode in one paced call)."""
        hvac_mode: HVACMode | None = kwargs.get(ATTR_HVAC_MODE)
        temp = kwargs.get(ATTR_TEMPERATURE)
        on: bool | None = None
        raw_mode: int | None = None

        if hvac_mode is not None:
            if hvac_mode == HVACMode.OFF:
                on = False
            else:
                raw_mode = HVAC_MODE_TO_RAW.get(hvac_mode)
                if raw_mode is None:
                    raise HomeAssistantError(f"Unsupported HVAC mode: {hvac_mode}")
                on = True

        await self._hub.async_write_unit(
            self._outdoor,
            self._indoor,
            on=on,
            mode=raw_mode,
            target_temp=float(temp) if temp is not None else None,
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new fan speed mode."""
        raw_fan = FAN_MODE_TO_RAW.get(fan_mode)
        if raw_fan is None:
            raise HomeAssistantError(f"Unsupported fan mode: {fan_mode!r}")
        await self._hub.async_write_unit(self._outdoor, self._indoor, fan=raw_fan)

    async def async_turn_on(self) -> None:
        """Turn the indoor unit on."""
        await self._hub.async_write_unit(self._outdoor, self._indoor, on=True)

    async def async_turn_off(self) -> None:
        """Turn the indoor unit off."""
        await self._hub.async_write_unit(self._outdoor, self._indoor, on=False)

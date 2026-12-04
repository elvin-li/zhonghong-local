"""Diagnostic sensors for ZhongHong Local VRF (per-unit fault code & gateway RTT)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import callback

from .const import DOMAIN
from .hub import UnitState, ZhongHongHub

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up gateway RTT sensor and per-unit fault code sensors."""
    hub: ZhongHongHub = getattr(entry, "runtime_data", None) or hass.data[DOMAIN][entry.entry_id]
    known: set[tuple[int, int]] = set()

    entities: list[SensorEntity] = [ZhongHongGatewayRttSensor(hub)]
    for addr in sorted(hub.units):
        known.add(addr)
        entities.append(ZhongHongFaultSensor(hub, addr[0], addr[1]))
    async_add_entities(entities)

    @callback
    def _add_unit(addr: tuple[int, int]) -> None:
        if addr in known:
            return
        known.add(addr)
        async_add_entities([ZhongHongFaultSensor(hub, addr[0], addr[1])])

    entry.async_on_unload(hub.async_add_unit_listener(_add_unit))


class ZhongHongFaultSensor(SensorEntity):
    """Per-indoor-unit VRF fault code sensor (0 = normal)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "fault_code"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, hub: ZhongHongHub, outdoor: int, indoor: int) -> None:
        self._hub = hub
        self._outdoor = outdoor
        self._indoor = indoor
        self._addr = (outdoor, indoor)
        self._attr_unique_id = f"{hub.entry.entry_id}_{outdoor}_{indoor}_fault"
        self._attr_device_info = hub.unit_device_info(outdoor, indoor)

    @property
    def _unit(self) -> UnitState | None:
        return self._hub.units.get(self._addr)

    @property
    def available(self) -> bool:
        unit = self._unit
        return unit is not None and unit.online

    @property
    def icon(self) -> str:
        val = self.native_value
        return "mdi:alert-circle" if val not in (None, 0) else "mdi:check-circle-outline"

    @property
    def native_value(self) -> int | None:
        unit = self._unit
        if unit is None or not unit.has_status:
            return None
        return unit.error_code

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        unit = self._unit
        code = unit.error_code if unit is not None else 0
        return {
            "fault_code": code,
            "fault_hex": f"0x{code:02X}",
            "has_fault": code != 0,
            "unit_address": f"{self._outdoor}-{self._indoor}",
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.async_add_state_listener(self._addr, self._handle_hub_update)
        )

    @callback
    def _handle_hub_update(self) -> None:
        self.async_write_ha_state()


class ZhongHongGatewayRttSensor(SensorEntity):
    """Gateway diagnostic round-trip latency sensor in milliseconds."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "gateway_rtt"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = "ms"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:lan-connect"

    def __init__(self, hub: ZhongHongHub) -> None:
        self._hub = hub
        self._attr_unique_id = f"{hub.entry.entry_id}_rtt"
        self._attr_device_info = hub.gateway_device_info()

    @property
    def available(self) -> bool:
        return self._hub.connected

    @property
    def native_value(self) -> float | None:
        if self._hub.rtt_ms is None:
            return None
        return round(self._hub.rtt_ms, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        ewma = self._hub.rtt_ewma_ms
        return {
            "transport": self._hub.cfg.transport,
            "port": self._hub.cfg.effective_port,
            "active_gateway": self._hub.client.active_gateway,
            "rtt_ewma_ms": round(ewma, 2) if ewma is not None else None,
            "frames_received": self._hub.client.frames,
            "sessions": self._hub.client.sessions,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.async_add_state_listener(None, self._handle_hub_update)
        )

    @callback
    def _handle_hub_update(self) -> None:
        self.async_write_ha_state()

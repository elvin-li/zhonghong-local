"""Diagnostic sensors for ZhongHong Local VRF (per-unit fault code & gateway RTT)."""
from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import callback

from .core import (
    ZhongHongConfigEntry,
    ZhongHongHub,
    ZhongHongUnitEntity,
    async_setup_unit_entities,
    get_hub,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZhongHongConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up gateway RTT sensor and per-unit fault code sensors."""
    hub = get_hub(entry)
    assert hub is not None
    async_setup_unit_entities(
        hub,
        entry,
        async_add_entities,
        lambda h, o, i: ZhongHongFaultSensor(h, o, i),
        extra=(ZhongHongGatewayRttSensor(hub),),
    )


class ZhongHongFaultSensor(ZhongHongUnitEntity, SensorEntity):
    """Per-indoor-unit VRF fault code sensor (0 = normal)."""

    _attr_translation_key = "fault_code"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unrecorded_attributes = frozenset(
        {"fault_code", "fault_hex", "has_fault", "unit_address"}
    )

    def __init__(self, hub: ZhongHongHub, outdoor: int, indoor: int) -> None:
        super().__init__(hub, outdoor, indoor, unique_suffix="_fault")
        unit = self._unit
        self._unit_addr = unit.addr_str if unit is not None else f"{outdoor}-{indoor}"
        self._ok_attrs: Mapping[str, Any] = MappingProxyType(
            {
                "fault_code": 0,
                "fault_hex": "0x00",
                "has_fault": False,
                "unit_address": self._unit_addr,
            }
        )
        self._last_written_sig: tuple[bool, int | None, str | None] | None = None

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
    def extra_state_attributes(self) -> Mapping[str, Any]:
        unit = self._unit
        code = unit.error_code if unit is not None else 0
        fault_text = unit.fault_text if unit is not None else None
        if code == 0 and not fault_text:
            return self._ok_attrs
        attrs: dict[str, Any] = {
            "fault_code": code,
            "fault_hex": f"0x{code:02X}",
            "has_fault": code != 0,
            "unit_address": self._unit_addr,
        }
        if fault_text:
            attrs["manufacturer_fault_code"] = fault_text
        return attrs

    @callback
    def _handle_hub_update(self) -> None:
        unit = self._unit
        sig = (
            self.available,
            self.native_value,
            unit.fault_text if unit is not None else None,
        )
        if sig == self._last_written_sig:
            return
        self._last_written_sig = sig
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
    _unrecorded_attributes = frozenset(
        {"transport", "port", "active_gateway", "rtt_ewma_ms", "frames_received", "sessions"}
    )

    def __init__(self, hub: ZhongHongHub) -> None:
        self._hub = hub
        self._attr_unique_id = f"{hub.entry.entry_id}_rtt"
        self._attr_device_info = hub.gateway_device_info()
        self._transport = hub.cfg.transport
        self._port = hub.cfg.effective_port
        self._last_written_rtt: float | None = None
        self._last_written_ts: float | None = None
        self._last_written_connected: bool | None = None
        self._last_written_gw: int | None = None
        self._last_written_sessions: int | None = None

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
            "transport": self._transport,
            "port": self._port,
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
        now = self._hub._clock()
        cur = None if self._hub.rtt_ms is None else round(self._hub.rtt_ms, 2)
        connected = self._hub.connected
        gw = self._hub.client.active_gateway
        sessions = self._hub.client.sessions
        recent = self._last_written_ts is not None and (now - self._last_written_ts) < 1.0
        rtt_jump = (
            not recent
            and cur is not None
            and self._last_written_rtt is not None
            and abs(cur - self._last_written_rtt) >= 0.5
        )

        should_write = (
            self._last_written_connected != connected
            or self._last_written_gw != gw
            or self._last_written_sessions != sessions
            or (cur is None) != (self._last_written_rtt is None)
            or rtt_jump
            or self._last_written_ts is None
            or (now - self._last_written_ts) >= 60.0
        )
        if not should_write:
            return

        self._last_written_rtt = cur
        self._last_written_ts = now
        self._last_written_connected = connected
        self._last_written_gw = gw
        self._last_written_sessions = sessions
        self.async_write_ha_state()

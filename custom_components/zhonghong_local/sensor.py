"""Diagnostic sensors for ZhongHong Local VRF (per-unit fault code & gateway RTT)."""
from __future__ import annotations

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
    from collections.abc import Mapping

    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .core import UnitState

_RTT_DEBOUNCE_S = 1.0
_RTT_JUMP_MS = 0.5
_RTT_HEARTBEAT_S = 60.0
_EMPTY_FAULT_SIG: tuple[bool, int | None, str | None] = (False, None, None)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZhongHongConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up gateway RTT sensor and per-unit fault code sensors."""
    hub = get_hub(entry)
    if hub is None:
        return
    async_setup_unit_entities(
        hub,
        entry,
        async_add_entities,
        ZhongHongFaultSensor,
        extra=(ZhongHongGatewayRttSensor(hub),),
    )


class ZhongHongFaultSensor(ZhongHongUnitEntity, SensorEntity):
    """Per-indoor-unit diagnostic fault code sensor (0 when normal, None before initial status)."""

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

    @property
    def icon(self) -> str:
        unit = self._unit
        return (
            "mdi:alert-circle"
            if (unit is not None and unit.has_status and unit.error_code)
            else "mdi:check-circle-outline"
        )

    @property
    def native_value(self) -> int | None:
        unit = self._unit
        return unit.error_code if unit is not None and unit.has_status else None

    @property
    def extra_state_attributes(self) -> Mapping[str, Any]:
        unit = self._unit
        if unit is None:
            return self._ok_attrs
        code = unit.error_code
        fault_text = unit.fault_text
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

    def _state_signature(self, unit: UnitState | None) -> tuple[bool, int | None, str | None]:
        if unit is None:
            return _EMPTY_FAULT_SIG
        return (
            unit.online,
            unit.error_code if unit.has_status else None,
            unit.fault_text,
        )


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
        rtt = self._hub.rtt_ms
        return None if rtt is None else round(rtt, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        hub = self._hub
        client = hub.client
        ewma = hub.rtt_ewma_ms
        return {
            "transport": self._transport,
            "port": self._port,
            "active_gateway": client.active_gateway,
            "rtt_ewma_ms": None if ewma is None else round(ewma, 2),
            "frames_received": client.frames,
            "sessions": client.sessions,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.async_add_state_listener(None, self._handle_hub_update)
        )

    @callback
    def _handle_hub_update(self) -> None:
        """Write state on link/session changes, >=0.5 ms RTT jumps after 1 s, or every 60 s."""
        hub = self._hub
        client = hub.client
        now = hub._clock()
        raw_rtt = hub.rtt_ms
        connected = hub.connected
        gw = client.active_gateway
        sessions = client.sessions
        last_ts = self._last_written_ts
        elapsed = 0.0 if last_ts is None else (now - last_ts)
        recent = last_ts is not None and elapsed < _RTT_DEBOUNCE_S

        meta_changed = (
            self._last_written_connected != connected
            or self._last_written_gw != gw
            or self._last_written_sessions != sessions
            or (raw_rtt is None) != (self._last_written_rtt is None)
            or last_ts is None
        )
        if recent and not meta_changed:
            return

        cur = None if raw_rtt is None else round(raw_rtt, 2)
        rtt_jump = (
            not recent
            and cur is not None
            and self._last_written_rtt is not None
            and abs(cur - self._last_written_rtt) >= _RTT_JUMP_MS
        )
        if not (meta_changed or rtt_jump or elapsed >= _RTT_HEARTBEAT_S):
            return

        self._last_written_rtt = cur
        self._last_written_ts = now
        self._last_written_connected = connected
        self._last_written_gw = gw
        self._last_written_sessions = sessions
        self.async_write_ha_state()

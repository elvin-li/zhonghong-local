"""Diagnostics support for ZhongHong Local VRF with IP/host redaction."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data

from .const import CONF_HOST, RAW_TO_FAN_MODE, infer_suggested_area
from .core import ZhongHongConfigEntry, get_hub
from .transport import protocol as P

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

TO_REDACT = frozenset({CONF_HOST, "ip", "gateway_uid", "serial_number"})


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ZhongHongConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics for a ZhongHong Local VRF config entry."""
    hub = get_hub(entry)

    raw_host = str(
        entry.options.get(CONF_HOST) or entry.data.get(CONF_HOST) or ""
    ).strip()
    title = entry.title or ""
    if raw_host and raw_host in title:
        title = title.replace(raw_host, "**REDACTED**")

    payload: dict[str, Any] = {
        "entry": {
            "entry_id": entry.entry_id,
            "title": title,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
    }

    if hub is not None:
        stats = hub.client.stats()
        payload["gateway"] = {
            "host": hub.cfg.host,
            "transport": hub.cfg.transport,
            "effective_port": hub.cfg.effective_port,
            "configured_gateway_addr": hub.cfg.gateway_addr,
            "active_gateway": hub.client.active_gateway,
            "connected": hub.connected,
            "rtt_ms": round(hub.rtt_ms, 3) if hub.rtt_ms is not None else None,
            "rtt_ewma_ms": (
                round(hub.rtt_ewma_ms, 3) if hub.rtt_ewma_ms is not None else None
            ),
            "last_error": hub.last_error,
        }
        payload["protocol_stats"] = stats
        units_out: list[dict[str, Any]] = []
        for addr in sorted(hub.units):
            unit = hub.units[addr]
            name = hub.unit_display_name(*addr)
            unit_dict: dict[str, Any] = {
                "address": unit.address_str,
                "name": name,
                "suggested_area": infer_suggested_area(name),
                "online": unit.online,
                "has_status": unit.has_status,
                "on": unit.effective_on,
                "hvac_mode": (
                    P.MODES.get(unit.effective_mode)
                    if unit.effective_mode is not None
                    else None
                ),
                "fan_mode": (
                    RAW_TO_FAN_MODE.get(unit.effective_fan)
                    if unit.effective_fan is not None
                    else None
                ),
                "target_temp": unit.effective_target_temp,
                "room_temp": unit.room_temp,
                "fault_code": unit.error_code,
                "pending_writes": len(unit.pending),
            }
            if unit.fault_text:
                unit_dict["manufacturer_fault_code"] = unit.fault_text
            units_out.append(unit_dict)
        payload["units_count"] = len(units_out)
        payload["units"] = units_out

    return dict(async_redact_data(payload, TO_REDACT))

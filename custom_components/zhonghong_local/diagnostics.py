"""Config entry diagnostics for ZhongHong Local VRF with host and identifier redaction."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data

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

    title = entry.title
    if (raw := entry.options.get(CONF_HOST) or entry.data.get(CONF_HOST)) and (
        raw_host := str(raw).strip()
    ) and raw_host in title:
        title = title.replace(raw_host, REDACTED)

    sensitive: dict[str, Any] = {
        "entry": {
            "entry_id": entry.entry_id,
            "title": title,
            "data": entry.data,
            "options": entry.options,
        },
    }

    if hub is None:
        return async_redact_data(sensitive, TO_REDACT)

    cfg = hub.cfg
    client = hub.client
    rtt = hub.rtt_ms
    ewma = hub.rtt_ewma_ms
    sensitive["gateway"] = {
        "host": cfg.host,
        "transport": cfg.transport,
        "effective_port": cfg.effective_port,
        "configured_gateway_addr": cfg.gateway_addr,
        "active_gateway": client.active_gateway,
        "connected": client.connected,
        "rtt_ms": round(rtt, 3) if rtt is not None else None,
        "rtt_ewma_ms": round(ewma, 3) if ewma is not None else None,
        "last_error": hub.last_error,
    }
    sensitive["protocol_stats"] = client.stats()

    out: dict[str, Any] = async_redact_data(sensitive, TO_REDACT)
    units_out: list[dict[str, Any]] = []
    for addr, unit in sorted(hub.units.items()):
        name = hub.unit_display_name(*addr)
        unit_dict: dict[str, Any] = {
            "address": unit.addr_str,
            "name": name,
            "suggested_area": infer_suggested_area(name),
            "online": unit.online,
            "has_status": unit.has_status,
            "on": unit.effective_on,
            "hvac_mode": (
                P.MODES.get(mode) if (mode := unit.effective_mode) is not None else None
            ),
            "fan_mode": (
                RAW_TO_FAN_MODE.get(fan) if (fan := unit.effective_fan) is not None else None
            ),
            "target_temp": unit.effective_target_temp,
            "room_temp": unit.room_temp,
            "fault_code": unit.error_code,
            "pending_writes": len(unit.pending),
        }
        if fault_text := unit.fault_text:
            unit_dict["manufacturer_fault_code"] = fault_text
        units_out.append(unit_dict)

    out["units_count"] = len(units_out)
    out["units"] = units_out
    return out

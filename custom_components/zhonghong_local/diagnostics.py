"""Diagnostics support for ZhongHong Local VRF with IP/host redaction."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from . import protocol as P
from .const import CONF_HOST, DOMAIN, RAW_TO_FAN_MODE, infer_suggested_area
from .hub import ZhongHongHub

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

try:
    from homeassistant.components.diagnostics import async_redact_data
except ImportError:  # pragma: no cover - fallback for standalone execution
    REDACTED = "**REDACTED**"

    def async_redact_data(data: Any, to_redact: Iterable[Any]) -> Any:
        keys = set(to_redact)
        if isinstance(data, Mapping):
            return {
                k: (REDACTED if k in keys else async_redact_data(v, keys))
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [async_redact_data(x, keys) for x in data]
        return data


TO_REDACT = frozenset({CONF_HOST, "ip", "gateway_uid", "serial_number"})


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics for a ZhongHong Local VRF config entry."""
    hub: ZhongHongHub | None = getattr(entry, "runtime_data", None) or hass.data.get(
        DOMAIN, {}
    ).get(entry.entry_id)

    payload: dict[str, Any] = {
        "entry": {
            "entry_id": entry.entry_id,
            "title": CONF_HOST,  # replaced below after redacting host inside title
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
    }
    raw_host = str(
        entry.options.get(CONF_HOST) or entry.data.get(CONF_HOST) or ""
    ).strip()
    title = entry.title or ""
    if raw_host and raw_host in title:
        title = title.replace(raw_host, "**REDACTED**")
    payload["entry"]["title"] = title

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
            units_out.append(
                {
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
            )
        payload["units_count"] = len(units_out)
        payload["units"] = units_out

    return dict(async_redact_data(payload, TO_REDACT))

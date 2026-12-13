"""ZhongHong Local VRF (中弘中央空调本地直连) Home Assistant integration."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .const import PLATFORMS
from .core import ZhongHongConfigEntry, ZhongHongHub

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

__all__ = ("async_setup_entry", "async_unload_entry")


async def async_setup_entry(hass: HomeAssistant, entry: ZhongHongConfigEntry) -> bool:
    """Set up ZhongHong Local VRF from a config entry."""
    hub = ZhongHongHub(hass, entry)
    entry.runtime_data = hub
    try:
        await hub.async_start()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        entry.runtime_data = None
        await hub.async_stop()
        raise
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ZhongHongConfigEntry) -> bool:
    """Unload config entry platforms and stop the runtime hub."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hub = getattr(entry, "runtime_data", None)
        try:
            if hub is not None:
                await hub.async_stop()
        finally:
            entry.runtime_data = None
    return unload_ok


async def _async_reload_entry(hass: HomeAssistant, entry: ZhongHongConfigEntry) -> None:
    """Reload config entry on options update."""
    await hass.config_entries.async_reload(entry.entry_id)

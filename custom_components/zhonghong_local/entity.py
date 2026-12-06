"""Shared entity base class and setup helpers for ZhongHong Local VRF."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .hub import UnitState, ZhongHongHub

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback


def get_hub(hass: HomeAssistant, entry: ConfigEntry) -> ZhongHongHub | None:
    """Return the active ZhongHongHub for *entry* if loaded."""
    return getattr(entry, "runtime_data", None) or hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )


def async_setup_unit_entities(
    hub: ZhongHongHub,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[ZhongHongHub, int, int], Entity],
    extra: Iterable[Entity] = (),
) -> None:
    """Register initial unit entities and listen for newly discovered units."""
    known: set[tuple[int, int]] = set()
    entities: list[Entity] = list(extra)
    for addr in sorted(hub.units):
        known.add(addr)
        entities.append(factory(hub, addr[0], addr[1]))
    if entities:
        async_add_entities(entities)

    @callback
    def _add_unit(addr: tuple[int, int]) -> None:
        if addr in known:
            return
        known.add(addr)
        async_add_entities([factory(hub, addr[0], addr[1])])

    entry.async_on_unload(hub.async_add_unit_listener(_add_unit))


class ZhongHongUnitEntity(Entity):
    """Base entity bound to one indoor unit on a ZhongHongHub."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        hub: ZhongHongHub,
        outdoor: int,
        indoor: int,
        *,
        unique_suffix: str = "",
    ) -> None:
        self._hub = hub
        self._outdoor = outdoor
        self._indoor = indoor
        self._addr = (outdoor, indoor)
        self._attr_unique_id = f"{hub.entry.entry_id}_{outdoor}_{indoor}{unique_suffix}"
        self._attr_device_info = hub.unit_device_info(outdoor, indoor)

    @property
    def _unit(self) -> UnitState | None:
        return self._hub.units.get(self._addr)

    @property
    def available(self) -> bool:
        unit = self._unit
        return unit is not None and unit.online

    async def async_added_to_hass(self) -> None:
        """Subscribe to state notifications from the unit hub."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.async_add_state_listener(self._addr, self._handle_hub_update)
        )

    @callback
    def _handle_hub_update(self) -> None:
        self.async_write_ha_state()

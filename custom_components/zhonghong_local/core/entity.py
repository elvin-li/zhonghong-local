"""Shared entity base class and setup helpers for ZhongHong Local VRF."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity

from .hub import ZhongHongHub

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .hub import UnitState

type ZhongHongConfigEntry = ConfigEntry[ZhongHongHub]


def get_hub(entry: ZhongHongConfigEntry) -> ZhongHongHub | None:
    """Return the ZhongHongHub in ``entry.runtime_data``, or None if unset."""
    return getattr(entry, "runtime_data", None)


def async_setup_unit_entities(
    hub: ZhongHongHub,
    entry: ZhongHongConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[ZhongHongHub, int, int], Entity],
    extra: Iterable[Entity] = (),
) -> None:
    """Register initial unit entities and subscribe to unit discovery."""
    known = set(hub.units)
    entities: list[Entity] = list(extra)
    entities.extend(factory(hub, out, ind) for out, ind in sorted(known))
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
        key = (outdoor, indoor)
        unit = hub.units.get(key)
        self._addr = unit.addr if unit is not None else key
        self._last_written_sig: tuple[Any, ...] | None = None
        self._attr_unique_id = f"{hub._id_prefix}{outdoor}_{indoor}{unique_suffix}"
        self._attr_device_info = hub.unit_device_info(outdoor, indoor)

    @property
    def _outdoor(self) -> int:
        return self._addr[0]

    @property
    def _indoor(self) -> int:
        return self._addr[1]

    @property
    def _unit(self) -> UnitState | None:
        return self._hub.units.get(self._addr)

    @property
    def available(self) -> bool:
        unit = self._unit
        return unit is not None and unit.online

    async def async_added_to_hass(self) -> None:
        """Subscribe to hub state updates for this indoor unit."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._hub.async_add_state_listener(self._addr, self._handle_hub_update)
        )

    def _state_signature(self, unit: UnitState | None) -> tuple[Any, ...] | None:
        return None

    @callback
    def _handle_hub_update(self) -> None:
        """Write HA state when the computed state signature changes."""
        sig = self._state_signature(self._hub.units.get(self._addr))
        if sig is not None:
            if sig == self._last_written_sig:
                return
            self._last_written_sig = sig
        self.async_write_ha_state()

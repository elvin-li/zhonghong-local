from __future__ import annotations

from typing import Any


class Entity:
    hass: Any = None
    _attr_should_poll = True
    _attr_has_entity_name = False

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self, f"_attr_{name}", None)

    @property
    def available(self) -> bool:
        return True

    @property
    def should_poll(self) -> bool:
        return self._attr_should_poll

    @property
    def has_entity_name(self) -> bool:
        return self._attr_has_entity_name

    def async_on_remove(self, func: Any) -> None:
        self.__dict__.setdefault("_on_remove", []).append(func)

    async def async_added_to_hass(self) -> None:
        return None

    def async_write_ha_state(self) -> None:
        self.__dict__["state_writes"] = self.__dict__.get("state_writes", 0) + 1

    async def async_remove(self) -> None:
        for cb in self.__dict__.pop("_on_remove", []):
            cb()

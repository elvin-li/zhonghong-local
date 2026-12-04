from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def DeviceInfo(**kw: Any) -> dict[str, Any]:
    return dict(kw)


@dataclass
class DeviceEntry:
    id: str
    identifiers: set[tuple[str, str]]
    config_entries: set[str] = field(default_factory=set)
    manufacturer: str | None = None
    model: str | None = None
    name: str | None = None
    suggested_area: str | None = None


@dataclass
class DeviceRegistry:
    devices: dict[str, DeviceEntry] = field(default_factory=dict)

    def async_get_device(self, identifiers: set[tuple[str, str]]) -> DeviceEntry | None:
        for dev in self.devices.values():
            if dev.identifiers & set(identifiers):
                return dev
        return None

    def async_get_or_create(
        self,
        *,
        identifiers: set[tuple[str, str]],
        config_entry_id: str | None = None,
        **kw: Any,
    ) -> DeviceEntry:
        dev = self.async_get_device(identifiers)
        if dev is None:
            dev = DeviceEntry(
                id=f"dev_{len(self.devices) + 1}", identifiers=set(identifiers)
            )
            self.devices[dev.id] = dev
        if config_entry_id:
            dev.config_entries.add(config_entry_id)
        for attr in ("manufacturer", "model", "name", "suggested_area"):
            if kw.get(attr) is not None:
                setattr(dev, attr, kw[attr])
        return dev


def async_get(hass: Any) -> DeviceRegistry:
    return hass.data.setdefault("_device_registry", DeviceRegistry())

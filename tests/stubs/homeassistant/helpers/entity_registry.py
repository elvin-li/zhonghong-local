from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RegistryEntry:
    entity_id: str
    unique_id: str
    platform: str
    config_entry_id: str | None = None
    device_id: str | None = None
    name: str | None = None
    disabled_by: str | None = None


@dataclass
class EntityRegistry:
    entities: dict[str, RegistryEntry] = field(default_factory=dict)

    def async_get(self, entity_id: str) -> RegistryEntry | None:
        return self.entities.get(entity_id)

    def async_get_or_create(
        self,
        domain: str,
        platform: str,
        unique_id: str,
        *,
        config_entry: Any = None,
        config_entry_id: str | None = None,
        device_id: str | None = None,
        suggested_object_id: str | None = None,
        name: str | None = None,
        disabled_by: str | None = None,
    ) -> RegistryEntry:
        for entry in self.entities.values():
            if entry.platform == platform and entry.unique_id == unique_id:
                return entry
        obj_id = suggested_object_id or unique_id.lower()
        entity_id = f"{domain}.{obj_id}"
        entry_id = config_entry.entry_id if config_entry is not None else config_entry_id
        entry = RegistryEntry(
            entity_id=entity_id,
            unique_id=unique_id,
            platform=platform,
            config_entry_id=entry_id,
            device_id=device_id,
            name=name,
            disabled_by=disabled_by,
        )
        self.entities[entity_id] = entry
        return entry

    def async_update_entity(
        self, entity_id: str, *, new_entity_id: str | None = None, **kw: Any
    ) -> RegistryEntry | None:
        entry = self.entities.get(entity_id)
        if entry is None:
            return None
        for attr, val in kw.items():
            if hasattr(entry, attr):
                setattr(entry, attr, val)
        if new_entity_id and new_entity_id != entity_id:
            self.entities.pop(entity_id)
            entry.entity_id = new_entity_id
            self.entities[new_entity_id] = entry
        return entry

    def async_remove(self, entity_id: str) -> None:
        self.entities.pop(entity_id, None)


def async_entries_for_config_entry(
    registry: EntityRegistry, config_entry_id: str
) -> list[RegistryEntry]:
    return [
        entry
        for entry in registry.entities.values()
        if entry.config_entry_id == config_entry_id
    ]


def async_entries_for_device(
    registry: EntityRegistry, device_id: str, include_disabled_entities: bool = False
) -> list[RegistryEntry]:
    return [
        entry
        for entry in registry.entities.values()
        if entry.device_id == device_id
        and (include_disabled_entities or entry.disabled_by is None)
    ]


def async_get(hass: Any) -> EntityRegistry:
    return hass.data.setdefault("_entity_registry", EntityRegistry())

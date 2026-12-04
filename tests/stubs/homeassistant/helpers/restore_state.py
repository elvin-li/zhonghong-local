from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from homeassistant.helpers.entity import Entity


@dataclass
class RestoredState:
    state: str
    attributes: dict[str, Any] = field(default_factory=dict)


class RestoreEntity(Entity):
    """Test stub for RestoreEntity supporting per-unique_id injected last states."""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

    async def async_get_last_state(self) -> RestoredState | None:
        if self.hass is None:
            return None
        store: dict[str, RestoredState] = self.hass.data.get("_restored_states", {})
        return store.get(getattr(self, "unique_id", ""))

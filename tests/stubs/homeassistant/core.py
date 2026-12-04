from __future__ import annotations

import asyncio
from typing import Any


def callback(func: Any) -> Any:
    func._hass_callback = True
    return func


class HomeAssistant:
    """Lightweight test HomeAssistant runtime."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.loop = asyncio.get_running_loop()
        self.config_entries: Any = None
        self._tasks: set[asyncio.Task[Any]] = set()

    def async_create_task(self, coro: Any, name: str | None = None) -> asyncio.Task[Any]:
        task = self.loop.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

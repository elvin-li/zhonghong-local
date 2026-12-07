from __future__ import annotations

import importlib
import itertools
from typing import Any

from homeassistant.data_entry_flow import AbortFlow

_ENTRY_IDS = itertools.count(1)
ConfigFlowResult = dict[str, Any]


class ConfigEntry:
    def __init__(
        self,
        *,
        domain: str,
        data: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        title: str = "",
        unique_id: str | None = None,
        entry_id: str | None = None,
    ) -> None:
        self.entry_id = entry_id or f"entry_{next(_ENTRY_IDS)}"
        self.domain = domain
        self.data = dict(data or {})
        self.options = dict(options or {})
        self.title = title
        self.unique_id = unique_id
        self.runtime_data: Any = None
        self._on_unload: list[Any] = []
        self._update_listeners: list[Any] = []

    def async_on_unload(self, func: Any) -> None:
        self._on_unload.append(func)

    def add_update_listener(self, listener: Any) -> Any:
        self._update_listeners.append(listener)

        def _remove() -> None:
            if listener in self._update_listeners:
                self._update_listeners.remove(listener)

        return _remove


class ConfigEntriesManager:
    """In-memory ConfigEntries harness supporting setup, platform forwarding, and reload."""

    def __init__(self, hass: Any) -> None:
        self.hass = hass
        self._entries: dict[str, ConfigEntry] = {}
        self.entities: dict[tuple[str, str], list[Any]] = {}
        self.reloads: list[str] = []

    def async_entries(self, domain: str | None = None) -> list[ConfigEntry]:
        if domain is None:
            return list(self._entries.values())
        return [e for e in self._entries.values() if e.domain == domain]

    def add_entry(self, entry: ConfigEntry) -> ConfigEntry:
        self._entries[entry.entry_id] = entry
        return entry

    def async_get_known_entry(self, entry_id: str) -> ConfigEntry:
        return self._entries[entry_id]

    async def async_setup(self, entry_id: str) -> bool:
        entry = self._entries[entry_id]
        mod = importlib.import_module(f"custom_components.{entry.domain}")
        return bool(await mod.async_setup_entry(self.hass, entry))

    async def async_unload(self, entry_id: str) -> bool:
        entry = self._entries[entry_id]
        mod = importlib.import_module(f"custom_components.{entry.domain}")
        ok = bool(await mod.async_unload_entry(self.hass, entry))
        if ok:
            while entry._on_unload:
                cb = entry._on_unload.pop()
                cb()
        return ok

    async def async_reload(self, entry_id: str) -> bool:
        self.reloads.append(entry_id)
        await self.async_unload(entry_id)
        return await self.async_setup(entry_id)

    async def async_update_options(
        self, entry: ConfigEntry, options: dict[str, Any]
    ) -> None:
        entry.options = dict(options)
        for listener in list(entry._update_listeners):
            await listener(self.hass, entry)

    async def async_forward_entry_setups(
        self, entry: ConfigEntry, platforms: tuple[str, ...] | list[str]
    ) -> None:
        loop = self.hass.loop
        for platform in platforms:
            mod = importlib.import_module(f"custom_components.{entry.domain}.{platform}")
            bucket = self.entities.setdefault((entry.entry_id, platform), [])

            def _make_adder(target: list[Any]) -> Any:
                def _add_entities(new_entities: list[Any]) -> None:
                    for ent in new_entities:
                        ent.hass = self.hass
                        target.append(ent)
                        loop.create_task(ent.async_added_to_hass())

                return _add_entities

            await mod.async_setup_entry(self.hass, entry, _make_adder(bucket))
        await self.hass.loop.create_task(_drain_once())

    async def async_unload_platforms(
        self, entry: ConfigEntry, platforms: tuple[str, ...] | list[str]
    ) -> bool:
        for platform in platforms:
            for ent in self.entities.pop((entry.entry_id, platform), []):
                await ent.async_remove()
        return True


async def _drain_once() -> None:
    return None


class ConfigFlow:
    VERSION = 1
    domain: str = ""
    hass: Any = None
    context: dict[str, Any]
    unique_id: str | None = None

    def __init_subclass__(cls, domain: str | None = None, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if domain:
            cls.domain = domain

    def _async_current_entries(self) -> list[ConfigEntry]:
        if self.hass is None or self.hass.config_entries is None:
            return []
        return list(self.hass.config_entries.async_entries(self.domain))

    async def async_set_unique_id(self, uid: str) -> None:
        self.unique_id = uid

    def _abort_if_unique_id_configured(self) -> None:
        for entry in self._async_current_entries():
            if entry.unique_id == self.unique_id:
                raise AbortFlow("already_configured")

    def async_show_form(
        self,
        *,
        step_id: str,
        data_schema: Any = None,
        errors: dict[str, str] | None = None,
        description_placeholders: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": dict(errors or {}),
            "description_placeholders": description_placeholders,
        }

    def async_create_entry(
        self, *, title: str, data: dict[str, Any], options: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return {
            "type": "create_entry",
            "title": title,
            "data": dict(data),
            "options": dict(options or {}),
            "unique_id": self.unique_id,
        }

    def async_abort(self, *, reason: str) -> ConfigFlowResult:
        return {"type": "abort", "reason": reason}


class OptionsFlow:
    hass: Any = None
    handler: str | None = None
    _config_entry: ConfigEntry | None = None

    @property
    def config_entry(self) -> ConfigEntry:
        if self._config_entry is not None:
            return self._config_entry
        if self.hass is None or self.handler is None:
            raise ValueError("The config entry is not available during initialisation")
        return self.hass.config_entries.async_get_known_entry(self.handler)

    @config_entry.setter
    def config_entry(self, value: ConfigEntry | None) -> None:
        self._config_entry = value

    def async_show_form(
        self,
        *,
        step_id: str,
        data_schema: Any = None,
        errors: dict[str, str] | None = None,
        description_placeholders: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": dict(errors or {}),
            "description_placeholders": description_placeholders,
        }

    def async_create_entry(self, *, title: str = "", data: dict[str, Any]) -> ConfigFlowResult:
        return {"type": "create_entry", "title": title, "data": dict(data)}

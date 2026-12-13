"""UI ConfigFlow and OptionsFlow for ZhongHong Local VRF."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_GATEWAY_ADDR,
    CONF_HOST,
    CONF_PORT,
    CONF_TRANSPORT,
    CONF_UNIT_NAMES,
    DEFAULT_GATEWAY_ADDR,
    DEFAULT_PORT,
    DOMAIN,
    TRANSPORT_UDP,
    TRANSPORTS,
    format_unit_names,
    merged_entry_config,
    parse_unit_names,
)
from .transport import CannotConnectError, InvalidHostError, ProbeResult, async_probe_gateway

_TRANSPORT_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=list(TRANSPORTS),
        mode=SelectSelectorMode.DROPDOWN,
        translation_key="transport",
    )
)
_UNIT_NAMES_SELECTOR = TextSelector(TextSelectorConfig(multiline=True))


def _safe_int(raw: Any, default: int) -> int:
    if type(raw) is int:
        return raw
    if raw is None or isinstance(raw, bool):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _normalize_transport(raw: Any) -> str:
    transport = str(raw).strip().lower() if raw is not None else TRANSPORT_UDP
    return transport if transport in TRANSPORTS else TRANSPORT_UDP


def _build_schema(defaults: Mapping[str, Any] | None = None) -> vol.Schema:
    if not defaults:
        return _DEFAULT_SCHEMA
    vals = defaults
    host_default = str(raw_host) if (raw_host := vals.get(CONF_HOST)) is not None else ""
    transport_default = _normalize_transport(vals.get(CONF_TRANSPORT))
    raw_names = vals.get(CONF_UNIT_NAMES)
    if isinstance(raw_names, Mapping):
        try:
            names_default = format_unit_names(parse_unit_names(raw_names))
        except ValueError:
            names_default = ""
    else:
        names_default = "" if raw_names is None else str(raw_names)
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=host_default): str,
            vol.Required(CONF_TRANSPORT, default=transport_default): _TRANSPORT_SELECTOR,
            vol.Required(CONF_PORT, default=_safe_int(vals.get(CONF_PORT), DEFAULT_PORT)): int,
            vol.Required(
                CONF_GATEWAY_ADDR,
                default=_safe_int(vals.get(CONF_GATEWAY_ADDR), DEFAULT_GATEWAY_ADDR),
            ): int,
            vol.Optional(CONF_UNIT_NAMES, default=names_default): _UNIT_NAMES_SELECTOR,
        }
    )


_DEFAULT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST, default=""): str,
        vol.Required(CONF_TRANSPORT, default=TRANSPORT_UDP): _TRANSPORT_SELECTOR,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
        vol.Required(CONF_GATEWAY_ADDR, default=DEFAULT_GATEWAY_ADDR): int,
        vol.Optional(CONF_UNIT_NAMES, default=""): _UNIT_NAMES_SELECTOR,
    }
)


def _parse_bounded_int(
    raw: Any, default: int, max_val: int, errors: dict[str, str]
) -> int:
    try:
        val = int(default if raw is None else raw)
    except (TypeError, ValueError):
        errors["base"] = "cannot_connect"
        return default
    if not 0 <= val <= max_val:
        errors["base"] = "cannot_connect"
    return val


def _validate_and_normalize_inputs(
    user_input: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate and normalize gateway form inputs before probing."""
    errors: dict[str, str] = {}
    host = str(user_input.get(CONF_HOST) or "").strip()
    transport = _normalize_transport(user_input.get(CONF_TRANSPORT))

    port = _parse_bounded_int(user_input.get(CONF_PORT), DEFAULT_PORT, 65535, errors)
    gateway_addr = _parse_bounded_int(
        user_input.get(CONF_GATEWAY_ADDR), DEFAULT_GATEWAY_ADDR, 255, errors
    )

    raw_unit_names = str(user_input.get(CONF_UNIT_NAMES, "") or "")
    try:
        normalized_unit_names = format_unit_names(parse_unit_names(raw_unit_names))
    except ValueError:
        normalized_unit_names = raw_unit_names.strip()
        errors[CONF_UNIT_NAMES] = "invalid_unit_names"

    return {
        CONF_HOST: host,
        CONF_TRANSPORT: transport,
        CONF_PORT: port,
        CONF_GATEWAY_ADDR: gateway_addr,
        CONF_UNIT_NAMES: normalized_unit_names,
    }, errors


class _ZhongHongFlowMixin:
    """Shared validation, gateway probing, and entry payload formatting for UI flows."""

    async def _async_probe(
        self, host: str, transport: str, port: int, gateway_addr: int
    ) -> ProbeResult:
        """Probe gateway connectivity with UI flow timeouts."""
        return await async_probe_gateway(
            host,
            transport=transport,
            port=port,
            gateway_addr=gateway_addr,
            timeout=2.5,
            tcp_timeout=8.0,
        )

    async def _async_validate_and_probe(
        self, user_input: Mapping[str, Any]
    ) -> tuple[dict[str, Any], ProbeResult | None, dict[str, str]]:
        cleaned, errors = _validate_and_normalize_inputs(user_input)
        probe: ProbeResult | None = None
        if not errors:
            try:
                probe = await self._async_probe(
                    cleaned[CONF_HOST],
                    cleaned[CONF_TRANSPORT],
                    cleaned[CONF_PORT],
                    cleaned[CONF_GATEWAY_ADDR],
                )
            except InvalidHostError:
                errors[CONF_HOST] = "invalid_host"
            except CannotConnectError:
                errors["base"] = "cannot_connect"
        return cleaned, probe, errors

    @staticmethod
    def _build_entry_payload(cleaned: Mapping[str, Any], probe: ProbeResult) -> dict[str, Any]:
        gateway_addr = cleaned[CONF_GATEWAY_ADDR]
        if gateway_addr == 0 and probe.gateway_addr not in (0, 1):
            gateway_addr = probe.gateway_addr
        return {
            CONF_HOST: probe.host,
            CONF_TRANSPORT: probe.transport,
            CONF_PORT: probe.port,
            CONF_GATEWAY_ADDR: gateway_addr,
            CONF_UNIT_NAMES: cleaned[CONF_UNIT_NAMES],
        }

    async def _async_handle_form_submit(
        self, step_id: str, user_input: dict[str, Any]
    ) -> tuple[dict[str, Any], ProbeResult] | ConfigFlowResult:
        cleaned, probe, errors = await self._async_validate_and_probe(user_input)
        if errors or probe is None:
            return self.async_show_form(  # type: ignore[attr-defined]
                step_id=step_id,
                data_schema=_build_schema(user_input),
                errors=errors,
            )
        return self._build_entry_payload(cleaned, probe), probe


class ZhongHongLocalConfigFlow(_ZhongHongFlowMixin, ConfigFlow, domain=DOMAIN):
    """Config flow for ZhongHong Local VRF."""

    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> ZhongHongLocalOptionsFlow:
        """Create options flow handler."""
        return ZhongHongLocalOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show setup form or validate gateway and create config entry."""
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=_build_schema())

        outcome = await self._async_handle_form_submit("user", user_input)
        if not isinstance(outcome, tuple):
            return outcome
        payload, probe = outcome

        unique_id = (probe.gateway_uid or probe.host).lower()
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=f"ZhongHong VRF ({probe.host})",
            data=payload,
        )


class ZhongHongLocalOptionsFlow(_ZhongHongFlowMixin, OptionsFlow):
    """Runtime options flow for ZhongHong Local VRF."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show options form or validate and save updated settings."""
        if user_input is None:
            try:
                entry: ConfigEntry | None = self.config_entry
            except (AttributeError, ValueError):
                entry = None
            current = merged_entry_config(entry) if entry is not None else None
            return self.async_show_form(
                step_id="init", data_schema=_build_schema(current)
            )

        outcome = await self._async_handle_form_submit("init", user_input)
        if not isinstance(outcome, tuple):
            return outcome
        payload, _ = outcome
        return self.async_create_entry(title="", data=payload)

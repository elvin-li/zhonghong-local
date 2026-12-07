"""UI ConfigFlow and OptionsFlow for ZhongHong Local VRF."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)
import voluptuous as vol

from .const import (
    CONF_GATEWAY_ADDR,
    CONF_HOST,
    CONF_PORT,
    CONF_TRANSPORT,
    CONF_UNIT_NAMES,
    DEFAULT_GATEWAY_ADDR,
    DEFAULT_PORT,
    DOMAIN,
    TRANSPORTS,
    TRANSPORT_UDP,
    format_unit_names,
    parse_unit_names,
)
from .transport import CannotConnectError, InvalidHostError, ProbeResult, async_probe_gateway


def _build_schema(defaults: Mapping[str, Any] | None = None) -> vol.Schema:
    vals = dict(defaults or {})
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=str(vals.get(CONF_HOST, ""))): str,
            vol.Required(
                CONF_TRANSPORT, default=str(vals.get(CONF_TRANSPORT, TRANSPORT_UDP))
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(TRANSPORTS),
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="transport",
                )
            ),
            vol.Required(CONF_PORT, default=int(vals.get(CONF_PORT, DEFAULT_PORT))): int,
            vol.Required(
                CONF_GATEWAY_ADDR,
                default=int(vals.get(CONF_GATEWAY_ADDR, DEFAULT_GATEWAY_ADDR)),
            ): int,
            vol.Optional(
                CONF_UNIT_NAMES, default=str(vals.get(CONF_UNIT_NAMES, ""))
            ): TextSelector(TextSelectorConfig(multiline=True)),
        }
    )


def _validate_and_normalize_inputs(
    user_input: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate form values prior to network probing."""
    errors: dict[str, str] = {}
    host = str(user_input.get(CONF_HOST, "")).strip()
    transport = str(user_input.get(CONF_TRANSPORT, TRANSPORT_UDP)).strip().lower()
    if transport not in TRANSPORTS:
        transport = TRANSPORT_UDP

    try:
        port = int(user_input.get(CONF_PORT, DEFAULT_PORT))
        if not 0 <= port <= 65535:
            errors["base"] = "cannot_connect"
    except (TypeError, ValueError):
        port = DEFAULT_PORT
        errors["base"] = "cannot_connect"

    try:
        gateway_addr = int(user_input.get(CONF_GATEWAY_ADDR, DEFAULT_GATEWAY_ADDR))
        if not 0 <= gateway_addr <= 255:
            errors["base"] = "cannot_connect"
    except (TypeError, ValueError):
        gateway_addr = DEFAULT_GATEWAY_ADDR
        errors["base"] = "cannot_connect"

    raw_unit_names = str(user_input.get(CONF_UNIT_NAMES, "") or "")
    normalized_unit_names = raw_unit_names.strip()
    try:
        parsed_names = parse_unit_names(raw_unit_names)
        normalized_unit_names = format_unit_names(parsed_names)
    except ValueError:
        errors[CONF_UNIT_NAMES] = "invalid_unit_names"

    cleaned = {
        CONF_HOST: host,
        CONF_TRANSPORT: transport,
        CONF_PORT: port,
        CONF_GATEWAY_ADDR: gateway_addr,
        CONF_UNIT_NAMES: normalized_unit_names,
    }
    return cleaned, errors


class _ZhongHongFlowMixin:
    """Shared validation, gateway probing, and entry payload formatting for UI flows."""

    async def _async_probe(
        self, host: str, transport: str, port: int, gateway_addr: int
    ) -> ProbeResult:
        """Probe the gateway over UDP/TCP with automatic UDP 43708 <-> TCP 9999 fallback."""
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


class ZhongHongLocalConfigFlow(_ZhongHongFlowMixin, ConfigFlow, domain=DOMAIN):
    """Handle initial setup config flow for ZhongHong Local VRF."""

    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> ZhongHongLocalOptionsFlow:
        """Create the options flow handler."""
        return ZhongHongLocalOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial setup step."""
        if user_input is None:
            return self.async_show_form(step_id="user", data_schema=_build_schema())

        cleaned, probe, errors = await self._async_validate_and_probe(user_input)
        if errors or probe is None:
            return self.async_show_form(
                step_id="user",
                data_schema=_build_schema(user_input),
                errors=errors,
            )

        unique_id = (probe.gateway_uid or probe.host).lower()
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=f"ZhongHong VRF ({probe.host})",
            data=self._build_entry_payload(cleaned, probe),
        )


class ZhongHongLocalOptionsFlow(_ZhongHongFlowMixin, OptionsFlow):
    """Handle runtime options updates for ZhongHong Local VRF."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage gateway connection settings and indoor unit room names."""
        try:
            entry: ConfigEntry | None = self.config_entry
        except (AttributeError, ValueError):
            entry = None
        current: dict[str, Any] = {**entry.data, **entry.options} if entry is not None else {}

        if user_input is None:
            return self.async_show_form(
                step_id="init", data_schema=_build_schema(current)
            )

        cleaned, probe, errors = await self._async_validate_and_probe(user_input)
        if errors or probe is None:
            return self.async_show_form(
                step_id="init",
                data_schema=_build_schema(user_input),
                errors=errors,
            )

        return self.async_create_entry(
            title="", data=self._build_entry_payload(cleaned, probe)
        )

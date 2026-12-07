"""Tests for UI ConfigFlow, live UDP<->TCP auto-fallback, and OptionsFlow reload."""
from __future__ import annotations

import pytest

from custom_components.zhonghong_local.transport.client import async_probe_gateway
from custom_components.zhonghong_local.config_flow import ZhongHongLocalConfigFlow
from custom_components.zhonghong_local.const import (
    CONF_GATEWAY_ADDR,
    CONF_HOST,
    CONF_PORT,
    CONF_TRANSPORT,
    CONF_UNIT_NAMES,
    DOMAIN,
    TRANSPORT_TCP,
    TRANSPORT_UDP,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.data_entry_flow import AbortFlow
from tests.fake_gateway import FakeTcpGateway, FakeUdpGateway, FakeUnit


async def test_config_flow_validation_errors(hass) -> None:
    flow = ZhongHongLocalConfigFlow()
    flow.hass = hass

    step = await flow.async_step_user(None)
    assert step["type"] == "form" and step["step_id"] == "user"

    # Invalid host
    bad_host = await flow.async_step_user(
        {
            CONF_HOST: "http://bad-url/path",
            CONF_TRANSPORT: TRANSPORT_UDP,
            CONF_PORT: 0,
            CONF_GATEWAY_ADDR: 0,
            CONF_UNIT_NAMES: "",
        }
    )
    assert bad_host["type"] == "form"
    assert bad_host["errors"] == {CONF_HOST: "invalid_host"}

    # Invalid unit_names syntax
    bad_names = await flow.async_step_user(
        {
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_UDP,
            CONF_PORT: 0,
            CONF_GATEWAY_ADDR: 0,
            CONF_UNIT_NAMES: "not-an-address",
        }
    )
    assert bad_names["type"] == "form"
    assert bad_names["errors"] == {CONF_UNIT_NAMES: "invalid_unit_names"}

    # Unreachable port -> cannot_connect
    dead = await FakeUdpGateway([FakeUnit(1, 1)]).start()
    closed_port = dead.port
    await dead.stop()

    async def _fast_probe(host: str, transport: str, port: int, gw: int):
        return await async_probe_gateway(
            host, transport=transport, port=port, gateway_addr=gw, timeout=0.25
        )

    flow._async_probe = _fast_probe  # type: ignore[method-assign]
    unreachable = await flow.async_step_user(
        {
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_UDP,
            CONF_PORT: closed_port,
            CONF_GATEWAY_ADDR: 0,
            CONF_UNIT_NAMES: "",
        }
    )
    assert unreachable["type"] == "form"
    assert unreachable["errors"] == {"base": "cannot_connect"}


async def test_config_flow_udp_success_and_duplicate_abort(hass) -> None:
    fake = await FakeUdpGateway([FakeUnit(1, 1), FakeUnit(1, 2)]).start()
    try:
        flow = ZhongHongLocalConfigFlow()
        flow.hass = hass
        result = await flow.async_step_user(
            {
                CONF_HOST: "127.0.0.1",
                CONF_TRANSPORT: TRANSPORT_UDP,
                CONF_PORT: fake.port,
                CONF_GATEWAY_ADDR: 0,
                CONF_UNIT_NAMES: "1-1=餐厅空调\n1-2=书房空调",
            }
        )
        assert result["type"] == "create_entry"
        assert result["title"] == "ZhongHong VRF (127.0.0.1)"
        assert result["data"] == {
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_UDP,
            CONF_PORT: fake.port,
            CONF_GATEWAY_ADDR: 0,
            CONF_UNIT_NAMES: "1-1=餐厅空调\n1-2=书房空调",
        }

        hass.config_entries.add_entry(
            ConfigEntry(
                domain=DOMAIN,
                data=result["data"],
                title=result["title"],
                unique_id=result["unique_id"],
            )
        )

        flow2 = ZhongHongLocalConfigFlow()
        flow2.hass = hass
        with pytest.raises(AbortFlow) as exc_info:
            await flow2.async_step_user(
                {
                    CONF_HOST: "127.0.0.1",
                    CONF_TRANSPORT: TRANSPORT_UDP,
                    CONF_PORT: fake.port,
                    CONF_GATEWAY_ADDR: 0,
                    CONF_UNIT_NAMES: "",
                }
            )
        assert exc_info.value.reason == "already_configured"
    finally:
        await fake.stop()


async def test_probe_auto_fallback_tcp_to_udp_and_udp_to_tcp(hass) -> None:
    # Case 1: B17 firmware where TCP fails and UDP succeeds -> auto-falls back to UDP!
    udp_gw = await FakeUdpGateway([FakeUnit(1, 1)], gw=0).start()
    dead_tcp = await FakeTcpGateway([FakeUnit(1, 1)]).start()
    dead_tcp_port = dead_tcp.port
    await dead_tcp.stop()

    try:
        probe_res = await async_probe_gateway(
            "127.0.0.1",
            transport=TRANSPORT_TCP,
            port=dead_tcp_port,
            gateway_addr=0,
            timeout=0.3,
            fallback_port=udp_gw.port,
        )
        assert probe_res.fell_back is True
        assert probe_res.transport == TRANSPORT_UDP
        assert probe_res.effective_port == udp_gw.port

        flow = ZhongHongLocalConfigFlow()
        flow.hass = hass

        async def _fallback_probe(host: str, transport: str, port: int, gw: int):
            return await async_probe_gateway(
                host,
                transport=transport,
                port=dead_tcp_port,
                gateway_addr=gw,
                timeout=0.3,
                fallback_port=udp_gw.port,
            )

        flow._async_probe = _fallback_probe  # type: ignore[method-assign]
        res = await flow.async_step_user(
            {
                CONF_HOST: "127.0.0.1",
                CONF_TRANSPORT: TRANSPORT_TCP,
                CONF_PORT: 0,
                CONF_GATEWAY_ADDR: 0,
                CONF_UNIT_NAMES: "",
            }
        )
        assert res["type"] == "create_entry"
        assert res["data"][CONF_TRANSPORT] == TRANSPORT_UDP
        assert res["data"][CONF_PORT] == udp_gw.port
    finally:
        await udp_gw.stop()

    # Case 2: Legacy firmware where UDP is silent and TCP 9999 succeeds -> falls back to TCP!
    tcp_gw = await FakeTcpGateway([FakeUnit(1, 1)], gw=1).start()
    dead_udp = await FakeUdpGateway([FakeUnit(1, 1)]).start()
    dead_udp_port = dead_udp.port
    await dead_udp.stop()
    try:
        probe_tcp = await async_probe_gateway(
            "127.0.0.1",
            transport=TRANSPORT_UDP,
            port=dead_udp_port,
            gateway_addr=0,
            timeout=0.3,
            fallback_port=tcp_gw.port,
        )
        assert probe_tcp.fell_back is True
        assert probe_tcp.transport == TRANSPORT_TCP
        assert probe_tcp.gateway_addr == 1
    finally:
        await tcp_gw.stop()


async def test_options_flow_updates_and_reloads_entry(hass) -> None:
    fake = await FakeUdpGateway([FakeUnit(1, 1), FakeUnit(1, 2)]).start()
    try:
        entry = hass.config_entries.add_entry(
            ConfigEntry(
                domain=DOMAIN,
                title="ZhongHong VRF (127.0.0.1)",
                data={
                    CONF_HOST: "127.0.0.1",
                    CONF_TRANSPORT: TRANSPORT_UDP,
                    CONF_PORT: fake.port,
                    CONF_GATEWAY_ADDR: 0,
                    CONF_UNIT_NAMES: "1-1=餐厅空调",
                },
            )
        )
        assert await hass.config_entries.async_setup(entry.entry_id)

        opt_flow = ZhongHongLocalConfigFlow.async_get_options_flow(entry)
        opt_flow.hass = hass
        opt_flow.handler = entry.entry_id
        assert opt_flow.config_entry is entry
        form = await opt_flow.async_step_init(None)
        assert form["type"] == "form"

        saved = await opt_flow.async_step_init(
            {
                CONF_HOST: "127.0.0.1",
                CONF_TRANSPORT: TRANSPORT_UDP,
                CONF_PORT: fake.port,
                CONF_GATEWAY_ADDR: 0,
                CONF_UNIT_NAMES: "1-1=餐厅空调\n1-2=主卧空调",
            }
        )
        assert saved["type"] == "create_entry"
        assert saved["data"][CONF_UNIT_NAMES] == "1-1=餐厅空调\n1-2=主卧空调"

        await hass.config_entries.async_update_options(entry, saved["data"])
        assert hass.config_entries.reloads == [entry.entry_id]
        assert entry.runtime_data.unit_display_name(1, 2) == "主卧空调"

        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await fake.stop()

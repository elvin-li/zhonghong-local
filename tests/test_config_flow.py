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


async def test_tcp_single_frame_rs485_delayed_gateway_probe_and_hub(hass) -> None:
    """Strict 7-byte single-frame TCP gateway with slow RS485 bus scan succeeds in probe & runtime."""
    import asyncio
    from custom_components.zhonghong_local.core.hub import ZhongHongHub
    from custom_components.zhonghong_local.transport import protocol as P

    writes_seen: list[bytes] = []
    fake_unit = FakeUnit(1, 1, on=1, target=25, mode=P.MODE_COOL, fan=0x04, room=26)
    status_frame_bytes = P.build(
        1, P.FN_STATUS, P.ST_ALL, 1, fake_unit.record()
    )
    bus_frame_bytes = P.build(
        1, P.FN_STATUS, P.ST_BUS, 1, bytes((1, 1, P.ONLINE_OK))
    )

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await reader.read(1024)
                if not chunk:
                    break
                writes_seen.append(chunk)
                # Drop any concatenated multi-frame TCP bursts (>7 bytes) like strict RS485 bridges
                if len(chunk) != 7:
                    continue
                if chunk == P.query_bus(1):
                    await asyncio.sleep(0.48)
                    writer.write(bus_frame_bytes)
                    await writer.drain()
                elif chunk == P.query_all(1):
                    await asyncio.sleep(0.10)
                    writer.write(status_frame_bytes)
                    await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        probe = await async_probe_gateway(
            "127.0.0.1",
            transport=TRANSPORT_TCP,
            port=port,
            gateway_addr=0,
            timeout=1.6,
        )
        assert probe.transport == TRANSPORT_TCP
        assert probe.gateway_addr == 1
        assert probe.discovered_units == 1
        assert writes_seen and all(len(w) == 7 for w in writes_seen)

        entry = ConfigEntry(
            domain=DOMAIN,
            title="ZhongHong Strict RS485",
            data={
                CONF_HOST: "127.0.0.1",
                CONF_TRANSPORT: TRANSPORT_TCP,
                CONF_PORT: port,
                CONF_GATEWAY_ADDR: 0,
            },
        )
        hub = ZhongHongHub(hass, entry)
        hub.cfg.connect_timeout = 2.0
        await hub.async_start(initial_wait=1.5)
        try:
            assert hub.connected
            assert (1, 1) in hub.units
        finally:
            await hub.async_stop()
    finally:
        server.close()
        await server.wait_closed()


async def test_tcp_probe_answer_bus_false_gw2_and_eof_reconnect(hass) -> None:
    """Cover ST_ALL-only gateways, gw=2 auto-detection, and single-slot EOF reconnect."""
    import asyncio
    from custom_components.zhonghong_local.transport import protocol as P

    # Case 1: gw=1 answers only ST_ALL (answer_bus=False)
    gw_no_bus = await FakeTcpGateway(
        [FakeUnit(1, 2, on=1, target=24)], gw=1, strict_gw=True
    ).start()
    gw_no_bus.answer_bus = False
    try:
        res1 = await async_probe_gateway(
            "127.0.0.1",
            transport=TRANSPORT_TCP,
            port=gw_no_bus.port,
            gateway_addr=0,
            timeout=1.0,
        )
        assert res1.gateway_addr == 1
        assert res1.discovered_units == 1
    finally:
        await gw_no_bus.stop()

    # Case 2: gw=2 auto-detection when gateway_addr=0, persisted into payload
    gw2 = await FakeTcpGateway(
        [FakeUnit(2, 1, on=0, target=26)], gw=2, strict_gw=True
    ).start()
    try:
        flow = ZhongHongLocalConfigFlow()
        flow.hass = hass

        async def _gw2_probe(host: str, transport: str, port: int, gw: int):
            return await async_probe_gateway(
                host, transport=transport, port=port, gateway_addr=gw, timeout=1.0
            )

        flow._async_probe = _gw2_probe  # type: ignore[method-assign]
        res2 = await flow.async_step_user(
            {
                CONF_HOST: "127.0.0.1",
                CONF_TRANSPORT: TRANSPORT_TCP,
                CONF_PORT: gw2.port,
                CONF_GATEWAY_ADDR: 0,
                CONF_UNIT_NAMES: "",
            }
        )
        assert res2["type"] == "create_entry"
        assert res2["data"][CONF_GATEWAY_ADDR] == 2
    finally:
        await gw2.stop()

    # Case 3: immediate EOF on first TCP connection (single-slot release), succeeds on reconnect
    conn_count = 0
    bus_reply = P.build(1, P.FN_STATUS, P.ST_BUS, 1, bytes((1, 1, P.ONLINE_OK)))

    async def handle_eof(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal conn_count
        conn_count += 1
        idx = conn_count
        try:
            if idx == 1:
                writer.close()
                await asyncio.sleep(0)
                return
            chunk = await reader.read(1024)
            if chunk == P.query_bus(1):
                writer.write(bus_reply)
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    srv = await asyncio.start_server(handle_eof, "127.0.0.1", 0)
    try:
        res3 = await async_probe_gateway(
            "127.0.0.1",
            transport=TRANSPORT_TCP,
            port=srv.sockets[0].getsockname()[1],
            gateway_addr=1,
            timeout=1.2,
        )
        assert conn_count >= 2
        assert res3.gateway_addr == 1
        assert res3.discovered_units == 1
    finally:
        srv.close()
        await srv.wait_closed()

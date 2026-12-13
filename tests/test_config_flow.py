"""Tests for UI ConfigFlow, live UDP<->TCP auto-fallback, and OptionsFlow reload."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.data_entry_flow import AbortFlow

from custom_components.zhonghong_local.config_flow import (
    ZhongHongLocalConfigFlow,
    ZhongHongLocalOptionsFlow,
    _build_schema,
    _normalize_transport,
    _parse_bounded_int,
    _safe_int,
)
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
from custom_components.zhonghong_local.core import ZhongHongHub
from custom_components.zhonghong_local.transport import protocol as P
from custom_components.zhonghong_local.transport.client import async_probe_gateway
from tests.fake_gateway import (
    FakeTcpGateway,
    FakeUdpGateway,
    FakeUnit,
    unused_localhost_port,
)


def _user_input(
    *,
    host: str = "127.0.0.1",
    transport: str = TRANSPORT_UDP,
    port: int = 0,
    gateway_addr: int = 0,
    unit_names: str = "",
) -> dict[str, Any]:
    return {
        CONF_HOST: host,
        CONF_TRANSPORT: transport,
        CONF_PORT: port,
        CONF_GATEWAY_ADDR: gateway_addr,
        CONF_UNIT_NAMES: unit_names,
    }


def _make_flow(hass, **probe_kwargs: Any) -> ZhongHongLocalConfigFlow:
    flow = ZhongHongLocalConfigFlow()
    flow.hass = hass
    if probe_kwargs:
        override_port = probe_kwargs.pop("port", None)

        async def _probe(host: str, transport: str, port: int, gw: int):
            target_port = port if override_port is None else override_port
            return await async_probe_gateway(
                host, transport=transport, port=target_port, gateway_addr=gw, **probe_kwargs
            )

        flow._async_probe = _probe  # type: ignore[method-assign]
    return flow


async def test_config_flow_validation_errors(hass) -> None:
    flow = _make_flow(hass)

    step = await flow.async_step_user(None)
    assert step["type"] == "form" and step["step_id"] == "user"

    # Invalid host
    bad_host = await flow.async_step_user(_user_input(host="http://bad-url/path"))
    assert bad_host["type"] == "form"
    assert bad_host["errors"] == {CONF_HOST: "invalid_host"}

    # Invalid unit_names syntax
    bad_names = await flow.async_step_user(_user_input(unit_names="not-an-address"))
    assert bad_names["type"] == "form"
    assert bad_names["errors"] == {CONF_UNIT_NAMES: "invalid_unit_names"}

    # Unreachable port -> cannot_connect
    closed_port = unused_localhost_port()
    flow = _make_flow(hass, timeout=0.25)
    unreachable = await flow.async_step_user(_user_input(port=closed_port))
    assert unreachable["type"] == "form"
    assert unreachable["errors"] == {"base": "cannot_connect"}


async def test_config_flow_udp_success_and_duplicate_abort(hass) -> None:
    fake = await FakeUdpGateway([FakeUnit(1, 1), FakeUnit(1, 2)]).start()
    try:
        flow = _make_flow(hass)
        result = await flow.async_step_user(
            _user_input(port=fake.port, unit_names="1-1=餐厅空调\n1-2=书房空调")
        )
        assert result["type"] == "create_entry"
        assert result["title"] == "ZhongHong VRF (127.0.0.1)"
        assert result["data"] == _user_input(
            port=fake.port, unit_names="1-1=餐厅空调\n1-2=书房空调"
        )

        hass.config_entries.add_entry(
            ConfigEntry(
                domain=DOMAIN,
                data=result["data"],
                title=result["title"],
                unique_id=result["unique_id"],
            )
        )

        flow2 = _make_flow(hass)
        with pytest.raises(AbortFlow) as exc_info:
            await flow2.async_step_user(_user_input(port=fake.port))
        assert exc_info.value.reason == "already_configured"
    finally:
        await fake.stop()


async def test_probe_auto_fallback_tcp_to_udp_and_udp_to_tcp(hass) -> None:
    # Case 1: TCP fails and UDP succeeds -> auto-falls back to UDP
    udp_gw = await FakeUdpGateway([FakeUnit(1, 1)], gw=0).start()
    dead_tcp_port = unused_localhost_port()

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

        flow = _make_flow(hass, port=dead_tcp_port, timeout=0.3, fallback_port=udp_gw.port)
        res = await flow.async_step_user(_user_input(transport=TRANSPORT_TCP))
        assert res["type"] == "create_entry"
        assert res["data"][CONF_TRANSPORT] == TRANSPORT_UDP
        assert res["data"][CONF_PORT] == udp_gw.port
    finally:
        await udp_gw.stop()

    # Case 2: UDP silent and TCP succeeds -> auto-falls back to TCP
    tcp_gw = await FakeTcpGateway([FakeUnit(1, 1)], gw=1).start()
    dead_udp_port = unused_localhost_port()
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
                data=_user_input(port=fake.port, unit_names="1-1=餐厅空调"),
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
            _user_input(port=fake.port, unit_names="1-1=餐厅空调\n1-2=主卧空调")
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
                # Drop concatenated multi-frame TCP bursts (>7 bytes) like strict RS485 bridges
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

    # Case 2: gw=2 auto-detection when gateway_addr=0 persists detected address in entry data
    gw2 = await FakeTcpGateway(
        [FakeUnit(2, 1, on=0, target=26)], gw=2, strict_gw=True
    ).start()
    try:
        flow = _make_flow(hass, timeout=1.0)
        res2 = await flow.async_step_user(
            _user_input(transport=TRANSPORT_TCP, port=gw2.port)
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
        try:
            if conn_count == 1:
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


async def test_config_flow_helpers_and_options_validation_errors(hass) -> None:
    assert _safe_int(None, 7777) == 7777
    assert _safe_int(True, 7777) == 7777
    assert _safe_int("8080", 7777) == 8080
    assert _safe_int("bad", 7777) == 7777
    assert _normalize_transport(None) == TRANSPORT_UDP
    assert _normalize_transport(" TCP ") == TRANSPORT_TCP
    assert _normalize_transport("ws") == TRANSPORT_UDP

    defaults_ok = {k.key: k.default for k in _build_schema({CONF_UNIT_NAMES: {"1-1": "客厅"}}).schema}
    assert defaults_ok[CONF_UNIT_NAMES] == "1-1=客厅"
    defaults_bad = {k.key: k.default for k in _build_schema({CONF_UNIT_NAMES: {"bad": "x"}}).schema}
    assert defaults_bad[CONF_UNIT_NAMES] == ""

    errs: dict[str, str] = {}
    assert _parse_bounded_int(None, 7777, 65535, errs) == 7777 and errs == {}
    assert _parse_bounded_int(0, 7777, 65535, errs) == 0 and errs == {}
    _parse_bounded_int("x", 0, 65535, errs)
    assert errs["base"] == "cannot_connect"
    errs.clear()
    _parse_bounded_int(-1, 0, 65535, errs)
    assert errs["base"] == "cannot_connect"
    errs.clear()
    _parse_bounded_int(65536, 0, 65535, errs)
    assert errs["base"] == "cannot_connect"

    unattached_res = await ZhongHongLocalOptionsFlow().async_step_init(None)
    assert unattached_res["type"] == "form"

    entry = hass.config_entries.add_entry(
        ConfigEntry(
            domain=DOMAIN,
            title="OptErr",
            data={CONF_HOST: "127.0.0.1", CONF_TRANSPORT: TRANSPORT_UDP, CONF_PORT: 43708},
        )
    )
    opt_flow = ZhongHongLocalOptionsFlow()
    opt_flow.hass = hass
    opt_flow.handler = entry.entry_id
    bad_res = await opt_flow.async_step_init(
        _user_input(host="http://bad/url", port=-1, unit_names="bad")
    )
    assert bad_res["type"] == "form"
    assert bad_res["errors"] == {
        CONF_UNIT_NAMES: "invalid_unit_names",
        "base": "cannot_connect",
    }

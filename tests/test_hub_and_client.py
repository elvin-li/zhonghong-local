"""Loopback UDP and TCP client and hub integration tests."""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque
from itertools import pairwise
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.zhonghong_local.climate import ZhongHongClimateEntity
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
from custom_components.zhonghong_local.core import hub as hub_mod
from custom_components.zhonghong_local.sensor import ZhongHongFaultSensor
from custom_components.zhonghong_local.transport import (
    GatewayConfig,
    ZhongHongTcpClient,
    ZhongHongUdpClient,
)
from custom_components.zhonghong_local.transport import client as client_mod
from custom_components.zhonghong_local.transport import protocol as P
from custom_components.zhonghong_local.transport.client import async_probe_gateway
from tests.fake_gateway import (
    FakeTcpGateway,
    FakeUdpGateway,
    FakeUnit,
    bus_frame,
    status_frame,
    wait_until,
)


def _noop_frame(_frame: P.Frame) -> None:
    pass


def _make_entry(
    title: str = "ZhongHong VRF",
    *,
    transport: str = TRANSPORT_UDP,
    port: int = 43708,
    gateway_addr: int = 0,
    unit_names: str = "",
    entry_id: str | None = None,
) -> ConfigEntry:
    data: dict[str, Any] = {
        CONF_HOST: "127.0.0.1",
        CONF_TRANSPORT: transport,
        CONF_PORT: port,
        CONF_GATEWAY_ADDR: gateway_addr,
    }
    if unit_names:
        data[CONF_UNIT_NAMES] = unit_names
    kw: dict[str, Any] = {"domain": DOMAIN, "title": title, "data": data}
    if entry_id is not None:
        kw["entry_id"] = entry_id
    return ConfigEntry(**kw)


async def test_udp_auto_gateway_addr_pacing_and_clean_shutdown(hass) -> None:
    before_tasks = {t for t in asyncio.all_tasks() if not t.done()}
    fake = await FakeUdpGateway(
        [
            FakeUnit(1, 1, on=0, target=25, mode=P.MODE_DRY, fan=0x04, room=27),
            FakeUnit(1, 6, on=0, target=26, mode=P.MODE_COOL, fan=0x04, room=26),
        ],
        gw=0,
        strict_gw=True,
    ).start()

    # Configure gateway_addr=1 against a strict gw=0 B17 fake to verify auto-adaptation
    entry = _make_entry(port=fake.port, gateway_addr=1, unit_names="1-1=餐厅空调")
    hub = ZhongHongHub(hass, entry, offline_grace=0.15)
    hub.cfg.poll_interval = 0.12
    hub.cfg.probe_timeout = 0.15
    hub.cfg.connect_timeout = 0.8
    hub.cfg.backoff_min = 0.05
    hub.cfg.backoff_max = 0.2

    await hub.async_start(initial_wait=1.0)
    try:
        await wait_until(lambda: hub.connected and len(hub.units) == 2)
        assert hub.client.active_gateway == 0
        assert hub.client.gateway_uid == "A1B2C3D4E5F60718293A4B5C6D7E8F90"
        assert hub.rtt_ms is not None and hub.rtt_ewma_ms is not None

        # Bus offline mark (0x02) updates unit availability
        fake.units[(1, 6)].online = P.ONLINE_OFF
        fake.push_bus()
        await wait_until(lambda: hub.units[(1, 6)].online is False)

        # Multi-property write enforces 100 ms pacing and updates gateway
        await hub.async_write_unit(
            1, 1, on=True, mode=P.MODE_COOL, target_temp=23, fan=0x06
        )
        cmd_times = [
            ts
            for req, ts in zip(fake.received, fake.received_at, strict=True)
            if len(req) == 7 and req[1] in P.CONTROL_FUNCTIONS
        ]
        assert len(cmd_times) == 4
        assert all(b - a >= 0.08 for a, b in pairwise(cmd_times))
        assert (
            fake.units[(1, 1)].on,
            fake.units[(1, 1)].mode,
            fake.units[(1, 1)].target,
            fake.units[(1, 1)].fan,
        ) == (1, P.MODE_COOL, 23, 0x06)

        await wait_until(lambda: not hub.units[(1, 1)].pending)
    finally:
        await hub.async_stop()
        await fake.stop()

    remaining = {t for t in asyncio.all_tasks() if not t.done()} - before_tasks
    assert remaining == set()


async def test_udp_silence_reconnects_and_recovers() -> None:
    fake = await FakeUdpGateway(
        [FakeUnit(1, 1, on=1, target=24, mode=P.MODE_COOL, fan=0x00)]
    ).start()
    frames: list[P.Frame] = []
    states: list[bool] = []
    cfg = GatewayConfig(
        host="127.0.0.1",
        transport=TRANSPORT_UDP,
        port=fake.port,
        gateway_addr=0,
        poll_interval=0.06,
        probe_timeout=0.06,
        max_probe_failures=2,
        connect_timeout=0.4,
        backoff_min=0.04,
        backoff_max=0.15,
    )
    client = ZhongHongUdpClient(
        cfg, on_frame=frames.append, on_state=lambda c, _e: states.append(c)
    )
    await client.start()
    try:
        await wait_until(lambda: client.connected and len(frames) >= 1)
        fake.answer_queries = False
        await wait_until(lambda: not client.connected, timeout=2.0)
        fake.answer_queries = True
        await wait_until(lambda: client.connected and client.sessions >= 2, timeout=2.0)
        assert True in states and False in states
    finally:
        await client.stop()
        await fake.stop()


async def test_tcp_push_live_discovery_write_revert_and_grace(hass) -> None:
    fake = await FakeTcpGateway(
        [FakeUnit(1, 1, on=1, target=22, mode=P.MODE_HEAT, fan=0x02, room=20)],
        gw=1,
        strict_gw=True,
    ).start()

    entry = _make_entry("ZhongHong TCP", transport=TRANSPORT_TCP, port=fake.port)
    discovered: list[tuple[int, int]] = []
    hub = ZhongHongHub(hass, entry, confirm_window=0.25, offline_grace=5.0)
    hub.cfg.ack_timeout = 0.25
    hub.cfg.backoff_min = 0.05
    hub.cfg.backoff_max = 0.15
    hub.async_add_unit_listener(discovered.append)

    await hub.async_start(initial_wait=1.0)
    try:
        await wait_until(lambda: hub.connected and (1, 1) in hub.units)
        assert hub.client.active_gateway == 1
        assert fake.max_live == 1

        # Phantom ST_ONE frame not present in authoritative ST_BUS never creates a unit
        await fake.push(
            status_frame(
                1,
                P.ST_ONE,
                [FakeUnit(9, 9, on=0, target=26, mode=P.MODE_COOL, fan=0x02, room=18)],
            )
        )
        await wait_until(lambda: (9, 9) in hub._rejected_bus_addrs)
        assert (9, 9) not in hub.units
        assert (9, 9) not in discovered

        # Unsolicited push for a real unit present on ST_BUS discovers indoor unit 2-5
        await fake.push_unit((2, 5), on=1, room=23) if (2, 5) in fake.units else None
        fake.units[(2, 5)] = FakeUnit(2, 5, on=1, room=23)
        await fake.push(status_frame(1, P.ST_ONE, [fake.units[(2, 5)]]))
        await wait_until(lambda: (2, 5) in discovered)
        assert hub.units[(2, 5)].room_temp == 23.0

        # Brief TCP drop within offline_grace keeps units online
        prev_all = len(fake.requests(P.FN_STATUS, P.ST_ALL))
        await fake.drop()
        await wait_until(
            lambda: hub.client.sessions >= 2
            and hub.connected
            and len(fake.requests(P.FN_STATUS, P.ST_ALL)) > prev_all,
            timeout=2.0,
        )
        assert hub.units[(1, 1)].online is True

        # Failed echo reverts optimistic pending write and raises HomeAssistantError
        fake.echo = False
        fake.push_on_write = False
        with pytest.raises(HomeAssistantError):
            await hub.async_write_unit(1, 1, fan=0x01)
        assert hub.units[(1, 1)].effective_fan == 0x02
        assert not hub.units[(1, 1)].pending
    finally:
        await hub.async_stop()
        await fake.stop()


@pytest.mark.parametrize("configured_gw", [0, 1])
async def test_tcp_auto_gateway_fallback_to_gw0_and_probe(
    hass, configured_gw: int
) -> None:
    fake = await FakeTcpGateway(
        [FakeUnit(1, 1, on=0, target=25, mode=P.MODE_COOL, fan=0x04, room=24)],
        gw=0,
        strict_gw=True,
    ).start()

    probe_res = await async_probe_gateway(
        "127.0.0.1",
        transport=TRANSPORT_TCP,
        port=fake.port,
        gateway_addr=configured_gw,
        timeout=1.2,
    )
    assert probe_res.gateway_addr == 0
    assert probe_res.discovered_units == 1

    entry = _make_entry(
        "ZhongHong TCP gw=0",
        transport=TRANSPORT_TCP,
        port=fake.port,
        gateway_addr=configured_gw,
    )
    hub = ZhongHongHub(hass, entry)
    hub.cfg.connect_timeout = 0.8
    hub.cfg.ack_timeout = 0.4
    await hub.async_start(initial_wait=1.0)
    try:
        await wait_until(lambda: hub.connected and (1, 1) in hub.units)
        assert hub.client.active_gateway == 0
        await hub.async_write_unit(1, 1, on=True, target_temp=22)
        assert fake.units[(1, 1)].on == 1
        assert fake.units[(1, 1)].target == 22
    finally:
        await hub.async_stop()
        await fake.stop()


async def test_signed_int8_room_temp_and_fault_sentinels(hass) -> None:
    entry = _make_entry("ZhongHong Temp")
    hub = ZhongHongHub(hass, entry)
    hub._ensure_unit(1, 1)

    def _push_room(raw_room: int) -> None:
        raw = status_frame(
            0,
            P.ST_ONE,
            [FakeUnit(1, 1, on=1, target=24, mode=P.MODE_HEAT, fan=0x02, room=raw_room)],
        )
        frame = P.FrameReader(None).feed(raw)[0]
        hub._on_frame(frame)

    # Initial fault sentinels (< -40 or > 100) are skipped, keeping room_temp=None
    for sentinel in (0xD7, 0x80, 0x65, 0x7F):
        _push_room(sentinel)
        assert hub.units[(1, 1)].room_temp is None

    # Valid negative and boundary temperatures decode as signed int8
    for raw_room, expected in (
        (0xFB, -5.0),
        (0xEC, -20.0),
        (0xD8, -40.0),
        (0x00, 0.0),
        (0x18, 24.0),
        (0x64, 100.0),
    ):
        _push_room(raw_room)
        assert hub.units[(1, 1)].room_temp == expected

    # Subsequent fault sentinels preserve the last valid room_temp
    for sentinel in (0xD7, 0x80, 0x65, 0x7F):
        _push_room(sentinel)
        assert hub.units[(1, 1)].room_temp == 100.0


async def test_concurrent_identical_commands_and_nonblocking_probe() -> None:
    fake = await FakeUdpGateway([FakeUnit(1, 1)], gw=0).start()
    cfg = GatewayConfig(
        host="127.0.0.1",
        transport=TRANSPORT_UDP,
        port=fake.port,
        gateway_addr=0,
        min_command_gap=0.15,
        ack_timeout=1.0,
    )
    client = ZhongHongUdpClient(cfg, on_frame=_noop_frame)
    await client.start()
    try:
        await wait_until(lambda: client.connected)
        # Concurrent identical writes resolve via FIFO ACK queue
        rtts = await asyncio.gather(
            client.send_command(P.FN_TARGET, 23, 1, 1),
            client.send_command(P.FN_TARGET, 23, 1, 1),
        )
        assert len(rtts) == 2 and all(r >= 0.0 for r in rtts)
        assert len(fake.requests(P.FN_TARGET)) == 2

        # Read queries do not block behind min_command_gap command pacing
        paced_write = asyncio.create_task(client.send_command(P.FN_TARGET, 24, 1, 1))
        t_q = time.monotonic()
        await client.query_unit(1, 1)
        await client.query_faults()
        assert time.monotonic() - t_q < 0.1
        await paced_write

        # Direct task cancel cleanly closes socket transport
        task = client._task
        assert task is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert client._transport is None
    finally:
        await client.stop()
        await fake.stop()


async def test_hub_raw_cache_bus_pruning_and_fault_query(hass) -> None:
    u1 = FakeUnit(1, 1, on=1, target=24, error=0, fault_text="")
    u2 = FakeUnit(1, 2, on=0, target=25, error=12, fault_text="P04")
    fake = await FakeUdpGateway([u1, u2], gw=0).start()
    entry = _make_entry("ZhongHong Cache", port=fake.port)
    hub = ZhongHongHub(hass, entry)
    hub.cfg.poll_interval = 0.05
    await hub.async_start(initial_wait=1.0)
    try:
        await wait_until(lambda: (1, 2) in hub.units and hub.units[(1, 2)].fault_text == "P04")
        u1_calls = 0

        def nonlocal_inc() -> None:
            nonlocal u1_calls
            u1_calls += 1

        hub.async_add_state_listener((1, 1), nonlocal_inc)

        # Steady identical ST_ALL polls short-circuit without firing unit listeners
        raw_all = status_frame(0, P.ST_ALL, [u1, u2])
        frame_all = P.decode_datagram(raw_all, 0)[0][0]
        hub._on_frame(frame_all)
        hub._on_frame(frame_all)
        assert u1_calls == 0

        # Missing unit in subsequent ST_BUS marks it offline
        hub._on_frame(P.decode_datagram(bus_frame(0, [u1]), 0)[0][0])
        assert hub.units[(1, 1)].online is True
        assert hub.units[(1, 2)].online is False
    finally:
        await hub.async_stop()
        await fake.stop()


async def test_haif_hi32_real_capture_ignores_offline_slot_and_prunes_orphans(hass) -> None:
    entry = _make_entry(
        "ZhongHong HAIF",
        transport=TRANSPORT_TCP,
        port=9999,
        entry_id="haif_entry",
    )
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    # Seed default unit 0-0 with kong_diao entity IDs plus an orphan 1-1 device/entity
    d00 = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_0_0")},
        name="空调 0-0",
    )
    ent_reg.async_get_or_create(
        "climate",
        DOMAIN,
        f"{entry.entry_id}_0_0",
        config_entry=entry,
        device_id=d00.id,
        suggested_object_id="kong_diao_0_0",
    )
    ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{entry.entry_id}_0_0_fault",
        config_entry=entry,
        device_id=d00.id,
        suggested_object_id="kong_diao_0_0_fault_code",
    )
    d11 = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_1_1")},
        name="空调 1-1",
    )
    ent_reg.async_get_or_create(
        "climate",
        DOMAIN,
        f"{entry.entry_id}_1_1",
        config_entry=entry,
        device_id=d11.id,
        suggested_object_id="kong_diao_1_1",
    )

    hub = ZhongHongHub(hass, entry)
    hub.migrate_default_entity_ids()
    assert ent_reg.async_get("climate.ac_0_0") is not None
    assert ent_reg.async_get("climate.kong_diao_0_0") is None
    assert ent_reg.async_get("sensor.ac_0_0_fault_code") is not None
    assert dev_reg.async_get(d00.id).name == "AC 0-0"
    assert hub.unit_display_name(0, 0) == "AC 0-0"

    capture = bytes.fromhex(
        "aa550e10001325240eaff2f44c59c32000f50000000000000000"
        "0150020400000100010100020100030161"
        "0150ff04"
        "0000001a010212000000"
        "0001001901020f000000"
        "0002001a040211000000"
        "0003001a010212000000"
        "14"
        "015001010101021a01021200000086"
    )
    for frame in P.FrameReader(None).feed(capture):
        hub._on_frame(frame)

    # Ignore phantom ST_ONE frames with scratch bytes (0x00/0x01) absent from ST_BUS
    for phantom in (
        FakeUnit(1, 2, on=0, target=26, mode=P.MODE_COOL, fan=0x02, room=18),
        FakeUnit(2, 1, on=1, target=26, mode=P.MODE_COOL, fan=0x02, room=18),
    ):
        for frame in P.FrameReader(1).feed(status_frame(1, P.ST_ONE, [phantom])):
            hub._on_frame(frame)

    # Evict pre-bus ST_ALL units absent from authoritative ST_BUS
    hub._bus_known = False
    hub._on_frame(
        P.FrameReader(1).feed(
            status_frame(
                1,
                P.ST_ALL,
                [FakeUnit(3, 8, on=0, target=26, mode=P.MODE_COOL, fan=0x02, room=18)],
            )
        )[0]
    )
    assert (3, 8) in hub.units
    hub._on_frame(P.FrameReader(1).feed(capture)[0])

    assert sorted(hub.units) == [(0, 0), (0, 1), (0, 2), (0, 3)]
    assert (1, 1) not in hub.units
    assert (1, 2) not in hub.units
    assert (2, 1) not in hub.units
    assert (3, 8) not in hub.units
    assert dev_reg.async_get(d11.id) is None
    assert ent_reg.async_get("climate.kong_diao_1_1") is None
    assert ent_reg.async_get("climate.ac_1_1") is None
    assert (hub.units[(0, 0)].on, hub.units[(0, 0)].target_temp, hub.units[(0, 0)].room_temp) == (
        False,
        26,
        18.0,
    )
    assert (hub.units[(0, 1)].target_temp, hub.units[(0, 1)].room_temp) == (25, 15.0)
    assert (hub.units[(0, 2)].mode, hub.units[(0, 2)].room_temp) == (P.MODE_FAN_ONLY, 17.0)
    assert (hub.units[(0, 3)].target_temp, hub.units[(0, 3)].room_temp) == (26, 18.0)


async def test_tcp_write_readback_without_gateway_push(hass) -> None:
    fake = await FakeTcpGateway(
        [FakeUnit(0, 0, on=0, target=26, mode=P.MODE_COOL, fan=0x02, room=22)],
        gw=1,
        strict_gw=True,
    ).start()
    fake.push_on_write = False

    entry = _make_entry("ZhongHong Readback", transport=TRANSPORT_TCP, port=fake.port)
    hub = ZhongHongHub(hass, entry, confirm_window=0.5, readback_delays=(0.04, 0.12))
    hub.cfg.ack_timeout = 0.25
    await hub.async_start(initial_wait=1.0)
    try:
        await wait_until(lambda: hub.connected and hub.units[(0, 0)].has_status)
        before_q1 = len(fake.requests(P.FN_STATUS, P.ST_ONE))
        await hub.async_write_unit(0, 0, on=True, target_temp=23)
        await wait_until(lambda: not hub.units[(0, 0)].pending)
        assert len(fake.requests(P.FN_STATUS, P.ST_ONE)) > before_q1
        assert hub.units[(0, 0)].on is True
        assert hub.units[(0, 0)].target_temp == 23
    finally:
        await hub.async_stop()
        await fake.stop()


async def test_tcp_periodic_sync_not_starved_by_heartbeats(hass) -> None:
    fake = await FakeTcpGateway(
        [FakeUnit(0, 0, on=1, target=24, mode=P.MODE_COOL, fan=0x02, room=24)],
        gw=1,
        strict_gw=True,
    ).start()

    entry = _make_entry("ZhongHong Sync", transport=TRANSPORT_TCP, port=fake.port)
    hub = ZhongHongHub(hass, entry)
    hub.cfg.probe_interval = 0.08
    await hub.async_start(initial_wait=1.0)

    async def _hb_pump() -> None:
        while True:
            await fake.push(P.HEARTBEAT_BYTES)
            await asyncio.sleep(0.02)

    hb_task = asyncio.create_task(_hb_pump())
    try:
        await wait_until(lambda: hub.connected and hub.units[(0, 0)].room_temp == 24.0)
        fake.units[(0, 0)].room = 21
        await wait_until(lambda: hub.units[(0, 0)].room_temp == 21.0, timeout=1.5)
    finally:
        hb_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await hb_task
        await hub.async_stop()
        await fake.stop()


async def test_tcp_pre_bus_unsolicited_st_one_waits_for_bus_and_st_all(hass) -> None:
    fake = await FakeTcpGateway(
        [FakeUnit(0, 0, on=1, target=25, mode=P.MODE_COOL, fan=0x02, room=24)],
        gw=1,
        strict_gw=True,
    ).start()
    fake.answer_bus = False
    fake.answer_queries = False

    entry = _make_entry(
        "ZhongHong PreBus", transport=TRANSPORT_TCP, port=fake.port, gateway_addr=1
    )
    hub = ZhongHongHub(hass, entry)
    hub.cfg.connect_timeout = 1.0
    hub.cfg.probe_interval = 0.08
    await hub.async_start(initial_wait=0.05)
    try:
        await wait_until(lambda: fake.live == 1)
        # Unsolicited ST_ONE before ST_BUS neither unblocks handshake nor creates a unit
        await fake.push(
            status_frame(
                1,
                P.ST_ONE,
                [FakeUnit(4, 4, on=0, target=26, mode=P.MODE_COOL, fan=0x02, room=18)],
            )
        )
        await asyncio.sleep(0.05)
        assert (4, 4) not in hub.units
        assert not hub.initial_sync.is_set()

        fake.answer_bus = True
        fake.answer_queries = True
        await wait_until(lambda: hub.initial_sync.is_set() and sorted(hub.units) == [(0, 0)])
        assert (4, 4) not in hub.units
        assert hub.units[(0, 0)].room_temp == 24.0
    finally:
        await hub.async_stop()
        await fake.stop()


async def test_gateway_agnostic_5byte_ack_and_0ms_tcp_handshake_eof() -> None:
    # TCP gateway stamps gw=1 in control echoes even when client addresses gw=0
    fake_tcp = await FakeTcpGateway(
        [FakeUnit(1, 1, on=1, target=25)], gw=1, strict_gw=False
    ).start()
    tcp_ack = ZhongHongTcpClient(
        GatewayConfig(
            host="127.0.0.1",
            transport=TRANSPORT_TCP,
            port=fake_tcp.port,
            gateway_addr=0,
            ack_timeout=0.5,
        ),
        on_frame=_noop_frame,
    )
    await tcp_ack.start()
    try:
        await wait_until(lambda: tcp_ack.connected and len(fake_tcp.requests(P.FN_STATUS)) >= 1)
        tcp_ack.active_gateway = 0
        rtt = await tcp_ack.send_command(P.FN_TARGET, 23, 1, 1)
        assert rtt >= 0.0
        assert fake_tcp.units[(1, 1)].target == 23
    finally:
        await tcp_ack.stop()
        await fake_tcp.stop()

    # Immediate TCP EOF after query_bus aborts handshake in <0.2s rather than connect_timeout
    closed_calls = 0

    async def _close_immediately(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        nonlocal closed_calls
        closed_calls += 1
        with contextlib.suppress(Exception):
            await reader.read(7)
        writer.close()

    server = await asyncio.start_server(_close_immediately, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    errors: list[str] = []
    tcp = ZhongHongTcpClient(
        GatewayConfig(
            host="127.0.0.1",
            transport=TRANSPORT_TCP,
            port=port,
            connect_timeout=5.0,
            backoff_min=0.05,
        ),
        on_frame=_noop_frame,
        on_state=lambda conn, err: errors.append(err) if not conn and err else None,
    )
    await tcp.start()
    try:
        t0 = time.monotonic()
        await wait_until(lambda: closed_calls >= 1 and len(errors) >= 1, timeout=0.6)
        assert time.monotonic() - t0 < 0.35
    finally:
        await tcp.stop()
        server.close()
        await server.wait_closed()


async def test_shared_device_info_slotted_unsubs_and_mapping_proxy(hass) -> None:
    entry = _make_entry("ZhongHong Shared", unit_names="1-1=客厅空调")
    hub = ZhongHongHub(hass, entry)
    clim = ZhongHongClimateEntity(hub, 1, 1)
    fault = ZhongHongFaultSensor(hub, 1, 1)

    assert clim.device_info is fault.device_info
    assert isinstance(clim.extra_state_attributes, MappingProxyType)
    assert isinstance(fault.extra_state_attributes, MappingProxyType)
    with pytest.raises(TypeError):
        clim.extra_state_attributes["fault_code"] = 99  # type: ignore[index]
    with pytest.raises(TypeError):
        fault.extra_state_attributes["fault_code"] = 99  # type: ignore[index]

    unit_calls = 0
    state_calls = 0

    def _u(_addr: tuple[int, int]) -> None:
        nonlocal unit_calls
        unit_calls += 1

    def _s() -> None:
        nonlocal state_calls
        state_calls += 1

    unsub_u = hub.async_add_unit_listener(_u)
    unsub_s = hub.async_add_state_listener((1, 1), _s)
    assert hasattr(unsub_u, "__slots__") and not hasattr(unsub_u, "__dict__")
    assert hasattr(unsub_s, "__slots__") and not hasattr(unsub_s, "__dict__")

    hub._notify_new_unit((1, 1))
    hub._notify_state((1, 1))
    assert unit_calls == 1 and state_calls == 1

    # Idempotent unsubscribe
    unsub_u()
    unsub_u()
    unsub_s()
    unsub_s()
    hub._notify_new_unit((1, 1))
    hub._notify_state((1, 1))
    assert unit_calls == 1 and state_calls == 1
    assert (1, 1) not in hub._state_listeners


class _DummyDatagramTr:
    def __init__(self, closing: bool = False) -> None:
        self.sent: list[bytes] = []
        self.closed = False
        self._closing = closing

    def sendto(self, data: bytes) -> None:
        self.sent.append(data)

    def is_closing(self) -> bool:
        return self._closing

    def close(self) -> None:
        self.closed = True


async def test_client_primitives_acks_and_gateway_session_paths() -> None:
    assert client_mod._resolve_port(TRANSPORT_UDP, 0) == 43708
    assert client_mod._resolve_port(TRANSPORT_TCP, 0) == 9999
    assert client_mod._udp_candidates(2) == (2, 0, 1)

    loop = asyncio.get_running_loop()
    f_pending: asyncio.Future[None] = loop.create_future()
    client_mod._settle_future(f_pending)
    assert f_pending.cancelled()

    f_err: asyncio.Future[None] = loop.create_future()
    f_err.set_exception(OSError("done"))
    client_mod._settle_future(f_err)

    t_cancel = loop.create_task(asyncio.sleep(10))
    t_cancel.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await t_cancel
    assert isinstance(client_mod._propagate_task_error(t_cancel, "cx"), ConnectionError)
    t_ok = loop.create_task(asyncio.sleep(0))
    await t_ok
    assert isinstance(client_mod._propagate_task_error(t_ok, "ok"), ConnectionError)

    bo = client_mod.Backoff(1.0, 4.0, spread=0.0)
    assert bo._next_delay() == 1.0
    assert bo.after_session(0.1) == 2.0 and bo.attempt == 2
    assert bo.after_session(4.0) == 1.0 and bo.attempt == 0

    client_mod.configure_tcp_socket(SimpleNamespace(get_extra_info=lambda _: None))

    f_done: asyncio.Future[int] = loop.create_future()
    f_done.set_result(42)
    assert await client_mod.finish_cleanup(f_done) == 42

    t_wait = loop.create_task(client_mod.finish_cleanup(asyncio.sleep(10), grace=0.001))
    await asyncio.sleep(0)
    t_wait.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_wait

    # Stale UDP protocol transport filtering
    events: list[Any] = []
    tr1 = _DummyDatagramTr()
    owner = SimpleNamespace(
        _transport=None,
        _on_datagram=lambda d: events.append(("d", d)),
        _on_udp_error=lambda e: events.append(("e", type(e).__name__)),
    )
    proto = client_mod._UdpProtocol(owner)
    proto.connection_made(tr1)  # type: ignore[arg-type]
    owner._transport = object()
    proto.datagram_received(b"a", ("127.0.0.1", 1))
    proto.error_received(OSError("stale"))
    proto.connection_lost(None)
    assert events == []

    owner._transport = tr1
    proto.datagram_received(b"b", ("127.0.0.1", 1))
    proto.error_received(OSError("boom"))
    proto.connection_lost(RuntimeError("lost"))
    proto.connection_lost(None)
    assert events == [("d", b"b"), ("e", "OSError"), ("e", "RuntimeError"), ("e", "ConnectionResetError")]

    # ACK helpers
    acks: dict[bytes, deque[asyncio.Future[None]]] = {}
    client_mod._pop_ack(acks, b"none")
    c_fut = loop.create_future()
    c_fut.cancel()
    ok_fut = loop.create_future()
    acks[b"k"] = deque([c_fut, ok_fut])
    client_mod._pop_ack(acks, b"k")
    assert ok_fut.done() and b"k" not in acks

    bad_discard = loop.create_future()
    acks[b"d"] = deque([bad_discard])
    client_mod._discard_ack(acks, b"missing", bad_discard)
    client_mod._discard_ack(acks, b"d", loop.create_future())
    client_mod._discard_ack(acks, b"d", bad_discard)
    assert b"d" not in acks

    p1 = loop.create_future()
    p2 = loop.create_future()
    p2.set_result(None)
    acks[b"f"] = deque([p1, p2])
    client_mod._fail_all_acks(acks, "down")
    assert p1.done() and isinstance(p1.exception(), ConnectionError) and not acks

    # Base _GatewaySession hooks, lifecycle, and send_command guards
    base = client_mod._GatewaySession(
        GatewayConfig(host="127.0.0.1", ack_timeout=0.005, min_command_gap=0.002),
        initial_gateway=0,
        on_frame=_noop_frame,
        on_state=lambda _c, _e: (_ for _ in ()).throw(RuntimeError("state")),
    )
    assert base._dropped_bytes == 0
    with pytest.raises(NotImplementedError):
        base._is_link_ready()
    for coro in (base._send_frame(b"x"), base._session(), base._close_with("x")):
        with pytest.raises(NotImplementedError):
            await coro

    now_v = 10.0

    class _StubSess(client_mod._GatewaySession):
        def __init__(self) -> None:
            super().__init__(
                GatewayConfig(host="127.0.0.1", ack_timeout=0.005, min_command_gap=0.002),
                initial_gateway=0,
                on_frame=lambda _f: (_ for _ in ()).throw(RuntimeError("frame")),
                on_state=lambda _c, _e: (_ for _ in ()).throw(RuntimeError("state")),
                clock=lambda: now_v,
            )
            self.ready = True
            self.sent: list[bytes] = []

        def _is_link_ready(self) -> bool:
            return self.ready

        async def _send_frame(self, data: bytes) -> float:
            self.sent.append(data)
            return now_v

        async def _close_with(self, msg: str) -> None:
            self.connected = False

        async def _session(self) -> None:
            raise ValueError()

    sess = _StubSess()
    assert not sess.running
    sess._task = loop.create_task(asyncio.sleep(0))
    await sess._task
    await sess.start()  # starts task after done task
    await sess.start()  # duplicate start is a no-op
    sess._stopped = True
    await sess.stop()
    assert not sess.running

    sess.connected = False
    with pytest.raises(ConnectionError):
        await sess.send_command(P.FN_POWER, 1, 1, 1)

    sess.connected = True
    sess.ready = True
    sess._last_cmd_ts = now_v

    async def _flip_ready() -> None:
        await asyncio.sleep(0)
        sess.ready = False

    flip_t = loop.create_task(_flip_ready())
    with pytest.raises(ConnectionError):
        await sess.send_command(P.FN_POWER, 1, 1, 1)
    await flip_t

    sess.ready = True
    sess._last_cmd_ts = None
    with pytest.raises(TimeoutError):
        await sess.send_command(P.FN_POWER, 1, 1, 1)

    long_ctl = P.build(1, P.FN_POWER, 1, 2, b"\x01\x01\x01\x02")
    sess._emit_frames(P.FrameReader(1).feed(long_ctl))
    assert sess.frames == 1


async def test_udp_client_edge_branches_waiters_and_poll30() -> None:
    rtts: list[float] = []
    now_v = 100.0
    tr = _DummyDatagramTr()

    udp = ZhongHongUdpClient(
        GatewayConfig(host="127.0.0.1", transport=TRANSPORT_UDP, poll_interval=0.0, connect_timeout=0.1),
        on_frame=_noop_frame,
        on_state=lambda _c, _e: None,
        on_rtt=rtts.append,
        clock=lambda: now_v,
    )
    with pytest.raises(ConnectionError):
        await udp.query_all()
    udp._transport = _DummyDatagramTr(closing=True)  # type: ignore[assignment]
    with pytest.raises(ConnectionError):
        await udp.query_all()
    udp._transport = None

    # Stopped during create_endpoint
    async def _create_and_stop(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        udp._stopped = True
        return tr, client_mod._UdpProtocol(udp)

    udp._create_endpoint = _create_and_stop
    with pytest.raises(ConnectionError):
        await udp._session()
    assert tr.closed is True

    # Waiter guards & error propagation
    udp._stopped = False
    loop = asyncio.get_running_loop()
    f_rx = loop.create_future()
    f_sl = loop.create_future()
    f_sl.set_result(None)
    udp._rx_waiter = f_rx
    udp._sleep_waiter = f_sl
    udp._on_udp_error(OSError("first"))
    udp._on_udp_error(RuntimeError("second"))
    with contextlib.suppress(OSError):
        await f_rx
    assert isinstance(udp._udp_error, OSError)
    for coro in (udp._wait_rx(0.05), udp._sleep(0.05)):
        with pytest.raises(OSError):
            await coro

    udp._udp_error = None
    udp._got_frame_flag = True
    await udp._wait_rx(0.05, handshake=True)

    loop.call_soon(udp._clear_waiters)
    with pytest.raises(asyncio.CancelledError):
        await udp._await_waiter("_rx_waiter", 0.01)

    # Datagram dedup, raising on_frame, dropped bytes, and initial RTT
    pkt = status_frame(0, P.ST_ALL, [FakeUnit(1, 1)])
    udp._on_datagram(b"\xff\xfe")
    assert udp.dropped_bytes == 2 and udp.frames == 0

    udp._probe_sent_at = None
    udp._on_datagram(pkt)
    assert udp.connected is True and rtts == []

    udp.connected = False
    udp._probe_sent_at = 99.995
    udp._on_datagram(pkt)
    assert rtts == [pytest.approx(5.0)]

    # Dedup hit & error suppression
    frames_before = udp.frames
    udp._on_datagram(pkt)
    assert udp.frames == frames_before + 1
    udp._on_frame = lambda _f: (_ for _ in ()).throw(RuntimeError("cb"))  # type: ignore[assignment]
    udp._on_datagram(pkt)

    # Poll 30 query_bus and clean exit
    poll_count = 0

    class _PollTr(_DummyDatagramTr):
        def sendto(self, data: bytes) -> None:
            nonlocal poll_count
            super().sendto(data)
            if data == P.query_all(0):
                poll_count += 1
                loop.call_soon(udp2._on_datagram, pkt)
            elif data == P.query_bus(0):
                loop.call_soon(udp2._on_datagram, pkt)
                if poll_count >= 30:
                    udp2._stopped = True

    udp2 = ZhongHongUdpClient(
        GatewayConfig(host="127.0.0.1", transport=TRANSPORT_UDP, poll_interval=0.0, connect_timeout=0.5),
        on_frame=_noop_frame,
        on_state=lambda _c, _e: None,
        clock=lambda: 10.0,
    )
    poll_tr = _PollTr()

    async def _create_poll_ep(*_a: Any, **_k: Any) -> tuple[Any, Any]:
        return poll_tr, client_mod._UdpProtocol(udp2)

    udp2._stopped = False
    udp2._create_endpoint = _create_poll_ep
    async with asyncio.timeout(1.0):
        await udp2._session()
    assert poll_count >= 30 and any(p == P.query_bus(0) for p in poll_tr.sent)


async def test_tcp_client_and_probe_edge_cases(monkeypatch) -> None:
    now_v = 10.0
    tcp = ZhongHongTcpClient(
        GatewayConfig(
            host="127.0.0.1",
            transport=TRANSPORT_TCP,
            port=9999,
            min_command_gap=0.002,
            stall_timeout=0.002,
            probe_interval=0.0,
            probe_timeout=0.002,
            max_probe_failures=2,
        ),
        on_frame=_noop_frame,
        on_state=lambda _c, _e: None,
        clock=lambda: now_v,
    )
    with pytest.raises(ConnectionError):
        await tcp._send_frame(b"x")

    class _FakeWriter:
        def __init__(self, *, close_on_sleep: bool = False, fail_drain: bool = False) -> None:
            self.closed = False
            self.close_on_sleep = close_on_sleep
            self.fail_drain = fail_drain

        def is_closing(self) -> bool:
            return self.closed

        def get_extra_info(self, _k: str) -> None:
            return None

        def write(self, _d: bytes) -> None:
            if self.fail_drain:
                return

        async def drain(self) -> None:
            if self.fail_drain:
                raise OSError("drain")

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return

    w_close = _FakeWriter()
    tcp._writer = w_close  # type: ignore[assignment]
    tcp._last_tx_ts = now_v
    asyncio.get_running_loop().call_soon(setattr, w_close, "closed", True)
    with pytest.raises(ConnectionError):
        await tcp._send_frame(b"x")

    w_err = _FakeWriter(fail_drain=True)
    tcp._writer = w_err  # type: ignore[assignment]
    tcp._last_tx_ts = None
    with pytest.raises(OSError):
        await tcp._send_frame(b"x")
    assert w_err.closed is True

    # _wait_handshake noop branches
    ev = asyncio.Event()
    ev.set()
    t_done = asyncio.create_task(asyncio.sleep(0))
    await t_done
    await tcp._wait_handshake(ev, t_done, 0.0)

    # _session stopped right after open_connection
    w_stop = _FakeWriter()
    async def _open_and_stop(*_a: Any, **_k: Any) -> tuple[Any, Any]:
        tcp._stopped = True
        return asyncio.StreamReader(), w_stop

    tcp._open = _open_and_stop  # type: ignore[assignment]
    with pytest.raises(ConnectionError):
        await tcp._session()
    assert w_stop.closed is True

    # _read_loop stall resync branch
    tcp._stopped = False
    class _StallReader:
        def __init__(self) -> None:
            self.calls = 0

        async def read(self, _n: int) -> bytes:
            self.calls += 1
            if self.calls == 1:
                return b"\x01\x50\xff"
            if self.calls == 2:
                await asyncio.sleep(0.02)
            return b""

    with pytest.raises(ConnectionResetError):
        await tcp._read_loop(_StallReader())  # type: ignore[arg-type]

    # _probe_loop cmd_idle < 0.35 & max_probe_failures timeout (advance fake clock on sleep)
    tcp._writer = _FakeWriter()  # type: ignore[assignment]
    tcp._last_sync_at = 0.0
    tcp._last_cmd_ts = now_v
    orig_sleep = asyncio.sleep

    async def _advancing_sleep(delay: float) -> None:
        nonlocal now_v
        now_v += max(delay, 0.01)
        await orig_sleep(0)

    with monkeypatch.context() as mp:
        mp.setattr(client_mod.asyncio, "sleep", _advancing_sleep)
        async with asyncio.timeout(1.0):
            with pytest.raises(TimeoutError):
                await tcp._probe_loop()

    # _probe_udp_once UID + error, and silent timeout
    uid_bytes = bytes.fromhex("a1b2c3d4e5f60718293a4b5c6d7e8f90")
    loop = asyncio.get_running_loop()

    async def _ep_uid_then_err(proto_fn, **_kw):
        p = proto_fn()
        loop.call_soon(p.datagram_received, uid_bytes, ("127.0.0.1", 43708))
        loop.call_soon(p.error_received, OSError("icmp"))
        return _DummyDatagramTr(), p

    monkeypatch.setattr(loop, "create_datagram_endpoint", _ep_uid_then_err)
    gw_u, uid_u, cnt_u, _ = await client_mod._probe_udp_once("127.0.0.1", 43708, 0, 0.2)
    assert gw_u == 0 and uid_u == uid_bytes.hex().upper() and cnt_u == 0

    async def _ep_silent(proto_fn, **_kw):
        p = proto_fn()
        return _DummyDatagramTr(), p

    monkeypatch.setattr(loop, "create_datagram_endpoint", _ep_silent)
    with pytest.raises(client_mod.CannotConnectError):
        await client_mod._probe_udp_once("127.0.0.1", 43708, 0, 0.01)

    # _probe_tcp_once empty status frame, heartbeat, drain OSError, and garbage timeout
    empty_status = P.build(1, P.FN_STATUS, P.ST_ALL, 0, b"")
    for payload in (empty_status, b"\x12\x34\xff\xff"):
        r = asyncio.StreamReader()
        r.feed_data(payload)
        r.feed_eof()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(r, _FakeWriter())))
        res = await client_mod._probe_tcp_once("127.0.0.1", 9999, 1, 0.3)
        assert res[0] == 1 and res[2] == 0

    r_bad = asyncio.StreamReader()
    r_bad.feed_data(b"not-a-valid-frame" * 40)
    monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(r_bad, _FakeWriter(fail_drain=True))))
    with pytest.raises(client_mod.CannotConnectError):
        await client_mod._probe_tcp_once("127.0.0.1", 9999, 1, 0.02)

    # async_probe_gateway bounds & dual failure (port=0 remains valid)
    for bad_kw in ({"port": -1}, {"port": 65536}, {"gateway_addr": 256}):
        with pytest.raises(client_mod.CannotConnectError):
            await async_probe_gateway("127.0.0.1", **bad_kw)

    monkeypatch.setattr(client_mod, "_probe_udp_once", AsyncMock(side_effect=OSError("u")))
    monkeypatch.setattr(client_mod, "_probe_tcp_once", AsyncMock(side_effect=OSError("t")))
    with pytest.raises(client_mod.CannotConnectError):
        await async_probe_gateway("127.0.0.1", port=0, timeout=0.05)


async def test_hub_lifecycle_frames_and_write_edge_branches(hass, monkeypatch) -> None:
    now_v = 100.0
    async def _fake_send(_fn, _val, _out, _ind):
        return 2.5

    dummy_client = SimpleNamespace(
        connected=True,
        active_gateway=0,
        gateway_uid="",
        start=AsyncMock(),
        stop=AsyncMock(),
        send_command=AsyncMock(side_effect=_fake_send),
        query_unit=AsyncMock(side_effect=[None, TimeoutError()]),
        query_all=AsyncMock(side_effect=[TimeoutError(), None]),
        query_bus=AsyncMock(side_effect=TimeoutError()),
        query_faults=AsyncMock(side_effect=TimeoutError()),
        stats=dict,
    )
    entry = _make_entry(transport="invalid_proto", unit_names="not_a_mapping")
    hub = ZhongHongHub(
        hass,
        entry,
        clock=lambda: now_v,
        client_override=dummy_client,  # type: ignore[arg-type]
        readback_delays=(),
    )
    assert hub.cfg.transport == TRANSPORT_UDP and hub.unit_names == {}
    assert hub.client is dummy_client

    # Unit creation, effective_swing, listener error isolation & unsub
    unit, created1 = hub._ensure_unit(1, 1)
    unit2, created2 = hub._ensure_unit(1, 1)
    assert created1 is True and created2 is False and unit is unit2
    unit.pending[P.FN_SWING] = (0x0F, 999.0)
    assert unit.effective_swing == 0x0F
    unit.pending.clear()

    good_calls = 0
    hub.async_add_unit_listener(lambda _a: (_ for _ in ()).throw(RuntimeError("u")))
    hub.async_add_unit_listener(lambda _a: None)
    unsub_bad = hub.async_add_state_listener((1, 1), lambda: (_ for _ in ()).throw(RuntimeError("s")))
    unsub_good = hub.async_add_state_listener((1, 1), lambda: nonlocal_inc())

    def nonlocal_inc() -> None:
        nonlocal good_calls
        good_calls += 1

    hub._notify_new_unit((1, 1))
    hub._notify_state((1, 1))
    unsub_bad()
    assert good_calls == 1 and len(hub._state_listeners[(1, 1)]) == 1
    unsub_good()

    # Background task factory & _stopped guards
    bg_called: list[str] = []
    monkeypatch.setattr(
        hass,
        "async_create_background_task",
        lambda coro, name, **_kw: (bg_called.append(name), asyncio.get_running_loop().create_task(coro))[1],
        raising=False,
    )
    t_bg = hub._spawn_tracked_task(lambda: asyncio.sleep(0), "t_bg")
    assert t_bg is not None and bg_called == ["t_bg"]
    await t_bg
    hub._stopped = True
    assert hub._spawn_tracked_task(lambda: asyncio.sleep(0), "t_stop") is None
    hub._stopped = False

    # async_start with initial_wait=0 and CancelledError cleanup
    await hub.async_start(initial_wait=0)
    rb_task = asyncio.create_task(asyncio.sleep(10))
    hub._readback_tasks[(1, 1)] = rb_task
    monkeypatch.setattr(hub.initial_sync, "wait", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await hub.async_start(initial_wait=1.0)
    await asyncio.sleep(0)
    assert dummy_client.stop.await_count >= 1 and rb_task.cancelled()

    # Registry migration & orphan pruning edge branches
    hub._stopped = False
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    dev_reg.async_get_or_create(config_entry_id=entry.entry_id, identifiers={("other", "x")}, name="Foreign")
    d_user = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{entry.entry_id}_0_0")}, name="空调 0-0"
    )
    dev_reg.async_update_device(d_user.id, name_by_user="Mine")
    dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{entry.entry_id}_0_1")}, name="空调 0-1"
    )
    hub.unit_names[(0, 1)] = "Room"
    ent_reg.async_get_or_create("climate", DOMAIN, f"{entry.entry_id}_0_2", suggested_object_id="kong_diao_0_2", config_entry_id=entry.entry_id)
    ent_reg.async_get_or_create("climate", DOMAIN, f"{entry.entry_id}_0_2_dup", suggested_object_id="ac_0_2", config_entry_id=entry.entry_id)
    ent_reg.async_get_or_create("switch", DOMAIN, f"{entry.entry_id}_0_3", suggested_object_id="kong_diao_0_3", config_entry_id=entry.entry_id)
    ent_reg.async_get_or_create("climate", DOMAIN, "foreign_uid", suggested_object_id="foreign_x", config_entry_id=entry.entry_id)
    ent_reg.async_get_or_create("climate", DOMAIN, f"{entry.entry_id}_9_9", suggested_object_id="orphan_9_9", config_entry_id=entry.entry_id)
    hub.migrate_default_entity_ids()
    hub._prune_orphan_registry_devices({(0, 0), (0, 2)})
    assert ent_reg.async_get("climate.orphan_9_9") is None

    # Readback full loop, bus/fault cooldowns & error suppression
    hub._readback_delays = (0.001, 0.002)
    monkeypatch.setattr(hub_mod.asyncio, "sleep", AsyncMock())
    unit.pending[P.FN_TARGET] = (24, 999.0)
    await hub._async_readback_unit((1, 1))
    assert (1, 1) not in hub._readback_tasks
    unit.pending.clear()

    dummy_client.connected = False
    hub._schedule_fault_query()
    dummy_client.connected = True
    hub._schedule_fault_query()
    hub._schedule_fault_query()
    await hub._async_query_bus()
    await hub._async_query_faults()

    # Frame handling edge branches: gw change on cached ST_ALL, invalid ST_BUS, pending discovery fault, offline 0xFF
    gw_notifies = 0
    hub.async_add_state_listener(None, lambda: _inc_gw())

    def _inc_gw() -> None:
        nonlocal gw_notifies
        gw_notifies += 1

    st_all = status_frame(0, P.ST_ALL, [FakeUnit(1, 1, on=1, target=25, room=26)])
    f_all = P.decode_datagram(st_all, 0)[0][0]
    hub._on_frame(f_all)
    hub._bus_known = False
    dummy_client.active_gateway = 1
    hub._on_frame(f_all)
    assert gw_notifies >= 1

    for bad_bus in (b"\x01\x01", bytes((1, 1, 0x03)), b""):
        hub._on_frame(P.Frame(0, P.FN_STATUS, P.ST_BUS, 1, bad_bus, b""))
    assert hub._bus_known is False

    # ST_ONE with error -> pending_discovery -> ST_BUS brings unit online with deferred fault query
    st_one_err = status_frame(0, P.ST_ONE, [FakeUnit(2, 1, on=1, target=25, room=26, error=5)])
    hub._on_frame(P.decode_datagram(st_one_err, 0)[0][0])
    assert (2, 1) in hub._pending_discovery
    hub._on_frame(P.Frame(0, P.FN_STATUS, P.ST_BUS, 2, bytes((2, 1, P.ONLINE_OK, 0, 0, P.ONLINE_OFF)), b""))
    assert (2, 1) in hub.units and hub.units[(2, 1)].error_code == 5

    # 0xFF offline slot updates idle unit and leaves pending unit online
    hub._ensure_unit(1, 1)
    unit_pend, _ = hub._ensure_unit(1, 2)
    unit_pend.online = True
    unit_pend.pending[P.FN_POWER] = (1, 999.0)
    off_payload = bytes((1, 1, 0xFF, 25, 1, 0, 26, 0, 0, 0)) + bytes((1, 2, 0xFF, 25, 1, 0, 26, 0, 0, 0))
    hub._on_frame(P.Frame(0, P.FN_STATUS, P.ST_SOME, 2, off_payload, b""))
    assert hub.units[(1, 1)].online is False and unit_pend.online is True

    # Invalid slot skipped during pre-bus multi-create ST_ALL
    hub._bus_known = False
    hub.units.clear()
    inv_plus_valid = (
        bytes((3, 1, 0x00, 0xFF, 1, 0, 26, 0, 0, 0))
        + bytes((3, 2, 0x01, 24, 1, 0, 26, 0, 0, 0))
        + bytes((3, 3, 0x01, 25, 1, 0, 26, 0, 0, 0))
    )
    hub._on_frame(P.Frame(0, P.FN_STATUS, P.ST_ALL, 3, inv_plus_valid, b""))
    assert (3, 1) not in hub.units and (3, 2) in hub.units and (3, 3) in hub.units

    # Expiry, _on_rtt error clear, and write validation/rollback/CancelledError
    u32 = hub.units[(3, 2)]
    u32.pending = {P.FN_TARGET: (20, 105.0), P.FN_FAN: (0x01, 110.0), P.FN_SWING: (0x0F, 120.0)}
    hub._expire_pending(u32)  # now_v=100.0 -> expired_any False
    now_v = 106.0
    hub._expire_pending(u32)  # removes FN_TARGET only
    assert P.FN_TARGET not in u32.pending and P.FN_FAN in u32.pending
    now_v = 125.0
    hub._expire_pending(u32)
    assert not u32.pending

    hub.last_error = "stale"
    hub._on_rtt(2.5)
    assert hub.last_error == ""

    with pytest.raises(HomeAssistantError):
        await hub.async_write_unit(9, 9, on=True)
    with pytest.raises(HomeAssistantError):
        await hub.async_write_unit(3, 2, mode=0x99)
    with pytest.raises(HomeAssistantError):
        await hub.async_write_unit(3, 2, fan=0x99)
    with pytest.raises(HomeAssistantError):
        await hub.async_write_unit(3, 2, swing=256)
    await hub.async_write_unit(3, 2)  # no-op

    dummy_client.connected = False
    with pytest.raises(HomeAssistantError):
        await hub.async_write_unit(3, 2, on=True)
    hub._mark_all_offline()  # early return if already offline

    dummy_client.connected = True
    async def _fail_second(fn: int, *_a: Any) -> float:
        if fn == P.FN_TARGET:
            # Overwrite pending token to test mismatch preservation during rollback
            u32.pending[P.FN_TARGET] = (28, 999.0)
            raise OSError("io")
        return 1.0

    dummy_client.send_command = AsyncMock(side_effect=_fail_second)
    with pytest.raises(HomeAssistantError):
        await hub.async_write_unit(3, 2, on=True, target_temp=22, swing=0x0F)
    assert u32.pending[P.FN_TARGET] == (28, 999.0) and P.FN_SWING not in u32.pending

    u32.pending.clear()
    dummy_client.send_command = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await hub.async_write_unit(3, 2, on=True)
    assert not u32.pending


def test_hub_sync_fallbacks_without_running_loop(hass) -> None:
    entry = _make_entry("SyncFallback")
    hub = ZhongHongHub(hass, entry)
    unit, _ = hub._ensure_unit(1, 1)
    unit.online = True
    unit.pending[P.FN_TARGET] = (22, 10.0)
    hub._arm_pending_timer(unit)
    assert unit.expire_timer is None

    hub.client.connected = True
    hub._mark_all_offline()
    assert unit.online is True

    hub.client.connected = False
    hub._on_connection_state(False, "drop")
    assert unit.online is False and hub.last_error == "drop"
    hub._on_connection_state(False, "")

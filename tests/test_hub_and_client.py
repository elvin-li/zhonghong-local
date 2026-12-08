"""Loopback UDP (:43708) & TCP (:9999) client and hub integration tests."""
from __future__ import annotations

import asyncio
import contextlib
import time

import pytest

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
from custom_components.zhonghong_local.transport import (
    GatewayConfig,
    ZhongHongUdpClient,
    protocol as P,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError
from tests.fake_gateway import FakeTcpGateway, FakeUdpGateway, FakeUnit, status_frame


async def wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("Condition not satisfied before timeout")
        await asyncio.sleep(0.01)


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

    # Configure gateway_addr=1 against a strict gw=0 B17 fake to prove auto-adaptation
    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong VRF",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_UDP,
            CONF_PORT: fake.port,
            CONF_GATEWAY_ADDR: 1,
            CONF_UNIT_NAMES: "1-1=餐厅空调",
        },
    )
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
            for req, ts in zip(fake.received, fake.received_at)
            if len(req) == 7 and req[1] in P.CONTROL_FUNCTIONS
        ]
        assert len(cmd_times) == 4
        assert all(b - a >= 0.08 for a, b in zip(cmd_times, cmd_times[1:]))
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

    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong TCP",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_TCP,
            CONF_PORT: fake.port,
            CONF_GATEWAY_ADDR: 0,  # auto-detects gw=1 on TCP
        },
    )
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

        # Phantom ST_ONE frame not present in authoritative ST_BUS must never create a unit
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
        u25 = FakeUnit(2, 5, on=1, room=23)
        fake.units[(2, 5)] = u25
        await fake.push(status_frame(1, P.ST_ONE, [u25]))
        await wait_until(lambda: (2, 5) in discovered)
        assert hub.units[(2, 5)].room_temp == 23.0

        # Brief TCP drop within offline_grace does NOT mark unit offline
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
    from custom_components.zhonghong_local.transport.client import async_probe_gateway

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

    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong TCP gw=0",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_TCP,
            CONF_PORT: fake.port,
            CONF_GATEWAY_ADDR: configured_gw,
        },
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
    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong Temp",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_UDP,
            CONF_PORT: 43708,
            CONF_GATEWAY_ADDR: 0,
        },
    )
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

    # Initial fault sentinels (< -40 or > 100) must be skipped, leaving room_temp=None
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

    # Subsequent fault sentinels must not overwrite the last valid room_temp
    for sentinel in (0xD7, 0x80, 0x65, 0x7F):
        _push_room(sentinel)
        assert hub.units[(1, 1)].room_temp == 100.0


async def test_concurrent_identical_commands_and_nonblocking_probe(hass) -> None:
    fake = await FakeUdpGateway([FakeUnit(1, 1)], gw=0).start()
    cfg = GatewayConfig(
        host="127.0.0.1",
        transport=TRANSPORT_UDP,
        port=fake.port,
        gateway_addr=0,
        min_command_gap=0.15,
        ack_timeout=1.0,
    )
    client = ZhongHongUdpClient(cfg, on_frame=lambda _f: None)
    await client.start()
    try:
        await wait_until(lambda: client.connected)
        # Concurrent identical writes both resolve via FIFO ACK queue
        rtts = await asyncio.gather(
            client.send_command(P.FN_TARGET, 23, 1, 1),
            client.send_command(P.FN_TARGET, 23, 1, 1),
        )
        assert len(rtts) == 2 and all(r >= 0.0 for r in rtts)
        assert len(fake.requests(P.FN_TARGET)) == 2

        # Read queries must not block behind min_command_gap command pacing
        paced_write = asyncio.create_task(client.send_command(P.FN_TARGET, 24, 1, 1))
        t_q = time.monotonic()
        await client.query_unit(1, 1)
        await client.query_faults()
        assert time.monotonic() - t_q < 0.1
        await paced_write

        # Direct task cancel cleanly shuts down socket transport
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
    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong Cache",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_UDP,
            CONF_PORT: fake.port,
            CONF_GATEWAY_ADDR: 0,
        },
    )
    hub = ZhongHongHub(hass, entry)
    hub.cfg.poll_interval = 0.05
    await hub.async_start(initial_wait=1.0)
    try:
        await wait_until(lambda: (1, 2) in hub.units and hub.units[(1, 2)].fault_text == "P04")
        u1_calls = 0
        hub.async_add_state_listener((1, 1), lambda: nonlocal_inc())

        def nonlocal_inc() -> None:
            nonlocal u1_calls
            u1_calls += 1

        # Steady identical ST_ALL polls must short-circuit without firing unit listeners
        raw_all = status_frame(0, P.ST_ALL, [u1, u2])
        frame_all = P.decode_datagram(raw_all, 0)[0][0]
        hub._on_frame(frame_all)
        hub._on_frame(frame_all)
        assert u1_calls == 0

        # Missing unit in subsequent ST_BUS marks it offline
        from tests.fake_gateway import bus_frame

        hub._on_frame(P.decode_datagram(bus_frame(0, [u1]), 0)[0][0])
        assert hub.units[(1, 1)].online is True
        assert hub.units[(1, 2)].online is False
    finally:
        await hub.async_stop()
        await fake.stop()


async def test_haif_hi32_real_capture_ignores_offline_slot_and_prunes_orphans(hass) -> None:
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong HAIF",
        entry_id="haif_entry",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_TCP,
            CONF_PORT: 9999,
            CONF_GATEWAY_ADDR: 0,
        },
    )
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    # Pre-seed legacy default unit 0-0 + untouched kong_diao entity ID + phantom 1-1 device/entity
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

    # Subsequent phantom ST_ONE frames reusing valid-looking scratch bytes (0x00/0x01) must be ignored
    for phantom in (
        FakeUnit(1, 2, on=0, target=26, mode=P.MODE_COOL, fan=0x02, room=18),
        FakeUnit(2, 1, on=1, target=26, mode=P.MODE_COOL, fan=0x02, room=18),
    ):
        for frame in P.FrameReader(1).feed(status_frame(1, P.ST_ONE, [phantom])):
            hub._on_frame(frame)

    # Phantom units appearing in pre-bus ST_ALL must also be evicted when ST_BUS confirms absence
    hub._bus_known = False
    hub._on_frame(
        P.FrameReader(1).feed(
            status_frame(1, P.ST_ALL, [FakeUnit(3, 8, on=0, target=26, mode=P.MODE_COOL, fan=0x02, room=18)])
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

    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong Readback",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_TCP,
            CONF_PORT: fake.port,
            CONF_GATEWAY_ADDR: 0,
        },
    )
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

    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong Sync",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_TCP,
            CONF_PORT: fake.port,
            CONF_GATEWAY_ADDR: 0,
        },
    )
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

    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong PreBus",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_TCP,
            CONF_PORT: fake.port,
            CONF_GATEWAY_ADDR: 1,
        },
    )
    hub = ZhongHongHub(hass, entry)
    hub.cfg.connect_timeout = 1.0
    hub.cfg.probe_interval = 0.08
    await hub.async_start(initial_wait=0.05)
    try:
        await wait_until(lambda: fake.live == 1)
        # Unsolicited ST_ONE arriving before ST_BUS must not unblock handshake or spawn phantom unit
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
    from custom_components.zhonghong_local.transport import ZhongHongTcpClient

    # TCP gateway stamps gw=1 in control echoes even when client addressed gw=0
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
        on_frame=lambda _f: None,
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

    # Immediate TCP EOF after query_bus aborts handshake in <0.2s rather than 2.0s timeout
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
        on_frame=lambda _f: None,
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
    from types import MappingProxyType

    from custom_components.zhonghong_local.climate import ZhongHongClimateEntity
    from custom_components.zhonghong_local.sensor import ZhongHongFaultSensor

    entry = ConfigEntry(
        domain=DOMAIN,
        title="ZhongHong Shared",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TRANSPORT: TRANSPORT_UDP,
            CONF_PORT: 43708,
            CONF_UNIT_NAMES: "1-1=客厅空调",
        },
    )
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

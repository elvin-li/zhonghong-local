"""Loopback UDP (:43708) & TCP (:9999) client and hub integration tests."""
from __future__ import annotations

import asyncio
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

        # Unsolicited push discovers brand-new indoor unit 2-5
        await fake.push(status_frame(1, P.ST_ONE, [FakeUnit(2, 5, on=1, room=23)]))
        await wait_until(lambda: (2, 5) in discovered)
        assert hub.units[(2, 5)].room_temp == 23.0

        # Brief TCP drop within offline_grace does NOT mark unit offline
        await fake.drop()
        await wait_until(
            lambda: hub.client.sessions >= 2 and hub.connected, timeout=2.0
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

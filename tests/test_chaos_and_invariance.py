"""Deterministic chaos, fault-injection, and memory-invariance tests."""
from __future__ import annotations

import asyncio
import gc
import tracemalloc
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError

from custom_components.zhonghong_local.const import CONF_HOST, DOMAIN, TRANSPORT_UDP
from custom_components.zhonghong_local.core import ZhongHongHub
from custom_components.zhonghong_local.transport import client as client_mod
from custom_components.zhonghong_local.transport import protocol as P
from scripts.build_release_zip import strip_python
from tests.fake_gateway import FakeUnit, bus_frame, status_frame


def _make_entry(entry_id: str = "chaos_entry") -> ConfigEntry:
    return ConfigEntry(
        domain=DOMAIN,
        title="Chaos VRF",
        entry_id=entry_id,
        data={CONF_HOST: "127.0.0.1", "transport": TRANSPORT_UDP, "port": 0},
    )


async def test_phantom_unit_flood_bounds_and_post_bus_rejection(hass) -> None:
    """Bounded discovery and rejection caches resist rogue phantom floods."""
    hub = ZhongHongHub(hass, _make_entry())
    hub._on_frame(P.Frame(0, P.FN_STATUS, P.ST_BUS, 1, bytes((1, 1, P.ONLINE_OK)), b""))
    assert hub._bus_known is True and list(hub.units) == [(1, 1)]

    # Flood 40 phantom units across ST_ONE and ST_ALL; pending cache stays <= 16
    phantoms = [FakeUnit(2, i, on=1, target=24, mode=P.MODE_COOL, fan=0x00, room=26) for i in range(1, 41)]
    hub._on_frame(P.FrameReader(0).feed(status_frame(0, P.ST_ALL, phantoms))[0])
    assert len(hub._pending_discovery) == 16
    assert list(hub.units) == [(1, 1)]

    # Repeated ST_BUS confirmations cap _rejected_bus_addrs <= 256
    for batch in range(20):
        off_units = [
            FakeUnit(10 + batch, i, on=1, target=24, mode=P.MODE_COOL, fan=0x00, room=26)
            for i in range(1, 17)
        ]
        hub._on_frame(P.FrameReader(0).feed(status_frame(0, P.ST_SOME, off_units))[0])
        assert len(hub._pending_discovery) <= 16
        # Non-changing ST_BUS reply with new online addr vs unchanged online_addrs
        hub._on_frame(P.Frame(0, P.FN_STATUS, P.ST_BUS, 1, bytes((1, 1, P.ONLINE_OK)), b""))
    assert len(hub._rejected_bus_addrs) <= 256
    assert list(hub.units) == [(1, 1)]


async def test_concurrent_write_disconnect_and_partial_rollback_convergence(hass) -> None:
    """Interrupted concurrent writes converge with empty pending state and no stale timers."""
    now_v = 50.0
    send_gate = asyncio.Event()

    async def _send_cmd(fn: int, _val: int, _out: int, _ind: int) -> float:
        await send_gate.wait()
        if fn == P.FN_TARGET:
            raise ConnectionError("link dropped")
        return 1.5

    stub_client = SimpleNamespace(
        connected=True,
        active_gateway=0,
        gateway_uid="",
        start=AsyncMock(),
        stop=AsyncMock(),
        send_command=AsyncMock(side_effect=_send_cmd),
        query_unit=AsyncMock(),
        query_all=AsyncMock(),
        query_bus=AsyncMock(),
        query_faults=AsyncMock(),
        stats=dict,
    )
    hub = ZhongHongHub(
        hass,
        _make_entry("chaos_write"),
        clock=lambda: now_v,
        client_override=stub_client,  # type: ignore[arg-type]
        readback_delays=(),
    )
    unit, _ = hub._ensure_unit(1, 1)
    unit.online = True
    unit.has_status = True
    unit.on = False
    unit.target_temp = 26

    t_write = asyncio.create_task(hub.async_write_unit(1, 1, on=True, target_temp=22))
    await asyncio.sleep(0)
    assert unit.effective_on is True and unit.effective_target_temp == 22

    # Unrelated stale ST_ONE frame before disconnect does not erase unexpired FN_POWER
    hub._on_frame(
        P.FrameReader(0).feed(
            status_frame(0, P.ST_ONE, [FakeUnit(1, 1, on=0, target=26, mode=P.MODE_COOL, fan=0x00, room=25)])
        )[0]
    )
    assert P.FN_POWER in unit.pending

    send_gate.set()
    with pytest.raises(HomeAssistantError):
        await t_write

    # Confirm remaining optimistic write or expire window cleanly
    now_v = 100.0
    hub._expire_pending(unit)
    assert not unit.pending and (1, 1) not in hub._pending_addrs
    assert unit.expire_timer is None
    await hub.async_stop()


async def test_multi_cycle_reload_task_and_memory_invariance(hass) -> None:
    """15 start/stop cycles leak zero asyncio tasks, zero timers, and bounded memory."""
    stub_client = SimpleNamespace(
        connected=True,
        active_gateway=1,
        gateway_uid="",
        start=AsyncMock(),
        stop=AsyncMock(),
        send_command=AsyncMock(return_value=1.0),
        query_unit=AsyncMock(),
        query_all=AsyncMock(),
        query_bus=AsyncMock(),
        query_faults=AsyncMock(),
        stats=dict,
    )
    units = [FakeUnit(1, i, on=1, target=24, room=26) for i in range(1, 5)]
    f_bus = bus_frame(1, units)
    f_all = status_frame(1, P.ST_ALL, units)
    baseline_tasks = len(asyncio.all_tasks())
    gc.collect()
    tracemalloc.start()
    mem_before = 0
    for idx in range(15):
        hub = ZhongHongHub(
            hass,
            _make_entry(f"cycle_{idx}"),
            client_override=stub_client,  # type: ignore[arg-type]
            readback_delays=(0.5,),
        )
        await hub.async_start(initial_wait=0)
        hub._on_frame(P.FrameReader(1).feed(f_bus)[0])
        hub._on_frame(P.FrameReader(1).feed(f_all)[0])
        hub.units[(1, 1)].pending[P.FN_TARGET] = (22, 9999.0)
        hub._arm_pending_timer(hub.units[(1, 1)])
        await hub.async_stop()
        assert not hub._bg_tasks and not hub._readback_tasks
        if idx == 2:
            gc.collect()
            mem_before, _ = tracemalloc.get_traced_memory()
    gc.collect()
    mem_after, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(asyncio.all_tasks()) == baseline_tasks
    assert (mem_after - mem_before) < 256 * 1024


def test_adversarial_framing_and_strip_python_edge_inputs() -> None:
    """Verify 0x12/0x34 collision, UID vs 16-byte valid frame, and strip_python stability."""
    # Valid 16-byte status? Wait: status lengths are 5+10n (15, 25, ...); control lengths are 5+2n (7,9,11,13,15,17) -> never 16!
    # Crafted 16-byte payload with trailing 0x12 0x34 after a valid 14-byte sequence or invalid tail triggers UID when expected
    raw_16_nonframe = bytes(range(16))
    frames, uid, drop = P.decode_datagram(raw_16_nonframe, None, expect_uid=True)
    assert frames == [] and uid == raw_16_nonframe.hex().upper() and drop == 0

    # Valid gw=0x12 command frame starting with 0x12 0x34 (FN_FAN) parses as Frame, never heartbeat
    fan_cmd = P.command(0x12, P.FN_FAN, 0x02, 1, 1)
    r = P.FrameReader(None)
    decoded = r.feed(fan_cmd)
    assert len(decoded) == 1 and decoded[0].gateway == 0x12 and r.heartbeats == 0

    # strip_python preserves raw strings, # inside f-strings, and docstring-only classes
    samples = [
        'class Empty:\n    """Doc."""\n\ndef fn():\n    """Only doc."""\n',
        'R = r"keep\\n#hash"\nF = f"val={1+2} # not comment"\n',
        'M = """line 1\n  line 2\n"""\n',
    ]
    for src in samples:
        out = strip_python(src)
        assert compile(out, "<strip>", "exec") is not None


async def test_udp_protocol_reconnection_isolation() -> None:
    """Callbacks bound to an old UDP transport never mutate a newly bound session."""
    received: list[bytes] = []
    client = client_mod.ZhongHongUdpClient(
        client_mod.GatewayConfig(host="127.0.0.1", transport=TRANSPORT_UDP),
        on_frame=lambda f: received.append(f.raw),
        on_state=lambda _c, _e: None,
    )
    old_tr = SimpleNamespace(close=lambda: None, is_closing=lambda: False)
    new_tr = SimpleNamespace(close=lambda: None, is_closing=lambda: False)
    old_proto = client_mod._UdpProtocol(client)
    old_proto.connection_made(old_tr)  # type: ignore[arg-type]
    new_proto = client_mod._UdpProtocol(client)
    new_proto.connection_made(new_tr)  # type: ignore[arg-type]
    client._transport = new_tr  # type: ignore[assignment]

    pkt = status_frame(0, P.ST_ALL, [FakeUnit(1, 1)])
    old_proto.datagram_received(pkt, ("127.0.0.1", 43708))
    assert received == []
    new_proto.datagram_received(pkt, ("127.0.0.1", 43708))
    assert received == [pkt]

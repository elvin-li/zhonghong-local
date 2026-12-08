"""Loopback (127.0.0.1) fake ZhongHong UDP & TCP VRF gateways and test helpers."""
from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass

from custom_components.zhonghong_local.transport import protocol as P

_FN_TO_ATTR: dict[int, str] = {
    P.FN_POWER: "on",
    P.FN_TARGET: "target",
    P.FN_MODE: "mode",
    P.FN_FAN: "fan",
    P.FN_SWING: "swing",
}


async def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    """Poll *predicate* until truthy or raise AssertionError after *timeout* seconds."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("Condition not met before timeout")
        await asyncio.sleep(0.01)


def unused_localhost_port() -> int:
    """Bind and close an ephemeral TCP port on 127.0.0.1 and return its number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass(slots=True)
class FakeUnit:
    outdoor: int
    indoor: int
    on: int = 0
    target: int = 24
    mode: int = P.MODE_COOL
    fan: int = 0x04
    room: int = 26
    error: int = 0
    swing: int = 0
    online: int = P.ONLINE_OK
    fault_text: str = ""

    def record(self) -> bytes:
        return bytes(
            (
                self.outdoor,
                self.indoor,
                self.on,
                self.target,
                self.mode,
                self.fan,
                self.room,
                self.error,
                self.swing,
                0,
            )
        )


def status_frame(gw: int, control: int, units: Collection[FakeUnit]) -> bytes:
    return P.build(gw, P.FN_STATUS, control, len(units), b"".join(u.record() for u in units))


def bus_frame(gw: int, units: Collection[FakeUnit]) -> bytes:
    return P.build(
        gw,
        P.FN_STATUS,
        P.ST_BUS,
        len(units),
        b"".join(bytes((u.outdoor, u.indoor, u.online)) for u in units),
    )


def fault_frame(gw: int, units: Collection[FakeUnit]) -> bytes:
    payload = b"".join(
        bytes((u.outdoor, u.indoor))
        + u.fault_text.encode("ascii", errors="replace")[:8].ljust(8, b"\x00")
        for u in units
    )
    return P.build(gw, P.FN_STATUS, P.ST_FAULT, len(units), payload)


class _BaseFakeGateway:
    """Shared fake unit store, request log, and protocol reply builders."""

    def __init__(self, units: list[FakeUnit], gw: int, *, strict_gw: bool) -> None:
        self.gw = gw
        self.strict_gw = strict_gw
        self.units = {(u.outdoor, u.indoor): u for u in units}
        self.received: list[bytes] = []
        self.received_at: list[float] = []
        self.echo = True
        self.apply_writes = True
        self.answer_queries = True
        self.answer_bus = True
        self.port = 0

    def requests(self, function: int, control: int | None = None) -> list[bytes]:
        return [
            r
            for r in self.received
            if len(r) >= 3 and r[1] == function and (control is None or r[2] == control)
        ]

    def _build_replies(self, req: bytes, *, push_on_write: bool) -> list[bytes]:
        gw, fn, ctl = req[0], req[1], req[2]
        if self.strict_gw and gw != self.gw:
            return []
        replies: list[bytes] = []
        if fn == P.FN_STATUS:
            if not self.answer_queries:
                return replies
            if ctl == P.ST_BUS and self.answer_bus:
                replies.append(bus_frame(self.gw, self.units.values()))
            elif ctl == P.ST_FAULT:
                replies.append(fault_frame(self.gw, self.units.values()))
            elif ctl == P.ST_ALL:
                replies.append(status_frame(self.gw, P.ST_ALL, self.units.values()))
            elif ctl == P.ST_ONE and (unit := self.units.get((req[4], req[5]))) is not None:
                replies.append(status_frame(self.gw, P.ST_ONE, [unit]))
        elif fn in P.CONTROL_FUNCTIONS:
            if self.echo:
                replies.append(P.command(self.gw, fn, ctl, req[4], req[5]))
            unit = self.units.get((req[4], req[5]))
            if unit is not None:
                if self.apply_writes:
                    setattr(unit, _FN_TO_ATTR[fn], ctl)
                if push_on_write:
                    replies.append(status_frame(self.gw, P.ST_ONE, [unit]))
        return replies


class FakeTcpGateway(_BaseFakeGateway):
    """Loopback fake ZhongHong TCP gateway (ephemeral port by default)."""

    def __init__(
        self, units: list[FakeUnit], gw: int = 1, *, strict_gw: bool = False
    ) -> None:
        super().__init__(units, gw, strict_gw=strict_gw)
        self.push_on_write = True
        self.live = 0
        self.max_live = 0
        self._server: asyncio.base_events.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []

    async def start(self, port: int = 0) -> FakeTcpGateway:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        await self.drop()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def drop(self) -> None:
        for writer in list(self._writers):
            writer.close()
        self._writers.clear()
        await asyncio.sleep(0)

    async def push(self, data: bytes) -> None:
        for writer in list(self._writers):
            writer.write(data)
            await writer.drain()

    async def push_unit(self, addr: tuple[int, int], **changes: int) -> None:
        unit = self.units[addr]
        for k, v in changes.items():
            setattr(unit, k, v)
        await self.push(status_frame(self.gw, P.ST_ONE, [unit]))

    async def _client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.live += 1
        self.max_live = max(self.max_live, self.live)
        self._writers.append(writer)
        buf = bytearray()
        try:
            while True:
                chunk = await reader.read(1024)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 7:
                    req = bytes(buf[:7])
                    del buf[:7]
                    self.received.append(req)
                    self.received_at.append(asyncio.get_running_loop().time())
                    replies = self._build_replies(req, push_on_write=self.push_on_write)
                    if replies:
                        for rep in replies:
                            writer.write(rep)
                        await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            self.live -= 1
            if writer in self._writers:
                self._writers.remove(writer)
            writer.close()


class _FakeUdpServerProto(asyncio.DatagramProtocol):
    def __init__(self, owner: FakeUdpGateway) -> None:
        self._owner = owner

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._owner._on_datagram(data, addr)


class FakeUdpGateway(_BaseFakeGateway):
    """Loopback fake ZhongHong UDP gateway modeling Keil-EWEB / B17 firmware."""

    def __init__(
        self,
        units: list[FakeUnit],
        gw: int = 0,
        uid: bytes = bytes.fromhex("a1b2c3d4e5f60718293a4b5c6d7e8f90"),
        *,
        strict_gw: bool = False,
    ) -> None:
        super().__init__(units, gw, strict_gw=strict_gw)
        self.uid = uid
        self.last_peer: tuple[str, int] | None = None
        self.answer_uid = True
        self._transport: asyncio.DatagramTransport | None = None

    async def start(self, port: int = 0) -> FakeUdpGateway:
        loop = asyncio.get_running_loop()
        tr, _ = await loop.create_datagram_endpoint(
            lambda: _FakeUdpServerProto(self), local_addr=("127.0.0.1", port)
        )
        self._transport = tr
        self.port = tr.get_extra_info("sockname")[1]
        return self

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        await asyncio.sleep(0)

    def push_unit(self, addr: tuple[int, int], **changes: int) -> None:
        unit = self.units.get(addr)
        if unit is None:
            unit = FakeUnit(addr[0], addr[1])
            self.units[addr] = unit
        for k, v in changes.items():
            setattr(unit, k, v)
        if self._transport is not None and self.last_peer is not None:
            self._transport.sendto(
                status_frame(self.gw, P.ST_ONE, [unit]), self.last_peer
            )

    def push_bus(self) -> None:
        if self._transport is not None and self.last_peer is not None:
            self._transport.sendto(
                bus_frame(self.gw, self.units.values()), self.last_peer
            )

    def _on_datagram(self, req: bytes, addr: tuple[str, int]) -> None:
        self.last_peer = addr
        self.received.append(req)
        self.received_at.append(asyncio.get_running_loop().time())
        tr = self._transport
        if tr is None or len(req) != 7 or P.checksum(req[:6]) != req[6]:
            return
        if req[1] == P.FN_GW_HELLO and req[0] == 0xFF:
            if self.answer_uid and self.answer_queries:
                tr.sendto(self.uid, addr)
            return
        for rep in self._build_replies(req, push_on_write=False):
            tr.sendto(rep, addr)

"""Zero-dependency asyncio UDP (:43708) and TCP (:9999) sessions for ZhongHong VRF gateways."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass
import ipaddress
import random
import re
import socket
import time
from typing import Any

from . import protocol as P
from .const import (
    DEFAULT_GATEWAY_ADDR,
    DEFAULT_PORT,
    DEFAULT_TCP_PORT,
    DEFAULT_UDP_PORT,
    TRANSPORT_TCP,
    TRANSPORT_UDP,
)

READ_CHUNK = 4096
_CLEANUPS: set[asyncio.Future[Any]] = set()
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$"
)


class InvalidHostError(ValueError):
    """Raised when the configured gateway host or IP is syntactically invalid."""


class CannotConnectError(ConnectionError):
    """Raised when the gateway cannot be reached over UDP or TCP."""


def validate_host(host: str) -> str:
    """Validate and normalize an IPv4/IPv6 literal or DNS hostname."""
    cleaned = (host or "").strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise InvalidHostError("Host must not be empty")
    if "/" in cleaned or "\\" in cleaned:
        raise InvalidHostError(f"Invalid host: {host!r}")
    # Strip IPv6 brackets if entered as [fe80::1]
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    try:
        ipaddress.ip_address(cleaned)
        return cleaned
    except ValueError:
        pass
    if ":" in cleaned:
        raise InvalidHostError(f"Port must not be included in host: {host!r}")
    if not _HOSTNAME_RE.match(cleaned) or cleaned.replace(".", "").isdigit():
        raise InvalidHostError(f"Invalid hostname or IP address: {host!r}")
    return cleaned


class Backoff:
    """Exponential reconnect backoff with optional spread jitter."""

    __slots__ = ("attempt", "factor", "max_s", "min_s", "rng", "spread")

    def __init__(
        self,
        min_s: float = 1.0,
        max_s: float = 60.0,
        *,
        factor: float = 2.0,
        spread: float = 0.2,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.min_s = min_s
        self.max_s = max_s
        self.factor = factor
        self.spread = spread
        self.rng = rng
        self.attempt = 0

    def next_delay(self) -> float:
        base = min(self.max_s, self.min_s * (self.factor ** min(max(self.attempt, 0), 30)))
        self.attempt += 1
        if self.spread > 0:
            return base * (1.0 - self.spread + 2.0 * self.spread * self.rng())
        return base

    def reset(self) -> None:
        self.attempt = 0

    def after_session(self, lasted_s: float) -> float:
        stable_s = min(15.0, max(0.2, self.max_s))
        if lasted_s >= stable_s:
            self.reset()
            return self.min_s
        return self.next_delay()


def configure_tcp_socket(writer: asyncio.StreamWriter) -> None:
    """Enable TCP_NODELAY and SO_KEEPALIVE on *writer* when supported."""
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)


async def safe_close_writer(writer: asyncio.StreamWriter | None, *, timeout: float = 1.0) -> None:
    """Close an asyncio StreamWriter cleanly without propagating transport errors."""
    if writer is None:
        return
    with contextlib.suppress(OSError, RuntimeError):
        writer.close()
    with contextlib.suppress(TimeoutError, OSError, ConnectionError, RuntimeError):
        await asyncio.wait_for(writer.wait_closed(), timeout)


async def cancel_task(task: asyncio.Task[Any] | None) -> None:
    """Cancel *task* and await its termination."""
    if task is None:
        return
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def _retrieve_cleanup(fut: asyncio.Future[Any]) -> None:
    _CLEANUPS.discard(fut)
    if not fut.cancelled():
        with contextlib.suppress(BaseException):
            _ = fut.exception()


async def finish_cleanup[T](aw: Awaitable[T], *, grace: float = 5.0) -> T:
    """Run a shutdown coroutine shielded from single cancellation so sockets never leak."""
    fut = asyncio.ensure_future(aw)
    if not fut.done():
        _CLEANUPS.add(fut)
    fut.add_done_callback(_retrieve_cleanup)
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        if not fut.done():
            await asyncio.wait({fut}, timeout=grace)
        raise


@dataclass(slots=True)
class GatewayConfig:
    """Connection parameters for a ZhongHong local VRF gateway."""

    host: str
    transport: str = TRANSPORT_UDP
    port: int = DEFAULT_PORT
    gateway_addr: int = DEFAULT_GATEWAY_ADDR
    connect_timeout: float = 5.0
    poll_interval: float = 1.0
    probe_interval: float = 60.0
    probe_timeout: float = 2.0
    max_probe_failures: int = 3
    ack_timeout: float = 3.0
    stall_timeout: float = 2.0
    min_command_gap: float = 0.1
    backoff_min: float = 1.0
    backoff_max: float = 60.0

    @property
    def effective_port(self) -> int:
        if self.port > 0:
            return self.port
        return DEFAULT_UDP_PORT if self.transport == TRANSPORT_UDP else DEFAULT_TCP_PORT

    @property
    def gateway_key(self) -> str:
        return f"{self.host}:{self.effective_port}"


class _UdpProtocol(asyncio.DatagramProtocol):
    __slots__ = ("_owner",)

    def __init__(self, owner: ZhongHongUdpClient) -> None:
        self._owner = owner

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self._owner._on_datagram(data)

    def error_received(self, exc: Exception) -> None:
        self._owner._on_udp_error(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if exc is not None:
            self._owner._on_udp_error(exc)


class ZhongHongUdpClient:
    """Async connected-UDP gateway session (default port 43708).

    Works on all Keil-EWEB / B17 local firmwares (even where TCP 9999 is closed),
    auto-detects the gateway address byte (``0`` vs ``1``), learns the 16-byte hardware UID,
    syncs all indoor units every ``poll_interval`` seconds (<1 ms LAN RTT), accepts
    unsolicited UDP frames immediately, and paces writes by ``min_command_gap`` (100 ms).
    """

    def __init__(
        self,
        cfg: GatewayConfig,
        *,
        on_frame: Callable[[P.Frame], None],
        on_state: Callable[[bool, str], None] | None = None,
        on_rtt: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        create_endpoint: Callable[..., Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self._on_frame = on_frame
        self._on_state = on_state or (lambda _c, _e: None)
        self._on_rtt = on_rtt or (lambda _ms: None)
        self._clock = clock
        self._create_endpoint = create_endpoint
        self._backoff = Backoff(cfg.backoff_min, cfg.backoff_max)
        self._transport: asyncio.DatagramTransport | None = None
        self._task: asyncio.Task[None] | None = None
        self._fatal: asyncio.Future[None] | None = None
        self._stopped = True
        self._send_lock = asyncio.Lock()
        self._last_cmd_ts: float | None = None
        self._probe_sent_at: float | None = None
        self._acks: dict[bytes, asyncio.Future[None]] = {}
        self._got_frame = asyncio.Event()
        self._rx = asyncio.Event()

        self.connected = False
        self.active_gateway = cfg.gateway_addr
        self.gateway_uid: str | None = None
        self.last_rx: float | None = None
        self.sessions = 0
        self.frames = 0
        self.probes = 0
        self.probe_failures = 0
        self.dropped_bytes = 0
        self.last_probe_rtt_ms: float | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name=f"zhonghong_local_udp:{self.cfg.gateway_key}"
        )

    async def stop(self) -> None:
        self._stopped = True
        task, self._task = self._task, None
        await finish_cleanup(self._shutdown(task))

    async def _shutdown(self, task: asyncio.Task[None] | None) -> None:
        await cancel_task(task)
        await self._close_with("")

    async def _run(self) -> None:
        while not self._stopped:
            t0 = self._clock()
            err = ""
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            await self._close_with(err)
            if self._stopped:
                break
            delay = self._backoff.after_session(self._clock() - t0)
            await asyncio.sleep(delay)

    async def _close_with(self, err: str) -> None:
        was_connected = self.connected
        self.connected = False
        if was_connected:
            self._on_state(False, err or "closed")
        elif err:
            self._on_state(False, err)
        tr, self._transport = self._transport, None
        if self._fatal is not None:
            if self._fatal.done() and not self._fatal.cancelled():
                with contextlib.suppress(BaseException):
                    _ = self._fatal.exception()
            self._fatal = None
        for fut in self._acks.values():
            if not fut.done():
                fut.set_exception(ConnectionError(err or "ZhongHong UDP session closed"))
        self._acks.clear()
        if tr is not None:
            tr.close()

    async def _await_with_fatal(self, coro: Any, timeout: float | None = None) -> None:
        fatal = self._fatal
        task = asyncio.ensure_future(coro)
        wait_set: set[asyncio.Future[Any]] = {task}
        if fatal is not None:
            wait_set.add(fatal)
        try:
            done, _ = await asyncio.wait(
                wait_set, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                raise TimeoutError
            if fatal is not None and fatal in done:
                exc = fatal.exception()
                if exc is not None:
                    raise exc
                raise ConnectionError("ZhongHong UDP endpoint closed")
            await task
        finally:
            if not task.done():
                await cancel_task(task)

    async def _session(self) -> None:
        cfg = self.cfg
        loop = asyncio.get_running_loop()
        create = self._create_endpoint or loop.create_datagram_endpoint
        tr, _ = await asyncio.wait_for(
            create(lambda: _UdpProtocol(self), remote_addr=(cfg.host, cfg.effective_port)),
            cfg.connect_timeout,
        )
        self._transport = tr
        self._fatal = loop.create_future()
        self._got_frame.clear()
        self._rx.clear()
        self._last_cmd_ts = None
        self.active_gateway = cfg.gateway_addr

        t0 = self._clock()
        self._probe_sent_at = t0
        await self._send(P.query_gateway_id())
        await self._send(P.query_bus(self.active_gateway))
        await self._send(P.query_all(self.active_gateway))
        first_wait = min(0.4, cfg.connect_timeout * 0.5)
        try:
            await self._await_with_fatal(self._got_frame.wait(), first_wait)
        except TimeoutError:
            alt = 0 if self.active_gateway != 0 else 1
            self._probe_sent_at = self._clock()
            await self._send(P.query_bus(alt))
            await self._send(P.query_all(alt))
            rem = max(0.05, cfg.connect_timeout - (self._clock() - t0))
            try:
                await self._await_with_fatal(self._got_frame.wait(), rem)
            except TimeoutError:
                raise TimeoutError("No UDP reply from ZhongHong gateway") from None
        await self._poll_loop()

    async def _poll_loop(self) -> None:
        cfg = self.cfg
        while True:
            idle = self._clock() - (self.last_rx or 0.0)
            if idle < cfg.poll_interval:
                await self._await_with_fatal(asyncio.sleep(cfg.poll_interval - idle))
                continue
            sent = self._clock()
            self.probes += 1
            self._rx.clear()
            await self._send(P.query_all(self.active_gateway))
            try:
                await self._await_with_fatal(self._rx.wait(), cfg.probe_timeout)
            except TimeoutError:
                self.probe_failures += 1
                if self.probe_failures >= cfg.max_probe_failures:
                    raise TimeoutError(
                        f"No answer to {self.probe_failures} UDP polls"
                    ) from None
                continue
            self.probe_failures = 0
            self.last_probe_rtt_ms = max(0.0, (self._clock() - sent) * 1000.0)
            self._on_rtt(self.last_probe_rtt_ms)

    def _on_datagram(self, data: bytes) -> None:
        frames, uid, dropped = P.decode_datagram(data, None)
        self.dropped_bytes += dropped
        if uid is not None:
            self.gateway_uid = uid
        if not frames:
            return
        now = self._clock()
        self.last_rx = now
        self.active_gateway = frames[0].gateway
        if not self.connected:
            self.sessions += 1
            self.probe_failures = 0
            self.connected = True
            self._on_state(True, "")
            if self._probe_sent_at is not None:
                self.last_probe_rtt_ms = max(0.0, (now - self._probe_sent_at) * 1000.0)
                self._on_rtt(self.last_probe_rtt_ms)
        self._got_frame.set()
        self._rx.set()
        for frame in frames:
            self.frames += 1
            if frame.function in P.CONTROL_FUNCTIONS:
                fut = self._acks.pop(frame.raw, None)
                if fut is not None and not fut.done():
                    fut.set_result(None)
            with contextlib.suppress(Exception):
                self._on_frame(frame)

    def _on_udp_error(self, exc: Exception) -> None:
        if self._fatal is not None and not self._fatal.done():
            self._fatal.set_exception(exc)

    async def _send(self, data: bytes, *, pace: bool = False) -> float:
        tr = self._transport
        if tr is None or tr.is_closing():
            raise ConnectionError("ZhongHong UDP gateway not connected")
        async with self._send_lock:
            if pace and self._last_cmd_ts is not None and self.cfg.min_command_gap > 0:
                gap = self.cfg.min_command_gap - (self._clock() - self._last_cmd_ts)
                if gap > 0:
                    await asyncio.sleep(gap)
            t0 = self._clock()
            tr.sendto(data)
            if pace:
                self._last_cmd_ts = self._clock()
            return t0

    async def send_command(
        self, function: int, value: int, outdoor: int, indoor: int
    ) -> float:
        """Send one control datagram (paced by 100 ms) and await the 7-byte echo."""
        if not self.connected or self._transport is None:
            raise ConnectionError("ZhongHong UDP gateway not connected")
        frame = P.command(self.active_gateway, function, value, outdoor, indoor)
        loop = asyncio.get_running_loop()
        fut = self._acks.get(frame)
        if fut is None or fut.done():
            fut = loop.create_future()
            self._acks[frame] = fut
        t0 = await self._send(frame, pace=True)
        try:
            await asyncio.wait_for(asyncio.shield(fut), self.cfg.ack_timeout)
        except TimeoutError:
            if self._acks.get(frame) is fut:
                del self._acks[frame]
            with contextlib.suppress(asyncio.InvalidStateError):
                fut.cancel()
            raise TimeoutError("ZhongHong gateway did not echo UDP command") from None
        return max(0.0, (self._clock() - t0) * 1000.0)

    async def query_unit(self, outdoor: int, indoor: int) -> None:
        await self._send(P.query_one(self.active_gateway, outdoor, indoor))

    def stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "sessions": self.sessions,
            "frames": self.frames,
            "probes": self.probes,
            "probe_failures": self.probe_failures,
            "dropped_bytes": self.dropped_bytes,
            "active_gateway": self.active_gateway,
            "connected": self.connected,
        }
        if self.gateway_uid:
            out["gateway_uid"] = self.gateway_uid
        return out


class ZhongHongTcpClient:
    """Async persistent TCP gateway session (default port 9999)."""

    def __init__(
        self,
        cfg: GatewayConfig,
        *,
        on_frame: Callable[[P.Frame], None],
        on_state: Callable[[bool, str], None] | None = None,
        on_rtt: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        open_connection: Callable[..., Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self._on_frame = on_frame
        self._on_state = on_state or (lambda _c, _e: None)
        self._on_rtt = on_rtt or (lambda _ms: None)
        self._clock = clock
        self._open = open_connection or asyncio.open_connection
        self._backoff = Backoff(cfg.backoff_min, cfg.backoff_max)
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = True
        self._send_lock = asyncio.Lock()
        self._last_cmd_ts: float | None = None
        self._probe_sent_at: float | None = None
        self._acks: dict[bytes, asyncio.Future[None]] = {}
        self._got_frame = asyncio.Event()
        self._rx = asyncio.Event()

        initial_gw = cfg.gateway_addr if cfg.gateway_addr > 0 else P.DEFAULT_TCP_GATEWAY_ADDR
        self.connected = False
        self.active_gateway = initial_gw
        self.gateway_uid: str | None = None
        self.last_rx: float | None = None
        self.sessions = 0
        self.frames = 0
        self.probes = 0
        self.probe_failures = 0
        self.last_probe_rtt_ms: float | None = None
        self.decoder = P.FrameReader(cfg.gateway_addr if cfg.gateway_addr > 0 else None)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name=f"zhonghong_local_tcp:{self.cfg.gateway_key}"
        )

    async def stop(self) -> None:
        self._stopped = True
        task, self._task = self._task, None
        await finish_cleanup(self._shutdown(task))

    async def _shutdown(self, task: asyncio.Task[None] | None) -> None:
        await cancel_task(task)
        await self._close_with("")

    async def _run(self) -> None:
        while not self._stopped:
            t0 = self._clock()
            err = ""
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            await self._close_with(err)
            if self._stopped:
                break
            delay = self._backoff.after_session(self._clock() - t0)
            await asyncio.sleep(delay)

    async def _close_with(self, err: str) -> None:
        was_connected = self.connected
        self.connected = False
        if was_connected:
            self._on_state(False, err or "closed")
        elif err:
            self._on_state(False, err)
        writer, self._writer = self._writer, None
        self._reader = None
        for fut in self._acks.values():
            if not fut.done():
                fut.set_exception(ConnectionError(err or "ZhongHong TCP connection closed"))
        self._acks.clear()
        await safe_close_writer(writer)

    async def _session(self) -> None:
        cfg = self.cfg
        t0 = self._clock()
        reader, writer = await asyncio.wait_for(
            self._open(cfg.host, cfg.effective_port), cfg.connect_timeout
        )
        self._reader, self._writer = reader, writer
        configure_tcp_socket(writer)

        auto_gw = cfg.gateway_addr == 0
        self.decoder = P.FrameReader(None if auto_gw else cfg.gateway_addr)
        self.active_gateway = P.DEFAULT_TCP_GATEWAY_ADDR if auto_gw else cfg.gateway_addr
        self._got_frame.clear()
        self._rx.clear()
        self._last_cmd_ts = None
        self.sessions += 1
        self.probe_failures = 0
        self.last_rx = self._clock()
        self.connected = True
        self.last_probe_rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._on_state(True, "")
        self._on_rtt(self.last_probe_rtt_ms)

        reader_task = asyncio.ensure_future(self._read_loop(reader))
        probe_task: asyncio.Task[None] | None = None
        try:
            await self._write(P.query_bus(self.active_gateway))
            await self._write(P.query_all(self.active_gateway))
            if auto_gw:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._got_frame.wait(), min(0.35, cfg.connect_timeout * 0.4)
                    )
                if not self._got_frame.is_set() and not reader_task.done():
                    await self._write(P.query_bus(0))
                    await self._write(P.query_all(0))

            probe_task = asyncio.ensure_future(self._probe_loop())
            done, _ = await asyncio.wait(
                {reader_task, probe_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
            raise ConnectionError("ZhongHong TCP session ended")
        finally:
            await cancel_task(reader_task)
            await cancel_task(probe_task)

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        while True:
            if self.decoder.pending:
                try:
                    chunk = await asyncio.wait_for(
                        reader.read(READ_CHUNK), self.cfg.stall_timeout
                    )
                except TimeoutError:
                    self._deliver(self.decoder.resync())
                    continue
            else:
                chunk = await reader.read(READ_CHUNK)
            if not chunk:
                raise ConnectionResetError("Gateway closed the TCP connection")
            self.last_rx = self._clock()
            self._rx.set()
            self._deliver(self.decoder.feed(chunk))

    def _deliver(self, frames: list[P.Frame]) -> None:
        for frame in frames:
            self.frames += 1
            self.active_gateway = frame.gateway
            self._got_frame.set()
            if frame.function in P.CONTROL_FUNCTIONS:
                fut = self._acks.pop(frame.raw, None)
                if fut is not None and not fut.done():
                    fut.set_result(None)
            with contextlib.suppress(Exception):
                self._on_frame(frame)

    async def _probe_loop(self) -> None:
        cfg = self.cfg
        while True:
            idle = self._clock() - (self.last_rx or 0.0)
            if idle < cfg.probe_interval:
                await asyncio.sleep(cfg.probe_interval - idle)
                continue
            sent = self._clock()
            self.probes += 1
            self._rx.clear()
            await self._write(P.query_all(self.active_gateway))
            try:
                await asyncio.wait_for(self._rx.wait(), cfg.probe_timeout)
            except TimeoutError:
                self.probe_failures += 1
                if self.probe_failures >= cfg.max_probe_failures:
                    raise TimeoutError(
                        f"No answer to {self.probe_failures} TCP health probes"
                    ) from None
                continue
            self.probe_failures = 0
            self.last_probe_rtt_ms = max(0.0, (self._clock() - sent) * 1000.0)
            self._on_rtt(self.last_probe_rtt_ms)

    async def _write(self, data: bytes, *, pace: bool = False) -> float:
        writer = self._writer
        if writer is None:
            raise ConnectionError("ZhongHong TCP gateway not connected")
        async with self._send_lock:
            if pace and self._last_cmd_ts is not None and self.cfg.min_command_gap > 0:
                gap = self.cfg.min_command_gap - (self._clock() - self._last_cmd_ts)
                if gap > 0:
                    await asyncio.sleep(gap)
            t0 = self._clock()
            writer.write(data)
            await asyncio.wait_for(writer.drain(), self.cfg.ack_timeout)
            if pace:
                self._last_cmd_ts = self._clock()
            return t0

    async def send_command(
        self, function: int, value: int, outdoor: int, indoor: int
    ) -> float:
        """Write one value (paced by 100 ms) and await the gateway's 7-byte echo."""
        if not self.connected or self._writer is None:
            raise ConnectionError("ZhongHong TCP gateway not connected")
        frame = P.command(self.active_gateway, function, value, outdoor, indoor)
        loop = asyncio.get_running_loop()
        fut = self._acks.get(frame)
        if fut is None or fut.done():
            fut = loop.create_future()
            self._acks[frame] = fut
        t0 = await self._write(frame, pace=True)
        try:
            await asyncio.wait_for(asyncio.shield(fut), self.cfg.ack_timeout)
        except TimeoutError:
            if self._acks.get(frame) is fut:
                del self._acks[frame]
            with contextlib.suppress(asyncio.InvalidStateError):
                fut.cancel()
            raise TimeoutError("ZhongHong gateway did not echo TCP command") from None
        return max(0.0, (self._clock() - t0) * 1000.0)

    async def query_unit(self, outdoor: int, indoor: int) -> None:
        await self._write(P.query_one(self.active_gateway, outdoor, indoor))

    def stats(self) -> dict[str, Any]:
        return {
            "sessions": self.sessions,
            "frames": self.frames,
            "probes": self.probes,
            "probe_failures": self.probe_failures,
            "dropped_bytes": self.decoder.dropped,
            "active_gateway": self.active_gateway,
            "connected": self.connected,
        }


# ------------------------------------------------------------------ ConfigFlow live probe


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Result of probing a ZhongHong gateway during ConfigFlow / OptionsFlow."""

    host: str
    transport: str
    port: int
    effective_port: int
    gateway_addr: int
    gateway_uid: str | None
    discovered_units: int
    rtt_ms: float
    fell_back: bool = False


async def _probe_udp_once(
    host: str,
    port: int,
    gateway_addr: int,
    timeout: float,
) -> tuple[int, str | None, int, float]:
    """Probe UDP port once; return ``(active_gw, uid, unit_count, rtt_ms)``."""
    loop = asyncio.get_running_loop()
    got = asyncio.Event()
    frames_seen: list[P.Frame] = []
    uid_holder: list[str] = []
    errors: list[Exception] = []

    class _ProbeProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: Any) -> None:
            frames, uid, _ = P.decode_datagram(
                data, gateway_addr if gateway_addr > 0 else None
            )
            if uid is not None:
                uid_holder.append(uid)
            if frames:
                frames_seen.extend(frames)
                got.set()
            elif uid is not None and gateway_addr == 0:
                # Keep listening briefly for bus/status frames, or accept UID if bus is empty
                pass

        def error_received(self, exc: Exception) -> None:
            errors.append(exc)
            got.set()

    t0 = time.monotonic()
    tr, _ = await asyncio.wait_for(
        loop.create_datagram_endpoint(_ProbeProto, remote_addr=(host, port)),
        timeout,
    )
    try:
        first_gw = gateway_addr
        tr.sendto(P.query_gateway_id())
        tr.sendto(P.query_bus(first_gw))
        tr.sendto(P.query_all(first_gw))
        first_wait = min(0.45, timeout * 0.45)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(got.wait(), first_wait)
        if errors and not frames_seen and not uid_holder:
            raise errors[0]
        if not frames_seen:
            alt_gw = 1 if first_gw == 0 else 0
            if gateway_addr == 0 or alt_gw == 0:
                tr.sendto(P.query_bus(alt_gw))
                tr.sendto(P.query_all(alt_gw))
                rem = max(0.1, timeout - (time.monotonic() - t0))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(got.wait(), rem)
        if not frames_seen and not uid_holder:
            raise CannotConnectError(f"No UDP reply from {host}:{port}")
        rtt_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
        detected_gw = frames_seen[0].gateway if frames_seen else gateway_addr
        addrs: set[tuple[int, int]] = set()
        for f in frames_seen:
            addrs.update(p.addr for p in f.presence())
            addrs.update(s.addr for s in f.statuses())
        return detected_gw, (uid_holder[0] if uid_holder else None), len(addrs), rtt_ms
    finally:
        tr.close()


async def _probe_tcp_once(
    host: str,
    port: int,
    gateway_addr: int,
    timeout: float,
) -> tuple[int, str | None, int, float]:
    """Probe TCP port once and verify ZhongHong framing; closes socket before returning."""
    t0 = time.monotonic()
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    try:
        configure_tcp_socket(writer)
        decoder = P.FrameReader(gateway_addr if gateway_addr > 0 else None)
        first_gw = P.DEFAULT_TCP_GATEWAY_ADDR if gateway_addr == 0 else gateway_addr
        writer.write(P.query_bus(first_gw) + P.query_all(first_gw))
        await asyncio.wait_for(writer.drain(), timeout)

        frames_seen: list[P.Frame] = []
        tried_alt = False
        deadline = t0 + timeout
        while time.monotonic() < deadline:
            wait_s = min(0.4, max(0.05, deadline - time.monotonic()))
            try:
                chunk = await asyncio.wait_for(reader.read(READ_CHUNK), wait_s)
            except TimeoutError:
                if gateway_addr == 0 and not tried_alt:
                    tried_alt = True
                    writer.write(P.query_bus(0) + P.query_all(0))
                    await asyncio.wait_for(writer.drain(), max(0.1, deadline - time.monotonic()))
                    continue
                break
            if not chunk:
                break
            frames_seen.extend(decoder.feed(chunk))
            if frames_seen or decoder.heartbeats > 0:
                break

        if not frames_seen and decoder.heartbeats == 0:
            raise CannotConnectError(f"No valid ZhongHong frame from TCP {host}:{port}")

        rtt_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
        detected_gw = frames_seen[0].gateway if frames_seen else first_gw
        addrs: set[tuple[int, int]] = set()
        for f in frames_seen:
            addrs.update(p.addr for p in f.presence())
            addrs.update(s.addr for s in f.statuses())
        return detected_gw, None, len(addrs), rtt_ms
    finally:
        await safe_close_writer(writer)


async def async_probe_gateway(
    host: str,
    *,
    transport: str = TRANSPORT_UDP,
    port: int = DEFAULT_PORT,
    gateway_addr: int = DEFAULT_GATEWAY_ADDR,
    timeout: float = 2.0,
    fallback_port: int | None = None,
) -> ProbeResult:
    """Validate *host* and probe the gateway, auto-falling back UDP 43708 <-> TCP 9999."""
    normalized_host = validate_host(host)
    mode = transport if transport in (TRANSPORT_UDP, TRANSPORT_TCP) else TRANSPORT_UDP
    if not 0 <= port <= 65535 or not 0 <= gateway_addr <= 255:
        raise CannotConnectError("Port or gateway address out of valid range")

    primary_port = (
        port
        if port > 0
        else (DEFAULT_UDP_PORT if mode == TRANSPORT_UDP else DEFAULT_TCP_PORT)
    )
    primary_fn = _probe_udp_once if mode == TRANSPORT_UDP else _probe_tcp_once

    try:
        gw, uid, units, rtt = await primary_fn(
            normalized_host, primary_port, gateway_addr, timeout
        )
        return ProbeResult(
            host=normalized_host,
            transport=mode,
            port=port,
            effective_port=primary_port,
            gateway_addr=gw,
            gateway_uid=uid,
            discovered_units=units,
            rtt_ms=rtt,
            fell_back=False,
        )
    except (OSError, TimeoutError, CannotConnectError) as primary_err:
        can_fallback = fallback_port is not None or port in (
            0,
            DEFAULT_UDP_PORT,
            DEFAULT_TCP_PORT,
        )
        if not can_fallback:
            raise CannotConnectError(str(primary_err) or "Gateway probe failed") from primary_err

        alt_mode = TRANSPORT_TCP if mode == TRANSPORT_UDP else TRANSPORT_UDP
        alt_effective_port = (
            fallback_port
            if fallback_port is not None
            else (DEFAULT_UDP_PORT if alt_mode == TRANSPORT_UDP else DEFAULT_TCP_PORT)
        )
        alt_fn = _probe_udp_once if alt_mode == TRANSPORT_UDP else _probe_tcp_once
        try:
            gw, uid, units, rtt = await alt_fn(
                normalized_host, alt_effective_port, gateway_addr, timeout
            )
        except (OSError, TimeoutError, CannotConnectError) as alt_err:
            raise CannotConnectError(
                f"Cannot reach gateway at {normalized_host} over {mode.upper()} "
                f"(:{primary_port}) or {alt_mode.upper()} (:{alt_effective_port})"
            ) from alt_err

        saved_port = (
            DEFAULT_PORT
            if port in (DEFAULT_PORT, DEFAULT_UDP_PORT, DEFAULT_TCP_PORT) and fallback_port is None
            else alt_effective_port
        )
        return ProbeResult(
            host=normalized_host,
            transport=alt_mode,
            port=saved_port,
            effective_port=alt_effective_port,
            gateway_addr=gw,
            gateway_uid=uid,
            discovered_units=units,
            rtt_ms=rtt,
            fell_back=True,
        )

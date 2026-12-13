"""Zero-dependency asyncio UDP (:43708) and TCP (:9999) sessions for ZhongHong VRF gateways."""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import random
import re
import socket
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from . import protocol as P
from .protocol import (
    DEFAULT_GATEWAY_ADDR,
    DEFAULT_PORT,
    DEFAULT_TCP_PORT,
    DEFAULT_UDP_PORT,
    TRANSPORT_TCP,
    TRANSPORT_UDP,
)

_LOGGER = logging.getLogger(__name__)
READ_CHUNK = 1024
UDP_BUS_POLL_EVERY = 30
_AUTO_PORTS = (DEFAULT_PORT, DEFAULT_UDP_PORT, DEFAULT_TCP_PORT)
_CLEANUPS: set[asyncio.Future[Any]] = set()
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$",
    re.ASCII,
)


def _noop(*_: Any) -> None:
    pass


def _resolve_port(transport: str, port: int = 0) -> int:
    if port > 0:
        return port
    return DEFAULT_UDP_PORT if transport == TRANSPORT_UDP else DEFAULT_TCP_PORT


def _tcp_gateway_addr(addr: int) -> int:
    return addr if addr > 0 else P.DEFAULT_TCP_GATEWAY_ADDR


def _udp_candidates(primary: int) -> tuple[int, ...]:
    if primary in (0, 1):
        return (primary, 1 - primary)
    return (primary, 0, 1)


def _settle_future(fut: asyncio.Future[Any] | None) -> None:
    if fut is None:
        return
    if not fut.done():
        fut.cancel()
    elif not fut.cancelled():
        with contextlib.suppress(BaseException):
            _ = fut.exception()


def _propagate_task_error(task: asyncio.Task[None], default_msg: str) -> BaseException:
    if not task.cancelled():
        exc = task.exception()
        if exc is not None:
            return exc
    return ConnectionError(default_msg)


class InvalidHostError(ValueError):
    """Configured gateway host or IP address is syntactically invalid."""


class CannotConnectError(ConnectionError):
    """Gateway is unreachable over UDP or TCP."""


def validate_host(host: str) -> str:
    """Validate and normalize an IPv4/IPv6 literal or DNS hostname."""
    cleaned = (host or "").strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise InvalidHostError("Host must not be empty")
    if "/" in cleaned or "\\" in cleaned:
        raise InvalidHostError(f"Invalid host: {host!r}")
    if cleaned.startswith("[") and cleaned.endswith("]"):
        try:
            addr = ipaddress.ip_address(cleaned[1:-1])
        except ValueError as exc:
            raise InvalidHostError(f"Invalid IPv6 host: {host!r}") from exc
        if addr.version != 6:
            raise InvalidHostError(f"Bracketed host must be IPv6: {host!r}")
        return str(addr)
    try:
        return str(ipaddress.ip_address(cleaned))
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

    def _next_delay(self) -> float:
        base = min(self.max_s, self.min_s * (self.factor ** min(max(self.attempt, 0), 30)))
        self.attempt += 1
        if self.spread > 0:
            return base * (1.0 - self.spread + 2.0 * self.spread * self.rng())
        return base

    def reset(self) -> None:
        self.attempt = 0

    def after_session(self, lasted_s: float) -> float:
        """Reset and return ``min_s`` after a stable session; otherwise return the next delay."""
        stable_s = min(15.0, max(0.2, self.max_s))
        if lasted_s >= stable_s:
            self.reset()
            return self.min_s
        return self._next_delay()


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
    """Close *writer* within *timeout* seconds, suppressing transport and timeout errors."""
    if writer is None:
        return
    with contextlib.suppress(OSError, RuntimeError):
        writer.close()
    with contextlib.suppress(TimeoutError, OSError, ConnectionError, RuntimeError):
        async with asyncio.timeout(timeout):
            await writer.wait_closed()


async def cancel_task(task: asyncio.Task[Any] | None) -> None:
    """Cancel *task* and await its completion."""
    if task is None:
        return
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def _retrieve_cleanup(fut: asyncio.Future[Any]) -> None:
    _CLEANUPS.discard(fut)
    _settle_future(fut)


async def finish_cleanup[T](aw: Awaitable[T], *, grace: float = 5.0) -> T:
    """Shield *aw* from cancellation and wait up to *grace* seconds before re-raising."""
    fut = asyncio.ensure_future(aw)
    if fut.done():
        return fut.result()
    _CLEANUPS.add(fut)
    fut.add_done_callback(_retrieve_cleanup)
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        if not fut.done():
            await asyncio.wait({fut}, timeout=grace)
        raise


def _create_task(
    coro: Any,
    name: str,
    factory: Callable[[Any, str], asyncio.Task[Any]] | None = None,
) -> asyncio.Task[Any]:
    if factory is not None:
        return factory(coro, name)
    loop = asyncio.get_running_loop()
    try:
        return loop.create_task(coro, name=name, eager_start=True)
    except TypeError:
        return loop.create_task(coro, name=name)


@dataclass(slots=True)
class GatewayConfig:
    """Transport, polling, probing, pacing, and backoff settings for a ZhongHong gateway."""

    host: str
    transport: str = TRANSPORT_UDP
    port: int = DEFAULT_PORT
    gateway_addr: int = DEFAULT_GATEWAY_ADDR
    connect_timeout: float = 5.0
    poll_interval: float = 1.0
    probe_interval: float = 3.0
    probe_timeout: float = 5.0
    max_probe_failures: int = 3
    ack_timeout: float = 3.0
    stall_timeout: float = 2.0
    min_command_gap: float = 0.1
    backoff_min: float = 1.0
    backoff_max: float = 60.0

    @property
    def effective_port(self) -> int:
        return _resolve_port(self.transport, self.port)

    @property
    def gateway_key(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.effective_port}"


class _UdpProtocol(asyncio.DatagramProtocol):
    __slots__ = ("_owner", "_transport")

    def __init__(self, owner: ZhongHongUdpClient) -> None:
        self._owner = owner
        self._transport: asyncio.BaseTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if self._transport is None or self._owner._transport is self._transport:
            self._owner._on_datagram(data)

    def error_received(self, exc: Exception) -> None:
        if self._transport is None or self._owner._transport is self._transport:
            self._owner._on_udp_error(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if self._transport is not None and self._owner._transport is not self._transport:
            return
        if exc is not None:
            self._owner._on_udp_error(exc)
        elif self._owner._transport is self._transport and self._transport is not None:
            self._owner._on_udp_error(ConnectionResetError("UDP transport closed"))


def _pop_ack(acks: dict[bytes, deque[asyncio.Future[None]]], raw: bytes) -> None:
    queue = acks.get(raw)
    if queue is None:
        return
    while queue:
        fut = queue.popleft()
        if not queue:
            del acks[raw]
        if not fut.done():
            fut.set_result(None)
            return


def _discard_ack(
    acks: dict[bytes, deque[asyncio.Future[None]]],
    raw: bytes,
    fut: asyncio.Future[None],
) -> None:
    queue = acks.get(raw)
    if queue is not None:
        with contextlib.suppress(ValueError):
            queue.remove(fut)
        if not queue:
            acks.pop(raw, None)
    _settle_future(fut)


def _fail_all_acks(acks: dict[bytes, deque[asyncio.Future[None]]], msg: str) -> None:
    for queue in acks.values():
        for fut in queue:
            if not fut.done():
                fut.set_exception(ConnectionError(msg))
            else:
                _settle_future(fut)
    acks.clear()


class _GatewaySession:
    """Shared lifecycle, paced command queue, ACK matching, and query helpers."""

    __slots__ = (
        "_acks",
        "_backoff",
        "_clock",
        "_cmd_lock",
        "_last_cmd_ts",
        "_on_frame",
        "_on_rtt",
        "_on_state",
        "_stopped",
        "_task",
        "_task_factory",
        "active_gateway",
        "cfg",
        "connected",
        "frames",
        "gateway_uid",
        "last_probe_rtt_ms",
        "last_rx",
        "probe_failures",
        "probes",
        "sessions",
    )

    _task_prefix: str = "zhonghong_local"
    _close_msg: str = "ZhongHong session closed"
    _not_connected_msg: str = "ZhongHong gateway not connected"
    _echo_timeout_msg: str = "ZhongHong gateway did not echo command"

    def __init__(
        self,
        cfg: GatewayConfig,
        *,
        initial_gateway: int,
        on_frame: Callable[[P.Frame], None],
        on_state: Callable[[bool, str], None] | None = None,
        on_rtt: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        task_factory: Callable[[Any, str], asyncio.Task[Any]] | None = None,
    ) -> None:
        self.cfg = cfg
        self._on_frame = on_frame
        self._on_state = on_state or _noop
        self._on_rtt = on_rtt or _noop
        self._clock = clock
        self._task_factory = task_factory
        self._backoff = Backoff(cfg.backoff_min, cfg.backoff_max)
        self._task: asyncio.Task[None] | None = None
        self._stopped = True
        self._cmd_lock = asyncio.Lock()
        self._last_cmd_ts: float | None = None
        self._acks: dict[bytes, deque[asyncio.Future[None]]] = {}

        self.connected = False
        self.active_gateway = initial_gateway
        self.gateway_uid: str | None = None
        self.last_rx: float | None = None
        self.sessions = 0
        self.frames = 0
        self.probes = 0
        self.probe_failures = 0
        self.last_probe_rtt_ms: float | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def _dropped_bytes(self) -> int:
        return 0

    def _spawn_task(self, coro: Any, name: str) -> asyncio.Task[Any]:
        return _create_task(coro, name, self._task_factory)

    async def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._task = self._spawn_task(
            self._run(), f"{self._task_prefix}:{self.cfg.gateway_key}"
        )

    async def stop(self) -> None:
        self._stopped = True
        task, self._task = self._task, None
        await finish_cleanup(self._shutdown(task))

    async def _shutdown(self, task: asyncio.Task[None] | None) -> None:
        try:
            await cancel_task(task)
        finally:
            await self._close_with("")

    async def _run(self) -> None:
        while not self._stopped:
            t0 = self._clock()
            err = ""
            try:
                await self._session()
            except asyncio.CancelledError:
                await self._close_with("")
                raise
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            await self._close_with(err)
            if self._stopped:
                break
            await asyncio.sleep(self._backoff.after_session(self._clock() - t0))

    async def _session(self) -> None:
        raise NotImplementedError

    async def _close_with(self, err: str) -> None:
        raise NotImplementedError

    def _is_link_ready(self) -> bool:
        raise NotImplementedError

    async def _send_frame(self, data: bytes) -> float:
        raise NotImplementedError

    def _close_acks_and_notify(self, err: str) -> None:
        was_connected = self.connected
        self.connected = False
        _fail_all_acks(self._acks, err or self._close_msg)
        if was_connected or err:
            try:
                self._on_state(False, err or "closed")
            except Exception:
                pass

    def _record_rtt(self, started_at: float, now: float | None = None) -> None:
        ms = max(0.0, ((self._clock() if now is None else now) - started_at) * 1000.0)
        self.last_probe_rtt_ms = ms
        self._on_rtt(ms)

    def _emit_frames(
        self, frames: list[P.Frame] | tuple[P.Frame, ...], *, update_active_per_frame: bool = False
    ) -> None:
        acks = self._acks
        on_frame = self._on_frame
        control_fns = P.CONTROL_FUNCTIONS
        for frame in frames:
            self.frames += 1
            if update_active_per_frame:
                self.active_gateway = frame.gateway
            if acks and frame.function in control_fns:
                raw = frame.raw
                if len(raw) == 7:
                    _pop_ack(acks, raw[1:6])
            try:
                on_frame(frame)
            except Exception:
                pass

    async def send_command(
        self, function: int, value: int, outdoor: int, indoor: int
    ) -> float:
        """Send one paced control frame, await its 7-byte echo, and return RTT in ms."""
        if not self.connected or not self._is_link_ready():
            raise ConnectionError(self._not_connected_msg)
        fut: asyncio.Future[None] | None = None
        ack_key = b""
        try:
            async with self._cmd_lock:
                if self._last_cmd_ts is not None and self.cfg.min_command_gap > 0:
                    gap = self.cfg.min_command_gap - (self._clock() - self._last_cmd_ts)
                    if gap > 0:
                        await asyncio.sleep(gap)
                if not self.connected or not self._is_link_ready():
                    raise ConnectionError(self._not_connected_msg)
                frame = P.command(self.active_gateway, function, value, outdoor, indoor)
                ack_key = frame[1:6]
                fut = asyncio.get_running_loop().create_future()
                acks = self._acks
                bucket = acks.get(ack_key)
                if bucket is None:
                    bucket = deque()
                    acks[ack_key] = bucket
                bucket.append(fut)
                t0 = await self._send_frame(frame)
                self._last_cmd_ts = self._clock()
            try:
                async with asyncio.timeout(self.cfg.ack_timeout):
                    await fut
            except TimeoutError:
                raise TimeoutError(self._echo_timeout_msg) from None
            fut = None
            return max(0.0, (self._clock() - t0) * 1000.0)
        finally:
            if ack_key and fut is not None:
                _discard_ack(self._acks, ack_key, fut)

    async def query_all(self) -> None:
        await self._send_frame(P.query_all(self.active_gateway))

    async def query_bus(self) -> None:
        await self._send_frame(P.query_bus(self.active_gateway))

    async def query_unit(self, outdoor: int, indoor: int) -> None:
        await self._send_frame(P.query_one(self.active_gateway, outdoor, indoor))

    async def query_faults(self) -> None:
        await self._send_frame(P.query_faults(self.active_gateway))

    def stats(self) -> dict[str, Any]:
        """Return diagnostic session counters and link metadata."""
        out: dict[str, Any] = {
            "sessions": self.sessions,
            "frames": self.frames,
            "probes": self.probes,
            "probe_failures": self.probe_failures,
            "active_gateway": self.active_gateway,
            "connected": self.connected,
            "dropped_bytes": self._dropped_bytes,
        }
        if self.gateway_uid:
            out["gateway_uid"] = self.gateway_uid
        return out


class ZhongHongUdpClient(_GatewaySession):
    """Connected-UDP session (:43708) with gateway probing, UID discovery, and idle polling."""

    _task_prefix = "zhonghong_local_udp"
    _close_msg = "ZhongHong UDP session closed"
    _not_connected_msg = "ZhongHong UDP gateway not connected"
    _echo_timeout_msg = "ZhongHong gateway did not echo UDP command"

    __slots__ = (
        "_awaiting_uid",
        "_create_endpoint",
        "_got_frame_flag",
        "_last_dgram",
        "_last_dgram_frame",
        "_probe_sent_at",
        "_rx_flag",
        "_rx_waiter",
        "_sleep_waiter",
        "_transport",
        "_udp_error",
        "dropped_bytes",
    )

    def __init__(
        self,
        cfg: GatewayConfig,
        *,
        on_frame: Callable[[P.Frame], None],
        on_state: Callable[[bool, str], None] | None = None,
        on_rtt: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        create_endpoint: Callable[..., Any] | None = None,
        task_factory: Callable[[Any, str], asyncio.Task[Any]] | None = None,
    ) -> None:
        super().__init__(
            cfg,
            initial_gateway=cfg.gateway_addr,
            on_frame=on_frame,
            on_state=on_state,
            on_rtt=on_rtt,
            clock=clock,
            task_factory=task_factory,
        )
        self._create_endpoint = create_endpoint
        self._transport: asyncio.DatagramTransport | None = None
        self._rx_waiter: asyncio.Future[None] | None = None
        self._sleep_waiter: asyncio.Future[None] | None = None
        self._udp_error: Exception | None = None
        self._probe_sent_at: float | None = None
        self._rx_flag = False
        self._got_frame_flag = False
        self._awaiting_uid = True
        self._last_dgram: bytes | None = None
        self._last_dgram_frame: P.Frame | None = None
        self.dropped_bytes = 0

    @property
    def _dropped_bytes(self) -> int:
        return self.dropped_bytes

    def _clear_waiters(self) -> None:
        _settle_future(self._rx_waiter)
        _settle_future(self._sleep_waiter)
        self._rx_waiter = None
        self._sleep_waiter = None

    async def _close_with(self, err: str) -> None:
        self._close_acks_and_notify(err)
        self._clear_waiters()
        self._udp_error = None
        self._last_dgram = None
        self._last_dgram_frame = None
        tr, self._transport = self._transport, None
        if tr is not None:
            tr.close()

    def _is_link_ready(self) -> bool:
        return self._transport is not None and not self._transport.is_closing()

    def _sendto(self, data: bytes) -> None:
        tr = self._transport
        if tr is None or tr.is_closing():
            raise ConnectionError(self._not_connected_msg)
        tr.sendto(data)

    async def _send_frame(self, data: bytes) -> float:
        t0 = self._clock()
        self._sendto(data)
        return t0

    async def _await_waiter(self, attr: str, timeout: float) -> None:
        fut = asyncio.get_running_loop().create_future()
        setattr(self, attr, fut)
        try:
            async with asyncio.timeout(timeout):
                await fut
        finally:
            if getattr(self, attr) is fut:
                setattr(self, attr, None)
            _settle_future(fut)

    async def _wait_rx(self, timeout: float, *, handshake: bool = False) -> None:
        if self._udp_error is not None:
            raise self._udp_error
        if self._got_frame_flag if handshake else self._rx_flag:
            return
        await self._await_waiter("_rx_waiter", timeout)

    async def _sleep(self, delay: float) -> None:
        if self._udp_error is not None:
            raise self._udp_error
        with contextlib.suppress(TimeoutError):
            await self._await_waiter("_sleep_waiter", delay)

    async def _session(self) -> None:
        cfg = self.cfg
        loop = asyncio.get_running_loop()
        create = self._create_endpoint or loop.create_datagram_endpoint
        async with asyncio.timeout(cfg.connect_timeout):
            tr, _ = await create(
                lambda: _UdpProtocol(self), remote_addr=(cfg.host, cfg.effective_port)
            )
        if self._stopped:
            tr.close()
            raise ConnectionError(self._close_msg)
        self._transport = tr
        self._udp_error = None
        self._got_frame_flag = False
        self._rx_flag = False
        self._awaiting_uid = self.gateway_uid is None
        self._last_dgram = None
        self._last_dgram_frame = None
        self._last_cmd_ts = None
        self.active_gateway = cfg.gateway_addr

        primary = cfg.gateway_addr
        candidate_cmds = tuple((P.query_bus(gw), P.query_all(gw)) for gw in _udp_candidates(primary))
        primary_cmds = candidate_cmds[:1]
        uid_cmd = P.query_gateway_id()
        deadline = self._clock() + cfg.connect_timeout
        round_idx = 0
        while not self._got_frame_flag:
            rem = deadline - self._clock()
            if rem <= 0:
                raise TimeoutError("No UDP reply from ZhongHong gateway")
            self._probe_sent_at = self._clock()
            if self.gateway_uid is None:
                self._sendto(uid_cmd)
            for bus_pkt, all_pkt in primary_cmds if round_idx == 0 else candidate_cmds:
                self._sendto(bus_pkt)
                self._sendto(all_pkt)
            wait_s = min(0.35 if round_idx == 0 else 0.5, rem)
            round_idx += 1
            with contextlib.suppress(TimeoutError):
                await self._wait_rx(wait_s, handshake=True)
        self._awaiting_uid = False
        await self._poll_loop()

    async def _poll_loop(self) -> None:
        cfg = self.cfg
        poll_num = 0
        cached_gw = -1
        all_pkt = b""
        bus_pkt = b""
        while not self._stopped:
            idle = self._clock() - (self.last_rx or 0.0)
            if idle < cfg.poll_interval:
                await self._sleep(cfg.poll_interval - idle)
                continue
            poll_num += 1
            gw = self.active_gateway
            if gw != cached_gw:
                cached_gw = gw
                all_pkt = P.query_all(gw)
                bus_pkt = P.query_bus(gw)
            sent = self._clock()
            self.probes += 1
            self._rx_flag = False
            if poll_num % UDP_BUS_POLL_EVERY == 0:
                self._sendto(bus_pkt)
            self._sendto(all_pkt)
            try:
                await self._wait_rx(cfg.probe_timeout)
            except TimeoutError:
                self.probe_failures += 1
                if self.probe_failures >= cfg.max_probe_failures:
                    raise TimeoutError(
                        f"No answer to {self.probe_failures} UDP polls"
                    ) from None
                continue
            self._record_rtt(sent)

    def _wake_rx(self, now: float) -> None:
        self.last_rx = now
        self.probe_failures = 0
        self._got_frame_flag = True
        self._rx_flag = True
        waiter = self._rx_waiter
        if waiter is not None and not waiter.done():
            waiter.set_result(None)

    def _on_datagram(self, data: bytes) -> None:
        cached = self._last_dgram_frame
        if self.connected and cached is not None and data == self._last_dgram:
            self._wake_rx(self._clock())
            self.frames += 1
            try:
                self._on_frame(cached)
            except Exception:
                pass
            return

        expected_gw = self.active_gateway if self.connected else None
        frames, uid, dropped = P.decode_datagram(
            data, expected_gw, expect_uid=self._awaiting_uid
        )
        if dropped:
            self.dropped_bytes += dropped
        if uid is not None:
            self.gateway_uid = uid
        if not frames:
            return
        gw0 = frames[0].gateway
        if (
            dropped == 0
            and uid is None
            and len(frames) == 1
            and frames[0].function == P.FN_STATUS
        ):
            self._last_dgram = data
            self._last_dgram_frame = frames[0]
        else:
            self._last_dgram = None
            self._last_dgram_frame = None
        now = self._clock()
        if self.active_gateway != gw0:
            self.active_gateway = gw0
        if self._awaiting_uid:
            self._awaiting_uid = False
        if not self.connected:
            self.sessions += 1
            self.connected = True
            self._on_state(True, "")
            if self._probe_sent_at is not None:
                self._record_rtt(self._probe_sent_at, now)
        self._wake_rx(now)
        self._emit_frames(frames)

    def _on_udp_error(self, exc: Exception) -> None:
        if self._udp_error is None:
            self._udp_error = exc
        for waiter in (self._rx_waiter, self._sleep_waiter):
            if waiter is not None and not waiter.done():
                waiter.set_exception(exc)


class ZhongHongTcpClient(_GatewaySession):
    """Async persistent TCP gateway session (:9999) with handshake and health probes."""

    _task_prefix = "zhonghong_local_tcp"
    _close_msg = "ZhongHong TCP connection closed"
    _not_connected_msg = "ZhongHong TCP gateway not connected"
    _echo_timeout_msg = "ZhongHong gateway did not echo TCP command"

    __slots__ = (
        "_got_all",
        "_got_bus",
        "_got_frame",
        "_last_sync_at",
        "_last_tx_ts",
        "_open",
        "_reader",
        "_rx",
        "_write_lock",
        "_writer",
        "decoder",
    )

    def __init__(
        self,
        cfg: GatewayConfig,
        *,
        on_frame: Callable[[P.Frame], None],
        on_state: Callable[[bool, str], None] | None = None,
        on_rtt: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        open_connection: Callable[..., Any] | None = None,
        task_factory: Callable[[Any, str], asyncio.Task[Any]] | None = None,
    ) -> None:
        super().__init__(
            cfg,
            initial_gateway=_tcp_gateway_addr(cfg.gateway_addr),
            on_frame=on_frame,
            on_state=on_state,
            on_rtt=on_rtt,
            clock=clock,
            task_factory=task_factory,
        )
        self._open = open_connection or asyncio.open_connection
        self._write_lock = asyncio.Lock()
        self._got_frame = asyncio.Event()
        self._got_bus = asyncio.Event()
        self._got_all = asyncio.Event()
        self._rx = asyncio.Event()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._last_sync_at: float = 0.0
        self._last_tx_ts: float | None = None
        self.decoder = P.FrameReader(None)

    @property
    def _dropped_bytes(self) -> int:
        return self.decoder.dropped

    async def _close_with(self, err: str) -> None:
        self._close_acks_and_notify(err)
        writer, self._writer = self._writer, None
        self._reader = None
        await safe_close_writer(writer)

    def _is_link_ready(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def _send_frame(self, data: bytes, *, clear_rx: bool = False) -> float:
        async with self._write_lock:
            writer = self._writer
            if writer is None or writer.is_closing():
                raise ConnectionError(self._not_connected_msg)
            if self._last_tx_ts is not None and self.cfg.min_command_gap > 0:
                tx_gap = min(0.08, self.cfg.min_command_gap) - (
                    self._clock() - self._last_tx_ts
                )
                if tx_gap > 0:
                    await asyncio.sleep(tx_gap)
                    writer = self._writer
                    if writer is None or writer.is_closing():
                        raise ConnectionError(self._not_connected_msg)
            if clear_rx:
                self._rx.clear()
            t0 = self._clock()
            writer.write(data)
            try:
                async with asyncio.timeout(self.cfg.ack_timeout):
                    await writer.drain()
            except (TimeoutError, OSError):
                with contextlib.suppress(OSError, RuntimeError):
                    writer.close()
                raise
            self._last_tx_ts = self._clock()
            return t0

    async def _session(self) -> None:
        cfg = self.cfg
        t0 = self._clock()
        async with asyncio.timeout(cfg.connect_timeout):
            reader, writer = await self._open(cfg.host, cfg.effective_port)
        if self._stopped:
            await safe_close_writer(writer)
            raise ConnectionError(self._close_msg)
        self._reader, self._writer = reader, writer
        configure_tcp_socket(writer)

        self.decoder = P.FrameReader(None)
        self.active_gateway = _tcp_gateway_addr(cfg.gateway_addr)
        self._got_frame.clear()
        self._got_bus.clear()
        self._got_all.clear()
        self._rx.clear()
        self._last_cmd_ts = None
        self._last_tx_ts = None
        self._last_sync_at = 0.0
        self.sessions += 1
        self.probe_failures = 0
        self.last_rx = self._clock()
        self.connected = True
        self._on_state(True, "")
        self._record_rtt(t0, self.last_rx)

        reader_task = self._spawn_task(
            self._read_loop(reader), f"{self._task_prefix}_rx:{cfg.gateway_key}"
        )
        probe_task: asyncio.Task[None] | None = None
        try:
            await self._send_frame(P.query_bus(self.active_gateway))
            await self._wait_handshake(
                self._got_bus, reader_task, min(2.0, cfg.connect_timeout * 0.35)
            )
            if not reader_task.done():
                if self._got_frame.is_set():
                    await self._send_frame(P.query_all(self.active_gateway))
                    await self._wait_handshake(
                        self._got_all, reader_task, min(2.0, cfg.connect_timeout * 0.40)
                    )
                else:
                    await self._send_frame(P.query_all(self.active_gateway))
                    await self._wait_handshake(
                        self._got_frame, reader_task, min(1.5, cfg.connect_timeout * 0.25)
                    )
                    if not self._got_frame.is_set() and not reader_task.done():
                        alt = 0 if self.active_gateway != 0 else 1
                        await self._send_frame(P.query_bus(alt))
                        await self._wait_handshake(
                            self._got_bus, reader_task, min(1.0, cfg.connect_timeout * 0.15)
                        )
                        if not reader_task.done() and not self._got_all.is_set():
                            gw_target = self.active_gateway if self._got_frame.is_set() else alt
                            await self._send_frame(P.query_all(gw_target))
                            await self._wait_handshake(
                                self._got_all, reader_task, min(1.5, cfg.connect_timeout * 0.20)
                            )

            if reader_task.done():
                raise _propagate_task_error(reader_task, "ZhongHong TCP session ended")

            probe_task = self._spawn_task(
                self._probe_loop(), f"{self._task_prefix}_probe:{cfg.gateway_key}"
            )
            done, _ = await asyncio.wait(
                {reader_task, probe_task}, return_when=asyncio.FIRST_COMPLETED
            )
            raise _propagate_task_error(next(iter(done)), "ZhongHong TCP session ended")
        finally:
            with contextlib.suppress(Exception):
                await cancel_task(probe_task)
            with contextlib.suppress(Exception):
                await cancel_task(reader_task)

    async def _wait_handshake(
        self, ev: asyncio.Event, reader_task: asyncio.Task[None], timeout: float
    ) -> None:
        if reader_task.done() or ev.is_set() or timeout <= 0:
            return
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                await ev.wait()

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        decoder = self.decoder
        feed = decoder.feed
        resync = decoder.resync
        read = reader.read
        rx = self._rx
        clock = self._clock
        deliver = self._deliver
        stall_timeout = self.cfg.stall_timeout
        try:
            while True:
                if decoder.pending:
                    try:
                        async with asyncio.timeout(stall_timeout):
                            chunk = await read(READ_CHUNK)
                    except TimeoutError:
                        deliver(resync())
                        continue
                else:
                    chunk = await read(READ_CHUNK)
                if not chunk:
                    raise ConnectionResetError("Gateway closed the TCP connection")
                self.last_rx = clock()
                rx.set()
                deliver(feed(chunk))
        finally:
            self._got_frame.set()
            self._got_bus.set()
            self._got_all.set()
            rx.set()

    def _deliver(self, frames: list[P.Frame]) -> None:
        if not frames:
            return
        got_frame = self._got_frame
        got_bus = self._got_bus
        got_all = self._got_all
        decoder = self.decoder
        need_frame = not got_frame.is_set()
        need_bus = not got_bus.is_set()
        need_all = not got_all.is_set()
        need_gw = decoder.gateway is None
        clock = self._clock
        fn_status = P.FN_STATUS
        st_bus = P.ST_BUS
        st_all = P.ST_ALL
        for frame in frames:
            if frame.function == fn_status:
                if need_frame:
                    got_frame.set()
                    need_frame = False
                if need_gw:
                    decoder.gateway = frame.gateway
                    need_gw = False
                ctl = frame.control
                if ctl == st_bus:
                    if need_bus:
                        got_bus.set()
                        need_bus = False
                elif ctl == st_all:
                    if need_all:
                        got_all.set()
                        need_all = False
                    self._last_sync_at = clock()
            elif not need_gw and need_frame:
                got_frame.set()
                need_frame = False
        self._emit_frames(frames, update_active_per_frame=True)

    async def _probe_loop(self) -> None:
        cfg = self.cfg
        while True:
            since_sync = self._clock() - self._last_sync_at
            if since_sync < cfg.probe_interval:
                await asyncio.sleep(cfg.probe_interval - since_sync)
                continue
            if self._last_cmd_ts is not None:
                cmd_idle = self._clock() - self._last_cmd_ts
                if cmd_idle < 0.35:
                    await asyncio.sleep(0.35 - cmd_idle)
                    continue
            sent = self._clock()
            self._last_sync_at = sent
            self.probes += 1
            await self._send_frame(P.query_all(self.active_gateway), clear_rx=True)
            try:
                async with asyncio.timeout(cfg.probe_timeout):
                    await self._rx.wait()
            except TimeoutError:
                self.probe_failures += 1
                if self.probe_failures >= cfg.max_probe_failures:
                    raise TimeoutError(
                        f"No answer to {self.probe_failures} TCP health probes"
                    ) from None
                continue
            self.probe_failures = 0
            self._record_rtt(sent)


# Gateway live probe


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Gateway probe outcome with transport, endpoint, gateway identity, unit count, and RTT."""

    host: str
    transport: str
    port: int
    effective_port: int
    gateway_addr: int
    gateway_uid: str | None
    discovered_units: int
    rtt_ms: float
    fell_back: bool = False


def _count_discovered_units(frames: list[P.Frame]) -> int:
    addrs: set[tuple[int, int]] = set()
    add = addrs.add
    for frame in frames:
        if frame.control == P.ST_BUS:
            for p in frame.presence():
                if p.online != P.ONLINE_OFF:
                    add((p.outdoor, p.indoor))
        else:
            for s in frame.statuses():
                if not s.is_offline:
                    add((s.outdoor, s.indoor))
    return len(addrs)


async def _probe_udp_once(
    host: str,
    port: int,
    gateway_addr: int,
    timeout: float,
) -> tuple[int, str | None, int, float]:
    """Probe UDP endpoint once; return ``(active_gw, uid, unit_count, rtt_ms)``."""
    loop = asyncio.get_running_loop()
    got = asyncio.Event()
    frames_seen: list[P.Frame] = []
    gateway_uid: str | None = None
    probe_error: Exception | None = None

    class _ProbeProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: Any) -> None:
            nonlocal gateway_uid
            frames, uid, _ = P.decode_datagram(data, None, expect_uid=gateway_uid is None)
            if uid is not None:
                gateway_uid = uid
            if frames:
                frames_seen.extend(frames)
                got.set()

        def error_received(self, exc: Exception) -> None:
            nonlocal probe_error
            if probe_error is None:
                probe_error = exc
            got.set()

    t0 = time.monotonic()
    async with asyncio.timeout(timeout):
        tr, _ = await loop.create_datagram_endpoint(_ProbeProto, remote_addr=(host, port))
    try:
        cands = _udp_candidates(gateway_addr)
        primary_cmds = ((P.query_bus(cands[0]), P.query_all(cands[0])),)
        candidate_cmds: tuple[tuple[bytes, bytes], ...] | None = None
        uid_cmd = P.query_gateway_id()
        deadline = t0 + timeout
        round_idx = 0
        while not frames_seen:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            got.clear()
            if gateway_uid is None:
                tr.sendto(uid_cmd)
            if round_idx == 0:
                cmds = primary_cmds
            else:
                if candidate_cmds is None:
                    candidate_cmds = tuple((P.query_bus(gw), P.query_all(gw)) for gw in cands)
                cmds = candidate_cmds
            for bus_pkt, all_pkt in cmds:
                tr.sendto(bus_pkt)
                tr.sendto(all_pkt)
            wait_s = min(0.35, timeout * 0.45) if round_idx == 0 else min(0.5, rem)
            round_idx += 1
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(min(wait_s, rem)):
                    await got.wait()
            if probe_error is not None and not frames_seen:
                if gateway_uid is None:
                    raise probe_error
                break
        if not frames_seen and gateway_uid is None:
            raise CannotConnectError(f"No UDP reply from {host}:{port}")
        rtt_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
        detected_gw = frames_seen[0].gateway if frames_seen else gateway_addr
        return (
            detected_gw,
            gateway_uid,
            _count_discovered_units(frames_seen),
            rtt_ms,
        )
    finally:
        tr.close()


async def _probe_tcp_once(
    host: str,
    port: int,
    gateway_addr: int,
    timeout: float,
) -> tuple[int, str | None, int, float]:
    """Probe TCP endpoint across candidate gateway addresses and close the socket on exit."""
    t0 = time.monotonic()
    async with asyncio.timeout(timeout):
        reader, writer = await asyncio.open_connection(host, port)
    try:
        configure_tcp_socket(writer)
        decoder = P.FrameReader(None)
        first_gw = _tcp_gateway_addr(gateway_addr)
        alt_gw = 0
        raw_steps: list[tuple[int, bytes, float]] = [
            (first_gw, P.query_bus(first_gw), 0.42),
            (first_gw, P.query_all(first_gw), 0.23),
            (alt_gw, P.query_bus(alt_gw), 0.15),
            (alt_gw, P.query_all(alt_gw), 0.10),
        ]
        if gateway_addr == 0:
            raw_steps.append((2, P.query_bus(2), 0.10))
        total_w = sum(w for _, _, w in raw_steps)
        steps = [(gw, req, w / total_w) for gw, req, w in raw_steps]

        frames_seen: list[P.Frame] = []
        raw_rx = bytearray()
        reconnected = False
        deadline = t0 + timeout

        async def _reopen_and_send(req: bytes) -> bool:
            nonlocal reader, writer, decoder, reconnected
            overall_rem = deadline - time.monotonic()
            if reconnected or overall_rem <= 0.25:
                return False
            reconnected = True
            await safe_close_writer(writer)
            await asyncio.sleep(min(0.15, overall_rem * 0.2))
            open_rem = deadline - time.monotonic()
            if open_rem <= 0.05:
                return False
            try:
                async with asyncio.timeout(open_rem):
                    reader, writer = await asyncio.open_connection(host, port)
                configure_tcp_socket(writer)
                decoder = P.FrameReader(None)
                raw_rx.clear()
                drain_rem = deadline - time.monotonic()
                if drain_rem <= 0.01:
                    return False
                writer.write(req)
                async with asyncio.timeout(drain_rem):
                    await writer.drain()
                return True
            except (OSError, EOFError, TimeoutError):
                return False

        aborted = False
        for idx, (gw, req, weight) in enumerate(steps):
            if aborted:
                break
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            step_budget = rem if idx == len(steps) - 1 else min(rem, max(0.04, timeout * weight))
            step_deadline = min(deadline, time.monotonic() + step_budget)

            try:
                writer.write(req)
                async with asyncio.timeout(max(0.05, step_deadline - time.monotonic())):
                    await writer.drain()
            except (OSError, EOFError, TimeoutError):
                if not await _reopen_and_send(req):
                    break
                step_deadline = min(deadline, time.monotonic() + step_budget)

            while True:
                step_rem = step_deadline - time.monotonic()
                if step_rem <= 0:
                    break
                try:
                    async with asyncio.timeout(max(0.01, step_rem)):
                        chunk = await reader.read(READ_CHUNK)
                except TimeoutError:
                    break
                except (OSError, EOFError):
                    chunk = b""

                if not chunk:
                    if await _reopen_and_send(req):
                        step_deadline = min(deadline, time.monotonic() + step_budget)
                        continue
                    aborted = True
                    break

                raw_space = 512 - len(raw_rx)
                if raw_space > 0:
                    raw_rx.extend(chunk if len(chunk) <= raw_space else memoryview(chunk)[:raw_space])
                frames_seen.extend(decoder.feed(chunk))
                if frames_seen or decoder.heartbeats > 0:
                    rtt_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
                    detected_gw = frames_seen[0].gateway if frames_seen else gw
                    return detected_gw, None, _count_discovered_units(frames_seen), rtt_ms
                if raw_space > 0:
                    empty_gw = P.is_empty_status_frame(raw_rx)
                    if empty_gw is not None:
                        rtt_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
                        return empty_gw, None, 0, rtt_ms

        _LOGGER.warning(
            "ZhongHong TCP probe to %s:%d connected without valid frame after %.2fs "
            "(rx_bytes=%d, sample=%s)",
            host,
            port,
            time.monotonic() - t0,
            len(raw_rx),
            raw_rx[:64].hex(),
        )
        raise CannotConnectError(f"No valid ZhongHong frame from TCP {host}:{port}")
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
    tcp_timeout: float | None = None,
) -> ProbeResult:
    """Validate *host* and probe the gateway, falling back to the alternate transport if permitted."""
    normalized_host = validate_host(host)
    mode = transport if transport in (TRANSPORT_UDP, TRANSPORT_TCP) else TRANSPORT_UDP
    if not 0 <= port <= 65535 or not 0 <= gateway_addr <= 255:
        raise CannotConnectError("Port or gateway address out of valid range")

    eff_tcp_timeout = timeout if tcp_timeout is None else tcp_timeout

    def _run_probe(m: str, eff_port: int) -> Awaitable[tuple[int, str | None, int, float]]:
        probe_fn = _probe_udp_once if m == TRANSPORT_UDP else _probe_tcp_once
        probe_tmo = timeout if m == TRANSPORT_UDP else eff_tcp_timeout
        return probe_fn(normalized_host, eff_port, gateway_addr, probe_tmo)

    primary_port = _resolve_port(mode, port)
    try:
        gw, uid, units, rtt = await _run_probe(mode, primary_port)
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
        if fallback_port is None and port not in _AUTO_PORTS:
            raise CannotConnectError(str(primary_err) or "Gateway probe failed") from primary_err

        alt_mode = TRANSPORT_TCP if mode == TRANSPORT_UDP else TRANSPORT_UDP
        alt_effective_port = (
            fallback_port if fallback_port is not None else _resolve_port(alt_mode)
        )
        try:
            gw, uid, units, rtt = await _run_probe(alt_mode, alt_effective_port)
        except (OSError, TimeoutError, CannotConnectError) as alt_err:
            raise CannotConnectError(
                f"Cannot reach gateway at {normalized_host} over {mode.upper()} "
                f"(:{primary_port}) or {alt_mode.upper()} (:{alt_effective_port})"
            ) from alt_err

        saved_port = (
            DEFAULT_PORT if port in _AUTO_PORTS and fallback_port is None else alt_effective_port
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

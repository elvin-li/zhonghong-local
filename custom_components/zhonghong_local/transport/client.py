"""Zero-dependency asyncio UDP (:43708) and TCP (:9999) sessions for ZhongHong VRF gateways."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass
import ipaddress
import logging
import random
import re
import socket
import time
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
_CLEANUPS: set[asyncio.Future[Any]] = set()
_HOSTNAME_RE: re.Pattern[str] | None = None


def _hostname_re() -> re.Pattern[str]:
    global _HOSTNAME_RE
    if _HOSTNAME_RE is None:
        _HOSTNAME_RE = re.compile(
            r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$"
        )
    return _HOSTNAME_RE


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
    if cleaned.startswith("[") and cleaned.endswith("]"):
        inner = cleaned[1:-1]
        try:
            addr = ipaddress.ip_address(inner)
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
    if not _hostname_re().match(cleaned) or cleaned.replace(".", "").isdigit():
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
        """Reset after a healthy session, otherwise return exponential jittered backoff."""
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
    """Close an asyncio StreamWriter cleanly without propagating transport errors."""
    if writer is None:
        return
    with contextlib.suppress(OSError, RuntimeError):
        writer.close()
    with contextlib.suppress(TimeoutError, OSError, ConnectionError, RuntimeError):
        async with asyncio.timeout(timeout):
            await writer.wait_closed()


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
    """Connection parameters for a ZhongHong local VRF gateway."""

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


def _pop_ack(acks: dict[bytes, deque[asyncio.Future[None]]], raw: bytes) -> None:
    queue = acks.get(raw)
    while queue:
        fut = queue.popleft()
        if not queue:
            acks.pop(raw, None)
        if not fut.done():
            fut.set_result(None)
            return
    acks.pop(raw, None)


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
    if fut.done() and not fut.cancelled():
        with contextlib.suppress(BaseException):
            _ = fut.exception()
    elif not fut.done():
        fut.cancel()


def _fail_all_acks(acks: dict[bytes, deque[asyncio.Future[None]]], msg: str) -> None:
    for queue in acks.values():
        for fut in queue:
            if not fut.done():
                fut.set_exception(ConnectionError(msg))
            elif not fut.cancelled():
                with contextlib.suppress(BaseException):
                    _ = fut.exception()
    acks.clear()


class _GatewaySession:
    """Shared lifecycle, paced command queue, ack tracking, and query helpers."""

    __slots__ = (
        "_acks",
        "_backoff",
        "_clock",
        "_cmd_lock",
        "_last_cmd_ts",
        "_on_frame",
        "_on_rtt",
        "_on_state",
        "_probe_sent_at",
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
        self._on_state = on_state or (lambda _c, _e: None)
        self._on_rtt = on_rtt or (lambda _ms: None)
        self._clock = clock
        self._task_factory = task_factory
        self._backoff = Backoff(cfg.backoff_min, cfg.backoff_max)
        self._task: asyncio.Task[None] | None = None
        self._stopped = True
        self._cmd_lock = asyncio.Lock()
        self._last_cmd_ts: float | None = None
        self._probe_sent_at: float | None = None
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
        await cancel_task(task)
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
        if was_connected:
            self._on_state(False, err or "closed")
        elif err:
            self._on_state(False, err)
        _fail_all_acks(self._acks, err or self._close_msg)

    def _emit_frames(
        self, frames: list[P.Frame], *, update_active_per_frame: bool = False
    ) -> None:
        for frame in frames:
            self.frames += 1
            if update_active_per_frame:
                self.active_gateway = frame.gateway
            if self._acks and frame.function in P.CONTROL_FUNCTIONS:
                raw = frame.raw
                if len(raw) == 7:
                    _pop_ack(self._acks, raw[1:6])
            try:
                self._on_frame(frame)
            except Exception:
                pass

    async def send_command(
        self, function: int, value: int, outdoor: int, indoor: int
    ) -> float:
        """Send one control frame (paced by min_command_gap) and await its 7-byte echo."""
        if not self.connected or not self._is_link_ready():
            raise ConnectionError(self._not_connected_msg)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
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
                self._acks.setdefault(ack_key, deque()).append(fut)
                t0 = await self._send_frame(frame)
                self._last_cmd_ts = self._clock()
            try:
                async with asyncio.timeout(self.cfg.ack_timeout):
                    await fut
            except TimeoutError:
                raise TimeoutError(self._echo_timeout_msg) from None
            return max(0.0, (self._clock() - t0) * 1000.0)
        finally:
            if ack_key:
                _discard_ack(self._acks, ack_key, fut)

    async def query_all(self) -> None:
        await self._send_frame(P.query_all(self.active_gateway))

    async def query_bus(self) -> None:
        await self._send_frame(P.query_bus(self.active_gateway))

    async def query_unit(self, outdoor: int, indoor: int) -> None:
        await self._send_frame(P.query_one(self.active_gateway, outdoor, indoor))

    async def query_faults(self) -> None:
        await self._send_frame(P.query_faults(self.active_gateway))

    def _base_stats(self) -> dict[str, Any]:
        return {
            "sessions": self.sessions,
            "frames": self.frames,
            "probes": self.probes,
            "probe_failures": self.probe_failures,
            "active_gateway": self.active_gateway,
            "connected": self.connected,
        }


class ZhongHongUdpClient(_GatewaySession):
    """Async connected-UDP gateway session (default port 43708).

    Works on local-only firmwares where TCP 9999 is closed, auto-detects the gateway
    address byte (``0`` vs ``1``), learns the 16-byte hardware UID, syncs all indoor units
    every ``poll_interval`` seconds, and accepts unsolicited datagrams at any time.
    """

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
        self._rx_flag = False
        self._got_frame_flag = False
        self._awaiting_uid = True
        self._last_dgram: bytes | None = None
        self._last_dgram_frame: P.Frame | None = None
        self.dropped_bytes = 0

    def _clear_waiters(self) -> None:
        for waiter in (self._rx_waiter, self._sleep_waiter):
            if waiter is None:
                continue
            if not waiter.done():
                waiter.cancel()
            elif not waiter.cancelled():
                with contextlib.suppress(BaseException):
                    _ = waiter.exception()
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

    def _sendto(self, data: bytes) -> float:
        tr = self._transport
        if tr is None or tr.is_closing():
            raise ConnectionError(self._not_connected_msg)
        t0 = self._clock()
        tr.sendto(data)
        return t0

    async def _send_frame(self, data: bytes) -> float:
        return self._sendto(data)

    async def _wait_rx(self, timeout: float, *, handshake: bool = False) -> None:
        if self._udp_error is not None:
            raise self._udp_error
        if self._got_frame_flag if handshake else self._rx_flag:
            return
        fut = asyncio.get_running_loop().create_future()
        self._rx_waiter = fut
        try:
            async with asyncio.timeout(timeout):
                await fut
        finally:
            if self._rx_waiter is fut:
                self._rx_waiter = None
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                with contextlib.suppress(BaseException):
                    _ = fut.exception()

    async def _sleep(self, delay: float) -> None:
        if self._udp_error is not None:
            raise self._udp_error
        if delay <= 0:
            return
        fut = asyncio.get_running_loop().create_future()
        self._sleep_waiter = fut
        try:
            async with asyncio.timeout(delay):
                await fut
        except TimeoutError:
            return
        finally:
            if self._sleep_waiter is fut:
                self._sleep_waiter = None
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                with contextlib.suppress(BaseException):
                    _ = fut.exception()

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
        self._clear_waiters()
        self._udp_error = None
        self._got_frame_flag = False
        self._rx_flag = False
        self._awaiting_uid = self.gateway_uid is None
        self._last_dgram = None
        self._last_dgram_frame = None
        self._last_cmd_ts = None
        self.active_gateway = cfg.gateway_addr

        primary = cfg.gateway_addr
        candidates = [primary, *(alt for alt in (0, 1) if alt != primary)]
        deadline = self._clock() + cfg.connect_timeout
        round_idx = 0
        while not self._got_frame_flag:
            rem = deadline - self._clock()
            if rem <= 0:
                raise TimeoutError("No UDP reply from ZhongHong gateway")
            self._probe_sent_at = self._clock()
            if self.gateway_uid is None:
                self._sendto(P.query_gateway_id())
            targets = (primary,) if round_idx == 0 else candidates
            for gw in targets:
                self._sendto(P.query_bus(gw))
                self._sendto(P.query_all(gw))
            wait_s = min(0.35 if round_idx == 0 else 0.5, rem)
            round_idx += 1
            with contextlib.suppress(TimeoutError):
                await self._wait_rx(wait_s, handshake=True)
        self._awaiting_uid = False
        await self._poll_loop()

    async def _poll_loop(self) -> None:
        cfg = self.cfg
        poll_num = 0
        while not self._stopped:
            idle = self._clock() - (self.last_rx or 0.0)
            if idle < cfg.poll_interval:
                await self._sleep(cfg.poll_interval - idle)
                continue
            poll_num += 1
            sent = self._clock()
            self.probes += 1
            self._rx_flag = False
            if poll_num % UDP_BUS_POLL_EVERY == 0:
                self._sendto(P.query_bus(self.active_gateway))
            self._sendto(P.query_all(self.active_gateway))
            try:
                await self._wait_rx(cfg.probe_timeout)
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
        cached = self._last_dgram_frame
        if self.connected and cached is not None and data == self._last_dgram:
            self.last_rx = self._clock()
            self.probe_failures = 0
            self._awaiting_uid = False
            self._got_frame_flag = True
            self._rx_flag = True
            if self._rx_waiter is not None and not self._rx_waiter.done():
                self._rx_waiter.set_result(None)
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
        self.dropped_bytes += dropped
        if uid is not None:
            self.gateway_uid = uid
        if not frames:
            return
        if len(frames) == 1 and frames[0].function == P.FN_STATUS:
            self._last_dgram = data
            self._last_dgram_frame = frames[0]
        else:
            self._last_dgram = None
            self._last_dgram_frame = None
        now = self._clock()
        self.last_rx = now
        self.active_gateway = frames[0].gateway
        self.probe_failures = 0
        self._awaiting_uid = False
        if not self.connected:
            self.sessions += 1
            self.connected = True
            self._on_state(True, "")
            if self._probe_sent_at is not None:
                self.last_probe_rtt_ms = max(0.0, (now - self._probe_sent_at) * 1000.0)
                self._on_rtt(self.last_probe_rtt_ms)
        self._got_frame_flag = True
        self._rx_flag = True
        if self._rx_waiter is not None and not self._rx_waiter.done():
            self._rx_waiter.set_result(None)
        self._emit_frames(frames)

    def _on_udp_error(self, exc: Exception) -> None:
        if self._udp_error is None:
            self._udp_error = exc
        for waiter in (self._rx_waiter, self._sleep_waiter):
            if waiter is not None and not waiter.done():
                waiter.set_exception(exc)

    def stats(self) -> dict[str, Any]:
        out = self._base_stats()
        out["dropped_bytes"] = self.dropped_bytes
        if self.gateway_uid:
            out["gateway_uid"] = self.gateway_uid
        return out


class ZhongHongTcpClient(_GatewaySession):
    """Async persistent TCP gateway session (default port 9999)."""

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
        initial_gw = cfg.gateway_addr if cfg.gateway_addr > 0 else P.DEFAULT_TCP_GATEWAY_ADDR
        super().__init__(
            cfg,
            initial_gateway=initial_gw,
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

    async def _close_with(self, err: str) -> None:
        self._close_acks_and_notify(err)
        writer, self._writer = self._writer, None
        self._reader = None
        await safe_close_writer(writer)

    def _is_link_ready(self) -> bool:
        return self._writer is not None

    async def _write(self, data: bytes, *, clear_rx: bool = False) -> float:
        async with self._write_lock:
            writer = self._writer
            if writer is None:
                raise ConnectionError(self._not_connected_msg)
            if self._last_tx_ts is not None and self.cfg.min_command_gap > 0:
                tx_gap = min(0.08, self.cfg.min_command_gap) - (
                    self._clock() - self._last_tx_ts
                )
                if tx_gap > 0:
                    await asyncio.sleep(tx_gap)
                    writer = self._writer
                    if writer is None:
                        raise ConnectionError(self._not_connected_msg)
            if clear_rx:
                self._rx.clear()
            t0 = self._clock()
            writer.write(data)
            async with asyncio.timeout(self.cfg.ack_timeout):
                await writer.drain()
            self._last_tx_ts = self._clock()
            return t0

    async def _send_frame(self, data: bytes) -> float:
        return await self._write(data)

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
        self.active_gateway = (
            P.DEFAULT_TCP_GATEWAY_ADDR if cfg.gateway_addr == 0 else cfg.gateway_addr
        )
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
        self.last_probe_rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._on_state(True, "")
        self._on_rtt(self.last_probe_rtt_ms)

        reader_task = self._spawn_task(
            self._read_loop(reader), f"{self._task_prefix}_rx:{cfg.gateway_key}"
        )
        probe_task: asyncio.Task[None] | None = None
        try:
            await self._write(P.query_bus(self.active_gateway))
            await self._wait_handshake(
                self._got_bus, reader_task, min(2.0, cfg.connect_timeout * 0.35)
            )
            if not reader_task.done():
                if self._got_bus.is_set() or self._got_frame.is_set():
                    await self._write(P.query_all(self.active_gateway))
                    await self._wait_handshake(
                        self._got_all, reader_task, min(2.0, cfg.connect_timeout * 0.40)
                    )
                else:
                    await self._write(P.query_all(self.active_gateway))
                    await self._wait_handshake(
                        self._got_frame, reader_task, min(1.5, cfg.connect_timeout * 0.25)
                    )
                    if not self._got_frame.is_set() and not reader_task.done():
                        alt = 0 if self.active_gateway != 0 else 1
                        await self._write(P.query_bus(alt))
                        await self._wait_handshake(
                            self._got_bus, reader_task, min(1.0, cfg.connect_timeout * 0.15)
                        )
                        if not reader_task.done() and not self._got_all.is_set():
                            gw_target = (
                                self.active_gateway if self._got_frame.is_set() else alt
                            )
                            await self._write(P.query_all(gw_target))
                            await self._wait_handshake(
                                self._got_all, reader_task, min(1.5, cfg.connect_timeout * 0.20)
                            )

            if reader_task.done():
                exc = reader_task.exception()
                if exc is not None:
                    raise exc
                raise ConnectionError("ZhongHong TCP session ended")

            probe_task = self._spawn_task(
                self._probe_loop(), f"{self._task_prefix}_probe:{cfg.gateway_key}"
            )
            done, _ = await asyncio.wait(
                {reader_task, probe_task}, return_when=asyncio.FIRST_COMPLETED
            )
            first_exc: BaseException | None = None
            for task in done:
                if task.cancelled():
                    continue
                exc = task.exception()
                if exc is not None and first_exc is None:
                    first_exc = exc
            if first_exc is not None:
                raise first_exc
            raise ConnectionError("ZhongHong TCP session ended")
        finally:
            with contextlib.suppress(Exception):
                await cancel_task(probe_task)
            with contextlib.suppress(Exception):
                await cancel_task(reader_task)

    async def _wait_handshake(
        self, ev: asyncio.Event, reader_task: asyncio.Task[None], timeout: float
    ) -> bool:
        if reader_task.done():
            return False
        if not ev.is_set() and timeout > 0:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(timeout):
                    await ev.wait()
        return not reader_task.done() and ev.is_set()

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                if self.decoder.pending:
                    try:
                        async with asyncio.timeout(self.cfg.stall_timeout):
                            chunk = await reader.read(READ_CHUNK)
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
        finally:
            self._got_frame.set()
            self._got_bus.set()
            self._got_all.set()
            self._rx.set()

    def _deliver(self, frames: list[P.Frame]) -> None:
        for frame in frames:
            if frame.function == P.FN_STATUS:
                self._got_frame.set()
                if self.decoder.gateway is None:
                    self.decoder.gateway = frame.gateway
                if frame.control == P.ST_BUS:
                    self._got_bus.set()
                elif frame.control == P.ST_ALL:
                    self._got_all.set()
                    self._last_sync_at = self._clock()
            elif self.decoder.gateway is not None:
                self._got_frame.set()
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
            await self._write(P.query_all(self.active_gateway), clear_rx=True)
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
            self.last_probe_rtt_ms = max(0.0, (self._clock() - sent) * 1000.0)
            self._on_rtt(self.last_probe_rtt_ms)

    def stats(self) -> dict[str, Any]:
        out = self._base_stats()
        out["dropped_bytes"] = self.decoder.dropped
        return out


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


def _count_discovered_units(frames: list[P.Frame]) -> int:
    addrs: set[tuple[int, int]] = set()
    for frame in frames:
        addrs.update(p.addr for p in frame.presence() if p.online != P.ONLINE_OFF)
        addrs.update(s.addr for s in frame.statuses() if not s.is_offline)
    return len(addrs)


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
            frames, uid, _ = P.decode_datagram(data, None, expect_uid=not uid_holder)
            if uid is not None:
                uid_holder.append(uid)
            if frames:
                frames_seen.extend(frames)
                got.set()

        def error_received(self, exc: Exception) -> None:
            errors.append(exc)
            got.set()

    t0 = time.monotonic()
    async with asyncio.timeout(timeout):
        tr, _ = await loop.create_datagram_endpoint(_ProbeProto, remote_addr=(host, port))
    try:
        candidates = [gateway_addr, *(alt for alt in (0, 1) if alt != gateway_addr)]
        deadline = t0 + timeout
        round_idx = 0
        while not frames_seen:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            if not uid_holder:
                tr.sendto(P.query_gateway_id())
            targets = (gateway_addr,) if round_idx == 0 else candidates
            for gw in targets:
                tr.sendto(P.query_bus(gw))
                tr.sendto(P.query_all(gw))
            wait_s = min(0.35, timeout * 0.45) if round_idx == 0 else min(0.5, rem)
            round_idx += 1
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(min(wait_s, rem)):
                    await got.wait()
            if errors and not frames_seen and not uid_holder:
                raise errors[0]
        if not frames_seen and not uid_holder:
            raise CannotConnectError(f"No UDP reply from {host}:{port}")
        rtt_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
        detected_gw = frames_seen[0].gateway if frames_seen else gateway_addr
        return (
            detected_gw,
            (uid_holder[0] if uid_holder else None),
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
    """Probe TCP port with single-frame RS485 pacing; closes socket before returning."""
    t0 = time.monotonic()
    async with asyncio.timeout(timeout):
        reader, writer = await asyncio.open_connection(host, port)
    try:
        configure_tcp_socket(writer)
        decoder = P.FrameReader(None)
        first_gw = P.DEFAULT_TCP_GATEWAY_ADDR if gateway_addr == 0 else gateway_addr
        alt_gw = 0 if first_gw != 0 else 1
        raw_steps: list[tuple[int, bytes, float]] = [
            (first_gw, P.query_bus(first_gw), 0.42),
            (first_gw, P.query_all(first_gw), 0.23),
            (alt_gw, P.query_bus(alt_gw), 0.15),
            (alt_gw, P.query_all(alt_gw), 0.10),
        ]
        if gateway_addr == 0 and 2 not in (first_gw, alt_gw):
            raw_steps.append((2, P.query_bus(2), 0.10))
        total_w = sum(w for _, _, w in raw_steps)
        steps = [(gw, req, w / total_w) for gw, req, w in raw_steps]

        frames_seen: list[P.Frame] = []
        raw_rx = bytearray()
        reconnected = False
        deadline = t0 + timeout

        async def _reopen_and_send(req: bytes) -> bool:
            nonlocal reader, writer, reconnected
            overall_rem = deadline - time.monotonic()
            if reconnected or overall_rem <= 0.25:
                return False
            reconnected = True
            await safe_close_writer(writer)
            await asyncio.sleep(min(0.15, overall_rem * 0.2))
            open_rem = deadline - time.monotonic()
            if open_rem <= 0.05:
                return False
            async with asyncio.timeout(open_rem):
                reader, writer = await asyncio.open_connection(host, port)
            configure_tcp_socket(writer)
            writer.write(req)
            drain_rem = deadline - time.monotonic()
            if drain_rem <= 0.01:
                return False
            async with asyncio.timeout(drain_rem):
                await writer.drain()
            return True

        for idx, (gw, req, weight) in enumerate(steps):
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            step_budget = rem if idx == len(steps) - 1 else min(rem, max(0.04, timeout * weight))
            step_deadline = time.monotonic() + step_budget

            try:
                writer.write(req)
                async with asyncio.timeout(max(0.05, step_deadline - time.monotonic())):
                    await writer.drain()
            except (OSError, EOFError):
                if not await _reopen_and_send(req):
                    break
                step_deadline = max(step_deadline, min(deadline, time.monotonic() + step_budget))

            while True:
                step_rem = min(step_deadline - time.monotonic(), deadline - time.monotonic())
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
                        step_deadline = max(step_deadline, min(deadline, time.monotonic() + step_budget))
                        continue
                    break

                if len(raw_rx) < 512:
                    raw_rx.extend(chunk[: 512 - len(raw_rx)])
                frames_seen.extend(decoder.feed(chunk))
                if frames_seen or decoder.heartbeats > 0:
                    rtt_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
                    detected_gw = frames_seen[0].gateway if frames_seen else gw
                    return detected_gw, None, _count_discovered_units(frames_seen), rtt_ms
                empty_gw = P.is_empty_status_frame(raw_rx)
                if empty_gw is not None:
                    rtt_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
                    return empty_gw, None, 0, rtt_ms

            if not frames_seen and decoder.heartbeats == 0 and raw_rx:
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
            bytes(raw_rx[:64]).hex(),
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
    """Validate *host* and probe the gateway, auto-falling back UDP 43708 <-> TCP 9999."""
    normalized_host = validate_host(host)
    mode = transport if transport in (TRANSPORT_UDP, TRANSPORT_TCP) else TRANSPORT_UDP
    if not 0 <= port <= 65535 or not 0 <= gateway_addr <= 255:
        raise CannotConnectError("Port or gateway address out of valid range")

    eff_tcp_timeout = timeout if tcp_timeout is None else tcp_timeout
    primary_port = (
        port
        if port > 0
        else (DEFAULT_UDP_PORT if mode == TRANSPORT_UDP else DEFAULT_TCP_PORT)
    )
    primary_fn = _probe_udp_once if mode == TRANSPORT_UDP else _probe_tcp_once
    primary_timeout = timeout if mode == TRANSPORT_UDP else eff_tcp_timeout

    try:
        gw, uid, units, rtt = await primary_fn(
            normalized_host, primary_port, gateway_addr, primary_timeout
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
        alt_timeout = timeout if alt_mode == TRANSPORT_UDP else eff_tcp_timeout
        try:
            gw, uid, units, rtt = await alt_fn(
                normalized_host, alt_effective_port, gateway_addr, alt_timeout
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

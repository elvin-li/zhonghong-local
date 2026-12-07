"""Runtime hub coordinating gateway state, auto-discovery, and optimistic VRF writes."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo

from ..const import (
    CONF_GATEWAY_ADDR,
    CONF_HOST,
    CONF_PORT,
    CONF_TRANSPORT,
    CONF_UNIT_NAMES,
    DEFAULT_GATEWAY_ADDR,
    DEFAULT_PORT,
    DOMAIN,
    GATEWAY_MODEL_TCP,
    GATEWAY_MODEL_UDP,
    MANUFACTURER,
    TRANSPORT_TCP,
    TRANSPORT_UDP,
    UNIT_MODEL,
    default_unit_name,
    infer_suggested_area,
    parse_unit_names,
)
from ..transport import (
    GatewayConfig,
    ZhongHongTcpClient,
    ZhongHongUdpClient,
    protocol as P,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class UnitState:
    """In-memory state and optimistic write window for a single VRF indoor unit."""

    outdoor: int
    indoor: int
    on: bool | None = None
    target_temp: int | None = None
    mode: int | None = None
    fan: int | None = None
    room_temp: float | None = None
    error_code: int = 0
    swing: int = 0
    fault_text: str | None = None
    online: bool = True
    bus_online: bool | None = None
    has_status: bool = False
    raw_status: bytes | None = None
    pending: dict[int, tuple[int, float]] = field(default_factory=dict)
    expire_timer: asyncio.TimerHandle | None = None

    @property
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)

    @property
    def address_str(self) -> str:
        return f"{self.outdoor}-{self.indoor}"

    def _pending_raw(self, fn: int) -> int | None:
        pend = self.pending.get(fn)
        return None if pend is None else pend[0]

    @property
    def effective_on(self) -> bool | None:
        raw = self._pending_raw(P.FN_POWER)
        return bool(raw & 1) if raw is not None else self.on

    @property
    def effective_target_temp(self) -> int | None:
        raw = self._pending_raw(P.FN_TARGET)
        return raw if raw is not None else self.target_temp

    @property
    def effective_mode(self) -> int | None:
        raw = self._pending_raw(P.FN_MODE)
        return raw if raw is not None else self.mode

    @property
    def effective_fan(self) -> int | None:
        raw = self._pending_raw(P.FN_FAN)
        return raw if raw is not None else self.fan

    @property
    def effective_swing(self) -> int:
        raw = self._pending_raw(P.FN_SWING)
        return raw if raw is not None else self.swing


class ZhongHongHub:
    """Manages one ZhongHong VRF gateway and all indoor units on its RS-485 bus."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        confirm_window: float = 8.0,
        offline_grace: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        client_override: ZhongHongUdpClient | ZhongHongTcpClient | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self._clock = clock
        self._confirm_window = confirm_window
        self._offline_grace = offline_grace

        merged: dict[str, Any] = {**entry.data, **entry.options}
        host = str(merged[CONF_HOST]).strip()
        transport = str(merged.get(CONF_TRANSPORT, TRANSPORT_UDP)).lower()
        if transport not in (TRANSPORT_UDP, TRANSPORT_TCP):
            transport = TRANSPORT_UDP
        port = int(merged.get(CONF_PORT, DEFAULT_PORT) or DEFAULT_PORT)
        gateway_addr = int(merged.get(CONF_GATEWAY_ADDR, DEFAULT_GATEWAY_ADDR) or 0)
        raw_names = merged.get(CONF_UNIT_NAMES, "")
        try:
            self.unit_names = parse_unit_names(raw_names)
        except ValueError:
            self.unit_names = {}

        probe_timeout = 2.0 if transport == TRANSPORT_UDP else 10.0
        self.cfg = GatewayConfig(
            host=host,
            transport=transport,
            port=port,
            gateway_addr=gateway_addr,
            probe_timeout=probe_timeout,
        )

        self.units: dict[tuple[int, int], UnitState] = {}
        self.initial_sync = asyncio.Event()
        self.last_error: str = ""
        self.rtt_ms: float | None = None
        self.rtt_ewma_ms: float | None = None

        self._unit_listeners: list[Callable[[tuple[int, int]], None]] = []
        self._state_listeners: dict[tuple[int, int] | None, list[Callable[[], None]]] = {}
        self._offline_timer: asyncio.TimerHandle | None = None
        self._stopped = False
        self._last_all_payload: bytes | None = None
        self._pending_addrs: set[tuple[int, int]] = set()
        self._last_active_gw: int | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._fault_query_cooldown: float = 0.0

        if client_override is not None:
            self.client: ZhongHongUdpClient | ZhongHongTcpClient = client_override
        elif transport == TRANSPORT_UDP:
            self.client = ZhongHongUdpClient(
                self.cfg,
                on_frame=self._on_frame,
                on_state=self._on_connection_state,
                on_rtt=self._on_rtt,
                clock=clock,
            )
        else:
            self.client = ZhongHongTcpClient(
                self.cfg,
                on_frame=self._on_frame,
                on_state=self._on_connection_state,
                on_rtt=self._on_rtt,
                clock=clock,
            )

        # Pre-register configured units so RestoreEntity restores state on startup
        for addr in sorted(self.unit_names):
            self.units[addr] = UnitState(outdoor=addr[0], indoor=addr[1])

    @property
    def gateway_id(self) -> str:
        return f"{self.entry.entry_id}_gateway"

    @property
    def connected(self) -> bool:
        return self.client.connected

    def unit_display_name(self, outdoor: int, indoor: int) -> str:
        return self.unit_names.get((outdoor, indoor)) or default_unit_name(outdoor, indoor)

    def gateway_device_info(self) -> DeviceInfo:
        model = (
            GATEWAY_MODEL_UDP
            if self.cfg.transport == TRANSPORT_UDP
            else GATEWAY_MODEL_TCP
        )
        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, self.gateway_id)},
            "manufacturer": MANUFACTURER,
            "model": model,
            "name": self.entry.title or "ZhongHong Local VRF",
        }
        if self.client.gateway_uid:
            kw["serial_number"] = self.client.gateway_uid
        return DeviceInfo(**kw)

    def unit_device_info(self, outdoor: int, indoor: int) -> DeviceInfo:
        name = self.unit_display_name(outdoor, indoor)
        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, f"{self.entry.entry_id}_{outdoor}_{indoor}")},
            "via_device": (DOMAIN, self.gateway_id),
            "manufacturer": MANUFACTURER,
            "model": UNIT_MODEL,
            "name": name,
        }
        area = infer_suggested_area(name)
        if area:
            kw["suggested_area"] = area
        return DeviceInfo(**kw)

    def register_gateway_device(self) -> None:
        """Ensure the parent VRF gateway hub device exists in HA's device registry."""
        dev_reg = dr.async_get(self.hass)
        info = self.gateway_device_info()
        dev_reg.async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers=info["identifiers"],
            manufacturer=info.get("manufacturer"),
            model=info.get("model"),
            name=info.get("name"),
        )

    async def async_start(self, *, initial_wait: float = 1.5) -> None:
        """Start the background UDP/TCP client and wait briefly for initial unit sync."""
        self._stopped = False
        self.register_gateway_device()
        await self.client.start()
        if initial_wait > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.initial_sync.wait(), timeout=initial_wait)

    async def async_stop(self) -> None:
        """Cleanly shut down timers, background tasks, and socket sessions."""
        self._stopped = True
        self._cancel_offline_timer()
        tasks = list(self._bg_tasks)
        self._bg_tasks.clear()
        for task in tasks:
            task.cancel()
        for unit in self.units.values():
            if unit.expire_timer is not None:
                unit.expire_timer.cancel()
                unit.expire_timer = None
            unit.pending.clear()
            unit.raw_status = None
        self._pending_addrs.clear()
        self._last_all_payload = None
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            try:
                await self.client.stop()
            finally:
                self._pending_addrs.clear()
                self._last_all_payload = None

    # -------------------------------------------------------------- subscriptions

    def async_add_unit_listener(
        self, listener: Callable[[tuple[int, int]], None]
    ) -> Callable[[], None]:
        """Subscribe to newly discovered indoor unit addresses."""
        self._unit_listeners.append(listener)

        def _remove() -> None:
            if listener in self._unit_listeners:
                self._unit_listeners.remove(listener)

        return _remove

    def async_add_state_listener(
        self, addr: tuple[int, int] | None, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Subscribe to state updates for *addr* (or gateway updates when ``None``)."""
        bucket = self._state_listeners.setdefault(addr, [])
        bucket.append(listener)

        def _remove() -> None:
            if listener in bucket:
                bucket.remove(listener)

        return _remove

    def _notify_state(self, addr: tuple[int, int] | None) -> None:
        for listener in list(self._state_listeners.get(addr, ())):
            with contextlib.suppress(Exception):
                listener()

    def _notify_new_unit(self, addr: tuple[int, int]) -> None:
        for listener in list(self._unit_listeners):
            with contextlib.suppress(Exception):
                listener(addr)

    # -------------------------------------------------------------- frame handling

    def _ensure_unit(self, outdoor: int, indoor: int) -> tuple[UnitState, bool]:
        addr = (outdoor, indoor)
        unit = self.units.get(addr)
        if unit is not None:
            return unit, False
        unit = UnitState(outdoor=outdoor, indoor=indoor)
        self.units[addr] = unit
        return unit, True

    def _schedule_fault_query(self) -> None:
        if self._stopped or not self.client.connected:
            return
        now = self._clock()
        if now < self._fault_query_cooldown:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._fault_query_cooldown = now + 5.0
        task = loop.create_task(self._async_query_faults())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _async_query_faults(self) -> None:
        with contextlib.suppress(TimeoutError, ConnectionError, OSError):
            await self.client.query_faults()

    def _on_frame(self, frame: P.Frame) -> None:
        if frame.function != P.FN_STATUS:
            return

        gw_changed = self.client.active_gateway != self._last_active_gw
        if (
            frame.control == P.ST_ALL
            and not self._pending_addrs
            and frame.payload == self._last_all_payload
            and self.initial_sync.is_set()
        ):
            if gw_changed:
                self._last_active_gw = self.client.active_gateway
                self._notify_state(None)
            return

        new_addrs: list[tuple[int, int]] = []
        p = frame.payload

        if frame.control == P.ST_BUS:
            self._last_all_payload = None
            seen_addrs: set[tuple[int, int]] = set()
            for i in range(0, len(p) - 2, 3):
                addr = (p[i], p[i + 1])
                online_byte = p[i + 2]
                seen_addrs.add(addr)
                online = online_byte != P.ONLINE_OFF
                unit = self.units.get(addr)
                if unit is None:
                    if online_byte == P.ONLINE_OK:
                        unit, created = self._ensure_unit(*addr)
                        unit.bus_online = True
                        unit.online = True
                        if created:
                            new_addrs.append(addr)
                else:
                    unit.bus_online = online
                    if unit.online != online:
                        unit.online = online
                        unit.raw_status = None
                        self._notify_state(addr)

            if seen_addrs:
                for addr, unit in self.units.items():
                    if addr not in seen_addrs:
                        unit.bus_online = False
                        if unit.online:
                            unit.online = False
                            unit.raw_status = None
                            self._notify_state(addr)
                self.initial_sync.set()

        elif frame.control == P.ST_FAULT:
            self._last_all_payload = None
            for fault in frame.faults():
                unit = self.units.get(fault.addr)
                new_txt = fault.code or None
                if unit is not None and unit.fault_text != new_txt:
                    unit.fault_text = new_txt
                    self._notify_state(fault.addr)

        elif frame.control in (P.ST_ONE, P.ST_SOME, P.ST_ALL):
            need_fault_query = False
            for i in range(0, len(p) - 9, 10):
                addr = (p[i], p[i + 1])
                rec = p[i : i + 9]
                unit = self.units.get(addr)
                if (
                    unit is not None
                    and unit.online
                    and not unit.pending
                    and unit.raw_status == rec
                ):
                    continue

                st = P.UnitStatus(
                    outdoor=p[i],
                    indoor=p[i + 1],
                    on=bool(p[i + 2] & 1),
                    target=p[i + 3],
                    mode=p[i + 4],
                    fan=p[i + 5],
                    room=p[i + 6],
                    error=p[i + 7],
                    swing=p[i + 8],
                )
                if unit is None:
                    unit, created = self._ensure_unit(*addr)
                else:
                    created = False

                prev_err = unit.error_code
                changed = self._apply_unit_status(unit, st)
                if not unit.pending:
                    self._pending_addrs.discard(addr)
                    if unit.online:
                        unit.raw_status = rec
                if unit.error_code == 0:
                    if unit.fault_text is not None:
                        unit.fault_text = None
                        changed = True
                elif prev_err != unit.error_code and unit.fault_text is None:
                    need_fault_query = True

                if created:
                    new_addrs.append(addr)
                elif changed:
                    self._notify_state(addr)

            if need_fault_query:
                self._schedule_fault_query()
            self._last_all_payload = (
                p if frame.control == P.ST_ALL and not self._pending_addrs else None
            )
            self.initial_sync.set()

        for addr in new_addrs:
            self._notify_new_unit(addr)
            self._notify_state(addr)

        if gw_changed:
            self._last_active_gw = self.client.active_gateway
            self._notify_state(None)

    @staticmethod
    def _unit_snapshot(unit: UnitState) -> tuple[Any, ...]:
        return (
            unit.online,
            unit.has_status,
            unit.effective_on,
            unit.effective_target_temp,
            unit.effective_mode,
            unit.effective_fan,
            unit.effective_swing,
            unit.room_temp,
            unit.error_code,
            unit.fault_text,
        )

    def _apply_unit_status(self, unit: UnitState, st: P.UnitStatus) -> bool:
        now = self._clock()
        before = self._unit_snapshot(unit)

        unit.online = True
        unit.has_status = True
        unit.on = st.on
        if P.TEMP_MIN <= st.target <= P.TEMP_MAX:
            unit.target_temp = st.target
        elif st.target > 0 and unit.target_temp is None:
            unit.target_temp = st.target
        if st.mode in P.MODES:
            unit.mode = st.mode
        if st.fan in P.FANS:
            unit.fan = st.fan
        room_val = st.room - 256 if st.room >= 0x80 else st.room
        if -40 <= room_val <= 100:
            unit.room_temp = float(room_val)
        unit.error_code = st.error
        unit.swing = st.swing

        reported_by_fn: dict[int, int | None] = {
            P.FN_POWER: 1 if st.on else 0,
            P.FN_TARGET: unit.target_temp,
            P.FN_MODE: unit.mode,
            P.FN_FAN: unit.fan,
            P.FN_SWING: unit.swing,
        }
        for fn, (optimistic_raw, deadline) in list(unit.pending.items()):
            reported = reported_by_fn.get(fn)
            if reported == optimistic_raw or now >= deadline:
                del unit.pending[fn]

        if not unit.pending and unit.expire_timer is not None:
            unit.expire_timer.cancel()
            unit.expire_timer = None

        return before != self._unit_snapshot(unit)

    def _arm_pending_timer(self, unit: UnitState) -> None:
        if unit.expire_timer is not None or not unit.pending:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        earliest = min(deadline for _, deadline in unit.pending.values())
        delay = max(0.0, earliest - self._clock())
        unit.expire_timer = loop.call_later(delay, self._expire_pending, unit)

    def _expire_pending(self, unit: UnitState) -> None:
        unit.expire_timer = None
        now = self._clock()
        expired_any = False
        for fn, (_raw, deadline) in list(unit.pending.items()):
            if now >= deadline:
                del unit.pending[fn]
                expired_any = True
        unit.raw_status = None
        self._last_all_payload = None
        if not unit.pending:
            self._pending_addrs.discard(unit.addr)
        if expired_any:
            self._notify_state(unit.addr)
        self._arm_pending_timer(unit)

    # -------------------------------------------------------------- connection & RTT

    def _on_connection_state(self, connected: bool, error: str) -> None:
        if connected:
            self.last_error = ""
            self._cancel_offline_timer()
            self._notify_state(None)
            return
        if self._stopped:
            return
        self._last_all_payload = None
        self.last_error = error or "disconnected"
        self._notify_state(None)
        if self._offline_timer is None and any(u.online for u in self.units.values()):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self._mark_all_offline()
                return
            self._offline_timer = loop.call_later(
                self._offline_grace, self._mark_all_offline
            )

    def _mark_all_offline(self) -> None:
        self._offline_timer = None
        if self.client.connected:
            return
        self._last_all_payload = None
        for addr, unit in self.units.items():
            if unit.online:
                unit.online = False
                unit.raw_status = None
                self._notify_state(addr)
        self._notify_state(None)

    def _cancel_offline_timer(self) -> None:
        if self._offline_timer is not None:
            self._offline_timer.cancel()
            self._offline_timer = None

    def _on_rtt(self, rtt_ms: float) -> None:
        ms = max(0.0, float(rtt_ms))
        self.rtt_ms = ms
        if self.rtt_ewma_ms is None:
            self.rtt_ewma_ms = ms
        else:
            self.rtt_ewma_ms = 0.7 * self.rtt_ewma_ms + 0.3 * ms
        if self.client.connected and self.last_error:
            self.last_error = ""
        self._notify_state(None)

    # -------------------------------------------------------------- optimistic writes

    async def async_write_unit(
        self,
        outdoor: int,
        indoor: int,
        *,
        on: bool | None = None,
        mode: int | None = None,
        target_temp: float | int | None = None,
        fan: int | None = None,
        swing: int | None = None,
    ) -> None:
        """Apply optimistic state, send paced commands, and verify gateway echo."""
        addr = (outdoor, indoor)
        unit = self.units.get(addr)
        if unit is None:
            raise HomeAssistantError(f"Unknown ZhongHong indoor unit {outdoor}-{indoor}")
        if not self.client.connected:
            raise HomeAssistantError("ZhongHong VRF gateway is currently disconnected")

        commands: list[tuple[int, int]] = []
        if on is not None:
            commands.append((P.FN_POWER, 1 if on else 0))
        if mode is not None:
            if mode not in P.MODES:
                raise HomeAssistantError(f"Unsupported HVAC mode byte: 0x{mode:02x}")
            commands.append((P.FN_MODE, mode))
        if target_temp is not None:
            clamped = max(P.TEMP_MIN, min(P.TEMP_MAX, int(round(float(target_temp)))))
            commands.append((P.FN_TARGET, clamped))
        if fan is not None:
            if fan not in P.FANS:
                raise HomeAssistantError(f"Unsupported fan speed byte: 0x{fan:02x}")
            commands.append((P.FN_FAN, fan))
        if swing is not None:
            if isinstance(swing, bool) or not 0 <= swing <= 0xFF:
                raise HomeAssistantError(f"Unsupported swing byte: {swing!r}")
            commands.append((P.FN_SWING, swing))

        if not commands:
            return

        deadline = self._clock() + self._confirm_window
        for fn, raw_val in commands:
            unit.pending[fn] = (raw_val, deadline)
        unit.raw_status = None
        self._last_all_payload = None
        self._pending_addrs.add(addr)
        self._notify_state(addr)

        for idx, (fn, raw_val) in enumerate(commands):
            try:
                rtt = await self.client.send_command(fn, raw_val, outdoor, indoor)
            except (TimeoutError, ConnectionError, OSError) as exc:
                # Revert unconfirmed commands so UI stays synced on a failed write
                for rev_fn, _ in commands[idx:]:
                    unit.pending.pop(rev_fn, None)
                if unit.pending:
                    self._arm_pending_timer(unit)
                else:
                    self._pending_addrs.discard(addr)
                self._notify_state(addr)
                self.last_error = str(exc) or type(exc).__name__
                self._notify_state(None)
                raise HomeAssistantError(
                    f"Failed to control indoor unit {outdoor}-{indoor}: {exc}"
                ) from exc
            except BaseException:
                for rev_fn, _ in commands[idx:]:
                    unit.pending.pop(rev_fn, None)
                if unit.pending:
                    self._arm_pending_timer(unit)
                else:
                    self._pending_addrs.discard(addr)
                self._notify_state(addr)
                raise
            self._on_rtt(rtt)

        self._arm_pending_timer(unit)

"""Runtime hub coordinating gateway state, auto-discovery, and optimistic VRF writes."""
from __future__ import annotations

import asyncio
import contextlib
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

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
    merged_entry_config,
    parse_unit_names,
)
from ..transport import (
    GatewayConfig,
    ZhongHongTcpClient,
    ZhongHongUdpClient,
)
from ..transport import (
    protocol as P,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_PINYIN_KONG_DIAO_RE = re.compile(r"^(climate|sensor)\.kong_diao_(\d+)_(\d+)(.*)$")


def _tuple_remove(items: tuple[Any, ...], target: Any) -> tuple[Any, ...] | None:
    try:
        idx = items.index(target)
    except ValueError:
        return None
    return items[:idx] + items[idx + 1 :]


def _cancel_expire_timer(unit: UnitState) -> None:
    timer = unit.expire_timer
    if timer is not None:
        timer.cancel()
        unit.expire_timer = None


def _decode_room_temp(raw_room: int) -> float | None:
    val = raw_room - 256 if raw_room >= 0x80 else raw_room
    return float(val) if -40 <= val <= 100 else None


@dataclass(slots=True)
class UnitState:
    """In-memory state and optimistic write window for one VRF indoor unit."""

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
    addr: tuple[int, int] = field(init=False, repr=False, compare=False)
    addr_str: str = field(init=False)
    device_info: dr.DeviceInfo | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        self.addr = (self.outdoor, self.indoor)
        self.addr_str = f"{self.outdoor}-{self.indoor}"

    @property
    def effective_on(self) -> bool | None:
        pend = self.pending
        if pend and (item := pend.get(P.FN_POWER)) is not None:
            return bool(item[0] & 1)
        return self.on

    @property
    def effective_target_temp(self) -> int | None:
        pend = self.pending
        if pend and (item := pend.get(P.FN_TARGET)) is not None:
            return item[0]
        return self.target_temp

    @property
    def effective_mode(self) -> int | None:
        pend = self.pending
        if pend and (item := pend.get(P.FN_MODE)) is not None:
            return item[0]
        return self.mode

    @property
    def effective_fan(self) -> int | None:
        pend = self.pending
        if pend and (item := pend.get(P.FN_FAN)) is not None:
            return item[0]
        return self.fan

    @property
    def effective_swing(self) -> int:
        pend = self.pending
        if pend and (item := pend.get(P.FN_SWING)) is not None:
            return item[0]
        return self.swing


class _UnitUnsub:
    """Slotted idempotent unsubscribe handle for unit-discovery listeners."""

    __slots__ = ("_cb", "_hub")

    def __init__(
        self, hub: ZhongHongHub, cb: Callable[[tuple[int, int]], None]
    ) -> None:
        self._hub: ZhongHongHub | None = hub
        self._cb: Callable[[tuple[int, int]], None] | None = cb

    def __call__(self) -> None:
        hub, cb = self._hub, self._cb
        self._hub = None
        self._cb = None
        if hub is None or cb is None:
            return
        nxt = _tuple_remove(hub._unit_listeners, cb)
        if nxt is not None:
            hub._unit_listeners = nxt


class _StateUnsub:
    """Slotted idempotent unsubscribe handle for unit and gateway state listeners."""

    __slots__ = ("_addr", "_cb", "_listeners")

    def __init__(
        self,
        listeners: dict[tuple[int, int] | None, tuple[Callable[[], None], ...]],
        addr: tuple[int, int] | None,
        cb: Callable[[], None],
    ) -> None:
        self._listeners: dict[tuple[int, int] | None, tuple[Callable[[], None], ...]] | None = (
            listeners
        )
        self._addr = addr
        self._cb: Callable[[], None] | None = cb

    def __call__(self) -> None:
        listeners, cb = self._listeners, self._cb
        self._listeners = None
        self._cb = None
        if listeners is None or cb is None:
            return
        bucket = listeners.get(self._addr)
        if not bucket:
            return
        nxt = _tuple_remove(bucket, cb)
        if nxt is None:
            return
        if nxt:
            listeners[self._addr] = nxt
        else:
            listeners.pop(self._addr, None)


class ZhongHongHub:
    """Coordinates one ZhongHong VRF gateway and indoor units on its RS-485 bus."""

    __slots__ = (
        "_bg_tasks",
        "_bus_addrs",
        "_bus_known",
        "_bus_query_cooldown",
        "_clock",
        "_confirm_window",
        "_fault_query_cooldown",
        "_id_prefix",
        "_last_active_gw",
        "_last_all_payload",
        "_offline_grace",
        "_offline_timer",
        "_pending_addrs",
        "_pending_discovery",
        "_readback_delays",
        "_readback_tasks",
        "_rejected_bus_addrs",
        "_state_listeners",
        "_stopped",
        "_unit_listeners",
        "_via_device",
        "cfg",
        "client",
        "entry",
        "hass",
        "initial_sync",
        "last_error",
        "rtt_ewma_ms",
        "rtt_ms",
        "unit_names",
        "units",
    )

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        confirm_window: float = 10.0,
        offline_grace: float = 30.0,
        readback_delays: tuple[float, ...] = (0.7, 2.2),
        clock: Callable[[], float] = time.monotonic,
        client_override: ZhongHongUdpClient | ZhongHongTcpClient | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self._clock = clock
        self._confirm_window = confirm_window
        self._offline_grace = offline_grace
        self._readback_delays = readback_delays
        self._id_prefix = f"{entry.entry_id}_"

        merged = merged_entry_config(entry)
        host = str(merged[CONF_HOST]).strip()
        transport = str(merged.get(CONF_TRANSPORT, TRANSPORT_UDP)).lower()
        if transport not in (TRANSPORT_UDP, TRANSPORT_TCP):
            transport = TRANSPORT_UDP
        port = int(merged.get(CONF_PORT) or DEFAULT_PORT)
        gateway_addr = int(merged.get(CONF_GATEWAY_ADDR) or DEFAULT_GATEWAY_ADDR)
        try:
            self.unit_names = parse_unit_names(merged.get(CONF_UNIT_NAMES, ""))
        except ValueError:
            self.unit_names = {}

        self.cfg = GatewayConfig(
            host=host,
            transport=transport,
            port=port,
            gateway_addr=gateway_addr,
            probe_timeout=2.0 if transport == TRANSPORT_UDP else 10.0,
        )

        self.units: dict[tuple[int, int], UnitState] = {
            addr: UnitState(*addr) for addr in sorted(self.unit_names)
        }
        self.initial_sync = asyncio.Event()
        self.last_error = ""
        self.rtt_ms: float | None = None
        self.rtt_ewma_ms: float | None = None

        self._unit_listeners: tuple[Callable[[tuple[int, int]], None], ...] = ()
        self._state_listeners: dict[tuple[int, int] | None, tuple[Callable[[], None], ...]] = {}
        self._offline_timer: asyncio.TimerHandle | None = None
        self._stopped = False
        self._last_all_payload: bytes | None = None
        self._pending_addrs: set[tuple[int, int]] = set()
        self._bus_addrs: set[tuple[int, int]] = set()
        self._bus_known = False
        self._bus_query_cooldown = 0.0
        self._pending_discovery: dict[tuple[int, int], bytes] = {}
        self._rejected_bus_addrs: set[tuple[int, int]] = set()
        self._last_active_gw: int | None = None
        self._via_device = (DOMAIN, f"{self._id_prefix}gateway")
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._readback_tasks: dict[tuple[int, int], asyncio.Task[None]] = {}
        self._fault_query_cooldown = 0.0

        if client_override is not None:
            self.client: ZhongHongUdpClient | ZhongHongTcpClient = client_override
        else:
            client_cls = ZhongHongUdpClient if transport == TRANSPORT_UDP else ZhongHongTcpClient
            self.client = client_cls(
                self.cfg,
                on_frame=self._on_frame,
                on_state=self._on_connection_state,
                on_rtt=self._on_rtt,
                clock=clock,
                task_factory=self._spawn_bg_task,
            )

    def _spawn_bg_task(self, coro: Any, name: str) -> asyncio.Task[Any]:
        bg = getattr(self.hass, "async_create_background_task", None)
        if callable(bg):
            try:
                return bg(coro, name, eager_start=True)
            except TypeError:
                return bg(coro, name)
        return asyncio.get_running_loop().create_task(coro, name=name)

    def _spawn_tracked_task(self, coro_fn: Callable[[], Any], name: str) -> asyncio.Task[Any] | None:
        if self._stopped:
            return None
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return None
        task = self._spawn_bg_task(coro_fn(), name)
        if not task.done():
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
        return task

    @property
    def gateway_id(self) -> str:
        return self._via_device[1]

    @property
    def connected(self) -> bool:
        return self.client.connected

    def unit_display_name(self, outdoor: int, indoor: int) -> str:
        return self.unit_names.get((outdoor, indoor)) or default_unit_name(outdoor, indoor)

    def gateway_device_info(self) -> dr.DeviceInfo:
        model = GATEWAY_MODEL_UDP if self.cfg.transport == TRANSPORT_UDP else GATEWAY_MODEL_TCP
        info = dr.DeviceInfo(
            identifiers={(DOMAIN, self.gateway_id)},
            manufacturer=MANUFACTURER,
            model=model,
            name=self.entry.title or "ZhongHong Local VRF",
        )
        if self.client.gateway_uid:
            info["serial_number"] = self.client.gateway_uid
        return info

    def unit_device_info(self, outdoor: int, indoor: int) -> dr.DeviceInfo:
        addr = (outdoor, indoor)
        unit = self.units.get(addr)
        if unit is not None and unit.device_info is not None:
            return unit.device_info
        name = self.unit_display_name(outdoor, indoor)
        info = dr.DeviceInfo(
            identifiers={(DOMAIN, f"{self._id_prefix}{outdoor}_{indoor}")},
            via_device=self._via_device,
            manufacturer=MANUFACTURER,
            model=UNIT_MODEL,
            name=name,
        )
        area = infer_suggested_area(name)
        if area:
            info["suggested_area"] = area
        if unit is not None:
            unit.device_info = info
        return info

    def register_gateway_device(self) -> None:
        """Ensure parent VRF gateway device exists in Home Assistant device registry."""
        dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id,
            **self.gateway_device_info(),
        )

    async def async_start(self, *, initial_wait: float | None = None) -> None:
        """Register gateway device, normalize default IDs, start client, and await initial sync."""
        self._stopped = False
        self.initial_sync.clear()
        self.register_gateway_device()
        self.migrate_default_entity_ids()
        await self.client.start()
        wait_s = (
            (3.0 if self.cfg.transport == TRANSPORT_TCP else 1.5)
            if initial_wait is None
            else initial_wait
        )
        if wait_s > 0:
            try:
                await asyncio.wait_for(self.initial_sync.wait(), timeout=wait_s)
            except TimeoutError:
                pass
            except BaseException:
                await self.async_stop()
                raise

    @staticmethod
    def _parse_addr_suffix(suffix: str) -> tuple[int, int] | None:
        out_s, sep, ind_s = suffix.partition("_")
        if sep and out_s.isascii() and out_s.isdigit() and ind_s.isascii() and ind_s.isdigit():
            return (int(out_s), int(ind_s))
        return None

    def _parse_unit_device_addr(self, identifiers: Any) -> tuple[int, int] | None:
        prefix = self._id_prefix
        prefix_len = len(prefix)
        for dom, ident in identifiers:
            if dom != DOMAIN or not ident.startswith(prefix):
                continue
            addr = self._parse_addr_suffix(ident[prefix_len:])
            if addr is not None:
                return addr
        return None

    def _parse_unit_unique_id(self, unique_id: str) -> tuple[int, int] | None:
        prefix = self._id_prefix
        if not unique_id.startswith(prefix):
            return None
        return self._parse_addr_suffix(unique_id[len(prefix) :].removesuffix("_fault"))

    def migrate_default_entity_ids(self) -> None:
        """Rename default ``空调 X-Y`` devices to ``AC X-Y`` and ``kong_diao_*`` IDs to ``ac_*``."""
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        entry_id = self.entry.entry_id

        unit_names = self.unit_names
        for dev in dr.async_entries_for_config_entry(dev_reg, entry_id):
            if dev.name_by_user is not None or not dev.name or not dev.name.startswith("空调 "):
                continue
            addr = self._parse_unit_device_addr(dev.identifiers)
            if addr is None or addr in unit_names:
                continue
            out, ind = addr
            if dev.name == f"空调 {out}-{ind}":
                dev_reg.async_update_device(dev.id, name=default_unit_name(out, ind))

        for reg_entry in er.async_entries_for_config_entry(ent_reg, entry_id):
            if reg_entry.name is not None or "kong_diao_" not in reg_entry.entity_id:
                continue
            match = _PINYIN_KONG_DIAO_RE.match(reg_entry.entity_id)
            if not match:
                continue
            domain, out_s, ind_s, suffix = match.groups()
            addr = (int(out_s), int(ind_s))
            if addr in unit_names:
                continue
            if reg_entry.device_id:
                dev = dev_reg.async_get(reg_entry.device_id)
                if dev is not None and dev.name_by_user is not None:
                    continue
            new_id = f"{domain}.ac_{out_s}_{ind_s}{suffix}"
            if ent_reg.async_get(new_id) is None:
                ent_reg.async_update_entity(reg_entry.entity_id, new_entity_id=new_id)

    def _prune_orphan_registry_devices(self, online_bus_addrs: set[tuple[int, int]]) -> None:
        """Remove unconfigured registry devices and entities absent from runtime units and ST_BUS."""
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        entry_id = self.entry.entry_id
        keep_addrs = online_bus_addrs.union(self.units, self.unit_names)
        for dev in dr.async_entries_for_config_entry(dev_reg, entry_id):
            addr = self._parse_unit_device_addr(dev.identifiers)
            if addr is None or addr in keep_addrs:
                continue
            for ent in er.async_entries_for_device(
                ent_reg, dev.id, include_disabled_entities=True
            ):
                ent_reg.async_remove(ent.entity_id)
            dev_reg.async_remove_device(dev.id)

        for reg_entry in er.async_entries_for_config_entry(ent_reg, entry_id):
            addr = self._parse_unit_unique_id(reg_entry.unique_id)
            if addr is None or addr in keep_addrs:
                continue
            ent_reg.async_remove(reg_entry.entity_id)

    def _clear_transient_state(self) -> None:
        for task in self._readback_tasks.values():
            if not task.done():
                task.cancel()
        self._readback_tasks.clear()
        self._pending_addrs.clear()
        self._pending_discovery.clear()
        self._rejected_bus_addrs.clear()
        self._last_all_payload = None

    async def async_stop(self) -> None:
        """Stop timers, background tasks, and the transport client."""
        self._stopped = True
        self._cancel_offline_timer()
        tasks = list(self._bg_tasks)
        self._bg_tasks.clear()
        for task in tasks:
            task.cancel()
        for unit in self.units.values():
            _cancel_expire_timer(unit)
            unit.pending.clear()
            unit.raw_status = None
        self._clear_transient_state()
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            try:
                await self.client.stop()
            finally:
                self._clear_transient_state()

    # Subscriptions

    def async_add_unit_listener(
        self, listener: Callable[[tuple[int, int]], None]
    ) -> Callable[[], None]:
        """Register callback for newly discovered indoor unit addresses."""
        self._unit_listeners = (*self._unit_listeners, listener)
        return _UnitUnsub(self, listener)

    def async_add_state_listener(
        self, addr: tuple[int, int] | None, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Register callback for unit updates (*addr*) or gateway updates (``None``)."""
        cur = self._state_listeners.get(addr, ())
        self._state_listeners[addr] = (*cur, listener)
        return _StateUnsub(self._state_listeners, addr, listener)

    def _notify_state(self, addr: tuple[int, int] | None) -> None:
        listeners = self._state_listeners.get(addr)
        if not listeners:
            return
        for listener in listeners:
            try:
                listener()
            except Exception:
                pass

    def _notify_new_unit(self, addr: tuple[int, int]) -> None:
        for listener in self._unit_listeners:
            try:
                listener(addr)
            except Exception:
                pass

    # Readback and background queries

    def _create_unit(self, addr: tuple[int, int]) -> UnitState:
        unit = UnitState(outdoor=addr[0], indoor=addr[1])
        self.units[unit.addr] = unit
        return unit

    def _ensure_unit(self, outdoor: int, indoor: int) -> tuple[UnitState, bool]:
        addr = (outdoor, indoor)
        unit = self.units.get(addr)
        if unit is not None:
            return unit, False
        return self._create_unit(addr), True

    def _set_unit_online(self, addr: tuple[int, int], unit: UnitState, online: bool) -> None:
        if unit.online != online:
            unit.online = online
            unit.raw_status = None
            self._notify_state(addr)

    def _cancel_readback(self, addr: tuple[int, int]) -> None:
        task = self._readback_tasks.pop(addr, None)
        if task is not None and not task.done():
            task.cancel()

    def _has_pending_readback(self, addr: tuple[int, int]) -> bool:
        unit = self.units.get(addr)
        return (
            not self._stopped
            and self.client.connected
            and unit is not None
            and bool(unit.pending)
        )

    def _schedule_readback(self, addr: tuple[int, int]) -> None:
        if self._stopped or not self._readback_delays:
            return
        self._cancel_readback(addr)
        task = self._spawn_tracked_task(
            lambda: self._async_readback_unit(addr),
            f"{DOMAIN}_readback_{addr[0]}_{addr[1]}",
        )
        if task is not None and not task.done():
            self._readback_tasks[addr] = task

    async def _async_readback_unit(self, addr: tuple[int, int]) -> None:
        current = asyncio.current_task()
        try:
            elapsed = 0.0
            for delay in self._readback_delays:
                wait = max(0.0, delay - elapsed)
                if wait > 0:
                    await asyncio.sleep(wait)
                elapsed = delay
                if not self._has_pending_readback(addr):
                    return
                with contextlib.suppress(TimeoutError, ConnectionError, OSError):
                    await self.client.query_unit(*addr)
                await asyncio.sleep(min(0.18, max(0.02, delay * 0.25)))
                if not self._has_pending_readback(addr):
                    return
                with contextlib.suppress(TimeoutError, ConnectionError, OSError):
                    await self.client.query_all()
        finally:
            if self._readback_tasks.get(addr) is current:
                self._readback_tasks.pop(addr, None)

    def _schedule_bus_query(self) -> None:
        if self._stopped or not self.client.connected:
            return
        now = self._clock()
        if now < self._bus_query_cooldown:
            return
        if self._spawn_tracked_task(self._async_query_bus, f"{DOMAIN}_bus_query") is not None:
            self._bus_query_cooldown = now + 2.0

    async def _async_query_bus(self) -> None:
        with contextlib.suppress(TimeoutError, ConnectionError, OSError):
            await self.client.query_bus()

    def _schedule_fault_query(self) -> None:
        if self._stopped or not self.client.connected:
            return
        now = self._clock()
        if now < self._fault_query_cooldown:
            return
        if self._spawn_tracked_task(self._async_query_faults, f"{DOMAIN}_fault_query") is not None:
            self._fault_query_cooldown = now + 5.0

    async def _async_query_faults(self) -> None:
        with contextlib.suppress(TimeoutError, ConnectionError, OSError):
            await self.client.query_faults()

    # Frame handling

    def _on_frame(self, frame: P.Frame) -> None:
        """Ingest decoded ``FN_STATUS`` frames, apply anti-phantom ``ST_BUS`` gating, and notify listeners."""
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

        new_addrs: list[tuple[int, int]] | None = None
        p = frame.payload
        units = self.units
        ctl = frame.control

        if ctl == P.ST_BUS:
            plen = len(p)
            if plen % 3 != 0:
                return
            valid_bus = (0x00, P.ONLINE_OK, P.ONLINE_OFF)
            for i in range(0, plen, 3):
                if p[i + 2] not in valid_bus:
                    return
            self._last_all_payload = None
            seen_addrs: set[tuple[int, int]] = set()
            online_addrs: set[tuple[int, int]] = set()
            need_fault_query = False
            online_ok = P.ONLINE_OK
            pending_discovery = self._pending_discovery
            for i in range(0, plen, 3):
                addr = (p[i], p[i + 1])
                online = p[i + 2] == online_ok
                seen_addrs.add(addr)
                if online:
                    online_addrs.add(addr)
                unit = units.get(addr)
                if unit is None:
                    if online:
                        cached_rec = pending_discovery.pop(addr, None)
                        unit = self._create_unit(addr)
                        unit.bus_online = True
                        unit.online = True
                        if cached_rec is not None:
                            self._apply_unit_raw(
                                unit,
                                cached_rec[2],
                                cached_rec[3],
                                cached_rec[4],
                                cached_rec[5],
                                cached_rec[6],
                                cached_rec[7],
                                cached_rec[8],
                            )
                            unit.raw_status = cached_rec
                            if unit.error_code != 0 and unit.fault_text is None:
                                need_fault_query = True
                        if new_addrs is None:
                            new_addrs = [unit.addr]
                        else:
                            new_addrs.append(unit.addr)
                else:
                    unit.bus_online = online
                    self._set_unit_online(addr, unit, online)

            if need_fault_query:
                self._schedule_fault_query()

            if seen_addrs:
                was_bus_known = self._bus_known
                self._bus_known = True
                bus_changed = online_addrs != self._bus_addrs
                if bus_changed:
                    self._rejected_bus_addrs.clear()
                self._bus_addrs = online_addrs
                if pending_discovery:
                    rejected = self._rejected_bus_addrs
                    for pend_addr in pending_discovery:
                        if pend_addr not in online_addrs and len(rejected) < 256:
                            rejected.add(pend_addr)
                    pending_discovery.clear()
                pruned_pre_bus = False
                pre_bus_remove: list[tuple[tuple[int, int], UnitState]] | None = None
                unit_names = self.unit_names
                for addr, unit in units.items():
                    if (
                        addr not in online_addrs
                        and unit.bus_online is None
                        and addr not in unit_names
                    ):
                        if pre_bus_remove is None:
                            pre_bus_remove = [(addr, unit)]
                        else:
                            pre_bus_remove.append((addr, unit))
                    elif addr not in seen_addrs:
                        unit.bus_online = False
                        self._set_unit_online(addr, unit, False)
                if pre_bus_remove is not None:
                    for addr, unit in pre_bus_remove:
                        _cancel_expire_timer(unit)
                        self._cancel_readback(addr)
                        self._pending_addrs.discard(addr)
                        units.pop(addr, None)
                    pruned_pre_bus = True
                if not was_bus_known or bus_changed or pruned_pre_bus:
                    self._prune_orphan_registry_devices(online_addrs)
                if not self.initial_sync.is_set() and not any(u.online for u in units.values()):
                    self.initial_sync.set()

        elif ctl == P.ST_FAULT:
            self._last_all_payload = None
            for fault in frame.faults():
                unit = units.get(fault.addr)
                new_txt = fault.code or None
                if unit is not None and unit.fault_text != new_txt:
                    unit.fault_text = new_txt
                    self._notify_state(fault.addr)

        elif ctl in (P.ST_ONE, P.ST_SOME, P.ST_ALL):
            need_fault_query = False
            need_bus_query = False
            online_off = P.ONLINE_OFF
            apply_raw = self._apply_unit_raw
            notify_state = self._notify_state
            modes = P.MODES
            fans = P.FANS
            temp_min = P.TEMP_MIN
            temp_max = P.TEMP_MAX
            bus_known = self._bus_known
            is_all = ctl == P.ST_ALL
            pending_discovery = self._pending_discovery
            rejected_bus = self._rejected_bus_addrs
            pending_addrs = self._pending_addrs
            for i in range(0, len(p) - 9, 10):
                addr = (p[i], p[i + 1])
                raw_power = p[i + 2]
                unit = units.get(addr)
                if raw_power == online_off or raw_power > 0x03:
                    if unit is not None and not unit.pending:
                        self._set_unit_online(addr, unit, False)
                    continue
                if (
                    unit is not None
                    and unit.online
                    and not unit.pending
                    and unit.raw_status is not None
                    and p.startswith(unit.raw_status, i)
                ):
                    continue
                if unit is None:
                    if not (
                        raw_power in (0x00, 0x01, 0x03)
                        and temp_min <= p[i + 3] <= temp_max
                        and p[i + 4] in modes
                        and p[i + 5] in fans
                        and _decode_room_temp(p[i + 6]) is not None
                    ):
                        continue
                    if bus_known or not is_all:
                        if addr not in rejected_bus:
                            if len(pending_discovery) < 16:
                                pending_discovery[addr] = p[i : i + 9]
                            need_bus_query = True
                        continue
                    unit = self._create_unit(addr)
                    if new_addrs is None:
                        new_addrs = [unit.addr]
                    else:
                        new_addrs.append(unit.addr)
                    created = True
                else:
                    created = False

                prev_err = unit.error_code
                changed = apply_raw(
                    unit,
                    raw_power,
                    p[i + 3],
                    p[i + 4],
                    p[i + 5],
                    p[i + 6],
                    p[i + 7],
                    p[i + 8],
                )
                if not unit.pending:
                    if pending_addrs:
                        pending_addrs.discard(addr)
                    unit.raw_status = p[i : i + 9]
                if unit.error_code == 0:
                    if unit.fault_text is not None:
                        unit.fault_text = None
                        changed = True
                elif prev_err != unit.error_code and unit.fault_text is None:
                    need_fault_query = True

                if changed and not created:
                    notify_state(addr)

            if need_bus_query:
                self._schedule_bus_query()
            if need_fault_query:
                self._schedule_fault_query()
            self._last_all_payload = (
                p
                if is_all
                and not pending_addrs
                and not pending_discovery
                and not need_bus_query
                and not need_fault_query
                else None
            )
            if is_all or units:
                self.initial_sync.set()

        if new_addrs is not None:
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
        )

    def _apply_unit_raw(
        self,
        unit: UnitState,
        raw_power: int,
        target: int,
        mode: int,
        fan: int,
        room: int,
        error: int,
        swing: int,
    ) -> bool:
        """Apply raw status bytes to *unit*, reconcile optimistic writes, and return True if state changed."""
        pending = unit.pending
        if pending:
            before = self._unit_snapshot(unit)
        else:
            prev_online = unit.online
            prev_has_status = unit.has_status
            prev_on = unit.on
            prev_target = unit.target_temp
            prev_mode = unit.mode
            prev_fan = unit.fan
            prev_room = unit.room_temp
            prev_error = unit.error_code
            prev_swing = unit.swing

        on = bool(raw_power & 1)
        new_target = target if (P.TEMP_MIN <= target <= P.TEMP_MAX or (target > 0 and unit.target_temp is None)) else unit.target_temp
        new_mode = mode if mode in P.MODES else unit.mode
        new_fan = fan if fan in P.FANS else unit.fan
        room_c = _decode_room_temp(room)
        new_room = room_c if room_c is not None else unit.room_temp

        unit.online = True
        unit.has_status = True
        unit.on = on
        unit.target_temp = new_target
        unit.mode = new_mode
        unit.fan = new_fan
        unit.room_temp = new_room
        unit.error_code = error
        unit.swing = swing

        if not pending:
            return (
                not prev_online
                or not prev_has_status
                or on != prev_on
                or new_target != prev_target
                or new_mode != prev_mode
                or new_fan != prev_fan
                or new_room != prev_room
                or error != prev_error
                or swing != prev_swing
            )

        now = self._clock()
        power_raw = 1 if on else 0
        for fn in list(pending):
            optimistic_raw, deadline = pending[fn]
            reported: int | None = None
            if fn == P.FN_POWER:
                reported = power_raw
            elif fn == P.FN_TARGET:
                reported = unit.target_temp
            elif fn == P.FN_MODE:
                reported = unit.mode
            elif fn == P.FN_FAN:
                reported = unit.fan
            elif fn == P.FN_SWING:
                reported = unit.swing
            if reported == optimistic_raw or now >= deadline:
                del pending[fn]

        if not pending:
            _cancel_expire_timer(unit)
            self._pending_addrs.discard(unit.addr)
            self._cancel_readback(unit.addr)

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
        for fn in list(unit.pending):
            if now >= unit.pending[fn][1]:
                del unit.pending[fn]
                expired_any = True
        unit.raw_status = None
        self._last_all_payload = None
        if not unit.pending:
            self._pending_addrs.discard(unit.addr)
            self._cancel_readback(unit.addr)
        if expired_any:
            self._notify_state(unit.addr)
        self._arm_pending_timer(unit)

    # Connection state and RTT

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
            self._set_unit_online(addr, unit, False)
        self._notify_state(None)

    def _cancel_offline_timer(self) -> None:
        if self._offline_timer is not None:
            self._offline_timer.cancel()
            self._offline_timer = None

    def _on_rtt(self, rtt_ms: float) -> None:
        ms = max(0.0, float(rtt_ms))
        self.rtt_ms = ms
        self.rtt_ewma_ms = ms if self.rtt_ewma_ms is None else 0.7 * self.rtt_ewma_ms + 0.3 * ms
        if self.client.connected and self.last_error:
            self.last_error = ""
        self._notify_state(None)

    # Optimistic writes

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
            clamped = max(P.TEMP_MIN, min(P.TEMP_MAX, round(float(target_temp))))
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
        unit_pending = unit.pending
        for fn, raw_val in commands:
            unit_pending[fn] = (raw_val, deadline)
        unit.raw_status = None
        self._last_all_payload = None
        self._pending_addrs.add(addr)
        self._notify_state(addr)

        def _rollback(start_idx: int) -> None:
            for rev_fn, rev_val in commands[start_idx:]:
                if unit_pending.get(rev_fn) == (rev_val, deadline):
                    unit_pending.pop(rev_fn, None)
            if unit_pending:
                self._arm_pending_timer(unit)
                self._schedule_readback(addr)
            else:
                _cancel_expire_timer(unit)
                self._cancel_readback(addr)
                self._pending_addrs.discard(addr)
            self._notify_state(addr)

        for idx, (fn, raw_val) in enumerate(commands):
            try:
                rtt = await self.client.send_command(fn, raw_val, outdoor, indoor)
            except (TimeoutError, ConnectionError, OSError) as exc:
                # Revert unconfirmed commands so UI reflects confirmed unit state
                _rollback(idx)
                self.last_error = str(exc) or type(exc).__name__
                self._notify_state(None)
                raise HomeAssistantError(
                    f"Failed to control indoor unit {outdoor}-{indoor}: {exc}"
                ) from exc
            except BaseException:
                _rollback(idx)
                raise
            self._on_rtt(rtt)

        self._arm_pending_timer(unit)
        self._schedule_readback(addr)

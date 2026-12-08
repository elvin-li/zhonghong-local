"""Runtime hub coordinating gateway state, auto-discovery, and optimistic VRF writes."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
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
_LEGACY_KONG_DIAO_RE: re.Pattern[str] | None = None


def _legacy_kong_diao_re() -> re.Pattern[str]:
    global _LEGACY_KONG_DIAO_RE
    if _LEGACY_KONG_DIAO_RE is None:
        _LEGACY_KONG_DIAO_RE = re.compile(r"^(climate|sensor)\.kong_diao_(\d+)_(\d+)(.*)$")
    return _LEGACY_KONG_DIAO_RE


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
    addr_str: str = field(init=False)
    device_info: DeviceInfo | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        self.addr_str = f"{self.outdoor}-{self.indoor}"

    @property
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)

    @property
    def address_str(self) -> str:
        return self.addr_str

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


class _UnitUnsub:
    """Slotted idempotent unsubscribe handle for unit-discovery listeners."""

    __slots__ = ("_cb", "_hub")

    def __init__(
        self, hub: ZhongHongHub, cb: Callable[[tuple[int, int]], None]
    ) -> None:
        self._hub = hub
        self._cb = cb

    def __call__(self) -> None:
        cur = self._hub._unit_listeners
        try:
            idx = cur.index(self._cb)
        except ValueError:
            return
        self._hub._unit_listeners = cur[:idx] + cur[idx + 1 :]


class _StateUnsub:
    """Slotted idempotent unsubscribe handle for per-address state listeners."""

    __slots__ = ("_addr", "_cb", "_listeners")

    def __init__(
        self,
        listeners: dict[tuple[int, int] | None, tuple[Callable[[], None], ...]],
        addr: tuple[int, int] | None,
        cb: Callable[[], None],
    ) -> None:
        self._listeners = listeners
        self._addr = addr
        self._cb = cb

    def __call__(self) -> None:
        bucket = self._listeners.get(self._addr)
        if not bucket:
            return
        try:
            idx = bucket.index(self._cb)
        except ValueError:
            return
        nxt = bucket[:idx] + bucket[idx + 1 :]
        if nxt:
            self._listeners[self._addr] = nxt
        else:
            self._listeners.pop(self._addr, None)


class ZhongHongHub:
    """Manages one ZhongHong VRF gateway and all indoor units on its RS-485 bus."""

    __slots__ = (
        "_bg_tasks",
        "_bus_addrs",
        "_bus_known",
        "_bus_query_cooldown",
        "_clock",
        "_confirm_window",
        "_fault_query_cooldown",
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

        self._unit_listeners: tuple[Callable[[tuple[int, int]], None], ...] = ()
        self._state_listeners: dict[tuple[int, int] | None, tuple[Callable[[], None], ...]] = {}
        self._offline_timer: asyncio.TimerHandle | None = None
        self._stopped = False
        self._last_all_payload: bytes | None = None
        self._pending_addrs: set[tuple[int, int]] = set()
        self._bus_addrs: set[tuple[int, int]] = set()
        self._bus_known = False
        self._bus_query_cooldown: float = 0.0
        self._pending_discovery: dict[tuple[int, int], bytes] = {}
        self._rejected_bus_addrs: set[tuple[int, int]] = set()
        self._last_active_gw: int | None = None
        self._via_device = (DOMAIN, f"{entry.entry_id}_gateway")
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._readback_tasks: dict[tuple[int, int], asyncio.Task[None]] = {}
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
                task_factory=self._spawn_bg_task,
            )
        else:
            self.client = ZhongHongTcpClient(
                self.cfg,
                on_frame=self._on_frame,
                on_state=self._on_connection_state,
                on_rtt=self._on_rtt,
                clock=clock,
                task_factory=self._spawn_bg_task,
            )

        # Pre-register configured units so RestoreEntity restores state on startup
        for addr in sorted(self.unit_names):
            self.units[addr] = UnitState(outdoor=addr[0], indoor=addr[1])

    def _spawn_bg_task(self, coro: Any, name: str) -> asyncio.Task[Any]:
        bg = getattr(self.hass, "async_create_background_task", None)
        if callable(bg):
            try:
                return bg(coro, name, eager_start=True)
            except TypeError:
                return bg(coro, name)
        loop = asyncio.get_running_loop()
        try:
            return loop.create_task(coro, name=name, eager_start=True)
        except TypeError:
            return loop.create_task(coro, name=name)

    @property
    def gateway_id(self) -> str:
        return self._via_device[1]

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
        addr = (outdoor, indoor)
        unit = self.units.get(addr)
        if unit is not None and unit.device_info is not None:
            return unit.device_info
        name = self.unit_display_name(outdoor, indoor)
        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, f"{self.entry.entry_id}_{outdoor}_{indoor}")},
            "via_device": self._via_device,
            "manufacturer": MANUFACTURER,
            "model": UNIT_MODEL,
            "name": name,
        }
        area = infer_suggested_area(name)
        if area:
            kw["suggested_area"] = area
        info = DeviceInfo(**kw)
        if unit is not None:
            unit.device_info = info
        return info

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

    async def async_start(self, *, initial_wait: float | None = None) -> None:
        """Start the background UDP/TCP client and wait briefly for initial unit sync."""
        self._stopped = False
        self.register_gateway_device()
        self.migrate_default_entity_ids()
        await self.client.start()
        wait_s = (
            (3.0 if self.cfg.transport == TRANSPORT_TCP else 1.5)
            if initial_wait is None
            else initial_wait
        )
        if wait_s > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.initial_sync.wait(), timeout=wait_s)

    def _parse_unit_device_addr(self, identifiers: Any) -> tuple[int, int] | None:
        prefix = f"{self.entry.entry_id}_"
        for dom, ident in identifiers:
            if dom != DOMAIN or not ident.startswith(prefix) or ident == self.gateway_id:
                continue
            parts = ident[len(prefix) :].split("_")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                return (int(parts[0]), int(parts[1]))
        return None

    def migrate_default_entity_ids(self) -> None:
        """Rename untouched ``kong_diao_*`` entities and ``空调 X-Y`` devices to ``AC X-Y``."""
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)

        for dev in list(dr.async_entries_for_config_entry(dev_reg, self.entry.entry_id)):
            addr = self._parse_unit_device_addr(dev.identifiers)
            if addr is None or addr in self.unit_names or dev.name_by_user is not None:
                continue
            out, ind = addr
            if dev.name == f"空调 {out}-{ind}":
                dev_reg.async_update_device(dev.id, name=default_unit_name(out, ind))

        legacy_re: re.Pattern[str] | None = None
        for reg_entry in list(er.async_entries_for_config_entry(ent_reg, self.entry.entry_id)):
            if reg_entry.name is not None or "kong_diao_" not in reg_entry.entity_id:
                continue
            if legacy_re is None:
                legacy_re = _legacy_kong_diao_re()
            match = legacy_re.match(reg_entry.entity_id)
            if not match:
                continue
            domain, out_s, ind_s, suffix = match.groups()
            addr = (int(out_s), int(ind_s))
            if addr in self.unit_names:
                continue
            if reg_entry.device_id:
                dev = dev_reg.async_get(reg_entry.device_id)
                if dev is not None and dev.name_by_user is not None:
                    continue
            new_id = f"{domain}.ac_{addr[0]}_{addr[1]}{suffix}"
            if ent_reg.async_get(new_id) is None:
                ent_reg.async_update_entity(reg_entry.entity_id, new_entity_id=new_id)

    def _parse_unit_unique_id(self, unique_id: str) -> tuple[int, int] | None:
        prefix = f"{self.entry.entry_id}_"
        if not unique_id.startswith(prefix):
            return None
        rest = unique_id[len(prefix) :]
        if rest.endswith("_fault"):
            rest = rest[:-6]
        parts = rest.split("_")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return (int(parts[0]), int(parts[1]))
        return None

    def _prune_orphan_registry_devices(self, online_bus_addrs: set[tuple[int, int]]) -> None:
        """Remove unconfigured orphan devices and entities absent from an authoritative ST_BUS reply."""
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        keep_addrs = online_bus_addrs | set(self.units) | set(self.unit_names)
        for dev in list(dr.async_entries_for_config_entry(dev_reg, self.entry.entry_id)):
            addr = self._parse_unit_device_addr(dev.identifiers)
            if addr is None or addr in keep_addrs:
                continue
            for ent in er.async_entries_for_device(
                ent_reg, dev.id, include_disabled_entities=True
            ):
                ent_reg.async_remove(ent.entity_id)
            dev_reg.async_remove_device(dev.id)

        for reg_entry in list(er.async_entries_for_config_entry(ent_reg, self.entry.entry_id)):
            addr = self._parse_unit_unique_id(reg_entry.unique_id)
            if addr is None or addr in keep_addrs:
                continue
            ent_reg.async_remove(reg_entry.entity_id)

    async def async_stop(self) -> None:
        """Cleanly shut down timers, background tasks, and socket sessions."""
        self._stopped = True
        self._cancel_offline_timer()
        self._readback_tasks.clear()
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
        self._pending_discovery.clear()
        self._rejected_bus_addrs.clear()
        self._last_all_payload = None
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            try:
                await self.client.stop()
            finally:
                self._readback_tasks.clear()
                self._pending_addrs.clear()
                self._pending_discovery.clear()
                self._rejected_bus_addrs.clear()
                self._last_all_payload = None

    # -------------------------------------------------------------- subscriptions

    def async_add_unit_listener(
        self, listener: Callable[[tuple[int, int]], None]
    ) -> Callable[[], None]:
        """Subscribe to newly discovered indoor unit addresses."""
        self._unit_listeners = (*self._unit_listeners, listener)
        return _UnitUnsub(self, listener)

    def async_add_state_listener(
        self, addr: tuple[int, int] | None, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Subscribe to state updates for *addr* (or gateway updates when ``None``)."""
        cur = self._state_listeners.get(addr, ())
        self._state_listeners[addr] = (*cur, listener)
        return _StateUnsub(self._state_listeners, addr, listener)

    def _notify_state(self, addr: tuple[int, int] | None) -> None:
        for listener in self._state_listeners.get(addr, ()):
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

    # -------------------------------------------------------------- frame handling

    def _ensure_unit(self, outdoor: int, indoor: int) -> tuple[UnitState, bool]:
        addr = (outdoor, indoor)
        unit = self.units.get(addr)
        if unit is not None:
            return unit, False
        unit = UnitState(outdoor=outdoor, indoor=indoor)
        self.units[addr] = unit
        return unit, True

    def _cancel_readback(self, addr: tuple[int, int]) -> None:
        task = self._readback_tasks.pop(addr, None)
        if task is not None and not task.done():
            task.cancel()

    def _schedule_readback(self, addr: tuple[int, int]) -> None:
        if self._stopped or not self._readback_delays:
            return
        self._cancel_readback(addr)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        task = self._spawn_bg_task(
            self._async_readback_unit(addr),
            f"{DOMAIN}_readback_{addr[0]}_{addr[1]}",
        )
        self._readback_tasks[addr] = task
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _async_readback_unit(self, addr: tuple[int, int]) -> None:
        current = asyncio.current_task()
        try:
            elapsed = 0.0
            for delay in self._readback_delays:
                wait = max(0.0, delay - elapsed)
                if wait > 0:
                    await asyncio.sleep(wait)
                elapsed = delay
                unit = self.units.get(addr)
                if self._stopped or not self.client.connected or unit is None or not unit.pending:
                    return
                with contextlib.suppress(TimeoutError, ConnectionError, OSError):
                    await self.client.query_unit(*addr)
                gap = min(0.18, max(0.02, delay * 0.25))
                await asyncio.sleep(gap)
                unit = self.units.get(addr)
                if (
                    self._stopped
                    or not self.client.connected
                    or unit is None
                    or not unit.pending
                ):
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
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._bus_query_cooldown = now + 2.0
        task = self._spawn_bg_task(self._async_query_bus(), f"{DOMAIN}_bus_query")
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _async_query_bus(self) -> None:
        with contextlib.suppress(TimeoutError, ConnectionError, OSError):
            await self.client.query_bus()

    def _schedule_fault_query(self) -> None:
        if self._stopped or not self.client.connected:
            return
        now = self._clock()
        if now < self._fault_query_cooldown:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._fault_query_cooldown = now + 5.0
        task = self._spawn_bg_task(self._async_query_faults(), f"{DOMAIN}_fault_query")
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
            if len(p) % 3 != 0:
                return
            for i in range(0, len(p), 3):
                if p[i + 2] not in (0x00, P.ONLINE_OK, P.ONLINE_OFF):
                    return
            self._last_all_payload = None
            seen_addrs: set[tuple[int, int]] = set()
            online_addrs: set[tuple[int, int]] = set()
            for i in range(0, len(p), 3):
                addr = (p[i], p[i + 1])
                online_byte = p[i + 2]
                seen_addrs.add(addr)
                online = online_byte == P.ONLINE_OK
                if online:
                    online_addrs.add(addr)
                unit = self.units.get(addr)
                if unit is None:
                    cached_rec = self._pending_discovery.pop(addr, None)
                    if online:
                        unit, created = self._ensure_unit(*addr)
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
                            if unit.online:
                                unit.raw_status = cached_rec
                        if created:
                            new_addrs.append(addr)
                else:
                    unit.bus_online = online
                    if unit.online != online:
                        unit.online = online
                        unit.raw_status = None
                        self._notify_state(addr)

            if seen_addrs:
                self._bus_known = True
                if online_addrs != self._bus_addrs:
                    self._rejected_bus_addrs.clear()
                self._bus_addrs = set(online_addrs)
                for pend_addr in list(self._pending_discovery):
                    if pend_addr not in online_addrs:
                        self._pending_discovery.pop(pend_addr, None)
                        if len(self._rejected_bus_addrs) < 256:
                            self._rejected_bus_addrs.add(pend_addr)
                for addr, unit in list(self.units.items()):
                    if (
                        addr not in online_addrs
                        and unit.bus_online is None
                        and addr not in self.unit_names
                    ):
                        if unit.expire_timer is not None:
                            unit.expire_timer.cancel()
                            unit.expire_timer = None
                        self._cancel_readback(addr)
                        self._pending_addrs.discard(addr)
                        self.units.pop(addr, None)
                    elif addr not in seen_addrs:
                        unit.bus_online = False
                        if unit.online:
                            unit.online = False
                            unit.raw_status = None
                            self._notify_state(addr)
                self._prune_orphan_registry_devices(online_addrs)
                if not any(u.online for u in self.units.values()):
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
            need_bus_query = False
            for i in range(0, len(p) - 9, 10):
                addr = (p[i], p[i + 1])
                raw_power = p[i + 2]
                unit = self.units.get(addr)
                if raw_power == P.ONLINE_OFF or raw_power > 0x03:
                    if unit is not None and not unit.pending and unit.online:
                        unit.online = False
                        unit.raw_status = None
                        self._notify_state(addr)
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
                    room_raw = p[i + 6]
                    room_s = room_raw - 256 if room_raw >= 0x80 else room_raw
                    valid_fields = (
                        raw_power in (0x00, 0x01, 0x03)
                        and P.TEMP_MIN <= p[i + 3] <= P.TEMP_MAX
                        and p[i + 4] in P.MODES
                        and p[i + 5] in P.FANS
                        and -40 <= room_s <= 100
                    )
                    if not valid_fields:
                        continue
                    if not (frame.control == P.ST_ALL and not self._bus_known):
                        if addr not in self._rejected_bus_addrs:
                            if len(self._pending_discovery) < 16:
                                self._pending_discovery[addr] = p[i : i + 9]
                            need_bus_query = True
                        continue

                rec = p[i : i + 9]
                if unit is None:
                    unit, created = self._ensure_unit(*addr)
                else:
                    created = False

                prev_err = unit.error_code
                changed = self._apply_unit_raw(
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

            if need_bus_query:
                self._schedule_bus_query()
            if need_fault_query:
                self._schedule_fault_query()
            self._last_all_payload = (
                p if frame.control == P.ST_ALL and not self._pending_addrs else None
            )
            if frame.control == P.ST_ALL or self.units or new_addrs:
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
        unit.online = True
        unit.has_status = True
        unit.on = on
        if P.TEMP_MIN <= target <= P.TEMP_MAX:
            unit.target_temp = target
        elif target > 0 and unit.target_temp is None:
            unit.target_temp = target
        if mode in P.MODES:
            unit.mode = mode
        if fan in P.FANS:
            unit.fan = fan
        room_val = room - 256 if room >= 0x80 else room
        if -40 <= room_val <= 100:
            unit.room_temp = float(room_val)
        unit.error_code = error
        unit.swing = swing

        if not pending:
            return (
                not prev_online
                or not prev_has_status
                or unit.on != prev_on
                or unit.target_temp != prev_target
                or unit.mode != prev_mode
                or unit.fan != prev_fan
                or unit.room_temp != prev_room
                or unit.error_code != prev_error
                or unit.swing != prev_swing
            )

        now = self._clock()
        reported_by_fn: dict[int, int | None] = {
            P.FN_POWER: 1 if on else 0,
            P.FN_TARGET: unit.target_temp,
            P.FN_MODE: unit.mode,
            P.FN_FAN: unit.fan,
            P.FN_SWING: unit.swing,
        }
        for fn, (optimistic_raw, deadline) in list(pending.items()):
            reported = reported_by_fn.get(fn)
            if reported == optimistic_raw or now >= deadline:
                del pending[fn]

        if not pending:
            if unit.expire_timer is not None:
                unit.expire_timer.cancel()
                unit.expire_timer = None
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
        for fn, (_raw, deadline) in list(unit.pending.items()):
            if now >= deadline:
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
        self._schedule_readback(addr)

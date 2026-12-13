"""ZhongHong (中弘/中宏) VRF local wire protocol (V2.37 + Keil-EWEB B17).

Both binary transports share one frame layout::

    gateway | function | control | count | payload ... | checksum

``checksum`` equals ``sum(preceding_bytes) & 0xFF``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from struct import Struct

_STATUS_REC_STRUCT = Struct("9Bx")
_PRESENCE_REC_STRUCT = Struct("3B")
_ADDR_REC_STRUCT = Struct("2B")

TRANSPORT_UDP = "udp"
TRANSPORT_TCP = "tcp"
DEFAULT_PORT = 0  # 0 selects the transport default port
DEFAULT_GATEWAY_ADDR = 0  # 0 enables handshake auto-detection
DEFAULT_TCP_PORT = 9999
DEFAULT_UDP_PORT = 43708
DEFAULT_TCP_GATEWAY_ADDR = 1

FN_STATUS = 0x50
FN_POWER = 0x31
FN_TARGET = 0x32
FN_MODE = 0x33
FN_FAN = 0x34
FN_SWING = 0x35
FN_GW_HELLO = 0xB0
CONTROL_FUNCTIONS = frozenset({FN_POWER, FN_TARGET, FN_MODE, FN_FAN, FN_SWING})

ST_ONE = 0x01
ST_BUS = 0x02
ST_FAULT = 0x04
ST_SOME = 0x0F
ST_ALL = 0xFF
ONLINE_OK = 0x01
ONLINE_OFF = 0x02

_STATUS_RECORD_LEN: dict[int, int] = {
    ST_ONE: 10,
    ST_FAULT: 10,
    ST_SOME: 10,
    ST_ALL: 10,
    ST_BUS: 3,
}
_CLIMATE_CONTROLS = frozenset({ST_ONE, ST_SOME, ST_ALL})
_ADDR_RECORD_LEN = 2

MODE_AUTO = 0x00
MODE_COOL = 0x01
MODE_DRY = 0x02
MODE_FAN_ONLY = 0x04
MODE_HEAT = 0x08

MODES: dict[int, str] = {
    MODE_AUTO: "auto",
    MODE_COOL: "cool",
    MODE_DRY: "dry",
    MODE_FAN_ONLY: "fan_only",
    MODE_HEAT: "heat",
}

FANS: dict[int, str] = {
    0x00: "auto",
    0x06: "breeze",
    0x04: "low",
    0x05: "medium_low",
    0x02: "medium",
    0x03: "medium_high",
    0x01: "high",
}

TEMP_MIN = 16
TEMP_MAX = 32

HEADER_LEN = 4
GW_UID_LEN = 16
HEARTBEAT_BYTES = b"\x12\x34"
_HB0, _HB1 = HEARTBEAT_BYTES
MAX_FRAME = HEADER_LEN + 10 * 255 + 1
_QUERY_GW_ID = b"\xff\xb0\x00\x00\x00\x00\xaf"
_QUERY_ALL_FIXED = (
    b"\x00\x50\xff\xff\xff\xff\x4c",
    b"\x01\x50\xff\xff\xff\xff\x4d",
    b"\x02\x50\xff\xff\xff\xff\x4e",
)
_QUERY_BUS_FIXED = (
    b"\x00\x50\x02\xff\xff\xff\x4f",
    b"\x01\x50\x02\xff\xff\xff\x50",
    b"\x02\x50\x02\xff\xff\xff\x51",
)
_QUERY_FAULTS_FIXED = (
    b"\x00\x50\x04\xff\xff\xff\x51",
    b"\x01\x50\x04\xff\xff\xff\x52",
    b"\x02\x50\x04\xff\xff\xff\x53",
)


class ZhongHongProtocolError(ValueError):
    """Invalid outbound ZhongHong frame field or control function."""


def checksum(data: bytes | bytearray | memoryview) -> int:
    """Return 8-bit additive checksum over *data*."""
    return sum(data) & 0xFF


def _byte(value: int, field_name: str) -> int:
    if type(value) is int and 0 <= value <= 0xFF:
        return value
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFF:
        raise ZhongHongProtocolError(f"{field_name} must be an int in 0..255, got {value!r}")
    return int(value)


def build(
    gateway: int,
    function: int,
    control: int,
    count: int,
    payload: bytes = b"",
) -> bytes:
    """Build a framed ZhongHong packet with trailing modulo-256 checksum."""
    if (
        type(gateway) is int
        and type(function) is int
        and type(control) is int
        and type(count) is int
        and 0 <= (gateway | function | control | count) <= 0xFF
    ):
        gw, fn, ctl, cnt = gateway, function, control, count
    else:
        gw = _byte(gateway, "gateway")
        fn = _byte(function, "function")
        ctl = _byte(control, "control")
        cnt = _byte(count, "count")
    if not payload:
        return bytes((gw, fn, ctl, cnt, (gw + fn + ctl + cnt) & 0xFF))
    raw_payload = payload if type(payload) is bytes else bytes(payload)
    n_payload = len(raw_payload)
    frame = bytearray(5 + n_payload)
    frame[0] = gw
    frame[1] = fn
    frame[2] = ctl
    frame[3] = cnt
    frame[4 : 4 + n_payload] = raw_payload
    frame[-1] = (gw + fn + ctl + cnt + sum(raw_payload)) & 0xFF
    return bytes(frame)


def _broadcast_query(gateway: int, control: int, fixed: tuple[bytes, bytes, bytes]) -> bytes:
    if type(gateway) is int:
        if 0 <= gateway <= 2:
            return fixed[gateway]
        if 0 <= gateway <= 0xFF:
            return bytes(
                (gateway, FN_STATUS, control, 0xFF, 0xFF, 0xFF, (gateway + FN_STATUS + control - 3) & 0xFF)
            )
    return build(gateway, FN_STATUS, control, 0xFF, b"\xff\xff")


def _unit_frame(gateway: int, function: int, control: int, outdoor: int, indoor: int) -> bytes:
    if (
        type(gateway) is int
        and type(function) is int
        and type(control) is int
        and type(outdoor) is int
        and type(indoor) is int
        and 0 <= (gateway | function | control | outdoor | indoor) <= 0xFF
    ):
        return bytes(
            (
                gateway,
                function,
                control,
                1,
                outdoor,
                indoor,
                (gateway + function + control + 1 + outdoor + indoor) & 0xFF,
            )
        )
    gw = _byte(gateway, "gateway")
    fn = _byte(function, "function")
    ctl = _byte(control, "control")
    out = _byte(outdoor, "outdoor")
    ind = _byte(indoor, "indoor")
    return bytes((gw, fn, ctl, 1, out, ind, (gw + fn + ctl + 1 + out + ind) & 0xFF))


def query_all(gateway: int) -> bytes:
    """Build status-of-all-units query (also serves as health/sync probe)."""
    return _broadcast_query(gateway, ST_ALL, _QUERY_ALL_FIXED)


def query_bus(gateway: int) -> bytes:
    """Build indoor-unit bus presence query."""
    return _broadcast_query(gateway, ST_BUS, _QUERY_BUS_FIXED)


def query_faults(gateway: int) -> bytes:
    """Build V2.37 OEM ASCII fault-code query."""
    return _broadcast_query(gateway, ST_FAULT, _QUERY_FAULTS_FIXED)


def query_gateway_id() -> bytes:
    """Return fixed UDP gateway UID query frame (FF B0 00 00 00 00 AF -> 16-byte UID)."""
    return _QUERY_GW_ID


def query_one(gateway: int, outdoor: int, indoor: int) -> bytes:
    """Build status query for a single indoor unit."""
    return _unit_frame(gateway, FN_STATUS, ST_ONE, outdoor, indoor)


def command(gateway: int, function: int, value: int, outdoor: int, indoor: int) -> bytes:
    """Build a single-unit control write frame."""
    if type(function) is int and FN_POWER <= function <= FN_SWING:
        return _unit_frame(gateway, function, value, outdoor, indoor)
    if isinstance(function, bool) or not isinstance(function, int) or function not in CONTROL_FUNCTIONS:
        fn_repr = f"0x{function:02x}" if type(function) is int else repr(function)
        raise ZhongHongProtocolError(f"Unsupported control function: {fn_repr}")
    return _unit_frame(gateway, function, value, outdoor, indoor)


class _UnitAddr:
    """Shared `(outdoor, indoor)` address accessor for unit record dataclasses."""

    __slots__ = ()
    outdoor: int
    indoor: int

    @property
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)


@dataclass(frozen=True, slots=True)
class UnitStatus(_UnitAddr):
    """Indoor unit climate status from a 10-byte status record."""

    outdoor: int
    indoor: int
    on: bool
    target: int
    mode: int
    fan: int
    room: int
    error: int
    swing: int = 0
    raw_power: int | None = None

    @property
    def is_offline(self) -> bool:
        rp = self.raw_power
        return rp is not None and (rp == ONLINE_OFF or rp > 0x03)


@dataclass(frozen=True, slots=True)
class UnitPresence(_UnitAddr):
    """Indoor unit bus presence from a 3-byte status record."""

    outdoor: int
    indoor: int
    online: int


@dataclass(frozen=True, slots=True)
class UnitFault(_UnitAddr):
    """Indoor unit V2.37 OEM ASCII fault code from a 10-byte fault record."""

    outdoor: int
    indoor: int
    code: str


@dataclass(frozen=True, slots=True)
class Frame:
    """Validated ZhongHong wire frame."""

    gateway: int
    function: int
    control: int
    count: int
    payload: bytes
    _raw: bytes | None = field(default=None, repr=False, compare=False)

    @property
    def raw(self) -> bytes:
        return (
            self._raw
            if self._raw is not None
            else build(self.gateway, self.function, self.control, self.count, self.payload)
        )

    def statuses(self) -> list[UnitStatus]:
        if self.function != FN_STATUS or self.control not in _CLIMATE_CONTROLS:
            return []
        p = self.payload
        rem = len(p) % 10
        buf = p if rem == 0 else memoryview(p)[: len(p) - rem]
        return [
            UnitStatus(out, ind, (pw & ~2) == 1, tgt, mode, fan, room, err, swing, pw)
            for out, ind, pw, tgt, mode, fan, room, err, swing in _STATUS_REC_STRUCT.iter_unpack(buf)
        ]

    def presence(self) -> list[UnitPresence]:
        if self.function != FN_STATUS or self.control != ST_BUS:
            return []
        p = self.payload
        rem = len(p) % 3
        buf = p if rem == 0 else memoryview(p)[: len(p) - rem]
        return [UnitPresence(out, ind, on) for out, ind, on in _PRESENCE_REC_STRUCT.iter_unpack(buf)]

    def faults(self) -> list[UnitFault]:
        if self.function != FN_STATUS or self.control != ST_FAULT:
            return []
        p = self.payload
        out: list[UnitFault] = []
        for i in range(0, len(p) - 9, 10):
            if p[i + 2] == 0:
                code = ""
            else:
                end = p.find(0, i + 2, i + 10)
                code = p[i + 2 : (i + 10 if end < 0 else end)].strip().decode("ascii", errors="replace")
            out.append(UnitFault(p[i], p[i + 1], code))
        return out

    def addresses(self) -> list[tuple[int, int]]:
        if self.function not in CONTROL_FUNCTIONS or (
            self.count > 1 and self.payload == b"\xff\xff"
        ):
            return []
        p = self.payload
        rem = len(p) & 1
        buf = p if rem == 0 else memoryview(p)[: len(p) - 1]
        return list(_ADDR_REC_STRUCT.iter_unpack(buf))


def payload_len(function: int, control: int, count: int) -> int | None:
    """Return expected payload byte length for header, or None if unknown."""
    if function == FN_STATUS:
        rec_len = _STATUS_RECORD_LEN.get(control)
        return None if rec_len is None else rec_len * count
    if function in CONTROL_FUNCTIONS:
        return _ADDR_RECORD_LEN * count
    return None


def _starts_valid_frame(
    view: memoryview, start: int, rem: int, gateway: int | None
) -> bool:
    """Return True if ``view[start : start + rem]`` begins with a valid frame or 7-byte 0xFF query."""
    if rem < 5:
        return False
    gw, fn, ctl, n = view[start], view[start + 1], view[start + 2], view[start + 3]
    if gateway is not None and gw != gateway:
        return False
    if n == 0:
        return (
            fn == FN_STATUS
            and ctl in _STATUS_RECORD_LEN
            and view[start + 4] == ((gw + FN_STATUS + ctl) & 0xFF)
        )
    if rem < 7:
        return False
    if (
        n == 0xFF
        and (fn == FN_STATUS or fn in CONTROL_FUNCTIONS)
        and view[start + 4] == 0xFF
        and view[start + 5] == 0xFF
    ):
        return view[start + 6] == ((gw + fn + ctl + n - 2) & 0xFF)
    if n == 0xFF and fn in CONTROL_FUNCTIONS:
        return False
    plen = payload_len(fn, ctl, n)
    if plen is None:
        return False
    total = HEADER_LEN + plen + 1
    if rem < total:
        return False
    return (sum(view[start : start + total - 1]) & 0xFF) == view[start + total - 1]


def is_empty_status_frame(data: bytes | bytearray, gateway: int | None = None) -> int | None:
    """Return gateway byte if *data* contains a valid 5-byte empty status reply (count == 0)."""
    end = len(data) - 3
    pos = 1
    while pos < end:
        j = data.find(FN_STATUS, pos, end)
        if j < 0:
            return None
        gw = data[j - 1]
        ctl = data[j + 1]
        if (
            (gateway is None or gw == gateway)
            and ctl in _STATUS_RECORD_LEN
            and data[j + 2] == 0
            and ((gw + FN_STATUS + ctl) & 0xFF) == data[j + 3]
        ):
            return gw
        pos = j + 1
    return None


def _is_heartbeat_head(
    view: memoryview, pos: int, rem: int, gateway: int | None
) -> bool | None:
    """Classify leading ``0x12 0x34``: True for heartbeat, False for ``gw=0x12 FN_FAN``, or None if incomplete."""
    if gateway is not None and gateway != _HB0:
        return True
    if rem < 4:
        return True if rem == 3 and view[pos + 2] not in FANS else None
    ctl, n = view[pos + 2], view[pos + 3]
    if ctl not in FANS or n == 0:
        return True
    if n > 1:
        if _starts_valid_frame(view, pos + 2, rem - 2, gateway):
            return True
        if rem >= 7 and view[pos + 4] == 0xFF and view[pos + 5] == 0xFF:
            return ((ctl + n + 0x44) & 0xFF) != view[pos + 6]
        if n == 0xFF:
            if rem < 7 and (rem < 5 or view[pos + 4] == 0xFF) and (rem < 6 or view[pos + 5] == 0xFF):
                return None
            return True
    need = HEADER_LEN + _ADDR_RECORD_LEN * n + 1
    if rem < need:
        return None
    return (sum(view[pos : pos + need - 1]) & 0xFF) != view[pos + need - 1]


def _scan_frames(
    view: memoryview,
    gateway: int | None,
    frames: list[Frame],
    raw_bytes: bytes | None = None,
) -> tuple[int, int, int]:
    """Append valid decoded frames from *view* into *frames* and return ``(consumed, dropped, heartbeats)``."""
    n_buf = len(view)
    pos = 0
    dropped = 0
    heartbeats = 0
    status_len_get = _STATUS_RECORD_LEN.get
    control_fns = CONTROL_FUNCTIONS
    append_frame = frames.append
    hdr_len = HEADER_LEN
    hb0, hb1 = _HB0, _HB1
    fn_status = FN_STATUS
    while pos < n_buf:
        rem = n_buf - pos
        b0 = view[pos]
        if b0 == hb0 and rem >= 2 and view[pos + 1] == hb1:
            hb = _is_heartbeat_head(view, pos, rem, gateway)
            if hb is True:
                pos += 2
                heartbeats += 1
                continue
            if hb is None:
                break
        if rem < 5:
            break
        if gateway is not None and b0 != gateway:
            pos += 1
            dropped += 1
            continue
        fn, ctl, count = view[pos + 1], view[pos + 2], view[pos + 3]
        if count == 0:
            if (
                fn == fn_status
                and ctl in _STATUS_RECORD_LEN
                and view[pos + 4] == ((b0 + fn_status + ctl) & 0xFF)
            ):
                pos += 5  # Consume valid 5-byte empty status reply
                continue
            pos += 1
            dropped += 1
            continue
        if (
            fn == fn_status
            and count == 0xFF
            and rem >= 7
            and view[pos + 4] == 0xFF
            and view[pos + 5] == 0xFF
        ):
            if view[pos + 6] == ((b0 + ctl + 0x4D) & 0xFF):
                pos += 7  # Skip reflected 7-byte status query
            else:
                pos += 1
                dropped += 1
            continue
        if count > 1 and fn in control_fns:
            if count == 0xFF and (
                (rem >= 5 and view[pos + 4] != 0xFF)
                or (rem >= 6 and view[pos + 5] != 0xFF)
            ):
                pos += 1
                dropped += 1
                continue
            if rem < 7:
                break
            if (
                view[pos + 4] == 0xFF
                and view[pos + 5] == 0xFF
                and view[pos + 6] == ((b0 + fn + ctl + count - 2) & 0xFF)
            ):
                raw = raw_bytes if (raw_bytes is not None and pos == 0 and n_buf == 7) else bytes(view[pos : pos + 7])
                append_frame(Frame(b0, fn, ctl, count, b"\xff\xff", raw))
                pos += 7
                continue
            if count == 0xFF:
                pos += 1
                dropped += 1
                continue
        if fn == fn_status:
            rec_len = status_len_get(ctl)
            plen = None if rec_len is None else rec_len * count
        elif fn in control_fns:
            plen = _ADDR_RECORD_LEN * count
        else:
            plen = None
        if plen is None:
            pos += 1
            dropped += 1
            continue
        total = hdr_len + plen + 1
        if rem < total:
            break
        raw = raw_bytes if (raw_bytes is not None and pos == 0 and total == n_buf) else bytes(view[pos : pos + total])
        if ((sum(raw) - raw[-1]) & 0xFF) != raw[-1]:
            pos += 1
            dropped += 1
            continue
        append_frame(Frame(b0, fn, ctl, count, raw[hdr_len : total - 1], raw))
        pos += total
    return pos, dropped, heartbeats


class FrameReader:
    """Streaming TCP/UDP frame decoder with single-byte resynchronization."""

    __slots__ = ("_buf", "dropped", "gateway", "heartbeats")

    def __init__(self, gateway: int | None = None) -> None:
        self._buf = bytearray()
        self.gateway = gateway
        self.dropped = 0
        self.heartbeats = 0

    @property
    def pending(self) -> int:
        return len(self._buf)

    def resync(self) -> list[Frame]:
        """Consume a stalled 2-byte heartbeat or drop one leading byte, then drain valid frames."""
        buf = self._buf
        if buf == HEARTBEAT_BYTES:
            buf.clear()
            self.heartbeats += 1
            return []
        if buf:
            del buf[:1]
            self.dropped += 1
        return self._drain_frames()

    def feed(self, data: bytes | bytearray | memoryview) -> list[Frame]:
        """Consume *data* and return all complete, checksum-verified frames."""
        if not data:
            return []
        buf = self._buf
        if not buf:
            frames: list[Frame] = []
            raw_bytes = data if type(data) is bytes else None
            view = data if isinstance(data, memoryview) else memoryview(data)
            try:
                pos, dropped, hbs = _scan_frames(view, self.gateway, frames, raw_bytes)
                self.dropped += dropped
                self.heartbeats += hbs
                if pos < len(view):
                    buf.extend(view[pos:])
            finally:
                if not isinstance(data, memoryview):
                    view.release()
            return frames
        buf += data
        return self._drain_frames()

    def _drain_frames(self) -> list[Frame]:
        buf = self._buf
        if not buf:
            return []
        frames: list[Frame] = []
        view = memoryview(buf)
        try:
            pos, dropped, hbs = _scan_frames(view, self.gateway, frames)
            self.dropped += dropped
            self.heartbeats += hbs
        finally:
            view.release()
        if pos >= len(buf):
            buf.clear()
        elif pos > 0:
            del buf[:pos]
        return frames


def decode_datagram(
    data: bytes | bytearray | memoryview,
    gateway: int | None = None,
    *,
    expect_uid: bool = True,
) -> tuple[list[Frame], str | None, int]:
    """Decode one UDP datagram into ``(frames, gateway_uid, dropped_bytes)``.

    Valid status/bus/control frames have lengths ``5 + 10n``, ``5 + 3n``, or ``5 + 2n``
    (never 16); a 16-byte non-frame datagram is the ``0xB0`` hardware UID reply when
    ``expect_uid`` is enabled.
    """
    raw = data if type(data) is bytes else bytes(data)
    if raw == HEARTBEAT_BYTES:
        return [], None, 0
    nbytes = len(raw)
    if nbytes == 5:
        gw, fn, ctl, count = raw[0], raw[1], raw[2], raw[3]
        if (
            count == 0
            and (gateway is None or gw == gateway)
            and fn == FN_STATUS
            and ctl in _STATUS_RECORD_LEN
            and ((gw + FN_STATUS + ctl) & 0xFF) == raw[4]
        ):
            return [], None, 0
    elif nbytes >= 7:
        gw, fn, ctl, count = raw[0], raw[1], raw[2], raw[3]
        if count >= 1 and (gateway is None or gw == gateway):
            if fn == FN_STATUS:
                rec_len = _STATUS_RECORD_LEN.get(ctl)
                if (
                    rec_len is not None
                    and nbytes == HEADER_LEN + rec_len * count + 1
                    and ((sum(raw) - raw[-1]) & 0xFF) == raw[-1]
                ):
                    return (
                        [Frame(gw, fn, ctl, count, raw[HEADER_LEN : nbytes - 1], raw)],
                        None,
                        0,
                    )
            elif fn in CONTROL_FUNCTIONS:
                if nbytes == 7:
                    if count == 1 and ((gw + fn + ctl + 1 + raw[4] + raw[5]) & 0xFF) == raw[6]:
                        return [Frame(gw, fn, ctl, 1, raw[4:6], raw)], None, 0
                    if (
                        count > 1
                        and raw[4] == 0xFF
                        and raw[5] == 0xFF
                        and ((gw + fn + ctl + count - 2) & 0xFF) == raw[6]
                    ):
                        return [Frame(gw, fn, ctl, count, b"\xff\xff", raw)], None, 0
                elif (
                    count < 0xFF
                    and nbytes == HEADER_LEN + _ADDR_RECORD_LEN * count + 1
                    and ((sum(raw) - raw[-1]) & 0xFF) == raw[-1]
                ):
                    return (
                        [Frame(gw, fn, ctl, count, raw[HEADER_LEN : nbytes - 1], raw)],
                        None,
                        0,
                    )
    reader = FrameReader(gateway)
    frames = reader.feed(raw)
    if reader.pending == len(HEARTBEAT_BYTES) and reader._buf == HEARTBEAT_BYTES:
        frames.extend(reader.resync())
    if expect_uid and nbytes == GW_UID_LEN and (not frames or reader.dropped or reader.pending):
        return [], raw.hex().upper(), 0
    return frames, None, reader.dropped + reader.pending

"""ZhongHong (中弘/中宏) VRF local wire protocol (V2.37 + Keil-EWEB B17).

Both binary transports use the same frame layout::

    gateway | function | control | count | payload ... | checksum

``checksum`` is ``sum(preceding_bytes) & 0xFF``.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

TRANSPORT_UDP = "udp"
TRANSPORT_TCP = "tcp"
DEFAULT_PORT = 0  # 0 selects the protocol default (43708 UDP / 9999 TCP)
DEFAULT_GATEWAY_ADDR = 0  # 0 = auto-detect
DEFAULT_TCP_PORT = 9999
DEFAULT_UDP_PORT = 43708
DEFAULT_TCP_GATEWAY_ADDR = 1
DEFAULT_UDP_GATEWAY_ADDR = 0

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
POWER_OFF = 0x00
POWER_ON = 0x01
POWER_OFFLINE = ONLINE_OFF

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
_HB0 = HEARTBEAT_BYTES[0]
_HB1 = HEARTBEAT_BYTES[1]
MAX_FRAME = HEADER_LEN + 10 * 255 + 1
_BUF_SHRINK_THRESHOLD = 256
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
    """Raised when a ZhongHong frame cannot be encoded or validated."""


def checksum(data: bytes | bytearray | memoryview) -> int:
    """Return 8-bit additive checksum over *data*."""
    return sum(data) & 0xFF


def _byte(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFF:
        raise ZhongHongProtocolError(f"{field_name} must be an int in 0..255, got {value!r}")
    return value


def build(
    gateway: int,
    function: int,
    control: int,
    count: int,
    payload: bytes = b"",
) -> bytes:
    """Build a framed ZhongHong packet with trailing modulo-256 checksum."""
    head = bytes((
        _byte(gateway, "gateway"),
        _byte(function, "function"),
        _byte(control, "control"),
        _byte(count, "count"),
    ))
    body = head + bytes(payload)
    return body + bytes((checksum(body),))


def query_all(gateway: int) -> bytes:
    """Build status-of-all-units query (also used as health/sync probe)."""
    if type(gateway) is int:
        if 0 <= gateway <= 2:
            return _QUERY_ALL_FIXED[gateway]
        if 0 <= gateway <= 0xFF:
            return bytes(
                (gateway, FN_STATUS, ST_ALL, 0xFF, 0xFF, 0xFF, (gateway + 0x34C) & 0xFF)
            )
    return build(gateway, FN_STATUS, ST_ALL, 0xFF, b"\xff\xff")


def query_bus(gateway: int) -> bytes:
    """Build indoor-unit bus presence query."""
    if type(gateway) is int:
        if 0 <= gateway <= 2:
            return _QUERY_BUS_FIXED[gateway]
        if 0 <= gateway <= 0xFF:
            return bytes(
                (gateway, FN_STATUS, ST_BUS, 0xFF, 0xFF, 0xFF, (gateway + 0x24F) & 0xFF)
            )
    return build(gateway, FN_STATUS, ST_BUS, 0xFF, b"\xff\xff")


def query_faults(gateway: int) -> bytes:
    """Build V2.37 OEM ASCII fault-code query."""
    if type(gateway) is int:
        if 0 <= gateway <= 2:
            return _QUERY_FAULTS_FIXED[gateway]
        if 0 <= gateway <= 0xFF:
            return bytes(
                (gateway, FN_STATUS, ST_FAULT, 0xFF, 0xFF, 0xFF, (gateway + 0x251) & 0xFF)
            )
    return build(gateway, FN_STATUS, ST_FAULT, 0xFF, b"\xff\xff")


def query_gateway_id() -> bytes:
    """Build UDP gateway identity query (FF B0 00 00 00 00 AF -> 16-byte UID)."""
    return _QUERY_GW_ID


def query_one(gateway: int, outdoor: int, indoor: int) -> bytes:
    """Build status query for a single indoor unit."""
    if (
        type(gateway) is int
        and type(outdoor) is int
        and type(indoor) is int
        and 0 <= (gateway | outdoor | indoor) <= 0xFF
    ):
        return bytes(
            (
                gateway,
                FN_STATUS,
                ST_ONE,
                1,
                outdoor,
                indoor,
                (gateway + FN_STATUS + ST_ONE + 1 + outdoor + indoor) & 0xFF,
            )
        )
    return build(
        gateway,
        FN_STATUS,
        ST_ONE,
        1,
        bytes((_byte(outdoor, "outdoor"), _byte(indoor, "indoor"))),
    )


def command(gateway: int, function: int, value: int, outdoor: int, indoor: int) -> bytes:
    """Build a single-unit control write frame."""
    if function not in CONTROL_FUNCTIONS:
        raise ZhongHongProtocolError(f"Unsupported control function: 0x{function:02x}")
    if (
        type(gateway) is int
        and type(function) is int
        and type(value) is int
        and type(outdoor) is int
        and type(indoor) is int
        and 0 <= (gateway | function | value | outdoor | indoor) <= 0xFF
    ):
        return bytes(
            (
                gateway,
                function,
                value,
                1,
                outdoor,
                indoor,
                (gateway + function + value + 1 + outdoor + indoor) & 0xFF,
            )
        )
    return build(
        gateway,
        function,
        value,
        1,
        bytes((_byte(outdoor, "outdoor"), _byte(indoor, "indoor"))),
    )


@dataclass(frozen=True, slots=True)
class UnitStatus:
    """Decoded 10-byte indoor unit status record."""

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
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)

    @property
    def is_offline(self) -> bool:
        return self.raw_power is not None and (
            self.raw_power == ONLINE_OFF or self.raw_power > 0x03
        )


@dataclass(frozen=True, slots=True)
class UnitPresence:
    """Decoded 3-byte VRF bus presence record."""

    outdoor: int
    indoor: int
    online: int

    @property
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)


@dataclass(frozen=True, slots=True)
class UnitFault:
    """Decoded 10-byte V2.37 OEM ASCII fault record."""

    outdoor: int
    indoor: int
    code: str

    @property
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)


@dataclass(frozen=True, slots=True)
class Frame:
    """Validated wire frame from the gateway."""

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
        return [
            UnitStatus(
                outdoor=p[i],
                indoor=p[i + 1],
                on=(p[i + 2] != ONLINE_OFF and p[i + 2] <= 0x03 and bool(p[i + 2] & 1)),
                target=p[i + 3],
                mode=p[i + 4],
                fan=p[i + 5],
                room=p[i + 6],
                error=p[i + 7],
                swing=p[i + 8],
                raw_power=p[i + 2],
            )
            for i in range(0, len(p) - 9, 10)
        ]

    def presence(self) -> list[UnitPresence]:
        if self.function != FN_STATUS or self.control != ST_BUS:
            return []
        p = self.payload
        return [UnitPresence(p[i], p[i + 1], p[i + 2]) for i in range(0, len(p) - 2, 3)]

    def faults(self) -> list[UnitFault]:
        if self.function != FN_STATUS or self.control != ST_FAULT:
            return []
        p = self.payload
        return [
            UnitFault(
                outdoor=p[i],
                indoor=p[i + 1],
                code=p[i + 2 : i + 10].split(b"\x00", 1)[0].strip().decode("ascii", errors="replace"),
            )
            for i in range(0, len(p) - 9, 10)
        ]

    def addresses(self) -> list[tuple[int, int]]:
        if self.function not in CONTROL_FUNCTIONS or (
            self.count > 1 and self.payload == b"\xff\xff"
        ):
            return []
        p = self.payload
        return [(p[i], p[i + 1]) for i in range(0, len(p) - 1, 2)]


def payload_len(function: int, control: int, count: int) -> int | None:
    """Return expected payload byte length for header, or None if unknown."""
    if function == FN_STATUS:
        rec_len = _STATUS_RECORD_LEN.get(control)
        return None if rec_len is None else rec_len * count
    if function in CONTROL_FUNCTIONS:
        return _ADDR_RECORD_LEN * count
    return None


def _starts_valid_frame(buf: bytearray, offset: int) -> bool:
    """Return True when ``buf[offset:]`` begins with a complete valid frame."""
    rem = len(buf) - offset
    if rem < 7:
        return False
    fn, ctl, n = buf[offset + 1], buf[offset + 2], buf[offset + 3]
    if n == 0:
        return False
    if (
        n == 0xFF
        and (fn == FN_STATUS or fn in CONTROL_FUNCTIONS)
        and buf[offset + 4] == 0xFF
        and buf[offset + 5] == 0xFF
    ):
        return buf[offset + 6] == (sum(buf[offset : offset + 6]) & 0xFF)
    plen = payload_len(fn, ctl, n)
    if plen is None:
        return False
    total = HEADER_LEN + plen + 1
    if rem < total:
        return False
    return (sum(buf[offset : offset + total - 1]) & 0xFF) == buf[offset + total - 1]


def is_empty_status_frame(data: bytes | bytearray, gateway: int | None = None) -> int | None:
    """Return gateway byte if *data* contains a valid 5-byte empty status reply (count == 0)."""
    for i in range(len(data) - 4):
        gw = data[i]
        if (
            (gateway is None or gw == gateway)
            and data[i + 1] == FN_STATUS
            and data[i + 2] in _STATUS_RECORD_LEN
            and data[i + 3] == 0
            and ((gw + FN_STATUS + data[i + 2]) & 0xFF) == data[i + 4]
        ):
            return gw
    return None


def _is_heartbeat_head(buf: bytearray, gateway: int | None) -> bool | None:
    """Disambiguate leading ``0x12 0x34`` between TCP heartbeat and ``gw=0x12 FN_FAN``."""
    if gateway is not None and gateway != _HB0:
        return True
    if len(buf) < 4:
        return True if len(buf) == 3 and buf[2] not in FANS else None
    ctl, n = buf[2], buf[3]
    if ctl not in FANS or n == 0:
        return True
    if n > 1:
        if len(buf) >= 7 and buf[4] == 0xFF and buf[5] == 0xFF:
            return (sum(buf[:6]) & 0xFF) != buf[6]
        if n == 0xFF:
            if len(buf) < 7 and buf[4:6].count(0xFF) == len(buf) - 4:
                return None
            return True
        if len(buf) >= 7 and _starts_valid_frame(buf, 2):
            return True
    need = HEADER_LEN + _ADDR_RECORD_LEN * n + 1
    if len(buf) < need:
        return None
    return (sum(buf[: need - 1]) & 0xFF) != buf[need - 1]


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
        """Drop one stalled leading byte and drain any valid frames behind it."""
        if self._buf == HEARTBEAT_BYTES:
            if self._buf.__sizeof__() > _BUF_SHRINK_THRESHOLD:
                self._buf = bytearray()
            else:
                self._buf.clear()
            self.heartbeats += 1
            return []
        if self._buf:
            del self._buf[:1]
            self.dropped += 1
        return list(self._drain())

    def feed(self, data: bytes) -> list[Frame]:
        """Append *data* and return all complete, checksum-verified frames."""
        self._buf += data
        return list(self._drain())

    def _drain(self) -> Iterator[Frame]:
        buf = self._buf
        while True:
            if len(buf) >= 2 and buf[0] == _HB0 and buf[1] == _HB1:
                hb = _is_heartbeat_head(buf, self.gateway)
                if hb is True:
                    del buf[:2]
                    self.heartbeats += 1
                    continue
                if hb is None:
                    break
            if len(buf) < HEADER_LEN + 1:
                break
            gw, fn, ctl, count = buf[0], buf[1], buf[2], buf[3]
            if self.gateway is not None and gw != self.gateway:
                del buf[:1]
                self.dropped += 1
                continue
            if fn == FN_STATUS and count == 0xFF and len(buf) >= 7:
                if buf[4] == 0xFF and buf[5] == 0xFF and (sum(buf[:6]) & 0xFF) == buf[6]:
                    del buf[:7]  # strip reflected query_all / query_bus / query_faults
                    continue
            if count > 1 and fn in CONTROL_FUNCTIONS:
                if count == 0xFF and (buf[4] != 0xFF or (len(buf) >= 6 and buf[5] != 0xFF)):
                    del buf[:1]
                    self.dropped += 1
                    continue
                if len(buf) < 7:
                    break
                if buf[4] == 0xFF and buf[5] == 0xFF and (sum(buf[:6]) & 0xFF) == buf[6]:
                    raw = bytes(buf[:7])
                    del buf[:7]
                    yield Frame(gw, fn, ctl, count, b"\xff\xff", raw)
                    continue
                if count == 0xFF:
                    del buf[:1]
                    self.dropped += 1
                    continue
            plen = payload_len(fn, ctl, count)
            if plen is None or count == 0:
                del buf[:1]
                self.dropped += 1
                continue
            total = HEADER_LEN + plen + 1
            if len(buf) < total:
                break
            raw = bytes(buf[:total])
            if ((sum(raw) - raw[-1]) & 0xFF) != raw[-1]:
                del buf[:1]
                self.dropped += 1
                continue
            del buf[:total]
            yield Frame(gw, fn, ctl, count, raw[HEADER_LEN : total - 1], raw)
        if len(buf) > MAX_FRAME:
            self.dropped += len(buf)
            buf.clear()
        if not buf and buf.__sizeof__() > _BUF_SHRINK_THRESHOLD:
            self._buf = bytearray()


def decode_datagram(
    data: bytes, gateway: int | None = None, *, expect_uid: bool = True
) -> tuple[list[Frame], str | None, int]:
    """Decode one discrete UDP datagram into ``(frames, gateway_uid, dropped_bytes)``.

    Valid status/bus/control frames have lengths ``5 + 10n``, ``5 + 3n`` or ``5 + 2n``,
    none of which can equal 16; a 16-byte datagram without a valid frame is the hardware
    UID reply to ``0xB0`` when ``expect_uid`` is enabled.
    """
    if data == HEARTBEAT_BYTES:
        return [], None, 0
    nbytes = len(data)
    if nbytes >= HEADER_LEN + 1:
        gw, fn, ctl, count = data[0], data[1], data[2], data[3]
        if count >= 1 and (gateway is None or gw == gateway):
            if fn == FN_STATUS:
                rec_len = _STATUS_RECORD_LEN.get(ctl)
                if (
                    rec_len is not None
                    and nbytes == HEADER_LEN + rec_len * count + 1
                    and ((sum(data) - data[-1]) & 0xFF) == data[-1]
                ):
                    return (
                        [Frame(gw, fn, ctl, count, data[HEADER_LEN : nbytes - 1], data)],
                        None,
                        0,
                    )
            elif fn in CONTROL_FUNCTIONS:
                if count > 1 and nbytes == 7 and data[4] == 0xFF and data[5] == 0xFF:
                    if ((sum(data) - data[-1]) & 0xFF) == data[-1]:
                        return [Frame(gw, fn, ctl, count, b"\xff\xff", data)], None, 0
                elif count < 0xFF and nbytes == HEADER_LEN + _ADDR_RECORD_LEN * count + 1:
                    if ((sum(data) - data[-1]) & 0xFF) == data[-1]:
                        return (
                            [Frame(gw, fn, ctl, count, data[HEADER_LEN : nbytes - 1], data)],
                            None,
                            0,
                        )
    reader = FrameReader(gateway)
    frames = reader.feed(data)
    if not frames and expect_uid and nbytes == GW_UID_LEN:
        return [], data.hex().upper(), 0
    return frames, None, reader.dropped + reader.pending

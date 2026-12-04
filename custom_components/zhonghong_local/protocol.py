"""Clean-room ZhongHong (中弘/中宏) VRF local wire protocol (V2.37 + Keil-EWEB B17).

Supports both local binary transports exposed by ZhongHong VRF gateways:

* **UDP port 43708**: active on all Keil-EWEB / B17 firmwares (including local-only
  firmwares where TCP 9999 is closed and HTTP 80 CGI single-connection polling lags).
* **TCP port 9999**: persistent push socket on firmwares with the TCP server enabled.

Wire frame layout::

    gateway | function | control | count | payload ... | checksum

``checksum`` is the sum of every preceding byte modulo 256.

* ``0x50`` status:
  * ``control`` ``0x01`` (single), ``0x0F`` (subset), ``0xFF`` (all): ``count`` records of
    10 bytes ``outdoor, indoor, power, target_c, mode, fan, room_c, error, swing, flags``.
  * ``control`` ``0x02`` (bus presence): ``count`` records of 3 bytes
    ``outdoor, indoor, online`` (``0x01`` online, ``0x02`` offline).
* ``0x31`` power, ``0x32`` target temperature, ``0x33`` mode, ``0x34`` fan speed,
  ``0x35`` swing: new value in ``control``, ``count = 1``, payload ``outdoor, indoor``.
  The gateway echoes single-unit writes byte for byte.
* ``0xB0`` gateway identity query on UDP 43708 (``FF B0 00 00 00 00 AF``): gateway replies
  with its 16-byte hardware UID.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

DEFAULT_TCP_PORT = 9999
DEFAULT_PORT = DEFAULT_TCP_PORT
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
ST_SOME = 0x0F
ST_ALL = 0xFF
ONLINE_OK = 0x01
ONLINE_OFF = 0x02

_STATUS_RECORD_LEN: dict[int, int] = {
    ST_ONE: 10,
    ST_SOME: 10,
    ST_ALL: 10,
    ST_BUS: 3,
}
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
MAX_FRAME = HEADER_LEN + 10 * 255 + 1


class ZhongHongProtocolError(ValueError):
    """Raised when a ZhongHong frame cannot be encoded or validated."""


def checksum(data: bytes | bytearray) -> int:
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
    return build(gateway, FN_STATUS, ST_ALL, 0xFF, b"\xff\xff")


def query_bus(gateway: int) -> bytes:
    """Build indoor-unit bus presence query."""
    return build(gateway, FN_STATUS, ST_BUS, 0xFF, b"\xff\xff")


def query_gateway_id() -> bytes:
    """Build UDP gateway identity query (FF B0 00 00 00 00 AF -> 16-byte UID)."""
    return build(0xFF, FN_GW_HELLO, 0x00, 0x00, b"\x00\x00")


def query_one(gateway: int, outdoor: int, indoor: int) -> bytes:
    """Build status query for a single indoor unit."""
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

    @property
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)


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
class Frame:
    """Validated wire frame from the gateway."""

    gateway: int
    function: int
    control: int
    count: int
    payload: bytes

    @property
    def raw(self) -> bytes:
        return build(self.gateway, self.function, self.control, self.count, self.payload)

    def statuses(self) -> list[UnitStatus]:
        if self.function != FN_STATUS or self.control == ST_BUS:
            return []
        p = self.payload
        return [
            UnitStatus(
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
            for i in range(0, len(p) - 9, 10)
        ]

    def presence(self) -> list[UnitPresence]:
        if self.function != FN_STATUS or self.control != ST_BUS:
            return []
        p = self.payload
        return [UnitPresence(p[i], p[i + 1], p[i + 2]) for i in range(0, len(p) - 2, 3)]

    def addresses(self) -> list[tuple[int, int]]:
        if self.function not in CONTROL_FUNCTIONS:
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
            if len(buf) >= 2 and buf[0] == 0x12 and buf[1] == 0x34 and self.gateway != 0x12:
                del buf[:2]
                self.heartbeats += 1
                continue
            if len(buf) < HEADER_LEN + 1:
                break
            gw, fn, ctl, count = buf[0], buf[1], buf[2], buf[3]
            if (
                fn == FN_STATUS
                and count == 0xFF
                and len(buf) >= 7
                and buf[4] == 0xFF
                and buf[5] == 0xFF
                and buf[6] == checksum(buf[:6])
            ):
                del buf[:7]  # strip reflected query_all / query_bus request
                continue
            plen = payload_len(fn, ctl, count)
            if plen is None or count == 0 or (self.gateway is not None and gw != self.gateway):
                del buf[:1]
                self.dropped += 1
                continue
            total = HEADER_LEN + plen + 1
            if len(buf) < total:
                break
            if checksum(buf[: total - 1]) != buf[total - 1]:
                del buf[:1]
                self.dropped += 1
                continue
            frame = Frame(gw, fn, ctl, count, bytes(buf[HEADER_LEN : total - 1]))
            del buf[:total]
            yield frame
        if len(buf) > MAX_FRAME:
            self.dropped += len(buf)
            buf.clear()


def decode_datagram(
    data: bytes, gateway: int | None = None
) -> tuple[list[Frame], str | None, int]:
    """Decode one discrete UDP datagram into ``(frames, gateway_uid, dropped_bytes)``.

    Valid status/bus/control frames have lengths ``5 + 10n``, ``5 + 3n`` or ``5 + 2n``,
    none of which can equal 16; a 16-byte datagram is the hardware UID reply to ``0xB0``.
    """
    if len(data) == GW_UID_LEN:
        return [], data.hex().upper(), 0
    reader = FrameReader(gateway)
    frames = reader.feed(data)
    return frames, None, reader.dropped + reader.pending

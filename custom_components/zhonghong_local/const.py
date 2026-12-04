"""Constants and naming helpers for the ZhongHong Local VRF integration."""
from __future__ import annotations

from collections.abc import Mapping
import re

DOMAIN = "zhonghong_local"
PLATFORMS: tuple[str, ...] = ("climate", "sensor")

CONF_HOST = "host"
CONF_TRANSPORT = "transport"
CONF_PORT = "port"
CONF_GATEWAY_ADDR = "gateway_addr"
CONF_UNIT_NAMES = "unit_names"

TRANSPORT_UDP = "udp"
TRANSPORT_TCP = "tcp"
TRANSPORTS: tuple[str, ...] = (TRANSPORT_UDP, TRANSPORT_TCP)

DEFAULT_UDP_PORT = 43708
DEFAULT_TCP_PORT = 9999
DEFAULT_PORT = 0  # 0 = automatic protocol default (43708 for UDP, 9999 for TCP)
DEFAULT_GATEWAY_ADDR = 0  # 0 = auto-detect

MANUFACTURER = "ZhongHong (中弘)"
GATEWAY_MODEL_UDP = "VRF Local Gateway (UDP 43708)"
GATEWAY_MODEL_TCP = "VRF Local Gateway (TCP 9999)"
UNIT_MODEL = "VRF Indoor Unit"

CLIMATE_TRANSLATION_KEY = "zhonghong_vrf"

FAN_AUTO = "auto"
FAN_BREEZE = "breeze"
FAN_DIFFUSE = "diffuse"
FAN_LOW = "low"
FAN_MEDIUM_LOW = "medium_low"
FAN_MEDIUM = "medium"
FAN_MEDIUM_HIGH = "medium_high"
FAN_HIGH = "high"

FAN_MODES: list[str] = [
    FAN_AUTO,
    FAN_BREEZE,
    FAN_LOW,
    FAN_MEDIUM_LOW,
    FAN_MEDIUM,
    FAN_MEDIUM_HIGH,
    FAN_HIGH,
]

RAW_TO_FAN_MODE: dict[int, str] = {
    0x00: FAN_AUTO,
    0x06: FAN_BREEZE,
    0x04: FAN_LOW,
    0x05: FAN_MEDIUM_LOW,
    0x02: FAN_MEDIUM,
    0x03: FAN_MEDIUM_HIGH,
    0x01: FAN_HIGH,
}

FAN_MODE_TO_RAW: dict[str, int] = {
    FAN_AUTO: 0x00,
    FAN_BREEZE: 0x06,
    FAN_DIFFUSE: 0x06,
    FAN_LOW: 0x04,
    FAN_MEDIUM_LOW: 0x05,
    FAN_MEDIUM: 0x02,
    FAN_MEDIUM_HIGH: 0x03,
    FAN_HIGH: 0x01,
}

_GENERIC_NAME_RE = re.compile(
    r"^(?:空调|中央空调|室内机|内机|indoor\s*unit|unit|vrf|hvac|ac)?[\s\-_#:：]*\d+[\-_.]\d+$",
    re.IGNORECASE,
)

_HVAC_SUFFIXES: tuple[str, ...] = (
    "中央空调室内机",
    "空调室内机",
    "中央空调",
    "空调内机",
    "室内机",
    "风管机",
    "多联机",
    "新风机",
    "空调",
    "内机",
    "air conditioner",
    "indoor unit",
    "fan coil",
    "fcu",
    "hvac",
    "vrf",
    "ac",
)

_ADDR_LINE_RE = re.compile(
    r"^\s*(\d{1,3})\s*[-_.]\s*(\d{1,3})\s*[=:：]\s*(.+?)\s*$"
)


def default_unit_name(outdoor: int, indoor: int) -> str:
    """Return the default display name for an unmapped indoor unit."""
    return f"空调 {outdoor}-{indoor}"


def infer_suggested_area(name: str | None) -> str | None:
    """Infer a Home Assistant suggested_area from an indoor unit name.

    Examples:
        "餐厅空调" -> "餐厅"
        "主卧中央空调" -> "主卧"
        "Living Room AC" -> "Living Room"
        "空调 1-1" -> None
    """
    if not name:
        return None
    cleaned = name.strip()
    if not cleaned or _GENERIC_NAME_RE.match(cleaned):
        return None

    lower = cleaned.lower()
    for suffix in _HVAC_SUFFIXES:
        if lower.endswith(suffix):
            prefix = cleaned[: len(cleaned) - len(suffix)].strip(" -_/:：·")
            if prefix and not prefix.isdigit() and not _GENERIC_NAME_RE.match(prefix):
                return prefix
            return None

    # Custom room-only label such as "餐厅" or "主卧"
    if not re.search(r"\d+\s*[-_.]\s*\d+", cleaned):
        return cleaned
    return None


def parse_unit_names(raw: str | Mapping[str, str] | None) -> dict[tuple[int, int], str]:
    """Parse optional multiline/comma-separated ``outdoor-indoor=Name`` mappings.

    Raises ValueError when any non-empty, non-comment entry is malformed.
    """
    if raw is None or raw == "":
        return {}
    if isinstance(raw, Mapping):
        out_map: dict[tuple[int, int], str] = {}
        for k, v in raw.items():
            label = str(v).strip()
            if not label:
                continue
            out_map.update(parse_unit_names(f"{k}={label}"))
        return out_map

    result: dict[tuple[int, int], str] = {}
    chunks = re.split(r"[\r\n,;；，]+", str(raw))
    for chunk in chunks:
        line = chunk.strip()
        if not line or line.startswith("#"):
            continue
        match = _ADDR_LINE_RE.match(line)
        if not match:
            raise ValueError(f"Invalid unit mapping entry: {line!r}")
        outdoor = int(match.group(1))
        indoor = int(match.group(2))
        unit_label = match.group(3).strip()
        if not (0 <= outdoor <= 255 and 0 <= indoor <= 255) or not unit_label:
            raise ValueError(f"Unit address out of range (0..255): {line!r}")
        result[(outdoor, indoor)] = unit_label
    return result


def format_unit_names(mapping: Mapping[tuple[int, int], str]) -> str:
    """Serialize ``{(outdoor, indoor): name}`` back into sorted ``1-1=Name`` lines."""
    return "\n".join(
        f"{out}-{ind}={label}"
        for (out, ind), label in sorted(mapping.items())
        if label
    )

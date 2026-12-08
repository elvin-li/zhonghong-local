"""Constants, config merging, and unit naming helpers for ZhongHong Local VRF."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .transport import protocol as P

DOMAIN = "zhonghong_local"
PLATFORMS: tuple[str, ...] = ("climate", "sensor")

CONF_HOST = "host"
CONF_TRANSPORT = "transport"
CONF_PORT = "port"
CONF_GATEWAY_ADDR = "gateway_addr"
CONF_UNIT_NAMES = "unit_names"

TRANSPORT_UDP = P.TRANSPORT_UDP
TRANSPORT_TCP = P.TRANSPORT_TCP
TRANSPORTS: tuple[str, ...] = (TRANSPORT_UDP, TRANSPORT_TCP)

DEFAULT_UDP_PORT = P.DEFAULT_UDP_PORT
DEFAULT_TCP_PORT = P.DEFAULT_TCP_PORT
DEFAULT_PORT = P.DEFAULT_PORT
DEFAULT_GATEWAY_ADDR = P.DEFAULT_GATEWAY_ADDR

MANUFACTURER = "ZhongHong (中弘)"
GATEWAY_MODEL_UDP = f"VRF Local Gateway (UDP {DEFAULT_UDP_PORT})"
GATEWAY_MODEL_TCP = f"VRF Local Gateway (TCP {DEFAULT_TCP_PORT})"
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

FAN_MODES: list[str] = list(P.FANS.values())

RAW_TO_FAN_MODE: dict[int, str] = dict(P.FANS)

FAN_MODE_TO_RAW: dict[str, int] = {
    **{name: raw for raw, name in P.FANS.items()},
    FAN_DIFFUSE: 0x06,
}

_HVAC_SUFFIXES_CJK: tuple[str, ...] = (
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
)
_HVAC_SUFFIXES_ASCII: tuple[str, ...] = (
    "air conditioner",
    "indoor unit",
    "fan coil",
    "fcu",
    "hvac",
    "vrf",
    "ac",
)

_GENERIC_NAME_RE = re.compile(
    r"^(?:空调|中央空调|室内机|内机|indoor\s*unit|unit|vrf|hvac|ac)?[\s\-_#:：]*\d+[\-_.]\d+$",
    re.IGNORECASE,
)
_EMBEDDED_ADDR_RE = re.compile(r"\d+\s*[-_.]\s*\d+")
_SPLIT_MAPPING_RE = re.compile(r"[\r\n,;；，]+")
_ADDR_LINE_RE = re.compile(r"^(\d{1,3})\s*[-_.]\s*(\d{1,3})\s*[=:：]\s*(.+)$")


def merged_entry_config(entry: Any) -> Mapping[str, Any]:
    """Return merged config entry data and options (options override data)."""
    return {**entry.data, **entry.options} if entry.options else entry.data


def default_unit_name(outdoor: int, indoor: int) -> str:
    """Return default display name for an unmapped indoor unit."""
    return f"AC {outdoor}-{indoor}"


def infer_suggested_area(name: str | None) -> str | None:
    """Infer suggested Home Assistant area from an indoor unit name."""
    if not name:
        return None
    cleaned = name.strip()
    if not cleaned:
        return None
    if cleaned[-1].isdigit():
        if cleaned.startswith(("AC ", "空调 ")):
            tail = cleaned[3:]
            dash = tail.find("-")
            if dash > 0 and tail[:dash].isdigit() and tail[dash + 1 :].isdigit():
                return None
        if _GENERIC_NAME_RE.match(cleaned):
            return None

    matched_len = 0
    if cleaned[-1].isascii():
        lower = cleaned.lower()
        if lower.endswith(_HVAC_SUFFIXES_ASCII):
            for suffix in _HVAC_SUFFIXES_ASCII:
                if lower.endswith(suffix):
                    matched_len = len(suffix)
                    break
    elif cleaned.endswith(_HVAC_SUFFIXES_CJK):
        for suffix in _HVAC_SUFFIXES_CJK:
            if cleaned.endswith(suffix):
                matched_len = len(suffix)
                break

    if matched_len:
        prefix = cleaned[:-matched_len].strip(" -_/:：·")
        if prefix and not prefix.isdigit() and (
            not prefix[-1].isdigit() or not _GENERIC_NAME_RE.match(prefix)
        ):
            return prefix
        return None

    if not _EMBEDDED_ADDR_RE.search(cleaned):
        return cleaned
    return None


def parse_unit_names(raw: str | Mapping[str, str] | None) -> dict[tuple[int, int], str]:
    """Parse unit-name mapping or delimited ``outdoor-indoor=Name`` text into ``{(out, in): name}``."""
    if not raw:
        return {}
    text = (
        "\n".join(
            f"{k}={label}"
            for k, v in raw.items()
            if (label := str(v).strip())
        )
        if isinstance(raw, Mapping)
        else str(raw)
    )
    if not text:
        return {}

    result: dict[tuple[int, int], str] = {}
    for chunk in _SPLIT_MAPPING_RE.split(text):
        line = chunk.strip()
        if not line or line.startswith("#"):
            continue
        match = _ADDR_LINE_RE.match(line)
        if not match:
            raise ValueError(f"Invalid unit mapping entry: {line!r}")
        outdoor = int(match.group(1))
        indoor = int(match.group(2))
        if outdoor > 255 or indoor > 255:
            raise ValueError(f"Unit address out of range (0..255): {line!r}")
        result[(outdoor, indoor)] = match.group(3)
    return result


def format_unit_names(mapping: Mapping[tuple[int, int], str]) -> str:
    """Format non-empty ``{(outdoor, indoor): name}`` entries as sorted ``out-in=Name`` lines."""
    if not mapping:
        return ""
    return "\n".join(
        f"{out}-{ind}={label}"
        for (out, ind), label in sorted(mapping.items())
        if label
    )

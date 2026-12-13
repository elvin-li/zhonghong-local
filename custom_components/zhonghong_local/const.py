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
_LINE_SPLIT_RE = re.compile(r"[\r\n]+")
_SPLIT_MAPPING_RE = re.compile(r"[,;；，]+")
_ADDR_LINE_RE = re.compile(r"^(\d{1,3})\s*[-_.]\s*(\d{1,3})\s*[=:：]\s*(.+)$")
_KEY_ADDR_RE = re.compile(r"^\s*(\d{1,3})\s*[-_.]\s*(\d{1,3})\s*$")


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
            dash = cleaned.find("-", 3)
            if dash > 3 and cleaned[3:dash].isdigit() and cleaned[dash + 1 :].isdigit():
                return None
        if _GENERIC_NAME_RE.match(cleaned):
            return None

    matched_len = 0
    if cleaned[-1].isascii():
        tail_lower = cleaned[-15:].lower()
        if tail_lower.endswith(_HVAC_SUFFIXES_ASCII):
            for suffix in _HVAC_SUFFIXES_ASCII:
                if tail_lower.endswith(suffix):
                    cut_pos = len(cleaned) - len(suffix)
                    if cut_pos == 0 or not (cleaned[cut_pos - 1].isascii() and cleaned[cut_pos - 1].isalpha()):
                        matched_len = len(suffix)
                    break
    elif cleaned.endswith(_HVAC_SUFFIXES_CJK):
        matched_len = len(next(s for s in _HVAC_SUFFIXES_CJK if cleaned.endswith(s)))

    if matched_len:
        prefix = cleaned[:-matched_len].strip(" -_/:：·")
        if (
            prefix
            and not prefix.isdigit()
            and (not prefix[-1].isdigit() or not _GENERIC_NAME_RE.match(prefix))
            and not _EMBEDDED_ADDR_RE.search(prefix)
        ):
            return prefix
        return None

    if not _EMBEDDED_ADDR_RE.search(cleaned):
        return cleaned
    return None


def _parse_addr_key(key: Any) -> tuple[int, int]:
    if (
        isinstance(key, tuple)
        and len(key) == 2
        and type(key[0]) is int
        and type(key[1]) is int
        and 0 <= key[0] <= 255
        and 0 <= key[1] <= 255
    ):
        return key
    match = _KEY_ADDR_RE.match(str(key))
    if not match:
        raise ValueError(f"Invalid unit mapping key: {key!r}")
    out, ind = int(match.group(1)), int(match.group(2))
    if out > 255 or ind > 255:
        raise ValueError(f"Unit address out of range (0..255): {key!r}")
    return (out, ind)


def parse_unit_names(raw: str | Mapping[Any, Any] | None) -> dict[tuple[int, int], str]:
    """Parse unit-name mapping or delimited ``outdoor-indoor=Name`` text into ``{(out, in): name}``."""
    if not raw:
        return {}
    result: dict[tuple[int, int], str] = {}
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            if label := str(v).strip():
                result[_parse_addr_key(k)] = label
        return result

    for raw_line in _LINE_SPLIT_RE.split(str(raw)):
        stripped_line = raw_line.strip()
        if not stripped_line or stripped_line.startswith("#"):
            continue
        chunks = (
            (stripped_line,)
            if (
                "," not in stripped_line
                and ";" not in stripped_line
                and "；" not in stripped_line
                and "，" not in stripped_line
            )
            else _SPLIT_MAPPING_RE.split(stripped_line)
        )
        for chunk in chunks:
            line = chunk.strip()
            if not line:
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
        f"{out}-{ind}={cleaned}"
        for (out, ind), label in sorted(mapping.items())
        if (cleaned := str(label).strip())
    )

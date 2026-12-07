"""Validation tests for manifest.json, hacs.json, translations parity, and privacy hygiene."""
from __future__ import annotations

import json
from pathlib import Path
import re

from custom_components.zhonghong_local.const import FAN_MODES

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "zhonghong_local"


def _shape(obj):
    if isinstance(obj, dict):
        return {k: _shape(v) for k, v in obj.items()}
    return type(obj).__name__


def _placeholders(obj, prefix: str = "") -> dict[str, list[str]]:
    if isinstance(obj, dict):
        out: dict[str, list[str]] = {}
        for k, v in obj.items():
            out.update(_placeholders(v, f"{prefix}.{k}"))
        return out
    if isinstance(obj, str):
        return {prefix: sorted(re.findall(r"\{(\w+)\}", obj))}
    return {}


def test_manifest_hassfest_key_order_and_zero_requirements() -> None:
    raw = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    keys = list(raw.keys())
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:]), "manifest.json keys after domain/name must be sorted"
    assert raw["domain"] == "zhonghong_local"
    assert raw["requirements"] == []
    assert raw["config_flow"] is True
    assert raw["iot_class"] == "local_push"
    assert raw["integration_type"] == "hub"


def test_hacs_json_configuration() -> None:
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["zip_release"] is True
    assert hacs["filename"] == "zhonghong_local.zip"
    assert hacs["homeassistant"] == "2026.9.0"


def test_strings_and_translations_parity_and_fan_modes() -> None:
    strings = json.loads((INTEGRATION / "strings.json").read_text(encoding="utf-8"))
    en = json.loads((INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8"))
    zh = json.loads(
        (INTEGRATION / "translations" / "zh-Hans.json").read_text(encoding="utf-8")
    )

    assert "title" not in strings
    assert {k: v for k, v in en.items() if k != "title"} == strings
    assert _shape(en) == _shape(zh)
    assert _placeholders(en) == _placeholders(zh)
    assert zh["title"] == "中弘中央空调本地直连"

    zh_fan_states = zh["entity"]["climate"]["zhonghong_vrf"]["state_attributes"][
        "fan_mode"
    ]["state"]
    for mode in (*FAN_MODES, "diffuse"):
        assert mode in zh_fan_states and zh_fan_states[mode]


def test_repository_privacy_and_path_hygiene() -> None:
    forbidden = (
        "192" + ".168.",
        "/" + "Users/",
        "Photo" + "Vault",
        "ai-" + "offload",
    )
    skip_dirs = {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".hypothesis",
        "dist",
        ".venv",
    }
    binary_Exts = {".png", ".zip", ".pyc"}

    offenders: list[tuple[str, str]] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = set(path.relative_to(ROOT).parts)
        if skip_dirs & rel_parts or path.suffix.lower() in binary_Exts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for needle in forbidden:
            if needle in text:
                offenders.append((path.relative_to(ROOT).as_posix(), needle))

    assert offenders == [], f"Privacy/hygiene violation found: {offenders}"

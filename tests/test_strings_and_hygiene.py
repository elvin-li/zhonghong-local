"""Validation tests for manifest.json, hacs.json, translations parity, privacy, and doc hygiene."""
from __future__ import annotations

import ast
import io
import json
import os
import re
import tokenize
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from custom_components.zhonghong_local.const import FAN_MODE_TO_RAW

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "zhonghong_local"
SKIP_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".hypothesis",
        "dist",
        ".venv",
    }
)
BINARY_EXTS = frozenset({".png", ".zip", ".pyc"})
_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
_FORBIDDEN_SUBSTRINGS = (
    "192" + ".168.",
    "/" + "Users/",
    "Photo" + "Vault",
    "ai-" + "offload",
)
_PAST_ZH = (
    "之" + "前",
    "原" + "来",
    "以" + "前",
    "原" + "有",
    "旧" + "版",
    "旧" + "式",
)
_PAST_EN_RE = re.compile(
    r"\b(?:" + "|".join(("prev" + "iously", "form" + "erly", "used " + "to")) + r")\b",
    re.IGNORECASE,
)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _iter_repo_text_files() -> Iterator[tuple[str, Path, str]]:
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            if name.startswith("._"):
                continue
            path = base / name
            if path.suffix.lower() in BINARY_EXTS:
                continue
            rel = path.relative_to(ROOT).as_posix()
            yield rel, path, path.read_text(encoding="utf-8", errors="ignore")


def _shape(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: _shape(v) for k, v in obj.items()}
    return type(obj).__name__


def _placeholders(obj: object, prefix: str = "") -> dict[str, list[str]]:
    if isinstance(obj, dict):
        out: dict[str, list[str]] = {}
        for k, v in obj.items():
            out.update(_placeholders(v, f"{prefix}.{k}"))
        return out
    if isinstance(obj, str):
        return {prefix: sorted(_PLACEHOLDER_RE.findall(obj))}
    return {}


def test_manifest_hassfest_key_order_and_zero_requirements() -> None:
    raw = _read_json(INTEGRATION / "manifest.json")
    keys = list(raw.keys())
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:]), "manifest.json keys after domain/name must be sorted"
    assert raw["domain"] == "zhonghong_local"
    assert raw["requirements"] == []
    assert raw["config_flow"] is True
    assert raw["iot_class"] == "local_push"
    assert raw["integration_type"] == "hub"


def test_hacs_json_configuration() -> None:
    hacs = _read_json(ROOT / "hacs.json")
    assert hacs["zip_release"] is True
    assert hacs["filename"] == "zhonghong_local.zip"
    assert hacs["homeassistant"] == "2026.9.0"


def test_strings_and_translations_parity_and_fan_modes() -> None:
    strings = _read_json(INTEGRATION / "strings.json")
    en = _read_json(INTEGRATION / "translations" / "en.json")
    zh = _read_json(INTEGRATION / "translations" / "zh-Hans.json")

    assert "title" not in strings
    assert {k: v for k, v in en.items() if k != "title"} == strings
    assert _shape(en) == _shape(zh)
    assert _placeholders(en) == _placeholders(zh)
    assert zh["title"] == "中弘中央空调本地直连"

    zh_fan_states = zh["entity"]["climate"]["zhonghong_vrf"]["state_attributes"][
        "fan_mode"
    ]["state"]
    for mode in FAN_MODE_TO_RAW:
        assert zh_fan_states.get(mode)


def test_repository_privacy_and_path_hygiene() -> None:
    offenders: list[tuple[str, str]] = []
    for rel, _, text in _iter_repo_text_files():
        for needle in _FORBIDDEN_SUBSTRINGS:
            if needle in text:
                offenders.append((rel, needle))

    assert offenders == [], f"Privacy/hygiene violations: {offenders}"


def test_no_past_tense_in_comments_and_docs() -> None:
    offenders: list[tuple[str, str]] = []
    for rel, path, text in _iter_repo_text_files():
        if rel == "CHANGELOG.md":
            continue
        snippets: list[str] = []
        suffix = path.suffix.lower()
        if suffix == ".py":
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(
                    node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                ) and (doc := ast.get_docstring(node, clean=False)):
                    snippets.append(doc)
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT:
                    snippets.append(tok.string)
        elif suffix in {".md", ".json"}:
            snippets.append(text)
        for snip in snippets:
            for needle in _PAST_ZH:
                if needle in snip:
                    offenders.append((rel, needle))
            if m := _PAST_EN_RE.search(snip):
                offenders.append((rel, m.group(0)))

    assert offenders == [], f"Past-tense phrasing in comments/docs: {offenders}"

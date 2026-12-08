"""Tests for scripts/build_release_zip.py and scripts/changelog_section.py."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import zipfile

import pytest

from scripts.build_release_zip import build, manifest_version
from scripts.changelog_section import extract_section

ROOT = Path(__file__).resolve().parent.parent


def test_build_release_zip_has_integration_at_root_and_is_deterministic(
    tmp_path: Path,
) -> None:
    ver = manifest_version()
    zip_a = build(f"v{ver}", tmp_path / "a" / "zhonghong_local.zip")
    zip_b = build(f"v{ver}", tmp_path / "b" / "zhonghong_local.zip")

    assert zip_a.read_bytes() == zip_b.read_bytes()

    with zipfile.ZipFile(zip_a) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "__init__.py" in names
        assert "climate.py" in names
        assert "sensor.py" in names
        assert "config_flow.py" in names
        assert "translations/zh-Hans.json" in names
        assert "translations/en.json" in names
        assert "brand/icon.png" in names
        assert "LICENSE" in names
        assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["domain"] == "zhonghong_local"
        assert manifest["version"] == ver
        assert manifest["requirements"] == []

        for name in names:
            raw = zf.read(name)
            if name.endswith(".py"):
                tree = ast.parse(raw.decode("utf-8"))
                assert ast.get_docstring(tree) is None
            elif name.endswith(".json"):
                assert b"\n" not in raw
            elif name.endswith(".png"):
                assert zf.getinfo(name).compress_type == zipfile.ZIP_STORED


def test_build_release_zip_rejects_mismatched_tag(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        build("v99.99.99", tmp_path / "bad.zip")


def test_changelog_section_extracts_current_release() -> None:
    ver = manifest_version()
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    notes = extract_section(ver, changelog)
    assert notes.strip()
    notes_010 = extract_section("0.1.0", changelog)
    assert "43708" in notes_010 and "ClimateEntity" in notes_010

"""Tests for scripts/build_release_zip.py and scripts/changelog_section.py."""
from __future__ import annotations

import ast
import json
import runpy
import sys
import zipfile
from pathlib import Path

import pytest

from scripts import build_release_zip as brz
from scripts.build_release_zip import build, collect_entries, manifest_version, strip_python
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


def _normalize_ast_without_docs(tree: ast.AST) -> ast.AST:
    """Drop module/class/function docstrings and top-level TYPE_CHECKING blocks for AST parity."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                node.body[0] = ast.Pass() if (len(node.body) == 1 and not isinstance(node, ast.Module)) else first
                if (len(node.body) > 1 or isinstance(node, ast.Module)) and node.body[0] is first:
                    del node.body[0]
    if isinstance(tree, ast.Module):
        has_future = any(
            isinstance(n, ast.ImportFrom) and n.module == "__future__" and any(a.name == "annotations" for a in n.names)
            for n in tree.body
        )
        if has_future:
            kept: list[ast.stmt] = []
            stripped_tc = False
            for stmt in tree.body:
                if (
                    isinstance(stmt, ast.If)
                    and not stmt.orelse
                    and isinstance(stmt.test, ast.Name)
                    and stmt.test.id == "TYPE_CHECKING"
                ):
                    stripped_tc = True
                    continue
                kept.append(stmt)
            if stripped_tc:
                tree.body = kept
                still_used = any(
                    isinstance(n, ast.Name) and n.id == "TYPE_CHECKING" for n in ast.walk(tree)
                )
                if not still_used:
                    tree.body = [
                        stmt
                        for stmt in tree.body
                        if not (
                            isinstance(stmt, ast.ImportFrom)
                            and stmt.module == "typing"
                            and len(stmt.names) == 1
                            and stmt.names[0].name == "TYPE_CHECKING"
                            and stmt.names[0].asname is None
                        )
                    ]
    return tree


def test_strip_python_ast_equivalence_across_integration() -> None:
    integration_dir = ROOT / "custom_components" / "zhonghong_local"
    for py_file in sorted(integration_dir.rglob("*.py")):
        raw = py_file.read_text(encoding="utf-8")
        stripped = strip_python(raw)
        expected_tree = _normalize_ast_without_docs(ast.parse(raw))
        actual_tree = ast.parse(stripped)
        assert ast.dump(actual_tree, include_attributes=False) == ast.dump(
            expected_tree, include_attributes=False
        ), f"AST mismatch for {py_file.name}"


def test_strip_python_edge_cases_and_cli_paths(tmp_path: Path, monkeypatch, capsys) -> None:
    tc_src = (
        "from __future__ import annotations\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    # comment inside type check\n"
        "    import os\n"
        "x = 1\n"
    )
    assert strip_python(tc_src) == "from __future__ import annotations\nx=1\n"

    kept_src = (
        "from __future__ import annotations\n"
        "def f():\n"
        "    if TYPE_CHECKING:\n"
        "        pass\n"
        "x = TYPE_CHECKING\n"
    )
    assert "if TYPE_CHECKING:" in strip_python(kept_src)
    assert strip_python("x = 1\n") == "x=1\n"
    assert strip_python('"""doc"""\n') == ""

    complex_src = 'a = 1 .__add__(2) + -3\nb = (\n    f"hi {a}"\n)\nc = """L1\nL2"""\n'
    out = strip_python(complex_src)
    assert ast.parse(out)
    assert "1 .__add__" in out
    assert '"""L1\nL2"""' in out

    # Collect filter & missing LICENSE error
    pkg = tmp_path / "pkg"
    (pkg / "brand").mkdir(parents=True)
    (pkg / "brand" / "logo.svg").write_text("<svg/>", encoding="utf-8")
    (pkg / "brand" / "icon.png").write_bytes(b"png")
    (pkg / ".DS_Store").write_text("x", encoding="utf-8")
    (pkg / "._x.py").write_text("x=1", encoding="utf-8")
    (pkg / "a.pyc").write_bytes(b"0")
    (pkg / "strings.json").write_text("{}", encoding="utf-8")
    (pkg / "mod.py").write_text("x=1\n", encoding="utf-8")
    (pkg / "manifest.json").write_text('{"version":"0.1.0"}', encoding="utf-8")
    lic = tmp_path / "LICENSE"
    with pytest.raises(FileNotFoundError):
        collect_entries(pkg, lic)
    lic.write_text("MIT", encoding="utf-8")
    arcnames = [name for _, name in collect_entries(pkg, lic)]
    assert arcnames == ["brand/icon.png", "manifest.json", "mod.py", "LICENSE"]

    # Temp zip cleanup on transform error
    def _boom(_path: Path, _arc: str) -> tuple[bytes, int]:
        raise RuntimeError("boom")

    monkeypatch.setattr(brz, "_transform_entry", _boom)
    out_zip = tmp_path / "out.zip"
    with pytest.raises(RuntimeError):
        build("v0.1.0", out_zip, integration_dir=pkg, license_path=lic)
    assert not out_zip.with_suffix(".zip.tmp").exists()

    # Main & script entrypoint coverage
    def _fake_build(_tag: str, dest: Path) -> Path:
        dest.write_bytes(b"x")
        return dest

    monkeypatch.setattr(brz, "build", _fake_build)
    assert brz.main(["--tag", "v0.1.0", "--out", str(out_zip)]) == 0
    assert "1 bytes)" in capsys.readouterr().out

    # Fenced changelog blocks, empty sections, and CLI execution
    fence_md = (
        "## [0.1.00]\nno\n"
        "```md\n## [0.1.0]\nfake\n```\n"
        "~~~\n## [0.1.0]\n~~~\n"
        "## [0.1.0]\n\n## [0.2.0]\n"
    )
    assert extract_section("0.1.0", fence_md) == ""
    assert extract_section("0.1.0", "## [0.1.0]") == ""
    with pytest.raises(SystemExit):
        extract_section("9.9.9", fence_md)

    monkeypatch.setattr(sys, "argv", ["changelog_section.py", "-h"])
    with pytest.raises(SystemExit):
        runpy.run_path(str(ROOT / "scripts" / "changelog_section.py"), run_name="__main__")
    monkeypatch.setattr(sys, "argv", ["changelog_section.py", manifest_version()])
    runpy.run_path(str(ROOT / "scripts" / "changelog_section.py"), run_name="__main__")
    assert capsys.readouterr().out.strip()

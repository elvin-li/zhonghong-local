#!/usr/bin/env python3
"""Build a deterministic HACS release zip with ``custom_components/zhonghong_local`` at root.

Usage:
    python scripts/build_release_zip.py --tag v0.1.0 [--out dist/zhonghong_local.zip]
"""
from __future__ import annotations

import argparse
import ast
import io
import json
from pathlib import Path
import sys
import tokenize
import zipfile

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "zhonghong_local"
LICENSE_FILE = ROOT / "LICENSE"
_SKIP_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}
_SKIP_NAMES = {".DS_Store", "strings.json"}
_FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def manifest_version(integration_dir: Path = INTEGRATION) -> str:
    """Read the version string from manifest.json."""
    data = json.loads((integration_dir / "manifest.json").read_text(encoding="utf-8"))
    return str(data["version"])


def _ast_offset(
    lines: list[str], offs: list[int], lineno: int, col_bytes: int
) -> int:
    char_col = len(lines[lineno - 1].encode("utf-8")[:col_bytes].decode("utf-8"))
    return offs[lineno - 1] + char_col


def _doc_cuts(src: str, lines: list[str], offs: list[int]) -> list[tuple[int, int, str]]:
    tree = ast.parse(src)
    cuts: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        if not node.body:
            continue
        first = node.body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
            and first.end_lineno is not None
            and first.end_col_offset is not None
        ):
            repl = (
                "pass"
                if len(node.body) == 1 and not isinstance(node, ast.Module)
                else ""
            )
            cuts.append(
                (
                    _ast_offset(lines, offs, first.lineno, first.col_offset),
                    _ast_offset(lines, offs, first.end_lineno, first.end_col_offset),
                    repl,
                )
            )
    return cuts


def strip_python(src: str) -> str:
    """Strip comments and docstrings from *src* for compact release packaging."""
    lines = src.splitlines(keepends=True)
    offs = [0]
    for ln in lines:
        offs.append(offs[-1] + len(ln))
    cuts = _doc_cuts(src, lines, offs)
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            if tok.start[0] <= 2 and "coding" in tok.string:
                continue
            cuts.append(
                (offs[tok.start[0] - 1] + tok.start[1], offs[tok.end[0] - 1] + tok.end[1], "")
            )

    buf: list[str] = []
    prev = 0
    for start, end, repl in sorted(cuts):
        if start > prev:
            buf.append(src[prev:start])
        if repl and start >= prev:
            buf.append(repl)
        prev = max(prev, end)
    buf.append(src[prev:])
    cleaned = "".join(buf)

    str_lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(cleaned).readline):
        if tok.type == tokenize.STRING and tok.start[0] != tok.end[0]:
            str_lines.update(range(tok.start[0], tok.end[0] + 1))

    out_lines: list[str] = []
    for idx, ln in enumerate(cleaned.splitlines(), 1):
        if idx in str_lines:
            out_lines.append(ln)
        else:
            stripped = ln.rstrip()
            if stripped:
                out_lines.append(stripped)
    res = "\n".join(out_lines) + "\n"
    ast.parse(res)
    return res


def collect_entries(
    integration_dir: Path = INTEGRATION, license_path: Path = LICENSE_FILE
) -> list[tuple[Path, str]]:
    """Return sorted ``(source_path, archive_name)`` entries for the release zip."""
    entries: list[tuple[Path, str]] = []
    for path in sorted(integration_dir.rglob("*")):
        rel = path.relative_to(integration_dir)
        if not path.is_file() or (_SKIP_DIRS & set(rel.parts)):
            continue
        if path.suffix in _SKIP_SUFFIXES or path.name in _SKIP_NAMES:
            continue
        if rel.parts[0] == "brand" and path.suffix.lower() == ".svg":
            continue
        entries.append((path, rel.as_posix()))
    if not license_path.is_file():
        raise FileNotFoundError(f"Required LICENSE file missing: {license_path}")
    entries.append((license_path, "LICENSE"))
    return entries


def _transform_entry(src_path: Path, arcname: str) -> tuple[bytes, int]:
    raw = src_path.read_bytes()
    lower = arcname.lower()
    if lower.endswith(".png"):
        return raw, zipfile.ZIP_STORED
    if lower.endswith(".json"):
        compact = json.dumps(
            json.loads(raw.decode("utf-8")), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        return compact, zipfile.ZIP_DEFLATED
    if lower.endswith(".py"):
        return strip_python(raw.decode("utf-8")).encode("utf-8"), zipfile.ZIP_DEFLATED
    return raw, zipfile.ZIP_DEFLATED


def build(
    tag: str,
    out: Path,
    *,
    integration_dir: Path = INTEGRATION,
    license_path: Path = LICENSE_FILE,
) -> Path:
    """Validate tag against manifest.json and write deterministic release zip."""
    expected_tag = f"v{manifest_version(integration_dir)}"
    if tag != expected_tag:
        raise SystemExit(f"Tag {tag!r} does not match manifest version {expected_tag!r}")

    entries = collect_entries(integration_dir, license_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for src_path, arcname in entries:
            data, ctype = _transform_entry(src_path, arcname)
            info = zipfile.ZipInfo(arcname, _FIXED_TIME)
            info.compress_type = ctype
            info.external_attr = 0o644 << 16
            if ctype == zipfile.ZIP_DEFLATED:
                zf.writestr(info, data, compresslevel=9)
            else:
                zf.writestr(info, data)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True, help="Release tag, e.g. v0.1.0")
    parser.add_argument(
        "--out", type=Path, default=ROOT / "dist" / "zhonghong_local.zip"
    )
    args = parser.parse_args(argv)
    out = build(args.tag, args.out)
    print(f"{out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

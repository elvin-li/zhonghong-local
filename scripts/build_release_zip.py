#!/usr/bin/env python3
"""Build a deterministic HACS release zip with integration files and LICENSE at archive root.

Usage:
    python scripts/build_release_zip.py --tag v0.1.0 [--out dist/zhonghong_local.zip]
"""
from __future__ import annotations

import argparse
import ast
import io
import itertools
import json
import os
import sys
import tokenize
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "zhonghong_local"
LICENSE_FILE = ROOT / "LICENSE"
_SKIP_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}
_SKIP_NAMES = {".DS_Store", "strings.json"}
_FIXED_TIME = (2026, 1, 1, 0, 0, 0)
_FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", -1)


def manifest_version(integration_dir: Path = INTEGRATION) -> str:
    """Return the version string from manifest.json."""
    data = json.loads((integration_dir / "manifest.json").read_bytes())
    return str(data["version"])


def _ast_offset(
    lines: list[str], offs: list[int], lineno: int, col_bytes: int
) -> int:
    ln = lines[lineno - 1]
    char_col = col_bytes if ln.isascii() else len(ln.encode("utf-8")[:col_bytes].decode("utf-8"))
    return offs[lineno - 1] + char_col


def _doc_cuts(src: str, lines: list[str], offs: list[int]) -> list[tuple[int, int, str]]:
    tree = ast.parse(src)
    has_future_annotations = any(
        isinstance(n, ast.ImportFrom)
        and n.module == "__future__"
        and any(a.name == "annotations" for a in n.names)
        for n in tree.body
    )
    cuts: list[tuple[int, int, str]] = []
    stripped_tc = False

    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
        ):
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
        if (
            has_future_annotations
            and isinstance(node, ast.If)
            and not node.orelse
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
            and node.end_lineno is not None
            and node.end_col_offset is not None
        ):
            stripped_tc = True
            cuts.append(
                (
                    _ast_offset(lines, offs, node.lineno, node.col_offset),
                    _ast_offset(lines, offs, node.end_lineno, node.end_col_offset),
                    "",
                )
            )

    if stripped_tc:
        for node in tree.body:
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "typing"
                and len(node.names) == 1
                and node.names[0].name == "TYPE_CHECKING"
                and node.end_lineno is not None
                and node.end_col_offset is not None
            ):
                cuts.append(
                    (
                        _ast_offset(lines, offs, node.lineno, node.col_offset),
                        _ast_offset(lines, offs, node.end_lineno, node.end_col_offset),
                        "",
                    )
                )
    return cuts


def strip_python(src: str) -> str:
    """Strip comments, docstrings, type-only blocks, and excess indentation for release packaging."""
    lines = src.splitlines(keepends=True)
    offs = [0, *itertools.accumulate(map(len, lines))]
    cuts = _doc_cuts(src, lines, offs)
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            cuts.append(
                (
                    offs[tok.start[0] - 1] + tok.start[1],
                    offs[tok.end[0] - 1] + tok.end[1],
                    "",
                )
            )

    buf: list[str] = []
    prev = 0
    for start, end, repl in sorted(cuts):
        if start < prev:
            continue
        buf.append(src[prev:start])
        if repl:
            buf.append(repl)
        prev = end
    buf.append(src[prev:])
    cleaned = "".join(buf)

    str_lines: set[int] = set()
    line_indent: dict[int, int] = {}
    cont_lines: set[int] = set()
    indent_depth = 0
    paren_depth = 0
    for tok in tokenize.generate_tokens(io.StringIO(cleaned).readline):
        ttype = tok.type
        if ttype in (tokenize.STRING, _FSTRING_MIDDLE) and tok.start[0] != tok.end[0]:
            str_lines.update(range(tok.start[0], tok.end[0] + 1))
        elif ttype == tokenize.INDENT:
            indent_depth += 1
        elif ttype == tokenize.DEDENT:
            indent_depth -= 1
        elif ttype == tokenize.OP:
            if tok.string in "([{":
                paren_depth += 1
            elif tok.string in ")]}":
                paren_depth -= 1
        if tok.start[0] not in line_indent and ttype not in (
            tokenize.INDENT,
            tokenize.DEDENT,
            tokenize.NL,
            tokenize.NEWLINE,
            tokenize.ENDMARKER,
        ):
            line_indent[tok.start[0]] = indent_depth
        if ttype == tokenize.NL and paren_depth > 0:
            cont_lines.add(tok.end[0] + 1)

    out_lines: list[str] = []
    for idx, ln in enumerate(cleaned.splitlines(), 1):
        if idx in str_lines:
            out_lines.append(ln)
            continue
        stripped = ln.strip()
        if not stripped:
            continue
        pad = " " * (line_indent.get(idx, 0) + (1 if idx in cont_lines else 0))
        out_lines.append(f"{pad}{stripped}")
    res = ("\n".join(out_lines) + "\n") if out_lines else ""
    ast.parse(res)
    return res


def collect_entries(
    integration_dir: Path = INTEGRATION, license_path: Path = LICENSE_FILE
) -> list[tuple[Path, str]]:
    """Return sorted ``(source_path, archive_name)`` pairs for the release zip."""
    entries: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(integration_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        root_dir = Path(dirpath)
        for name in sorted(filenames):
            if name in _SKIP_NAMES or name.startswith("._"):
                continue
            path = root_dir / name
            suffix = path.suffix.lower()
            if suffix in _SKIP_SUFFIXES:
                continue
            rel = path.relative_to(integration_dir)
            if rel.parts[0] == "brand" and suffix == ".svg":
                continue
            entries.append((path, rel.as_posix()))
    entries.sort(key=lambda item: item[1])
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
            json.loads(raw), ensure_ascii=False, separators=(",", ":")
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
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for src_path, arcname in entries:
            data, ctype = _transform_entry(src_path, arcname)
            info = zipfile.ZipInfo(arcname, _FIXED_TIME)
            info.compress_type = ctype
            info.create_system = 3
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    return out


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and build the release zip."""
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

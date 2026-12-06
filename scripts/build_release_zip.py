#!/usr/bin/env python3
"""Build a deterministic HACS release zip with ``custom_components/zhonghong_local`` at root.

Usage:
    python scripts/build_release_zip.py --tag v0.1.0 [--out dist/zhonghong_local.zip]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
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
            info = zipfile.ZipInfo(arcname, _FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, src_path.read_bytes())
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

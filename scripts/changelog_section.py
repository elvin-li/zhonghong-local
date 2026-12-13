#!/usr/bin/env python3
"""Extract the CHANGELOG.md section for a release version.

Usage:
    python scripts/changelog_section.py 0.1.0
"""
from __future__ import annotations

import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def extract_section(version: str, text: str) -> str:
    """Return trimmed markdown body for ``version`` from CHANGELOG text."""
    header = f"## [{version}]"
    lines = text.splitlines()
    start_idx: int | None = None
    in_fence = False
    for idx, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if start_idx is None:
            if line.startswith(header) and (
                len(line) == len(header) or line[len(header)] in " \t"
            ):
                start_idx = idx + 1
        elif line.startswith("## "):
            body = "\n".join(lines[start_idx:idx]).strip()
            return f"{body}\n" if body else ""
    if start_idx is None:
        raise SystemExit(f"CHANGELOG.md has no section for [{version}]")
    body = "\n".join(lines[start_idx:]).strip()
    return f"{body}\n" if body else ""


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] in {"-h", "--help"}:
        raise SystemExit(__doc__)
    sys.stdout.write(
        extract_section(sys.argv[1], CHANGELOG.read_text(encoding="utf-8"))
    )

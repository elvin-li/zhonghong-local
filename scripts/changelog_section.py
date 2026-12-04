#!/usr/bin/env python3
"""Extract the CHANGELOG.md section for a release version.

Usage:
    python scripts/changelog_section.py 0.1.0
"""
from __future__ import annotations

from pathlib import Path
import re
import sys

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def extract_section(version: str, text: str) -> str:
    header = re.compile(rf"^## \[{re.escape(version)}\]", re.MULTILINE)
    match = header.search(text)
    if not match:
        raise SystemExit(f"CHANGELOG.md has no section for [{version}]")
    rest = text[match.end() :]
    nxt = re.search(r"^## ", rest, re.MULTILINE)
    body = rest[: nxt.start()] if nxt else rest
    return body.split("\n", 1)[1].strip() + "\n"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    sys.stdout.write(
        extract_section(sys.argv[1], CHANGELOG.read_text(encoding="utf-8"))
    )

#!/usr/bin/env python3
"""Extract the CHANGELOG.md section for a release version.

Usage:
    python scripts/changelog_section.py 0.1.0
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def extract_section(version: str, text: str) -> str:
    """Return trimmed markdown body for ``version`` from CHANGELOG text."""
    pattern = rf"^## \[{re.escape(version)}\][^\n]*(?:\n|$)(.*?)(?=^## |\Z)"
    match = re.search(pattern, text, re.MULTILINE | re.DOTALL)
    if not match:
        raise SystemExit(f"CHANGELOG.md has no section for [{version}]")
    return match.group(1).strip() + "\n"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    sys.stdout.write(
        extract_section(sys.argv[1], CHANGELOG.read_text(encoding="utf-8"))
    )

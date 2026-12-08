"""Pytest fixtures and import path setup for zhonghong_local."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (str(HERE / "stubs"), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from homeassistant.config_entries import ConfigEntriesManager  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402


@pytest.fixture
async def hass() -> HomeAssistant:
    ha = HomeAssistant()
    ha.config_entries = ConfigEntriesManager(ha)
    return ha

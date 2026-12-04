from __future__ import annotations

from enum import StrEnum
from typing import Any


class SelectSelectorMode(StrEnum):
    LIST = "list"
    DROPDOWN = "dropdown"


class SelectSelectorConfig(dict[str, Any]):
    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)


class SelectSelector:
    def __init__(self, config: SelectSelectorConfig) -> None:
        self.config = config


class TextSelectorConfig(dict[str, Any]):
    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)


class TextSelector:
    def __init__(self, config: TextSelectorConfig | None = None) -> None:
        self.config = config or TextSelectorConfig()

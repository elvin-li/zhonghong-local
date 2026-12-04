"""Lightweight voluptuous stub for offline tests without external dependencies."""
from __future__ import annotations

from typing import Any


class Marker:
    def __init__(self, key: Any, default: Any = None, **kw: Any) -> None:
        self.key = key
        self.default = default

    def __hash__(self) -> int:
        return hash(self.key)

    def __eq__(self, other: Any) -> bool:
        return getattr(other, "key", other) == self.key


class Required(Marker):
    pass


class Optional(Marker):
    pass


class Invalid(Exception):
    pass


class Schema:
    def __init__(self, schema: Any, **kw: Any) -> None:
        self.schema = schema

    def __call__(self, data: Any) -> Any:
        return data

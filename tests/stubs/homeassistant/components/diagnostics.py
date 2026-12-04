from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

REDACTED = "**REDACTED**"


def async_redact_data(data: Any, to_redact: Iterable[Any]) -> Any:
    keys = set(to_redact)
    if isinstance(data, Mapping):
        return {
            k: (REDACTED if k in keys else async_redact_data(v, keys))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [async_redact_data(item, keys) for item in data]
    return data

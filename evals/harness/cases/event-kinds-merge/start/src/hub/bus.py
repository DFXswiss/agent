"""The bus of the hub: one row per event."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .kinds import KINDS

Write = Callable[[int, str, dict[str, Any]], None]


def publish(write: Write, kind: str, *, org: str, data: dict[str, Any]) -> None:
    """Write one event of `kind` for the organization `org`; an unknown kind is an error of the caller."""
    write(KINDS[kind], org, dict(data))

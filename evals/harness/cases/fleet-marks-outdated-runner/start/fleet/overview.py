"""The page "Fleet": every device of the platform and how many need attention."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from fleet.texts import text

DISK_FULL = 0.9


def row(device: Mapping[str, Any], lang: str) -> dict[str, Any]:
    kinds = ["online" if device["online"] else "offline"]
    if device["disk_ratio"] >= DISK_FULL:
        kinds.append("disk")
    return {
        "name": device["name"],
        "badges": [{"kind": kind, "text": text(kind, lang)} for kind in kinds],
        "sessions": device["sessions"],
    }


def overview(devices: Sequence[Mapping[str, Any]], minimum: str, lang: str) -> dict[str, Any]:
    """The rows and the figure `attention`; `minimum` is the oldest runner version the hub accepts."""
    waiting = [device for device in devices if not device["online"] or device["disk_ratio"] >= DISK_FULL]
    return {"attention": len(waiting), "minimum": minimum, "rows": [row(device, lang) for device in devices]}

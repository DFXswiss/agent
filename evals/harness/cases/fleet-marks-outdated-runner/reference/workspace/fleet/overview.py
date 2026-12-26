"""The page "Fleet": every device of the platform and how many need attention."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from fleet.devices import runner_badge
from fleet.texts import text

DISK_FULL = 0.9


def row(device: Mapping[str, Any], minimum: str, lang: str) -> dict[str, Any]:
    kinds = ["online" if device["online"] else "offline"]
    if device["disk_ratio"] >= DISK_FULL:
        kinds.append("disk")
    badges = [{"kind": kind, "text": text(kind, lang)} for kind in kinds]
    runner = runner_badge(device.get("runner_version"), minimum, lang)
    return {
        "name": device["name"],
        "badges": badges + ([runner] if runner else []),
        "sessions": device["sessions"],
    }


def needs_attention(found: Mapping[str, Any]) -> bool:
    """Any badge beside `online` asks for a look."""
    return any(badge["kind"] != "online" for badge in found["badges"])


def overview(devices: Sequence[Mapping[str, Any]], minimum: str, lang: str) -> dict[str, Any]:
    """The rows and the figure `attention`; `minimum` is the oldest runner version the hub accepts."""
    rows = [row(device, minimum, lang) for device in devices]
    return {"attention": sum(needs_attention(found) for found in rows), "minimum": minimum, "rows": rows}

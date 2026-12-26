"""The page "Devices": one card per device of the person."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from fleet.texts import text
from fleet.versions import parse


def runner_badge(running: object, minimum: str, lang: str) -> dict[str, str] | None:
    """The badge of a runner below the minimum or without a valid version; None for a current one."""
    found, least = parse(running), parse(minimum)
    if found is None:
        return {"kind": "runner_unknown", "text": text("runner_unknown", lang)}
    if least is None or found >= least:
        return None
    return {"kind": "outdated", "text": text("outdated", lang, running=str(running), minimum=minimum)}


def cards(devices: Sequence[Mapping[str, Any]], minimum: str, lang: str) -> list[dict[str, Any]]:
    found = []
    for device in devices:
        state = "online" if device["online"] else "offline"
        badges = [{"kind": state, "text": text(state, lang)}]
        below = runner_badge(device.get("runner_version"), minimum, lang)
        found.append({"name": device["name"], "badges": badges + ([below] if below else [])})
    return found

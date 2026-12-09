"""The section `capacity_move` of `GET /v1/device/state` (ADR-631, contracts/changes/ADR-631.md; ADR-027 section 4).

`capacity_move: {api: 1}` while the hub runs with `AGENT_HUB_CAPACITY_MOVE=1` (the gate of ADR-631): a runner then
answers release requests with the outbox item `session_release`. Without the gate the field is left out and the hub
lists no release request (`agent_hub.sessions.device_state`). The release request of a session is listed with the
session by the sessions area, which owns `sessions`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest

API = 1


def provide(request: StateRequest) -> Mapping[str, Any]:
    """`capacity_move` behind the gate (module docstring)."""
    return {"capacity_move": {"api": API} if request.config.capacity_move else OMIT}


SECTION = Section(fields=("capacity_move",), provide=provide)

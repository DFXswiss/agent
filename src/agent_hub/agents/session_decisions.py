"""`guest_change` of the `sessions[]` entries of the device state (`agent_hub.device.decisions.session_fields`): the
guest contract change the guest of the session's VM must hold - for a window of the second agent program, whose terminal
came with it (`agent_hub.agents.session_types`). Only the hub decides it; the runner looks at the guest of the VM it
starts the session in (`agent_runner.sessions.start`)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_hub.agents import session_types
from agent_hub.agents.combinations import CODEX
from agent_hub.device.state import StateRequest


def asks(depth: int, program: str | None) -> bool:
    """Whether `guest_change` asks for the type of a session of this depth and agent program: a main session of the
    second program. The device state reads the types of their tasks ahead (`agent_hub.sessions.device_state`)."""
    return depth == 0 and program == CODEX


def guest_change(state: StateRequest, sessions: list[dict[str, Any]]) -> dict[str, str]:
    """The change per session ID: every main session of the second program whose task has no prompt. One read for all of
    them, none for a device without a main session of that program."""
    mains = [item for item in sessions if asks(item["depth"], item.get("agent_program"))]
    found = session_types.types(state.connection, sorted({item["task_id"] for item in mains}))
    return {
        item["session_id"]: session_types.CHANGE for item in mains if found.get(item["task_id"]) == session_types.WINDOW
    }


FIELDS: Mapping[str, Callable[[StateRequest, list[dict[str, Any]]], Mapping[str, Any]]] = {"guest_change": guest_change}

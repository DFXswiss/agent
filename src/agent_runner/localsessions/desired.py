"""The section `local_sessions` of `GET /v1/device/state` (ADR-114 section 6,
`contracts/api/device-state.response.json`).

The hub is untrusted (00-overview.md section 3, B2): each field is checked, a malformed list fails the step
(`wire.ResponseInvalid`); a hub without the section lists none. Whether a session is adopted is decided by the tmux
session on this Mac (`adopt.py`), never by this list alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.reconcile import wire
from agent_runner.sessions.desired import SESSION_STATES


@dataclass(frozen=True)
class DesiredLocal:
    session_id: str
    task_id: str
    org_id: str
    wg_id: str
    state: str
    owner_id: str


def parse(item: object) -> DesiredLocal:
    data = wire.obj(item, "local_sessions")
    state = data.get("state")
    if not isinstance(state, str) or state not in SESSION_STATES:
        raise wire.ResponseInvalid("local_sessions")
    return DesiredLocal(
        session_id=wire.uuid_text(data.get("session_id"), "local_sessions"),
        task_id=wire.uuid_text(data.get("task_id"), "local_sessions"),
        org_id=wire.uuid_text(data.get("org_id"), "local_sessions"),
        wg_id=wire.uuid_text(data.get("wg_id"), "local_sessions"),
        state=state,
        owner_id=wire.uuid_text(data.get("owner_id"), "local_sessions"),
    )


def desired_local(answer: Mapping[str, Any]) -> list[DesiredLocal]:
    if "local_sessions" not in answer:
        return []
    return [parse(item) for item in wire.array(answer.get("local_sessions"), "local_sessions")]

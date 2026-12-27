"""The full current state of a session after the hub refused one of its transitions (HOT-44).

A `session_transition` the hub refuses (`rejected`, for example `request_invalid` when its state machine does not
allow the step) leaves the hub with a state the session no longer has: the web shows a wrong state and the task looks
stuck. The runner therefore reports the session's **full current state** once more, as a `session_transition` with
`resync: true` behind the items already written. The hub takes it from every state that has not begun to end
(`agent_hub.sessions.derive.resync_step`), so a refused transition never leaves the hub's state wrong for good.

`body(...)` builds that item from the local row (`runner.session`), in the caller's transaction:

- nothing for an unknown session, for a refused item that already was such a report (no loop: the hub refused the
  full state itself, for example because it ends the session), and for a session that has ended here (`stopped`,
  `failed`): its final transition is in the outbox already and the hub takes it from every state that has not ended;
- the refused body itself with `resync` when it still names the session's current state (its reason, wait and model
  fields stay as reported); otherwise the current state with the device time now and no reason. The pusher takes the
  platform prompt (`PROMPT`) out of the refused body first when the hub does not announce that it reads it
  (`PROMPT_REPORTS`): a hub rolled back to an older release would refuse the full state for the same field.

Several refusals of one session in a push give one report (`Pusher` keeps the sessions of the push).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

SESSION_TRANSITION = "session_transition"
FINAL = frozenset({"stopped", "failed"})
MODEL_FIELDS = ("model_access", "model_id")
PROMPT = "platform_prompt_id"
PROMPT_REPORTS = "platform_prompt_reports"


def time_text(seconds: float) -> str:
    """`2026-11-21T12:00:00.000Z` (contracts `time`) of a Unix time."""
    value = datetime.fromtimestamp(seconds, UTC)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


async def body(conn: AsyncConnection[Any], refused: Mapping[str, Any], wall: float) -> dict[str, Any] | None:
    """The `session_transition` body that reports the session's full current state, None when there is nothing to
    report (module docstring)."""
    session_id = refused.get("session_id")
    if refused.get("resync") is True or not isinstance(session_id, str):
        return None
    cur = await conn.execute(
        "SELECT state, vm_id, model_access, model_id, claude_session_id IS NOT NULL FROM runner.session WHERE id = %s",
        (session_id,),
    )
    row = await cur.fetchone()
    if row is None or row[0] in FINAL:
        return None
    state, vm_id, model_access, model_id, has_claude = row
    if refused.get("state") == state:
        found = dict(refused)
    else:
        found = {"session_id": session_id, "state": state, "reason": None, "at": time_text(wall)}
        for name, value in zip(MODEL_FIELDS, (model_access, model_id), strict=True):
            if value is not None:
                found[name] = value
        if has_claude:
            found["claude_session_id_present"] = True
        if "agent_version" in refused:
            found["agent_version"] = refused["agent_version"]
    if vm_id is not None:
        found["vm_id"] = vm_id
    found["resync"] = True
    return found

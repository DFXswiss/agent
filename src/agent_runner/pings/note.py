"""The sentence that makes a waiting main session end its turn instead of asking again (05-runner.md section 9 "Wake").

The wake (`pings.wake`) saves requests only when a session that waits for a subagent's turn or a pending operation ends
its turn instead of asking again. The platform's own answers say so where the session is about to ask again: the
answer of `get_operation` while the operation is `pending` and of `get_subagent_result` while the child's turn waits
or runs carry `wake` (`contracts/mcp/objects.json#/$defs/wake_note`) with `NOTES[kind]`.

`noted(conn, session, answer, kind, op_type)` adds it only where a wake follows (the caller asks only about what wakes
the session: its own operation, `queries.tools.get_operation._woken`, or its own child): for a main session (depth 0; a
subagent is never woken and keeps waiting with `wait_seconds`), for an operation not of the class `ask` (`ASK`: the
person's answer comes as a prompt, no wake), not of an operation the hub named quiet for the task (`quiet`, the turn
rules of a mode the hub drives: `pings.wake` wakes nobody for it there), and for a guest with the contract change
`WAKE-NOTE`
(`guest_features.WAKE_NOTE`; an older guest would refuse the field, so it gets the answer as before). Every other
answer stays as it is, so a session can always ask as before.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features

SUBAGENT = "subagent.finished"
OPERATION = "operation.finished"
FIELD = "wake"
NOTES = {
    SUBAGENT: (
        "This session gets a prompt when this turn of the subagent ends: with nothing else to do, end your turn now"
        " instead of asking again."
    ),
    OPERATION: (
        "This session gets a prompt when this operation is final: with nothing else to do, end your turn now instead"
        " of asking again."
    ),
}
ASK = frozenset(
    {
        "human.question",
        "human.approval",
        "person.request",
        "pull.note",
        "task.capture",
        "task.complete",
        "task.todo_add",
    }
)
"""The operation types of the class `ask` (`contracts/ops/classes.json`): no wake and no sentence for them."""


async def quiet(conn: Any, task_id: str, op_type: str) -> bool:
    """Whether the hub named `op_type` among the quiet operations of a mode on for the task (`runner.task_mode.turns`,
    `quiet_operations`, ADR-1417 addendum of 2026-12-21): its end wakes no session of the task (`pings.wake`)."""
    cursor = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM runner.task_mode WHERE task_id = %s AND turns->'quiet_operations' ? %s)",
        (task_id, op_type),
    )
    found = await cursor.fetchone()
    return bool(found and found[0])


async def noted(
    conn: Any, session: LocalSession, answer: Mapping[str, Any], kind: str, op_type: str | None = None
) -> dict[str, Any]:
    """`answer` with `wake` where a wake follows (module docstring), else as it is."""
    out = dict(answer)
    if session.depth != 0 or op_type in ASK:
        return out
    if op_type is not None and await quiet(conn, session.task_id, op_type):
        return out
    if not await guest_features.current_guest(conn, session.vm_id, guest_features.WAKE_NOTE):
        return out
    out[FIELD] = NOTES[kind]
    return out

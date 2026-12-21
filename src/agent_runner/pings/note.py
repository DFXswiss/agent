"""The sentence that makes a waiting main session end its turn instead of asking again (05-runner.md section 9 "Wake").

The wake (`pings.wake`) saves requests only when a session that waits for a subagent's turn or a pending operation ends
its turn instead of asking again. The platform's own answers say so where the session is about to ask again: the
answer of `get_operation` while the operation is `pending` and of `get_subagent_result` while the child's turn waits
or runs carry `wake` (`contracts/mcp/objects.json#/$defs/wake_note`) with `NOTES[kind]`.

`noted(conn, session, answer, kind, op_type)` adds it only where a wake follows (the caller asks only about what wakes
the session: its own operation, `queries.tools.get_operation._woken`, or its own child): for a main session (depth 0; a
subagent is never woken and keeps waiting with `wait_seconds`), for an operation not of the class `ask` (`ASK`: the
person's answer comes as a prompt, no wake), not of `QUIET` in a task of the working mode `coordinator` (`HUB_DRIVEN`:
`pings.wake` wakes nobody for it there), and for a guest with the contract change `WAKE-NOTE`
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
ASK = frozenset({"human.question", "human.approval", "person.request", "task.complete"})
"""The operation types of the class `ask` (`contracts/ops/classes.json`): no wake and no sentence for them."""
HUB_DRIVEN = "coordinator"
"""The working mode whose next step after a turn end is the hub's job (ADR-1417): its driver gives a job only while the
main session has ended its turn, so a wake that brings the session no work only holds that job back (task 01a2977e,
2026-12-21 07:43Z: the wake after `subagent.stop`)."""
QUIET = frozenset({"subagent.stop", "workvm.release", "browser.close", "mac.release"})
"""Operation types whose end gives the session nothing to do: in a task of `HUB_DRIVEN` their end wakes no session and
their pending answer names no wake (`pings.wake`)."""


async def hub_driven(conn: Any, task_id: str) -> bool:
    """Whether the working mode `HUB_DRIVEN` is on for the task (`runner.task_mode`, the hub's section `task_modes`)."""
    cursor = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM runner.task_mode WHERE task_id = %s AND mode = %s)", (task_id, HUB_DRIVEN)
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
    if op_type in QUIET and await hub_driven(conn, session.task_id):
        return out
    if not await guest_features.current_guest(conn, session.vm_id, guest_features.WAKE_NOTE):
        return out
    out[FIELD] = NOTES[kind]
    return out

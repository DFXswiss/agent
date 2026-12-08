"""Checkpoints whose restored start failed are not offered again (migration `0073_context_start_failures`).

A runner that restored a checkpoint into a main session whose start then failed (`START_FAILURES`, before the restored
agent ran - also a resumed session that moved to another VM) names that checkpoint in the `failed` transition
(`restored_object`, only to a hub that sends `restore_reports: true` in the device state, `RESTORE_REPORTS`). `record`
stores it in the transaction of that transition (`agent_hub.sessions.transitions.apply`). Only what the runner
restored counts: a start that took the emergency path, restored another checkpoint or failed before its restore
records nothing. The runner marks the same on its own device; the hub's record lets the rule hold on every device of
the workgroup, since the platform's next attempt (`agent_hub.sessions.recovery`) is placed on any of them.

`refused(task, object, session)`: the device state does not offer `object` to the main session `session` when a start
from it failed `FAILURES_MAX` times (never again), or when the task's previous start - the newest main session created
before `session`, without one a device refused for lack of capacity (it never got to its restore, `CAPACITY`) -
failed from it (the next start goes without it; when that one fails as well, the checkpoint was not the cause, and the
start after it may try it once more), or when that previous main session failed with `model_not_allowed` (ADR-791:
its conversation carries a model of the other provider family, so its successor starts a new conversation on its own
binding instead of resuming one that would be refused again). Instead of `context` the session's entry then names
`context_refused {object_id}`: the runner takes the reported emergency path `restore_failed` at once (workspace from the task's branch,
the task's messages) and waits for no checkpoint.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.contexts import store

Connection = psycopg.Connection[Any]
START_FAILURES = frozenset({"sandbox_failed", "agent_start_failed"})
"""Failures of a start that a restored checkpoint may have caused."""
FAILURES_MAX = 2
"""Failed starts from one checkpoint after which it is never offered again."""
MODEL_NOT_ALLOWED = "model_not_allowed"
"""A session served across provider families (ADR-791): its conversation carries the model of the other family, so
the task's next start goes without its checkpoint - a new session on its own binding."""
CAPACITY = "capacity_exhausted"
"""A session a device refused for lack of capacity never got to its restore (as `device_state._resume_from`)."""
RESTORE_REPORTS = "restore_reports"
"""The device state field that tells a runner that this hub reads `restored_object` of a failed transition."""


def failures(connection: Connection, task_id: str, object_id: str) -> int:
    row = connection.execute(
        "SELECT count(*) FROM hub.context_start_failure WHERE task_id = %s AND object_id = %s", (task_id, object_id)
    ).fetchone()
    return 0 if row is None else int(row[0])


def refused(connection: Connection, task_id: str, object_id: str, session_id: str) -> bool:
    """Whether `object_id` is not offered to the main session `session_id` (module docstring)."""
    count = failures(connection, task_id, object_id)
    if count >= FAILURES_MAX:
        return True
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.context_start_failure f WHERE f.session_id = p.id AND f.object_id = %s),"
        " p.state = 'failed' AND p.state_reason = %s"
        " FROM hub.session s JOIN hub.session p ON p.task_id = s.task_id AND p.depth = 0"
        " AND (p.created_at, p.id) < (s.created_at, s.id) AND (p.first_working_at IS NOT NULL OR p.state <> 'failed'"
        " OR p.state_reason <> %s) WHERE s.id = %s"
        " ORDER BY p.created_at DESC, p.id DESC LIMIT 1",
        (object_id, MODEL_NOT_ALLOWED, CAPACITY, session_id),
    ).fetchone()
    if row is None:
        return False
    failed_from_it, crossed = bool(row[0]), bool(row[1])
    return crossed or (count > 0 and failed_from_it)


def offered(
    connection: Connection, task_id: str, session_id: str, restore_object: object
) -> tuple[dict[str, Any] | None, str | None]:
    """`(context, refused_object)` of a main session's device state entry: the checkpoint it may restore (the pinned
    one while complete, else the newest), or None and the object it must not restore (module docstring)."""
    checkpoint = None if restore_object is None else store.complete_checkpoint(connection, task_id, str(restore_object))
    checkpoint = checkpoint or store.newest(connection, task_id)
    if checkpoint is None:
        return None, None
    if refused(connection, task_id, str(checkpoint["object_id"]), session_id):
        return None, str(checkpoint["object_id"])
    return checkpoint, None


def record(
    connection: Connection, session_id: UUID | str, reason: str | None, restored: str | None, failed_at: datetime
) -> bool:
    """The main session `session_id` failed with `reason` after its runner restored checkpoint `restored` (module
    docstring); whether a row was written."""
    if restored is None or reason not in START_FAILURES:
        return False
    row = connection.execute("SELECT task_id FROM hub.session WHERE id = %s AND depth = 0", (session_id,)).fetchone()
    if row is None:
        return False
    connection.execute(
        "INSERT INTO hub.context_start_failure (session_id, task_id, object_id, failed_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (session_id) DO NOTHING",
        (session_id, row[0], restored, failed_at),
    )
    return True

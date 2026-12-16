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
before `session`, without one that ended before it ever worked with a reason meaning no agent ran - refused for lack
of capacity, ended for the task's model (`model_outdated`) or moved off a failed device while it still started; it
never got to its restore (`agent_hub.sessions.derive.ran_no_agent_sql`, as `device_state.RESUME_FROM_SQL`) -
failed from it (the next start goes without it; when that one fails as well, the checkpoint was not the cause, and the
start after it may try it once more). Instead of `context` the session's entry then names `context_refused
{object_id}`: the runner takes the reported emergency path `restore_failed` at once (workspace from the task's branch,
the task's messages) and waits for no checkpoint.

`conversation(session)` (ADR-791): an offered checkpoint names the provider family of its conversation (`family`: its
session's binding, else the family of the access that session reported), so the runner starts a new conversation
when the restoring session is bound to the other family. A checkpoint whose conversation crossed families - its own
session failed `model_not_allowed`, or ran a model of the other family than its binding (else its access) - is offered
to no main session: the entry names `context_refused {object_id, reason: "model_family"}` instead, and the runner
starts a new conversation (emergency path `model_family_changed`). A later checkpoint of a later session is newer and
offered as usual.

`overflowed(session)` (ADR-064 section 1a): a checkpoint whose own session failed `context_overflow` - the provider
refused its conversation as too long for the model's context window and no compaction finished before the turn ended
- holds a conversation that no start can continue: it is offered to no main session, the entry names
`context_refused {object_id, reason: "context_overflow"}`, and the runner starts a new conversation the same way
(emergency path `context_overflow`: the task's messages and branch). Every main session's entry of such a task names
the task's sessions that failed so (`overflowed_sessions`) in a field of its own, whatever it offers or refuses - also
when the hub holds no checkpoint or offers an older one of another session -, so the runner restores none of their
checkpoints, cached ones included, and waits for no final checkpoint of them. The hub
ends such a session itself (`agent_hub.sessions.overflow`). Before, every new session of the task restored
the same too-long conversation and failed on its first turn (2026-12-10). A later checkpoint of a later session is
newer and offered as usual - also to the platform's attempt that pinned the overflowed session's checkpoint
(`agent_hub.sessions.recovery`): such a pin is passed over for the task's newest checkpoint.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.config import ModelCatalog
from agent_hub.contexts import store
from agent_hub.models.families import FAMILIES, foreign
from agent_hub.sessions.derive import ran_no_agent_sql

Connection = psycopg.Connection[Any]
START_FAILURES = frozenset({"sandbox_failed", "agent_start_failed"})
"""Failures of a start that a restored checkpoint may have caused."""
FAILURES_MAX = 2
"""Failed starts from one checkpoint after which it is never offered again."""
MODEL_NOT_ALLOWED = "model_not_allowed"
"""A session served across provider families (ADR-791): its conversation carries the model of the other family."""
MODEL_FAMILY = "model_family"
"""The reason of `context_refused` for a checkpoint of such a session."""
CONTEXT_OVERFLOW = "context_overflow"
"""The failure reason of a session whose conversation no longer fit the model's context window, and the reason of
`context_refused` for a checkpoint of such a session (module docstring)."""
MAX_REFUSED_SESSIONS = 100
"""The most sessions an entry's `overflowed_sessions` names (`contracts/api/device-state.response.json`)."""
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
    if count == 0:
        return False
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.context_start_failure f WHERE f.session_id = p.id AND f.object_id = %s)"
        " FROM hub.session s JOIN hub.session p ON p.task_id = s.task_id AND p.depth = 0"
        f" AND (p.created_at, p.id) < (s.created_at, s.id) AND NOT {ran_no_agent_sql('p')} WHERE s.id = %s"
        " ORDER BY p.created_at DESC, p.id DESC LIMIT 1",
        (object_id, session_id),
    ).fetchone()
    return row is not None and bool(row[0])


def conversation(connection: Connection, catalog: ModelCatalog, session_id: str) -> tuple[str | None, bool]:
    """`(family, crossed)` of the conversation of a checkpoint's own session `session_id` (module docstring, ADR-791):
    its bound family, else the family of the access it reported (a session from before the binding), None when it
    reported none; crossed when it failed `model_not_allowed`, or when its model - the bound one, else the one it
    reported - is one of the other family (`models.families.foreign`: served across families before the binding
    existed; migration `0101_session_model_binding` bound such a live session to the family of its access and the
    model of the other family, however it ended afterwards)."""
    row = connection.execute(
        "SELECT bound_family, bound_model_id, model_access, model_id, state = 'failed' AND state_reason = %s"
        " FROM hub.session WHERE id = %s",
        (MODEL_NOT_ALLOWED, session_id),
    ).fetchone()
    if row is None:
        return None, False
    bound, bound_model, access, model, failed = row
    family = bound if bound is not None else FAMILIES.get(access)
    ran = bound_model if bound is not None else model
    return family, bool(failed) or (family is not None and foreign(catalog, family, ran))


def overflowed(connection: Connection, session_id: str) -> bool:
    """The checkpoint's own session `session_id` failed `CONTEXT_OVERFLOW` (module docstring)."""
    row = connection.execute(
        "SELECT state = 'failed' AND state_reason = %s FROM hub.session WHERE id = %s", (CONTEXT_OVERFLOW, session_id)
    ).fetchone()
    return row is not None and bool(row[0])


def overflowed_sessions(connection: Connection, task_id: str) -> list[str]:
    """The sessions of the task that failed `CONTEXT_OVERFLOW`, oldest first, at most `MAX_REFUSED_SESSIONS` (the
    newest): an entry's `overflowed_sessions`, none of whose checkpoints the runner may restore (module docstring)."""
    rows = connection.execute(
        "SELECT id FROM (SELECT id, created_at FROM hub.session WHERE task_id = %s AND state = 'failed'"
        " AND state_reason = %s ORDER BY created_at DESC, id DESC LIMIT %s) newest ORDER BY created_at, id",
        (task_id, CONTEXT_OVERFLOW, MAX_REFUSED_SESSIONS),
    ).fetchall()
    return [str(row[0]) for row in rows]


def overflowed_sessions_of(connection: Connection, task_ids: Sequence[str]) -> dict[str, list[str]]:
    """`overflowed_sessions` of several tasks in one read, by task ID as text (`GET /v1/device/state`, ADR-1191)."""
    rows = connection.execute(
        "SELECT task_id::text, id::text FROM (SELECT task_id, id, created_at, row_number() OVER (PARTITION BY task_id"
        " ORDER BY created_at DESC, id DESC) AS n FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND state = 'failed'"
        " AND state_reason = %s) newest WHERE n <= %s ORDER BY task_id, created_at, id",
        (list(task_ids), CONTEXT_OVERFLOW, MAX_REFUSED_SESSIONS),
    ).fetchall()
    found: dict[str, list[str]] = {task: [] for task in task_ids}
    for task, session in rows:
        found.setdefault(task, []).append(session)
    return found


def offered(
    connection: Connection, catalog: ModelCatalog, task_id: str, session_id: str, restore_object: object
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """`(context, context_refused)` of a main session's device state entry: the checkpoint it may restore (the pinned
    one while complete, else the newest) with the `family` of its conversation when known, or None and `{object_id}`
    of the object it must not restore, with the reason `MODEL_FAMILY` when its conversation crossed families or
    `CONTEXT_OVERFLOW` when its session failed for a conversation too long for the model (module docstring)."""
    checkpoint = None if restore_object is None else store.complete_checkpoint(connection, task_id, str(restore_object))
    if checkpoint is not None and overflowed(connection, str(checkpoint["session_id"])):
        checkpoint = None  # pinned for the attempt after the overflow: its own later checkpoint is the one to offer
    checkpoint = checkpoint or store.newest(connection, task_id)
    if checkpoint is None:
        return None, None
    object_id = str(checkpoint["object_id"])
    family, crossed = conversation(connection, catalog, str(checkpoint["session_id"]))
    if crossed:
        return None, {"object_id": object_id, "reason": MODEL_FAMILY}
    if overflowed(connection, str(checkpoint["session_id"])):
        return None, {"object_id": object_id, "reason": CONTEXT_OVERFLOW}
    if refused(connection, task_id, object_id, session_id):
        return None, {"object_id": object_id}
    return checkpoint if family is None else {**checkpoint, "family": family}, None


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

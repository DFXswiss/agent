"""The final archive of a subagent at the hub (ADR-5806 step 4, KONZEPT E-109; ADR-072 addendum "the final archive of
a subagent").

An agent ends with its job, and its conversation is archived at the hub. The device a subagent ran on takes the final
export when the subagent ends and uploads it through the routes of a checkpoint (`agent_hub.contexts.store`): the same
pieces, limits, quota, signature and manifest, sealed under the key of the task's workgroup, which the hub never holds.

**The key of an archive** is the subagent's own session: `hub.context_object.session_id`. A parent names its child by
that identifier, and a successor of the child is found by it; `retry_of` of the session row names the first attempt of
a chain of the hub's attempts, each of which is a session of its own with an archive of its own.

**Kept per conversation, not per task.** A commit keeps the newest `AGENT_HUB_CONTEXT_KEEP` complete archives of that
session and removes the older ones of the same session (`prune`); it never touches a checkpoint of the task's main
sessions or the archive of another subagent. An archive is no checkpoint of its task: the order "newest first" of
`store` reads main sessions only, so no main session is ever restored from a subagent's conversation and no archive
displaces the checkpoint a paused main session continues from. The object itself says what it is
(`hub.context_object.child`), so these reads find the main sessions' checkpoints by an index of their own
(`context_object_main`), however many subagents a task had. Everything else follows the rules of a checkpoint: the
limit of one object (`store.put_chunk`), the removal of an interrupted upload
(`contexts.expire`), and the retention of a closed task (`agent_hub.storage.contexts`). What is removed moves to
`hub.context_object_removed` (rule E-66); the hub deletes nothing it received. The archives of an organization have a
quota of their own (`AGENT_HUB_CONTEXT_ARCHIVE_ORG_BYTES`, refused with the scope `archives`), so they never use up
the room of a main session's checkpoint.

**The state** of a subagent's archive is kept on its session row (migration `20270102132700_session_archive`):

- the outbox audit `session.archive {state, reason?, unsaved?, object_id?}` of the device (`reported`): `taken` with
  the object it sends and the files git did not hold, `none` with the reason, `refused` with the hub's code for an
  object the hub refused for good;
- `complete` when the hub commits the upload (`completed`);
- `none` when the hub ends the subagent itself (`agent_hub.sessions.transitions`), with the reason `never_placed` or
  `ended_by_hub` and the code of the end. The device's own report replaces it.

The upload and the outbox are two paths, so either may arrive first. An object ID is a UUIDv7 of the device: a report
or a commit about an older object than the row names changes nothing, `taken` for the object that is complete
already only adds its count, and `none` never replaces the state of an archive that exists (`taken`, `complete`,
`refused`): a subagent that was resumed and ended again without a new archive keeps the one it has. Every report is
an audit row as well, so the course stays readable.

`listed` answers `archives` of `GET /v1/tasks/{task}/contexts`: every subagent of the task that ended or was
reported about, newest first, with that state - NULL while the device that reported the end has not said what became of
the archive, for good when its runner is older than this step. Nothing here reads a rights profile, an agent program or
a kind of subscription.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time

Connection = psycopg.Connection[Any]
TAKEN, COMPLETE, NONE, REFUSED = "taken", "complete", "none", "refused"
STATES = (TAKEN, COMPLETE, NONE, REFUSED)
ENDED = ("stopped", "failed")
_NEWER = "(archive_object_id IS NULL OR archive_object_id <= %(object)s)"
"""The report or commit is about the object the row names or a later one of the device (UUIDv7)."""
_TAKEN = (
    "UPDATE hub.session SET archive_state = CASE WHEN archive_state = 'complete'"
    " AND archive_object_id = %(object)s THEN 'complete' ELSE 'taken' END, archive_reason = NULL,"
    " archive_unsaved = %(unsaved)s, archive_object_id = %(object)s, archive_at = %(now)s"
    f" WHERE id = %(session)s AND {_NEWER}"
)
_REFUSED = (
    "UPDATE hub.session SET archive_state = 'refused', archive_reason = %(reason)s,"
    " archive_object_id = %(object)s, archive_at = %(now)s"
    f" WHERE id = %(session)s AND {_NEWER}"
    " AND (archive_state IS DISTINCT FROM 'complete' OR archive_object_id IS DISTINCT FROM %(object)s)"
)
_NONE = (
    "UPDATE hub.session SET archive_state = 'none', archive_reason = %(reason)s, archive_at = %(now)s"
    " WHERE id = %(session)s AND (archive_state IS NULL OR archive_state = 'none')"
)
_COMPLETE = (
    "UPDATE hub.session SET archive_state = 'complete', archive_reason = NULL, archive_object_id = %(object)s,"
    f" archive_at = %(now)s WHERE id = %(session)s AND {_NEWER}"
)
_PRUNE = (
    "DELETE FROM hub.context_object o WHERE o.id IN (SELECT q.id FROM hub.context_object q WHERE q.task_id = %(task)s"
    " AND q.session_id = %(session)s AND q.state = 'complete' AND q.kind = 'context' ORDER BY q.id DESC"
    " OFFSET %(keep)s) AND o.id <> %(object)s RETURNING o.id"
)
"""The complete archives of one subagent beyond the newest `keep`, never the one just committed (index
`context_object_task`)."""
_LISTED = (
    "SELECT s.id, s.retry_of, s.state, s.archive_state, s.archive_reason, s.archive_unsaved, s.archive_object_id,"
    " s.archive_at FROM hub.session s WHERE s.task_id = %s AND s.depth > 0"
    " AND (s.state = ANY(%s) OR s.archive_state IS NOT NULL) ORDER BY s.created_at DESC, s.id DESC LIMIT %s"
)


def is_child(connection: Connection, session_id: UUID | str) -> bool:
    """Whether the session is a subagent's (`depth` above 0)."""
    row = connection.execute("SELECT depth FROM hub.session WHERE id = %s", (session_id,)).fetchone()
    return row is not None and row[0] != 0


def prune(connection: Connection, *, task_id: UUID, session_id: UUID, object_id: UUID, keep: int) -> list[UUID]:
    """Remove the complete archives of the subagent beyond the newest `keep` (module docstring); their IDs."""
    parameters = {"task": task_id, "session": session_id, "object": object_id, "keep": keep}
    return [row[0] for row in connection.execute(_PRUNE, parameters).fetchall()]


def completed(connection: Connection, *, session_id: UUID, object_id: UUID, now: datetime) -> None:
    """The hub committed the upload of the subagent's archive `object_id`. The caller appended its audit row before,
    so the session's row is written after the audit lock (`agent_hub.sessions.taskstate`)."""
    connection.execute(_COMPLETE, {"session": session_id, "object": object_id, "now": now})


def reported(
    connection: Connection,
    *,
    session_id: UUID | str,
    state: str,
    reason: str | None,
    unsaved: int | None,
    object_id: UUID | None,
    now: datetime,
) -> bool:
    """Store a device's report about the subagent's archive (module docstring); False when it changed nothing. The
    caller checked that the session is a subagent's and that `taken` and `refused` name their object."""
    parameters: dict[str, Any] = {"session": session_id, "now": now}
    if state == TAKEN:
        statement = _TAKEN
        parameters |= {"object": object_id, "unsaved": unsaved}
    elif state == REFUSED:
        statement = _REFUSED
        parameters |= {"object": object_id, "reason": reason}
    else:
        statement = _NONE
        parameters |= {"reason": reason}
    return connection.execute(statement, parameters).rowcount > 0


def listed(connection: Connection, task_id: UUID, limit: int) -> list[dict[str, Any]]:
    """`archives` of `GET /v1/tasks/{task}/contexts`: the subagents of the task that ended or were reported about,
    newest first (the session's creation time at the hub, then its ID), at most `limit`."""
    rows = connection.execute(_LISTED, (task_id, list(ENDED), limit)).fetchall()
    return [
        {
            "session_id": str(row[0]),
            "retry_of": None if row[1] is None else str(row[1]),
            "session_state": row[2],
            "state": row[3],
            "reason": row[4],
            "unsaved": row[5],
            "object_id": None if row[6] is None else str(row[6]),
            "at": None if row[7] is None else format_time(row[7]),
        }
        for row in rows
    ]

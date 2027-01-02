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
of capacity, ended for the task's model (`model_outdated`) or moved off a failed or not updated device while it
still started; it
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
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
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
    return _conversation(catalog, row)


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


OVERFLOWED_OF_SQL = (
    "SELECT task_id::text, id::text FROM (SELECT task_id, id, created_at, row_number() OVER (PARTITION BY task_id"
    " ORDER BY created_at DESC, id DESC) AS n FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND state = 'failed'"
    f" AND state_reason = '{CONTEXT_OVERFLOW}') newest WHERE n <= %s ORDER BY task_id, created_at, id"
)
"""The statement of `overflowed_sessions_of`. Its condition names the state and the reason as constants, as the
partial index `session_overflowed` does (hub migration `20261223025214_session_overflowed`): only so does a prepared,
generic plan read that index alone; through `session_task` it read every session of the device's tasks, one page of
`hub.session` per session when they were not cached (V1, ADR-1191)."""


def overflowed_read(task_ids: Sequence[str]) -> kept.Read:
    """The read of `overflowed_sessions_of`."""
    return kept.Read(OVERFLOWED_OF_SQL, (uuid_array(task_ids), MAX_REFUSED_SESSIONS))


def overflowed_sessions_of(connection: Connection, task_ids: Sequence[str]) -> dict[str, list[str]]:
    """`overflowed_sessions` of several tasks in one read, by task ID as text (`GET /v1/device/state`, ADR-1191)."""
    rows = kept.rows(connection, overflowed_read(task_ids))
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


Offer = tuple[dict[str, Any] | None, dict[str, Any] | None]
"""`(context, context_refused)` of a main session's entry (`offered`)."""

_PINNED_MANY = (
    "SELECT o.task_id::text, o.id::text, o.session_id, o.created_at, o.size"
    " FROM unnest(%s::uuid[], %s::uuid[]) AS w(task_id, id)"
    " JOIN hub.context_object o ON o.id = w.id AND o.task_id = w.task_id AND o.state = 'complete'"
    " AND o.kind = 'context' AND NOT o.child"
)
"""`store.complete_checkpoint` of every named `(task, object)` pair at once: the pinned checkpoints still complete."""
_NEWEST_MANY = (
    "SELECT w.task_id::text, n.id, n.session_id, n.created_at, n.size FROM unnest(%s::uuid[]) AS w(task_id)"
    " CROSS JOIN LATERAL (SELECT o.id, o.session_id, o.created_at, o.size FROM hub.context_object o"
    " JOIN hub.session s ON s.id = o.session_id WHERE o.task_id = w.task_id AND o.state = 'complete'"
    " AND o.kind = 'context' AND NOT o.child ORDER BY s.created_at DESC, s.id DESC, o.id DESC LIMIT 1) n"
)
"""`store.newest` of every named task at once, in its order (`store._NEWEST_FIRST`), each task by the partial index
`context_object_main`."""
_SESSIONS_MANY = (
    "SELECT id::text, bound_family, bound_model_id, model_access, model_id,"
    " state = 'failed' AND state_reason = %s, state = 'failed' AND state_reason = %s"
    " FROM hub.session WHERE id = ANY(%s::uuid[])"
)
"""What `conversation` and `overflowed` read of every named checkpoint's own session, by its key."""
_FAILURES_MANY = (
    "SELECT f.task_id::text, f.object_id::text, count(*) FROM unnest(%s::uuid[], %s::uuid[]) AS w(task_id, object_id)"
    " JOIN hub.context_start_failure f ON f.task_id = w.task_id AND f.object_id = w.object_id"
    " GROUP BY f.task_id, f.object_id"
)
"""`failures` of every named `(task, object)` pair at once; a pair without a failure has no row."""
_PREVIOUS_MANY = (
    "SELECT w.session_id::text, w.object_id::text,"
    " EXISTS (SELECT 1 FROM hub.context_start_failure f WHERE f.session_id = p.id AND f.object_id = w.object_id)"
    " FROM unnest(%s::uuid[], %s::uuid[]) AS w(session_id, object_id) JOIN hub.session s ON s.id = w.session_id"
    " CROSS JOIN LATERAL (SELECT p.id FROM hub.session p WHERE p.task_id = s.task_id AND p.depth = 0"
    f" AND (p.created_at, p.id) < (s.created_at, s.id) AND NOT {ran_no_agent_sql('p')}"
    " ORDER BY p.created_at DESC, p.id DESC LIMIT 1) p"
)
"""The second question of `refused` for every named `(session, object)` pair at once: whether the task's previous
start before the session failed from the object; a session without a previous start has no row."""


def _checkpoint(row: Sequence[Any]) -> dict[str, Any]:
    """A checkpoint in the form of `store.newest` from `(object, session, created_at, size)`."""
    return {"object_id": str(row[0]), "session_id": str(row[1]), "created_at": format_time(row[2]), "size": row[3]}


def offered_many(
    connection: Connection, catalog: ModelCatalog, mains: Sequence[tuple[str, str, object]]
) -> dict[str, Offer]:
    """`offered` of every main session of `mains` (`(task_id, session_id, restore_object)`), by session ID, in at most
    five statements whatever their number (`GET /v1/device/state`, ADR-1191: one read per session and question took
    13,944 statements in 21 requests of a device with 664 main sessions). Every answer is exactly `offered`'s, in its
    order of questions: the pinned checkpoint while it is complete and its session did not overflow, else the task's
    newest; refused for a crossed family, then for an overflow, then for failed starts."""
    return kept.alone(connection, offering(catalog, mains))


def offering(catalog: ModelCatalog, mains: Sequence[tuple[str, str, object]]) -> kept.Asking[dict[str, Offer]]:
    """`offered_many` in rounds (`agent_hub.db.kept.rounds`): the checkpoints, their sessions, their failed starts."""
    pins = sorted({(task, str(pin)) for task, _session, pin in mains if pin is not None})
    tasks = sorted({task for task, _session, _pin in mains})
    answered = yield [*_read(_PINNED_MANY, pins, _pairs(pins)), *_read(_NEWEST_MANY, tasks, (uuid_array(tasks),))]
    of_pins, of_tasks = answered if pins else ([], [row for rows in answered for row in rows])
    pinned = {(str(row[0]), str(row[1])): _checkpoint(row[1:]) for row in of_pins}
    newest = {str(row[0]): _checkpoint(row[1:]) for row in of_tasks}
    owners = sorted({str(found["session_id"]) for found in (*pinned.values(), *newest.values())})
    answered = yield _read(_SESSIONS_MANY, owners, (MODEL_NOT_ALLOWED, CONTEXT_OVERFLOW, uuid_array(owners)))
    facts = {str(row[0]): row[1:] for rows in answered for row in rows}

    def overflow(session: str) -> bool:
        found = facts.get(session)
        return found is not None and bool(found[5])

    answers: dict[str, Offer] = {}
    asked: list[tuple[str, str, dict[str, Any], str | None]] = []
    for task, session, pin in mains:
        checkpoint = None if pin is None else pinned.get((task, str(pin)))
        if checkpoint is not None and overflow(str(checkpoint["session_id"])):
            checkpoint = None  # pinned for the attempt after the overflow: its own later checkpoint is the one to offer
        checkpoint = checkpoint or newest.get(task)
        if checkpoint is None:
            answers[session] = (None, None)
            continue
        object_id, owner = str(checkpoint["object_id"]), str(checkpoint["session_id"])
        family, crossed = _conversation(catalog, facts.get(owner))
        if crossed:
            answers[session] = (None, {"object_id": object_id, "reason": MODEL_FAMILY})
        elif overflow(owner):
            answers[session] = (None, {"object_id": object_id, "reason": CONTEXT_OVERFLOW})
        else:
            asked.append((task, session, checkpoint, family))
    refusals = yield from _refusing([(task, session, str(found["object_id"])) for task, session, found, _ in asked])
    for _task, session, checkpoint, family in asked:
        if refusals[session]:
            answers[session] = (None, {"object_id": str(checkpoint["object_id"])})
        else:
            answers[session] = (checkpoint if family is None else {**checkpoint, "family": family}, None)
    return answers


def _read(statement: str, keys: Sequence[object], params: tuple[Any, ...]) -> list[kept.Read]:
    """The read of `statement` for `keys`, none without a key."""
    return [kept.Read(statement, params)] if keys else []


def _pairs(pairs: Sequence[tuple[str, str]]) -> tuple[str, str]:
    """The two `%s::uuid[]` parameters of an `unnest` of ID pairs (`agent_hub.db.arrays.uuid_array`: the IDs are the
    hub's own, read from its rows)."""
    return uuid_array(first for first, _ in pairs), uuid_array(second for _, second in pairs)


def _conversation(catalog: ModelCatalog, found: Sequence[Any] | None) -> tuple[str | None, bool]:
    """`conversation` from the row read of the checkpoint's session (`bound_family`, `bound_model_id`, `model_access`,
    `model_id`, failed `MODEL_NOT_ALLOWED`; `_SESSIONS_MANY` reads one more column), None for no such session."""
    if found is None:
        return None, False
    bound, bound_model, access, model, failed = found[0], found[1], found[2], found[3], found[4]
    family = bound if bound is not None else FAMILIES.get(access)
    ran = bound_model if bound is not None else model
    return family, bool(failed) or (family is not None and foreign(catalog, family, ran))


def _refusing(asked: Sequence[tuple[str, str, str]]) -> kept.Asking[dict[str, bool]]:
    """`refused` of every `(task, session, object)` of `asked`, by session, in at most two statements."""
    # each pair once: a pair named twice would count its failures twice
    pairs = sorted({(task, object_id) for task, _session, object_id in asked})
    answered = yield _read(_FAILURES_MANY, pairs, _pairs(pairs))
    counts = {(str(row[0]), str(row[1])): int(row[2]) for rows in answered for row in rows}
    found = {session: counts.get((task, object_id), 0) >= FAILURES_MAX for task, session, object_id in asked}
    once = sorted(
        {
            (session, object_id)
            for task, session, object_id in asked
            if 0 < counts.get((task, object_id), 0) < FAILURES_MAX
        }
    )
    answered = yield _read(_PREVIOUS_MANY, once, _pairs(once))
    previous = {(str(row[0]), str(row[1])): bool(row[2]) for rows in answered for row in rows}
    found.update({session: previous.get((session, object_id), False) for session, object_id in once})
    return found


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

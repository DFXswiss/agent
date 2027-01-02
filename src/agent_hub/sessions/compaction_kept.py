"""What applies to the main session of a task, kept with the task (ADR-5798, KONZEPT E-101).

`hub.task.compaction` holds what the task row of the API shows: the choice, and whether the task's newest main session
compacts early, at how many tokens and why not. No read derives it. `keep` writes it by the one rule
(`agent_hub.sessions.compaction.decide`) in the transaction that changes an input of it, and writes nothing where it is
the same:

| Input | Writer |
|---|---|
| a captured task is created | `agent_hub.tasks.service`, `agent_hub.tasks.requests`, `agent_hub.redrepair.orders` |
| a main session is created: a first start, a follow-up, a retry, a successor | `agent_hub.sessions.lifecycle` |
| that session is bound to the model it runs | `agent_hub.models.access.bind`, `agent_hub.sessions.transitions` |
| the handling or the role model | `agent_hub.handling.task` |
| the working mode `coordinator` | `agent_hub.modes.store` |
| the model of the task | `agent_hub.models.choice` |
| its agent program, chosen again by the hub | `agent_hub.sessions.rechoice` |

The model is the one the device state names for that session (`agent_hub.sessions.device_state`): the one it is bound
to, else the one of the session it continues, else the task's, else its owner's default (`access.main_model`). So what
is stored and what a start gets come from the same rule and the same facts. A session keeps what it was bound to when it
ends; the next one is decided when it is created.

The job `tasks.compaction` writes what no such transaction can: it is woken when a person's default model changed and
takes that person's open tasks without a model of their own; its first pass in a process goes through every task, which
completes the backfill of the migration `20270102111204_early_compaction` and follows a new model catalog; every later
pass takes the next `BATCH` tasks, so what the previous hub code wrote during a deployment, or a model retired by its
day, is corrected as well. It looks without a lock and then writes one task at a time, in a transaction of its own:
first the global audit lock, waited for only briefly, then the task's row, only tried - the one lock order of
`agent_hub.sessions.taskstate`. A task whose lock another transaction holds is left, and the next pass then starts where
this one did, so no changed default is missed.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditHeld, brief_audit_lock
from agent_hub.scheduler import settings
from agent_hub.sessions import compaction, rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import try_lock_task

Connection = psycopg.Connection[Any]
JOB = "tasks.compaction"
INTERVAL_SECONDS = 60.0
SPACING_SECONDS = 2.0
BATCH = 200
"""The tasks one statement of the job reads."""
OVERLAP = timedelta(minutes=2)
"""How far a pass looks back before the start of the last one: settings carry the time of their request, which may
commit after the pass that began later has read."""
_FACTS = (
    f"SELECT t.id, t.compaction, {compaction.MAIN_FACTS}, c.agent_program, c.provider_family, c.access_kind,"
    " COALESCE(s.bound_family, f.bound_family),"
    " CASE WHEN s.bound_family IS NOT NULL THEN s.bound_model_id ELSE f.bound_model_id END,"
    " t.model_id, u.model_id FROM hub.task t"
    " LEFT JOIN LATERAL (SELECT n.bound_family, n.bound_model_id, n.failover_of FROM hub.session n"
    " WHERE n.task_id = t.id AND n.depth = 0 ORDER BY n.created_at DESC, n.id DESC LIMIT 1) s ON true"
    " LEFT JOIN hub.session f ON f.id = s.failover_of"
    " LEFT JOIN hub.task_combination c ON c.task_id = t.id"
    " LEFT JOIN hub.user_settings u ON u.user_id = t.owner_id"
    " WHERE t.id = ANY(%b::uuid[])"
)
"""What is stored with each task and what the rule reads of it, by primary keys and the task's newest main session."""
_STORE = "UPDATE hub.task SET compaction = %s WHERE id = %s"
_NEXT = "SELECT id FROM hub.task WHERE id > %s ORDER BY id LIMIT %s"
_OF_OWNERS = (
    "SELECT t.id FROM hub.user_settings u JOIN hub.task t ON t.owner_id = u.user_id"
    " WHERE u.updated_at >= %s AND t.model_id IS NULL AND t.state <> 'closed' AND t.id > %s ORDER BY t.id LIMIT %s"
)
"""The open tasks without a model of their own whose owner's settings changed since a time."""
_FIRST = UUID(int=0)


def outdated(connection: Connection, tasks: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """Of `tasks` those that hold something else than the rule says now, each with what it says; one statement."""
    from agent_hub.models import access  # noqa: PLC0415 - it imports modules that import a writer of this one

    known = settings.access()
    catalog = None if known is None else known.catalog
    found = {}
    for row in connection.execute(_FACTS, (list(tasks),)).fetchall():
        task, held, facts, program, family, kind, bound_family, bound_model, chosen, default = row
        model = access.main_model(
            catalog, chosen, default, bound=(bound_family, bound_model), pinned=(program, family, kind)
        )
        value = compaction.stored(facts, compaction.window_of(catalog, model), program)
        if value != held:
            found[task] = value
    return found


def keep(connection: Connection, tasks: Iterable[UUID]) -> list[UUID]:
    """Store what applies to the main session of each task (module docstring), in the transaction that changed an input
    of it and holds the tasks or has just created them; the tasks it wrote."""
    asked = list(dict.fromkeys(tasks))
    if not asked:
        return []
    found = outdated(connection, asked)
    for task, value in found.items():
        connection.execute(_STORE, (Jsonb(value), task))
    return list(found)


class _Passes:
    """What the passes of this process keep between them."""

    since: datetime | None = None
    """When the last pass began that left no task; None before the first one."""
    last: UUID = _FIRST
    """The last task the walk through all tasks looked at."""


def _ids(context: Any, sql: str, params: tuple[Any, ...]) -> list[UUID]:
    with context.pool.connection() as connection:
        return [row[0] for row in connection.execute(sql, params).fetchall()]


def _correct(context: Any, tasks: list[UUID]) -> tuple[int, int]:
    """Write what is outdated of `tasks`, each in a transaction of its own; how many were written and how many were
    left, because another transaction holds the audit lock or the task."""
    if not tasks:
        return 0, 0
    with context.pool.connection() as connection:
        due = list(outdated(connection, tasks))
    written = left = 0
    for task in due:
        effects = Effects()
        try:
            with context.pool.connection() as connection, connection.transaction():
                brief_audit_lock(connection)
                if try_lock_task(connection, task) is None or not keep(connection, [task]):
                    continue
                row = rows.task_json(connection, task) or {}
                effects.org_frame(UUID(row["org_id"]), "task", row)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            left += 1
            continue
        written += 1
        effects.flush()
    return written, left


def run(context: Any) -> int:
    """One pass of the job (module docstring); how many tasks were written."""
    now, whole = context.clock(), _Passes.since is None
    done = []
    if _Passes.since is not None:
        after, more = _FIRST, True
        while more:
            found = _ids(context, _OF_OWNERS, (_Passes.since - OVERLAP, after, BATCH))
            done.append(_correct(context, found))
            more = len(found) == BATCH
            after = found[-1] if found else after
    while True:
        found = _ids(context, _NEXT, (_Passes.last, BATCH))
        done.append(_correct(context, found))
        ended = len(found) < BATCH
        _Passes.last = _FIRST if ended else found[-1]
        if ended or not whole:
            break
    if not any(left for _written, left in done):
        _Passes.since = now
    return sum(written for written, _left in done)

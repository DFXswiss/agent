"""Which tasks the hub is to start because they repair an entry of a repository's lists, and for whom it may
(ADR-5456). The job that starts them (`agent_hub.tasks.repair_starts`) and the record that says a task waits for its
place (`agent_hub.attention.store`) read the same rules here.

A start spends the model access of the task's owner on the word of a session, so both sides bound it. Each assignment is
judged by itself (`refusals`): one that fulfils the bounds lets the hub start the task (`allowed`), and only the rows of
such assignments are ordered and date the wait (`agent_hub.notices.row_repair`, `agent_hub.attention.store`):

- the owner still writes in the task's workgroup, and owns the task of the session that named it as well: a session
  spends for the person it works for and for nobody else;
- the task runs within the profile of that session (`agent_hub.profiles`), as a subagent does within its parent's. A
  captured task takes that profile when it is captured (`agent_hub.tasks.repairs.assign`);
- a profile that does not let a session repair anything (`REPAIRS`) starts none: it could only spend.

A task that may not be started stays one that nobody started, and a person starts it with a prompt.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.handling.settings import SESSION, TODO
from agent_hub.orgs import rights
from agent_hub.profiles import model
from agent_hub.profiles import store as profiles

Connection = psycopg.Connection[Any]
UNSTARTED = timedelta(hours=1)
"""How long a named task may go without a session before the hub starts it."""
CAPTURED = timedelta(days=1)
"""How long a captured task is due without a look at its row, which may not be on `develop` yet."""
REPAIRS = frozenset({"github.commit", "github.create_pull_request", "github.push", "test.run"})
"""What a session needs to repair an entry: to run it, and to bring the change and the new result in."""


def _interval(span: timedelta) -> str:
    return f"interval '{int(span.total_seconds())} seconds'"


_NOW = "%(now)s::timestamptz"
ROWS = (
    "hub.entry_repair r JOIN hub.core_repo c ON c.id = r.repo_id AND c.unlisted_at IS NULL AND c.coordinated"
    f" JOIN hub.task k ON k.id = r.task_id AND k.state <> 'closed' AND k.handling IN ('{TODO}', '{SESSION}')"
    " LEFT JOIN hub.core_list f ON f.repo_id = r.repo_id AND f.branch = 'develop' AND f.list = r.list"
    " LEFT JOIN hub.core_list_row l ON l.repo_id = r.repo_id AND l.branch = 'develop' AND l.list = r.list"
    f" AND l.entry = r.entry AND l.gone_at IS NULL AND l.ignored_until > {_NOW} AND l.result IS DISTINCT FROM 'pass'"
    " CROSS JOIN LATERAL (SELECT k.request_operation_id = r.operation_id"
    f" AND r.assigned_at > {_NOW} - {_interval(CAPTURED)} AS captured) q"
)
"""The assignments `r` of open tasks `k` in listed and coordinated repositories, with the stored list `f` of `develop`,
the ignored row `l` and whether the operation of the assignment captured the task within `CAPTURED`."""
DUE = f"(q.captured OR (r.assigned_at <= {_NOW} - {_interval(UNSTARTED)} AND l.entry IS NOT NULL))"
"""SQL over `ROWS`: the assignment asks for a session now, as far as the task has none."""
NAMED_AT = (
    f"CASE WHEN q.captured THEN r.assigned_at WHEN f.written_at > r.assigned_at + {_interval(UNSTARTED)}"
    " THEN f.written_at END"
)
"""SQL over `ROWS`: when an event made the assignment due, NULL where only the hour did."""
_SINCE = (
    "CASE WHEN q.captured OR (k.request_operation_id = r.operation_id"
    f" AND f.written_at <= r.assigned_at + {_interval(CAPTURED)}) THEN r.assigned_at"
    f" ELSE GREATEST(r.assigned_at + {_interval(UNSTARTED)}, f.written_at) END"
)
"""SQL over `ROWS`: since when a due assignment is due, as far as the stored list tells it. A named one is due from the
hour or from the list that ignored its row, whichever came later. A captured one is due from its assignment, also after
its day when the list that ignores its row was stored within it. `f.written_at` moves with every list that is stored
later, so the record of the wait keeps the beginning it once had (`agent_hub.attention.store`)."""


def waits_sql(task: str) -> str:
    """SQL, one JSON array of `[since, operation]` of the task whose ID is the SQL expression `task`: each assignment
    that asks for its session, with since when it does; NULL while none does. The caller looks that the task never had a
    session, and which assignments let the hub start it (`refusals`)."""
    return (
        f"(SELECT jsonb_agg(jsonb_build_array({_SINCE}, r.operation_id)) FROM {ROWS}"
        f" WHERE r.task_id = {task} AND {DUE})"
    )


_TASK = "SELECT owner_id, wg_id, agent_profile FROM hub.task WHERE id = %s"
_ASKERS = (
    "SELECT o.id, o.session_id FROM hub.operation o JOIN hub.session s ON s.id = o.session_id"
    " JOIN hub.task a ON a.id = s.task_id WHERE o.id = ANY(%b::uuid[]) AND a.owner_id = %s"
)
"""The operations of sessions of the owner's own tasks, each with its session."""
OWNER_MAY_NOT_WRITE = "owner_may_not_write"
TASK_MAY_NOT_REPAIR = "task_may_not_repair"
ANOTHER_OWNER = "assigned_for_another_owner"
FEWER_RIGHTS = "assigned_with_fewer_rights"
"""Why an assignment does not let the hub start the task (`refusals`): the first two hold for all of a task."""


def refusals(connection: Connection, task_id: UUID, operations: Sequence[UUID]) -> dict[UUID, str]:
    """Those of `operations` on whose word the hub may not start the task, each with the reason (module docstring)."""
    asked = set(operations)
    if not asked:
        return {}
    found = connection.execute(_TASK, (task_id,)).fetchone()
    if found is None or not rights.can(connection, found[0], rights.WG_WRITE, wg_id=found[1]):
        return dict.fromkeys(asked, OWNER_MAY_NOT_WRITE)
    own = model.from_json(found[2])
    if own is not None and not own.operations >= REPAIRS:
        return dict.fromkeys(asked, TASK_MAY_NOT_REPAIR)
    askers: dict[UUID, UUID] = dict(connection.execute(_ASKERS, (sorted(asked), found[0])).fetchall())
    ceilings = profiles.effective_many(connection, sorted(set(askers.values())), computed=False)
    refused = dict.fromkeys(asked - askers.keys(), ANOTHER_OWNER)
    for operation, session in askers.items():
        if not _within(own, ceilings[str(session)]):
            refused[operation] = FEWER_RIGHTS
    return refused


def allowed(connection: Connection, task_id: UUID, operations: Sequence[UUID]) -> bool:
    """Whether the hub may start the task on the word of one of `operations`."""
    return len(refusals(connection, task_id, operations)) < len(set(operations))


def _within(own: model.Profile | None, ceiling: model.Profile | None) -> bool:
    """A task without a profile has every right, so only a session without one reaches it."""
    return ceiling is None or (own is not None and model.within(own, ceiling))

"""Which tasks the hub is to start because they repair an entry of a repository's lists, and for whom it may
(ADR-5456). The job that starts them (`agent_hub.tasks.repair_starts`) and the record that says a task waits for its
place (`agent_hub.attention.store`) read the same rules here.

A start spends the model access of the task's owner on the word of a session, so both sides bound it (`allowed`):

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


def waits_sql(task: str) -> str:
    """SQL, one JSON array `[since, operations]` of the task whose ID is the SQL expression `task`: since when it is due
    and the operations that assigned it, NULL while no assignment asks for its session. The caller looks that it never
    had one."""
    since = f"CASE WHEN q.captured THEN r.assigned_at ELSE r.assigned_at + {_interval(UNSTARTED)} END"
    return (
        f"(SELECT jsonb_build_array(min({since}), jsonb_agg(r.operation_id)) FROM {ROWS}"
        f" WHERE r.task_id = {task} AND {DUE} HAVING count(*) > 0)"
    )


_TASK = "SELECT owner_id, wg_id, agent_profile FROM hub.task WHERE id = %s"
_ASKERS = (
    "SELECT DISTINCT o.session_id FROM hub.operation o JOIN hub.session s ON s.id = o.session_id"
    " JOIN hub.task a ON a.id = s.task_id WHERE o.id = ANY(%b::uuid[]) AND a.owner_id = %s"
)
"""The sessions of the owner's own tasks that assigned the entry."""


def allowed(connection: Connection, task_id: UUID, operations: Sequence[UUID]) -> bool:
    """Whether the hub may start the task on the word of one of `operations` (module docstring)."""
    found = connection.execute(_TASK, (task_id,)).fetchone()
    if found is None or not rights.can(connection, found[0], rights.WG_WRITE, wg_id=found[1]):
        return False
    own = model.from_json(found[2])
    if own is not None and not own.operations >= REPAIRS:
        return False
    askers = [row[0] for row in connection.execute(_ASKERS, (list(operations), found[0])).fetchall()]
    ceilings = profiles.effective_many(connection, askers, computed=False)
    return any(_within(own, ceilings[str(asker)]) for asker in askers)


def _within(own: model.Profile | None, ceiling: model.Profile | None) -> bool:
    """A task without a profile has every right, so only a session without one reaches it."""
    return ceiling is None or (own is not None and model.within(own, ceiling))

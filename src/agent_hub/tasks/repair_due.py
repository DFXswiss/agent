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

Since when it waits (`began`, KONZEPT E-106) follows from its current rows and its record, never from older versions of
the rows: the wait is the newest stretch without a gap in which at least one of its assignments asked for a session, as
far as the assignments let the hub start the task now.

- An assignment asks for a day from a capture, and otherwise from its hour on until its row expired, left the list or no
  longer asked (`Assigned.spans`). Spans that touch are one stretch.
- No row tells when it was listed first. While the record says the wait, a span therefore begins at its hour, and only a
  gap between these exact times begins a new wait; a list that is stored again begins none.
- What a stored list ends or brings back is seen by the pass its event wakes (`agent_hub.tasks.repair_starts`), which
  ends the record. The next wait begins no earlier than that record, and not before the stored list.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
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
_ASSIGNED = (
    "hub.entry_repair r JOIN hub.core_repo c ON c.id = r.repo_id AND c.unlisted_at IS NULL AND c.coordinated"
    f" JOIN hub.task k ON k.id = r.task_id AND k.state <> 'closed' AND k.handling IN ('{TODO}', '{SESSION}')"
    " LEFT JOIN hub.core_list f ON f.repo_id = r.repo_id AND f.branch = 'develop' AND f.list = r.list"
    " LEFT JOIN hub.core_list_row l ON l.repo_id = r.repo_id AND l.branch = 'develop' AND l.list = r.list"
    " AND l.entry = r.entry"
)
"""The assignments `r` of open tasks `k` in listed and coordinated repositories, with the stored list `f` of `develop`
and the row `l` as it is now, also one that asks for nothing any more."""
ROWS = (
    f"{_ASSIGNED} AND l.gone_at IS NULL AND l.ignored_until > {_NOW} AND l.result IS DISTINCT FROM 'pass'"
    " CROSS JOIN LATERAL (SELECT k.request_operation_id = r.operation_id"
    f" AND r.assigned_at > {_NOW} - {_interval(CAPTURED)} AS captured) q"
)
"""`_ASSIGNED` with the row `l` only while it is ignored and did not pass, and whether the operation of the assignment
captured the task within `CAPTURED`."""
DUE = f"(q.captured OR (r.assigned_at <= {_NOW} - {_interval(UNSTARTED)} AND l.entry IS NOT NULL))"
"""SQL over `ROWS`: the assignment asks for a session now, as far as the task has none."""
NAMED_AT = (
    f"CASE WHEN q.captured THEN r.assigned_at WHEN f.written_at > r.assigned_at + {_interval(UNSTARTED)}"
    " THEN f.written_at END"
)
"""SQL over `ROWS`: when an event made the assignment due, NULL where only the hour did."""


def waits_sql(task: str) -> str:
    """SQL, one JSON array of `[operation, at, captured, written, ended]` (`Assigned`) for each assignment of the task
    whose ID is the SQL expression `task`; NULL without one. The caller looks that the task never had a session, and
    which assignments let the hub start it (`refusals_many`)."""
    return (
        "(SELECT jsonb_agg(jsonb_build_array(r.operation_id, r.assigned_at, k.request_operation_id = r.operation_id,"
        " f.written_at, LEAST(l.ignored_until, l.gone_at, CASE WHEN l.result = 'pass' OR l.ignored_until IS NULL"
        f" THEN f.written_at END))) FROM {_ASSIGNED} WHERE r.task_id = {task})"
    )


@dataclass(frozen=True)
class Assigned:
    """An assignment of a task: its operation and time, whether that operation captured the task, when the list of its
    row was stored last, and until when the row asks for its repair, None without a row. One that passed, or is not
    ignored, stopped with the newest stored list at the latest."""

    operation: UUID
    at: datetime
    captured: bool
    written: datetime | None
    ended: datetime | None

    def spans(self, now: datetime, *, listed: bool) -> list[tuple[datetime, datetime]]:
        """From when until when the assignment asked for a session, as far as that began by `now`. `listed`: its row
        counts as listed since its hour, else since the newest stored list at the earliest (module docstring)."""
        found = [(self.at, self.at + CAPTURED)] if self.captured else []
        if self.ended is not None:
            hour = self.at + UNSTARTED
            stored = None if listed or self.written is None else min(self.written, now)
            found.append((hour if stored is None else max(hour, stored), self.ended))
        return [(since, until) for since, until in found if since < until and since <= now]

    def asks(self, now: datetime) -> bool:
        """Whether it asks for a session `now` (`DUE`)."""
        return any(until > now for _since, until in self.spans(now, listed=True))


def assigned(found: Iterable[Sequence[Any]]) -> list[Assigned]:
    """The assignments in the answer of `waits_sql`."""

    def time(value: str | None) -> datetime | None:
        return None if value is None else datetime.fromisoformat(value)

    return [
        Assigned(UUID(operation), datetime.fromisoformat(at), bool(captured), time(written), time(ended))
        for operation, at, captured, written, ended in found
    ]


def began(assignments: Sequence[Assigned], recorded: datetime | None, now: datetime, *, waits: bool) -> datetime | None:
    """Since when a task waits whose `assignments` let the hub start it (module docstring); None for one that does not
    wait `now`. `recorded`: the beginning its record names, and `waits` whether that is the beginning of this wait."""
    spans = [span for one in assignments for span in one.spans(now, listed=waits)]
    begins = min((since for since, until in spans if until > now), default=None)
    if begins is None:
        return None
    while earlier := [since for since, until in spans if since < begins <= until]:
        begins = min(earlier)
    return begins if recorded is None else max(begins, recorded)


_TASKS = "SELECT id, owner_id, wg_id, agent_profile FROM hub.task WHERE id = ANY(%b::uuid[])"
_ASKERS = (
    "SELECT o.id, o.session_id, a.owner_id FROM hub.operation o JOIN hub.session s ON s.id = o.session_id"
    " JOIN hub.task a ON a.id = s.task_id WHERE o.id = ANY(%b::uuid[])"
)
"""The operations of sessions, each with its session and the owner of that session's task."""
OWNER_MAY_NOT_WRITE = "owner_may_not_write"
TASK_MAY_NOT_REPAIR = "task_may_not_repair"
ANOTHER_OWNER = "assigned_for_another_owner"
FEWER_RIGHTS = "assigned_with_fewer_rights"
"""Why an assignment does not let the hub start the task (`refusals`): the first two hold for all of a task."""


def refusals(connection: Connection, task_id: UUID, operations: Sequence[UUID]) -> dict[UUID, str]:
    """Those of `operations` on whose word the hub may not start the task, each with the reason (module docstring)."""
    return refusals_many(connection, {task_id: operations})[task_id] if operations else {}


def refusals_many(connection: Connection, asked: Mapping[UUID, Sequence[UUID]]) -> dict[UUID, dict[UUID, str]]:
    """`refusals` of several tasks with the operations of each, at least one: a number of statements that does not grow
    with the tasks, each by key."""
    rows = connection.execute(_TASKS, (sorted(asked),)).fetchall()
    writers = rights.writers(connection, {(wg, owner) for _task, owner, wg, _profile in rows})
    refused = {task: dict.fromkeys(operations, OWNER_MAY_NOT_WRITE) for task, operations in asked.items()}
    judged: dict[UUID, tuple[UUID, model.Profile | None]] = {}
    for task, owner, wg, profile in rows:
        own = model.from_json(profile)
        if (wg, owner) not in writers:
            continue
        if own is not None and not own.operations >= REPAIRS:
            refused[task] = dict.fromkeys(asked[task], TASK_MAY_NOT_REPAIR)
        else:
            judged[task] = (owner, own)
    if not judged:
        return refused
    named = sorted({operation for task in judged for operation in asked[task]})
    askers = {row[0]: (row[1], row[2]) for row in connection.execute(_ASKERS, (named,)).fetchall()}
    ceilings = profiles.effective_many(connection, sorted({session for session, _ in askers.values()}), computed=False)
    for task, (owner, own) in judged.items():
        refused[task] = {}
        for operation in asked[task]:
            session, person = askers.get(operation, (None, None))
            if session is None or person != owner:
                refused[task][operation] = ANOTHER_OWNER
            elif not _within(own, ceilings[str(session)]):
                refused[task][operation] = FEWER_RIGHTS
    return refused


def allowed(connection: Connection, task_id: UUID, operations: Sequence[UUID]) -> bool:
    """Whether the hub may start the task on the word of one of `operations`."""
    return len(refusals(connection, task_id, operations)) < len(set(operations))


def _within(own: model.Profile | None, ceiling: model.Profile | None) -> bool:
    """A task without a profile has every right, so only a session without one reaches it."""
    return ceiling is None or (own is not None and model.within(own, ceiling))

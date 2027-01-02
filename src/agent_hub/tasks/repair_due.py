"""Which tasks the hub is to start because they repair an entry of a repository's lists, for whom it may, and since when
one of them waits (ADR-5456). The job that starts them (`agent_hub.tasks.repair_starts`) alone asks that, in its pass;
it stores the answer, which the record of the task reads (`agent_hub.attention.store`).

A start spends the model access of the task's owner on the word of a session, so both sides bound it. Each assignment is
judged by itself (`refusals`): one that fulfils the bounds lets the hub start the task (`allowed`), and only the rows of
such assignments are ordered and date the wait (`agent_hub.notices.row_repair`, `waits`):

- the owner still writes in the task's workgroup, and owns the task of the session that named it as well: a session
  spends for the person it works for and for nobody else;
- the task runs within the profile of that session (`agent_hub.profiles`), as a subagent does within its parent's. A
  captured task takes that profile when it is captured (`agent_hub.tasks.repairs.assign`);
- a profile that does not let a session repair anything (`REPAIRS`) starts none: it could only spend.

A task that may not be started stays one that nobody started, and a person starts it with a prompt.

A task waits while `DUE` holds over `ROWS` for an assignment that lets the hub start it, the very condition it is
started by. Since when (`began`, KONZEPT E-106) follows from the current rows and the beginning the pass before stored,
never from older versions of the rows: the wait is the newest stretch without a gap in which at least one of those
assignments asked for a session.

- An assignment asks for a day from a capture, and otherwise from its hour on until its row expired, left the list or no
  longer asked (`Assigned.spans`). Spans that touch are one stretch. One without a row on `develop` asks for nothing but
  that day.
- No row tells when it was listed first. While a wait is stored, a span therefore begins at its hour, and only a gap
  between these exact times begins a new wait; a list that is stored again begins none.
- What a stored list ends or brings back is seen by the pass its event wakes, which ends the stored wait. The next one
  begins no earlier than the record that followed, and not before the stored list.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.derive import REPAIR_PLACE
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
the row `l` only while it is ignored and did not pass, and whether the operation of the assignment captured the task
within `CAPTURED`."""
DUE = f"(q.captured OR (r.assigned_at <= {_NOW} - {_interval(UNSTARTED)} AND l.entry IS NOT NULL))"
"""SQL over `ROWS`: the assignment asks for a session now, as far as the task has none (`free_sql`)."""
NAMED_AT = (
    f"CASE WHEN q.captured THEN r.assigned_at WHEN f.written_at > r.assigned_at + {_interval(UNSTARTED)}"
    " THEN f.written_at END"
)
"""SQL over `ROWS`: when an event made the assignment due, NULL where only the hour did."""


def free_sql(task: str) -> str:
    """SQL: the task with the ID `task` never had a main session or a prompt."""
    return (
        f"NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = {task} AND s.depth = 0)"
        f" AND NOT EXISTS (SELECT 1 FROM hub.event p WHERE p.task_id = {task} AND p.kind = 'prompt')"
    )


NEXT = (
    f"SELECT min(x.at) FROM {ROWS} CROSS JOIN LATERAL (VALUES (r.assigned_at + CASE WHEN q.captured"
    f" THEN {_interval(CAPTURED)} ELSE {_interval(UNSTARTED)} END), (l.ignored_until)) AS x(at)"
    f" WHERE x.at > {_NOW} AND {free_sql('k.id')}"
)
"""When time alone changes next what one of the assignments asks for: its hour, the end of the day of a capture, or the
end of the ignore of its row."""
_ASSIGNED = (
    f"SELECT r.task_id, r.operation_id, r.assigned_at, k.request_operation_id = r.operation_id, {DUE}, f.written_at,"
    " CASE WHEN l.entry IS NOT NULL THEN l.ignored_until"
    " WHEN o.entry IS NOT NULL THEN LEAST(o.ignored_until, o.gone_at,"
    " CASE WHEN o.result = 'pass' OR o.ignored_until IS NULL"
    " THEN COALESCE(f.written_at, TIMESTAMPTZ '0001-01-01 00:00:00+00') END) END"
    f" FROM {ROWS} LEFT JOIN hub.core_list_row o ON o.repo_id = r.repo_id AND o.branch = 'develop' AND o.list = r.list"
    f" AND o.entry = r.entry WHERE r.task_id = ANY(%(tasks)s::uuid[]) AND {free_sql('k.id')}"
)
"""The assignments of some tasks that never had a session (`Assigned`), by the index `entry_repair_task`, with the row
`o` as it is now, also one that asks for nothing any more."""
_STORED = "SELECT task_id, repair_since, reason, since FROM hub.task_attention WHERE task_id = ANY(%b::uuid[])"


@dataclass(frozen=True)
class Assigned:
    """An assignment of a task: its operation and time, whether that operation captured the task, whether it is `DUE`,
    when the list of its row was stored last, and until when the row asks for its repair, None without a row. One that
    passed, or is not ignored, stopped with the newest stored list at the latest, and never asked where no time of that
    list is known."""

    operation: UUID
    at: datetime
    captured: bool
    due: bool
    written: datetime | None
    ended: datetime | None

    def spans(self, now: datetime, *, listed: bool) -> list[tuple[datetime, datetime]]:
        """From when until when the assignment asked for a session; one that is not due did so until `now` at the
        latest. `listed`: its row counts as listed since its hour, else since the newest stored list at the earliest
        (module docstring)."""
        found = [(self.at, self.at + CAPTURED)] if self.captured else []
        if self.ended is not None:
            hour = self.at + UNSTARTED
            stored = None if listed or self.written is None else min(self.written, now)
            found.append((hour if stored is None else max(hour, stored), self.ended))
        if not self.due:
            found = [(since, min(until, now)) for since, until in found]
        return [(since, until) for since, until in found if since < until]


def began(assignments: Iterable[Assigned], now: datetime, *, listed: bool) -> datetime | None:
    """The beginning of the newest stretch without a gap in which one of `assignments` asked for a session; None when
    none is due. The sorted spans are merged in one go."""
    found = list(assignments)
    if not any(one.due for one in found):
        return None
    begins: datetime | None = None
    ends: datetime | None = None
    for since, until in sorted(span for one in found for span in one.spans(now, listed=listed)):
        if begins is None or ends is None or since > ends:
            begins, ends = since, until
        else:
            ends = max(ends, until)
    return begins


@dataclass(frozen=True)
class Wait:
    """Since when a task waits for a place now, None where it does not, and whether that is `stored` already."""

    since: datetime | None
    stored: bool


def waits(connection: Connection, tasks: Sequence[UUID], now: datetime) -> dict[UUID, Wait]:
    """The wait of each of `tasks` (module docstring): one statement for the stored beginnings, one for the assignments
    of all tasks, and the bounds of the due ones asked together. Nothing is locked: an answer that is to be written is
    asked under the audit lock. A record that says the wait without a stored beginning is one of a hub before the
    column: its beginning goes on, and it is not `stored` until the job wrote it."""
    records = {row[0]: row[1:] for row in connection.execute(_STORED, (list(tasks),)).fetchall()}
    assigned: dict[UUID, list[Assigned]] = {}
    rows = connection.execute(_ASSIGNED, {"now": now, "tasks": list(tasks)}).fetchall()
    for task, operation, at, captured, asks, written, ended in rows:
        one = Assigned(operation, at, bool(captured), bool(asks), written, ended)
        assigned.setdefault(task, []).append(one)
    due = {task: found for task, found in assigned.items() if any(one.due for one in found)}
    asked = {task: [one.operation for one in found] for task, found in due.items()}
    refused = refusals_many(connection, asked) if asked else {}
    found: dict[UUID, Wait] = {}
    for task in tasks:
        stored, reason, recorded = records.get(task, (None, None, None))
        earlier = stored is None and reason == REPAIR_PLACE[1]
        known = recorded if earlier else stored
        may = [one for one in due.get(task, []) if one.operation not in refused[task]]
        since = began(may, now, listed=known is not None)
        earliest = known or recorded
        if since is not None and earliest is not None:
            since = max(since, earliest)
        found[task] = Wait(since, since == stored and not earlier)
    return found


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

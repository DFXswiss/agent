"""The rows of the hub's supervision and the decision of one task (ADR-1490 section 2; `hub.task_supervision`).

- `candidates`: the open tasks that changed a pull request of the hub's state within `LOOKBACK`, and the tasks whose
  newest row is `woken` or `escalated` (so an escalation is cleared also after that window), in turn by their IDs.
  The newest row of a task is always its newest row that is not `delivered` (`rules.newest`): a delivery reported
  after the hub escalated that wake is stored (E-66) and never takes the place of the escalation.
- `step`: one decision of one task in the caller's transaction. The facts are read and decided without a lock first;
  only a decision that writes takes the locks, and is read and decided again under them. The global audit lock is
  tried first, then the task
  row is taken `FOR NO KEY UPDATE SKIP LOCKED` (`taskstate.ROW_LOCK`, the lock of every writer of a task, after the
  audit lock; a task another transaction holds, or the audit lock held by another, is decided by the next pass,
  nothing waits). While the switch `open_pull_guard` is on, the
  locks of the task's pull requests follow, tried as well (`facts.lock_pulls`): the guard of ADR-1517 takes the lock of
  a pull request the same way before it reads this table and orders for it (`agent_hub.openpulls.store`), whatever task
  it orders for, so the two never decide one pull request at once and each reads the other's committed rows (the
  owner's decision of 2026-12-17, option A; ADR-1490 section 5). Then the facts are read (`facts.read`), the rule
  decides (`rules.decide`), and its one row is appended with the audit row `task.supervision {event, reason, pulls}` by
  the hub; an `escalated` or `cleared` row refreshes the task's attention record (`blocked/pulls_unfinished`, ADR-076).
  A `woken` row names the device of the session to tell (the hint `notice_now`, after the commit). A `resolved` row ends
  a wake whose case resolved (`rules.decide`): the task leaves the candidates and the wake the list of the devices; the
  attention record, which never counted a wake, is not refreshed.
- `delivered`: the device's outcome `delivered` of a wake, appended once and audited by the device.

Nothing is updated or deleted (E-66): the state of a task is its newest rows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.attention import store as attention
from agent_hub.audit.chain import AUDIT_LOCK, TRY_AUDIT_LOCK
from agent_hub.crypto.ids import uuid7
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, ROW_LOCK, Actor, TaskRow, audit, lock_task

from . import facts as reading
from .facts import HEAD_ROLES
from .rules import CLEARED, DELIVERED, ENDED, ESCALATED, WOKEN, Case, Decision, Row, decide, newest

Connection = psycopg.Connection[Any]
AUDIT = "task.supervision"
LOOKBACK = timedelta(days=7)
"""How far back a link that moved a head makes a task a candidate: a task whose newest input of a person is older has
nothing the decision takes, unless it still has an open row."""
FIRST = UUID(int=0)
_COLUMNS = "id, event, key, person_at, session_id, at, wake_id, reason"
OF_TODOS = "COALESCE({row}.heads -> 0, '{{}}'::jsonb) ? 'todo'"
"""SQL: the row `row` of `hub.task_supervision` is one of the task's open to-dos (`rules.Todo.json`), decided by
`agent_hub.supervision.todos` alone; every other row is one of its pull requests, decided here."""
_ROWS = (
    f"SELECT {_COLUMNS} FROM hub.task_supervision s WHERE s.task_id = %s AND NOT {OF_TODOS.format(row='s')}"
    " ORDER BY s.at, s.id"
)
_CANDIDATES = (
    "SELECT id FROM hub.task t WHERE t.state <> 'closed' AND t.id > %(after)s AND ("
    " EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.task_id = t.id AND ct.role = ANY(%(roles)s)"
    " AND ct.at > %(since)s)"
    " OR (SELECT s.event FROM hub.task_supervision s WHERE s.task_id = t.id AND s.event <> 'delivered'"
    " ORDER BY s.at DESC, s.id DESC LIMIT 1) IN ('woken', 'escalated'))"
    " ORDER BY t.id LIMIT %(limit)s"
)


@dataclass(frozen=True)
class Stepped:
    """One decision: the row appended and the device to tell of a new wake (None: no wake, or no device)."""

    event: str
    device: UUID | None


def candidates(connection: Connection, limit: int, now: datetime, after: UUID = FIRST) -> list[UUID]:
    """At most `limit` candidates (module docstring) from the one after `after` on, going round to the first ones when
    fewer follow, so a pass that names the last task of the pass before as `after` takes every task in turn."""
    params = {"roles": list(HEAD_ROLES), "since": now - LOOKBACK, "after": after, "limit": limit}
    found = [cast(UUID, row[0]) for row in connection.execute(_CANDIDATES, params).fetchall()]
    if len(found) < limit and after != FIRST:
        more = connection.execute(_CANDIDATES, {**params, "after": FIRST, "limit": limit - len(found)}).fetchall()
        found += [cast(UUID, row[0]) for row in more if row[0] not in found]
    return found


def rows_of(connection: Connection, task_id: UUID) -> list[Row]:
    """The task's rows about its pull requests, oldest first (never those about its to-dos, `OF_TODOS`)."""
    return [Row(*row) for row in connection.execute(_ROWS, (task_id,)).fetchall()]


def append(
    connection: Connection,
    task: TaskRow,
    session_id: UUID,
    decision: Decision,
    *,
    person_at: datetime | None,
    key: str,
    now: datetime,
    wake_id: UUID | None = None,
    actor: Actor = HUB,
    device: UUID | None = None,
    heads: list[dict[str, Any]] | None = None,
) -> UUID:
    """Append the row and its audit row; the row's ID. `heads`: what a row without a case names all the same (the end
    of a wake or an escalation of to-dos, which stays a row of the to-dos, `OF_TODOS`)."""
    found = decision.case
    if heads is None:
        heads = [] if found is None else [pull.json() for pull in found.pulls]
    row_id = UUID(uuid7())
    connection.execute(
        "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, person_at, heads, wake_id,"
        " reason, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            row_id,
            task.org_id,
            task.id,
            session_id,
            decision.event,
            key,
            person_at,
            Jsonb(heads),
            wake_id,
            decision.reason,
            now,
        ),
    )
    todos = sum("todo" in head for head in heads)
    pulls = len(heads) - todos
    detail: dict[str, str | int | None] = {"event": decision.event, "reason": decision.reason, "pulls": pulls}
    if todos:
        detail["todos"] = todos
    audit(connection, actor, AUDIT, task, now, detail=detail, session_id=session_id, device_id=device)
    return row_id


def hold(connection: Connection, task_id: UUID) -> TaskRow | None:
    """The global audit lock, then the task's row, both only tried (module docstring, `step`); None while another
    transaction holds one of them, or for an unknown task."""
    taken = cast(tuple[bool], connection.execute(TRY_AUDIT_LOCK, (AUDIT_LOCK,)).fetchone())[0]
    tried = f"SELECT 1 FROM hub.task WHERE id = %s {ROW_LOCK} SKIP LOCKED"
    if not taken or connection.execute(tried, (task_id,)).fetchone() is None:
        return None
    return lock_task(connection, task_id)  # the row is held since `tried`


def _decision(connection: Connection, task_id: UUID, now: datetime, *, guard: bool, records: bool) -> Decision | None:
    """The decision of the task's facts and rows as they are read now, without a lock (`step`); None: nothing to
    write."""
    found = reading.read(connection, task_id, now, guard=guard, records=records)
    return None if found is None else decide(found, rows_of(connection, task_id), now)


def step(
    connection: Connection,
    task_id: UUID,
    now: datetime,
    effects: Effects,
    *,
    guard: bool = False,
    records: bool = False,
) -> Stepped | None:
    """One decision of the task (module docstring); None when nothing changed or another transaction holds the task.
    The frames of a changed attention record go to `effects`, which the caller sends after the commit. `guard` is
    whether the switch `open_pull_guard` is on: then a head the guard ordered for is its own (`facts.read`); `records`
    whether the switch `records_decide` is on: then the reviews of the head are its review records (`facts.read`).
    The global audit lock comes before the task's row (`agent_hub.sessions.taskstate`, module docstring), only tried
    like the row (`TRY_AUDIT_LOCK`; None while another transaction holds it, decided on the next pass): the step audits
    its decision under the row, so it never waits for the audit lock while it holds the row, and waits for no lock.

    The facts are read and decided first without a lock (`_decision`): a task whose decision writes nothing - most
    candidates of a pass - takes neither the audit lock nor its row, so a pass holds the global audit lock only for the
    decisions that append a row (ADR-1191). Under the locks the facts are read and decided again, and only that decision
    is written: what changed between the two reads is decided as if the first read had not been."""
    if _decision(connection, task_id, now, guard=guard, records=records) is None:
        return None
    task = hold(connection, task_id)
    # the guard decides one of the task's pull requests now: decided on the next pass
    if task is None or (guard and not reading.lock_pulls(connection, task_id)):
        return None
    found = reading.read(connection, task_id, now, guard=guard, records=records)
    rows = rows_of(connection, task_id)
    decision = None if found is None else decide(found, rows, now)
    if found is None or decision is None:
        return None
    if decision.event in (CLEARED, ENDED):
        held = cast(Row, newest(rows))  # `decide` clears an escalation and ends a wake, the task's newest row
        append(connection, task, held.session_id, decision, person_at=held.person_at, key=held.key, now=now)
        if decision.event == ENDED:
            return Stepped(ENDED, None)  # the attention record never counted the wake: nothing to refresh
    else:
        case = cast(Case, decision.case)  # every other decision names its case (`rules.decide`)
        session = cast(UUID, found.session_id)  # a case has a session (`rules.case`)
        append(connection, task, session, decision, person_at=found.person_at, key=case.key, now=now)
    if decision.event in (ESCALATED, CLEARED):
        attention.refresh(connection, task_id, now, effects)
        return Stepped(decision.event, None)
    device = connection.execute("SELECT device_id FROM hub.session WHERE id = %s", (found.session_id,)).fetchone()
    return Stepped(WOKEN, None if device is None else cast(UUID | None, device[0]))


def was_delivered(connection: Connection, wake_id: UUID) -> bool:
    """Whether the wake `wake_id` has its `delivered` row; a read that takes no lock."""
    known = connection.execute(
        "SELECT 1 FROM hub.task_supervision WHERE wake_id = %s AND event = 'delivered'", (wake_id,)
    ).fetchone()
    return known is not None


def delivered(
    connection: Connection, task: TaskRow, wake: Row, session_id: UUID, now: datetime, *, device: UUID
) -> bool:
    """The wake reached the session: a `delivered` row is appended once and audited by the device; whether it changed
    (False: it was delivered before). The caller holds the task's row, so a second report waits for the first and
    then finds its row here."""
    if was_delivered(connection, wake.id):
        return False
    decision = Decision(DELIVERED)
    append(
        connection,
        task,
        session_id,
        decision,
        person_at=wake.person_at,
        key=wake.key,
        now=now,
        wake_id=wake.id,
        actor=Actor("device", device),
        device=device,
    )
    return True

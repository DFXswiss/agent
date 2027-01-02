"""The job `tasks.repair_starts` (ADR-5456): a task that repairs an entry of a repository's lists gets its session.

`task.capture` assigns such an entry to a task (`agent_hub.tasks.repairs`, `hub.entry_repair`). Without a session that
task is only a note, and the entry stays red until its ignore ends. The job starts a task of a listed and coordinated
repository that is open and never had a main session or a prompt:

- a task captured by the very operation that assigned the entry, at once, and for a day (`repair_due.CAPTURED`) if it
  has to wait;
- any other one an hour (`repair_due.UNSTARTED`) after the assignment, while the row is ignored on `develop` and its
  last run did not pass (`hub.core_list_row`, ADR-2784); so is a captured one after that day.

Each of these has its event, after which the job looks at once (`look`): the registration of the operation, and the
store of a list of `develop`, also by the mirror process (`agent_hub.pulls.redbranch.told`). So has every change that
may let the hub start a task again or no longer (`agent_hub.tasks.signals`). Only time passes without an event - the
hour, the day of a capture, the end of an ignore -, so the job also looks every `INTERVAL_SECONDS`, and at the next of
these times itself when that comes sooner (`repair_due.NEXT`): a list stored right after it does not date the wait then,
and no gap passes unseen. What the timed look finds although an event named it (`_report`) is a defect of the event's
path (E-105), and it is logged.

At most `AT_ONCE` of these tasks are at work in an organization at the same time, counted by every main session of such
a task, also one the platform started after a failure. The end of a turn or a session gives the place back and wakes
the job (`answer`). A session that could take its order and did not within `UNTAKEN` holds no place. A task that gets no
place waits for one: this job alone decides that and since when (`repair_due.waits`) and stores the beginning in
`hub.task_attention.repair_since`, until the pass that finds the wait over (`_say`, KONZEPT E-106). The record of the
task reads it there.

A task is started once and never again by this job: a main session of any kind ends the rule. A session that fails
before its order is done is started again by the platform's own attempts, which count the order like a prompt
(`agent_hub.sessions.prompts.order_unanswered`), within their limits.

The session is the one a person's first prompt creates (`handling.task.on_first_start`, `openpulls.store.start_main`),
for the owner of the task, within the bounds of `agent_hub.tasks.repair_due`: the owner must still write in the
workgroup, and a session that named the task bounds it. The hub has no key, so it writes no prompt: the order
is a notice (`agent_hub.notices.row_repair`), and `answer` names the devices to tell. Nothing is stored for the start:
the session's first transition holds the reason `ROW_REPAIR_REASON`, and its first turn ends the order.

Each start runs in a transaction of its own that waits for a lock only for a moment (`agent_hub.jobs.turns`).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention import store as attention_store
from agent_hub.attention.derive import REPAIR_PLACE
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.contexts import watch
from agent_hub.db.pool import transaction
from agent_hub.handling import task as handling
from agent_hub.jobs import next_pass, wake
from agent_hub.jobs.turns import HOLDING_MS, REFUSED, Turns, bound
from agent_hub.openpulls.store import prompt_lock, start_main
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import NO_TURN_SQL, ROW_ORDER_SQL, ROW_REPAIR_REASON, ROW_REPAIR_SQL
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, lock_task
from agent_hub.tasks import fields, repair_due

LOG = logging.getLogger("agent_hub.tasks.repair_starts")
Connection = psycopg.Connection[Any]
JOB = "tasks.repair_starts"
INTERVAL_SECONDS = 300.0
"""The look for what time alone makes due, and the net behind a lost event (E-105)."""
AT_ONCE = 3
"""The tasks of this job that are at work in an organization at the same time."""
SAID_TOGETHER = 20
"""The tasks whose wait for a place one transaction writes (`_say`)."""
UNTAKEN = timedelta(hours=1)
"""How long a session that waits for its order and does not take it holds its place."""
QUEUED = timedelta(seconds=30)
"""How long an event may be past before a task only the timed look found counts as missed."""
BUSY_AGAIN_S = 5.0
"""The pause before the job tries a task again that another writer held."""
STARTED, BUSY, FULL, GONE, NO_RIGHT = "started", "busy", "full", "gone", "no_right"


def _due_sql(asked: str) -> str:
    """SQL: the tasks to start whose assignments fulfil `asked`, the longest assigned first, each with its organization,
    when an event made it due, NULL where only the hour did, and the operations that assigned it."""
    return (
        "SELECT t.id, t.org_id, d.named_at, d.operations FROM (SELECT r.task_id, min(r.assigned_at) AS since,"
        f" min({repair_due.NAMED_AT}) AS named_at, array_agg(r.operation_id) AS operations FROM {repair_due.ROWS}"
        f" WHERE {asked} AND {repair_due.DUE}"
        f" GROUP BY r.task_id) d JOIN hub.task t ON t.id = d.task_id WHERE {repair_due.free_sql('t.id')}"
        " ORDER BY d.since, t.id"
    )


_DUE = _due_sql("r.task_id IS NOT NULL")
"""All of them, out of every assignment of a task."""
_DUE_OF = _due_sql("r.task_id = %(task)s")
"""One task, for the check under its lock, by the index `entry_repair_task`."""
_SAID = f"SELECT task_id FROM hub.task_attention WHERE repair_since IS NOT NULL OR reason = '{REPAIR_PLACE[1]}'"
"""The tasks with a stored wait for a place, or with one that a hub before the column wrote into the record alone, by
the partial index `task_attention_repair`, whose condition this is."""
_RESTS = "s.state IN ('idle', 'suspended', 'stopping', 'stopped', 'failed')"
_AT_WORK = (
    "SELECT count(DISTINCT s.task_id) FROM hub.session s WHERE s.org_id = %(org)s AND s.depth = 0"
    f" AND s.state NOT IN ('stopped', 'failed') AND NOT {_RESTS} AND {ROW_REPAIR_SQL}"
    f" AND NOT (s.state = 'prompt_delivering' AND {NO_TURN_SQL} AND (SELECT max(w.received_at)"
    " FROM hub.session_transition w WHERE w.session_id = s.id) <= %(untaken)s)"
)
"""The tasks of this job with a main session that starts or works, without those whose session does not take its order;
by the index `session_live`."""
NEWEST = (
    "s.depth = 0 AND s.id = (SELECT n.id FROM hub.session n"
    " WHERE n.task_id = s.task_id AND n.depth = 0 ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
)
"""SQL over `hub.session s`: the newest main session of its task."""
WAITING = (
    f"{NEWEST} AND s.state = 'prompt_delivering' AND {NO_TURN_SQL} AND {ROW_ORDER_SQL}"
    " AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = s.task_id AND t.state <> 'closed')"
)
"""SQL over `hub.session s`: the newest main session of an open task this job started waits for the order and never had
a turn."""
_ANSWER = (
    f"SELECT s.device_id, {WAITING}, {_RESTS} FROM hub.session s"
    f" WHERE s.task_id = ANY(%s) AND {NEWEST} AND {ROW_REPAIR_SQL}"
)
LEFT: Turns[UUID] = Turns(JOB)
"""The tasks another transaction's lock left over."""


@dataclass(frozen=True)
class Due:
    """A task to start: its organization, when an event made it due, and the operations that assigned it (`_DUE`)."""

    org: UUID
    named_at: datetime | None
    operations: list[UUID]


class Seen:
    """The due tasks the pass before found in this process; None before the first one and after one that failed."""

    tasks: set[UUID] | None = None


SEEN = Seen()


def look() -> None:
    """Something that may have made a task due or given a place back is committed: the job looks now."""
    wake(JOB)


def answer(connection: Connection, task_ids: Sequence[UUID]) -> tuple[set[UUID], bool]:
    """What the job's tasks among `task_ids`, a session of which became ready or rested, ask for: the devices to tell
    that a session waits for its order, and whether one of the tasks rests, so that its place is free (`look`)."""
    rows = connection.execute(_ANSWER, (list(task_ids),)).fetchall()
    return {device for device, waits, _rests in rows if waits and device is not None}, any(row[2] for row in rows)


def _due(connection: Connection, now: datetime, task: UUID | None = None) -> dict[UUID, Due]:
    """`_DUE`, in the order of the starts; `task`: of this one alone (`_DUE_OF`)."""
    query = _DUE if task is None else _DUE_OF
    return {row[0]: Due(*row[1:]) for row in connection.execute(query, {"now": now, "task": task}).fetchall()}


def _report(due: dict[UUID, Due], seen: set[UUID] | None, now: datetime) -> None:
    """Log each task that is new to this process's passes although its event is long past (module docstring)."""
    for task, found in due.items():
        if seen is None or task in seen or found.named_at is None or now - found.named_at <= QUEUED:
            continue
        LOG.warning("%s task=%s found by the timed look, no event announced it", JOB, task)


def _step(connection: Connection, context: Any, task_id: UUID, now: datetime, effects: Effects) -> str:
    """Start the task, or why not. The locks come first, so what is read after them holds until the commit, and two
    hubs count the tasks at work one after the other."""
    if not prompt_lock(connection, task_id) or not watch._task_free(connection, task_id, write=True):
        return BUSY
    task = cast(TaskRow, lock_task(connection, task_id))
    due = _due(connection, now, task_id).get(task_id)
    if due is None:
        return GONE
    if not repair_due.allowed(connection, task_id, due.operations):
        return NO_RIGHT
    asked = {"org": task.org_id, "untaken": now - UNTAKEN}
    if cast(tuple[int], connection.execute(_AT_WORK, asked).fetchone())[0] >= AT_ONCE:
        return FULL
    config = context.config
    handling.on_first_start(
        connection, task, actor=HUB, now=now, switches=config.features, catalog=config.model_catalog
    )
    if fields.start_progress(connection, task_id):
        audit(connection, HUB, "task.fields", task, now, detail={"status": fields.IN_PROGRESS})
    start_main(connection, task, now, config.device_online_seconds, effects, reason=ROW_REPAIR_REASON)
    return STARTED


def _start(context: Any, task_id: UUID, now: datetime, wait_ms: int) -> str | None:
    """The step of one task in its own transaction, with what goes out after the commit; None for one that failed,
    which is logged and stops no other. A lock held longer than `wait_ms` is raised (`LEFT`)."""
    effects = Effects()
    try:
        with transaction(context.pool) as connection:
            bound(connection, wait_ms)
            kind = _step(connection, context, task_id, now, effects)
    except REFUSED:
        raise
    except Exception:
        LOG.exception("%s task=%s failed", JOB, task_id)
        return None
    effects.flush()
    return kind


def _say(context: Any, waiting: Sequence[UUID], now: datetime) -> None:
    """Store since when each task that got no place waits for one, and end each stored wait that is over: the task
    started, its row left the list or passed, or the hub may not start it any more (`repair_due.waits`, KONZEPT E-106).
    The records follow in the same transaction. Each pass looks at all of them, so the event that ends a wait also ends
    its record. The look takes no lock and decides nothing: another hub may have written since. What it would change is
    decided again under the audit lock, by the time and the rows of that moment, and that answer is written."""
    with transaction(context.pool) as connection:
        said = {task_id for (task_id,) in connection.execute(_SAID).fetchall()}
    looked = sorted(said.union(waiting))
    for start in range(0, len(looked), SAID_TOGETHER):
        part, effects = looked[start : start + SAID_TOGETHER], Effects()
        try:
            with transaction(context.pool) as connection:
                found = repair_due.waits(connection, part, now)
                changed = [task for task, wait in found.items() if not wait.stored]
                # a hub of the release before may have written the record of a wait that goes on
                others = attention_store.moved(connection, [task for task in found if task not in changed], now)
            if changed or others:
                with transaction(context.pool) as connection:
                    bound(connection, HOLDING_MS)
                    wait_audit_lock(connection)
                    at = context.clock()
                    decided = repair_due.waits(connection, changed, at) if changed else {}
                    begun = {task: wait.since for task, wait in decided.items()}
                    attention_store.repair_waits(connection, begun, others, at, effects)
        except REFUSED:
            wake(JOB, after=BUSY_AGAIN_S)
            return
        except Exception:
            LOG.exception("%s the wait of %d tasks was not written", JOB, len(part))
            continue
        effects.flush()


def run(context: Any) -> dict[str, int]:
    """One pass (module docstring); the number of tasks by what became of them."""
    now = context.clock()
    seen, SEEN.tasks = SEEN.tasks, None
    with transaction(context.pool) as connection:
        due = _due(connection, now)
    _report(due, seen, now)
    SEEN.tasks = set(due)
    counted: dict[str, int] = {}
    full: set[UUID] = set()
    waiting: list[UUID] = []
    with LEFT.round() as pass_:
        for task_id in pass_.turns(due):
            org = due[task_id].org
            if org in full:
                waiting.append(task_id)
                continue
            with pass_.step(task_id) as wait_ms:
                kind = _start(context, task_id, now, wait_ms)
                if kind is not None:
                    counted[kind] = counted.get(kind, 0) + 1
                if kind == FULL:
                    full.add(org)
                    waiting.append(task_id)
    _say(context, waiting, now)
    with transaction(context.pool) as connection:
        changes = cast(tuple[datetime | None], connection.execute(repair_due.NEXT, {"now": now}).fetchone())[0]
    if changes is not None:  # counted from the end of this pass, as `next_pass` does
        next_pass(JOB, (changes - context.clock()).total_seconds())
    if BUSY in counted:
        wake(JOB, after=BUSY_AGAIN_S)
    if counted:
        LOG.info("%s %s", JOB, " ".join(f"{kind}={count}" for kind, count in sorted(counted.items())))
    return counted

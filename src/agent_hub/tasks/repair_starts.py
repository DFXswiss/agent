"""The job `tasks.repair_starts` (ADR-5456): a task that repairs an entry of a repository's lists gets its session.

`task.capture` assigns such an entry to a task (`agent_hub.tasks.repairs`, `hub.entry_repair`). Without a session that
task is only a note, and the entry stays red until its ignore ends. The job starts a task of a listed and coordinated
repository that is open and never had a main session or a prompt:

- a task captured by the very operation that assigned the entry, at once, and for `CAPTURED` if it has to wait;
- any other one `UNSTARTED` after the assignment, while the row is ignored on `develop` and its last run did not pass
  (`hub.core_list_row`, ADR-2784); so is a captured one after `CAPTURED`.

Each of these has its event, after which the job looks at once (`look`): the registration of the operation, and the
store of a list of `develop`, also by the mirror process (`agent_hub.pulls.redbranch.told`). Only the hour passes
without an event, so the job also looks every `INTERVAL_SECONDS`. What that look finds although an event named it
(`_report`) is a defect of the event's path (E-105), and it is logged.

At most `AT_ONCE` of these tasks are at work in an organization at the same time, counted by every main session of such
a task, also one the platform started after a failure. The end of a turn or a session gives the place back and wakes
the job (`answer`). A session that could take its order and did not within `UNTAKEN` holds no place.

A task is started once and never again by this job: a main session of any kind ends the rule. A session that fails
before its order is done is started again by the platform's own attempts, which count the order like a prompt
(`agent_hub.sessions.prompts.order_unanswered`), within their limits.

The session is the one a person's first prompt creates (`handling.task.on_first_start`, `openpulls.store.start_main`),
for the owner of the task, who must still write in the workgroup. The hub has no key, so it writes no prompt: the order
is a notice (`agent_hub.notices.row_repair`), and `answer` names the devices to tell. Nothing is stored for any of it:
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

from agent_hub.contexts import watch
from agent_hub.db.pool import transaction
from agent_hub.handling import task as handling
from agent_hub.handling.settings import SESSION, TODO
from agent_hub.jobs import wake
from agent_hub.jobs.turns import REFUSED, Turns, bound
from agent_hub.openpulls.store import prompt_lock, start_main
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import NO_TURN_SQL, ROW_ORDER_SQL, ROW_REPAIR_REASON, ROW_REPAIR_SQL
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, lock_task
from agent_hub.tasks import fields

LOG = logging.getLogger("agent_hub.tasks.repair_starts")
Connection = psycopg.Connection[Any]
JOB = "tasks.repair_starts"
INTERVAL_SECONDS = 300.0
"""The look for what time alone makes due, and the net behind a lost event (E-105)."""
UNSTARTED = timedelta(hours=1)
"""How long a named task may go without a session before the hub starts it."""
CAPTURED = timedelta(days=1)
"""How long a captured task is due without a look at its row, which may not be on `develop` yet."""
AT_ONCE = 3
"""The tasks of this job that are at work in an organization at the same time."""
UNTAKEN = timedelta(hours=1)
"""How long a session that waits for its order and does not take it holds its place."""
QUEUED = timedelta(seconds=30)
"""How long an event may be past before a task only the timed look found counts as missed."""
BUSY_AGAIN_S = 5.0
"""The pause before the job tries a task again that another writer held."""
STARTED, BUSY, FULL, GONE, NO_RIGHT = "started", "busy", "full", "gone", "no_right"
_DUE = (
    "SELECT t.id, t.org_id, d.named_at FROM (SELECT r.task_id, min(r.assigned_at) AS since,"
    " min(CASE WHEN q.captured THEN r.assigned_at WHEN f.written_at > r.assigned_at + %(unstarted)s::interval"
    " THEN f.written_at END) AS named_at FROM hub.entry_repair r"
    " JOIN hub.core_repo c ON c.id = r.repo_id AND c.unlisted_at IS NULL AND c.coordinated"
    " JOIN hub.task k ON k.id = r.task_id AND k.state <> 'closed'"
    " LEFT JOIN hub.core_list f ON f.repo_id = r.repo_id AND f.branch = 'develop' AND f.list = r.list"
    " LEFT JOIN hub.core_list_row l ON l.repo_id = r.repo_id AND l.branch = 'develop' AND l.list = r.list"
    " AND l.entry = r.entry AND l.gone_at IS NULL AND l.ignored_until > %(now)s AND l.result IS DISTINCT FROM 'pass'"
    " CROSS JOIN LATERAL (SELECT k.request_operation_id = r.operation_id"
    " AND r.assigned_at > %(now)s - %(captured)s::interval AS captured) q"
    " WHERE (%(task)s::uuid IS NULL OR r.task_id = %(task)s) AND (q.captured"
    " OR (r.assigned_at <= %(now)s - %(unstarted)s::interval AND l.entry IS NOT NULL))"
    " GROUP BY r.task_id) d JOIN hub.task t ON t.id = d.task_id"
    " WHERE t.handling = ANY(%(handlings)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0)"
    " AND NOT EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = t.id AND e.kind = 'prompt')"
    " ORDER BY d.since, t.id"
)
"""The tasks to start, the longest assigned first, each with its organization and when an event made it due, NULL where
only the hour did; of `task` alone for the check under its lock."""
_RESTS = "s.state IN ('idle', 'suspended', 'stopping', 'stopped', 'failed')"
_AT_WORK = (
    "SELECT count(DISTINCT s.task_id) FROM hub.session s WHERE s.org_id = %(org)s AND s.depth = 0"
    f" AND s.state NOT IN ('stopped', 'failed') AND NOT {_RESTS} AND {ROW_REPAIR_SQL}"
    f" AND NOT (s.state = 'prompt_delivering' AND {NO_TURN_SQL} AND (SELECT max(w.received_at)"
    " FROM hub.session_transition w WHERE w.session_id = s.id) <= %(untaken)s)"
)
"""The tasks of this job with a main session that starts or works, without those whose session does not take its order;
by the index `session_live`."""
_NEWEST = (
    "s.depth = 0 AND s.id = (SELECT n.id FROM hub.session n"
    " WHERE n.task_id = s.task_id AND n.depth = 0 ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
)
WAITING = (
    f"{_NEWEST} AND s.state = 'prompt_delivering' AND {NO_TURN_SQL} AND {ROW_ORDER_SQL}"
    " AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = s.task_id AND t.state <> 'closed')"
)
"""SQL over `hub.session s`: the newest main session of an open task this job started waits for the order and never had
a turn."""
_ANSWER = (
    f"SELECT s.device_id, {WAITING}, {_RESTS} FROM hub.session s"
    f" WHERE s.task_id = ANY(%s) AND {_NEWEST} AND {ROW_REPAIR_SQL}"
)
LEFT: Turns[UUID] = Turns(JOB)
"""The tasks another transaction's lock left over."""


@dataclass(frozen=True)
class Due:
    """A task to start: its organization, and when an event made it due (`_DUE`)."""

    org: UUID
    named_at: datetime | None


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
    """`_DUE`, in the order of the starts."""
    spans = {"unstarted": UNSTARTED, "captured": CAPTURED}
    named = {"now": now, **spans, "task": task, "handlings": [TODO, SESSION]}
    return {row[0]: Due(row[1], row[2]) for row in connection.execute(_DUE, named).fetchall()}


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
    if not _due(connection, now, task_id):
        return GONE
    asked = {"org": task.org_id, "untaken": now - UNTAKEN}
    if cast(tuple[int], connection.execute(_AT_WORK, asked).fetchone())[0] >= AT_ONCE:
        return FULL
    if not rights.can(connection, task.owner_id, rights.WG_WRITE, wg_id=task.wg_id):
        return NO_RIGHT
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
    with LEFT.round() as pass_:
        for task_id in pass_.turns(due):
            org = due[task_id].org
            if org in full:
                continue
            with pass_.step(task_id) as wait_ms:
                kind = _start(context, task_id, now, wait_ms)
                if kind is not None:
                    counted[kind] = counted.get(kind, 0) + 1
                if kind == FULL:
                    full.add(org)
    if BUSY in counted:
        wake(JOB, after=BUSY_AGAIN_S)
    if counted:
        LOG.info("%s %s", JOB, " ".join(f"{kind}={count}" for kind, count in sorted(counted.items())))
    return counted

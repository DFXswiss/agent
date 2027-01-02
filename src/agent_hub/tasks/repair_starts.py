"""The job `tasks.repair_starts` (ADR-5456): a task that repairs an entry of a repository's lists gets its session.

`task.capture` assigns such an entry to a task (`agent_hub.tasks.repairs`, `hub.entry_repair`). Without a session that
task is only a note, and the entry stays red until its ignore ends. The job starts a task of a listed and coordinated
repository that is open and never had a main session or a prompt:

- a task captured by the very operation that assigned the entry, at once: the registration wakes the job (`SIGNAL`);
- any other one `UNSTARTED` after the assignment, while the row is ignored on `develop` and its last run did not pass
  (`hub.core_list_row`, ADR-2784). This look also finds what the first rule missed.

At most `AT_ONCE` of these sessions work in an organization at the same time; the end of a turn wakes the job when a
task waits for that. A task is started once and never again by this job: a main session of any kind ends the rule, and
a start that fails is the matter of the platform's own attempts (`agent_hub.sessions.recovery`).

The session is the one a person's first prompt creates (`handling.task.on_first_start`, `openpulls.store.start_main`),
for the owner of the task, who must still write in the workgroup. The hub has no key, so it writes no prompt: the order
is a notice (`agent_hub.notices.row_repair`), and `takers` names the devices to tell. Nothing is stored for any of it:
the session's first transition holds the reason `ROW_REPAIR_REASON`, and its first turn ends the order.

Each start runs in a transaction of its own that waits for a lock only for a moment (`agent_hub.jobs.turns`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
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
from agent_hub.sessions.prompts import ROW_REPAIR_REASON
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, lock_task
from agent_hub.tasks import fields

LOG = logging.getLogger("agent_hub.tasks.repair_starts")
Connection = psycopg.Connection[Any]
JOB = "tasks.repair_starts"
INTERVAL_SECONDS = 300.0
"""The look for what time alone makes due, and the net behind a lost signal (E-105)."""
UNSTARTED = timedelta(hours=1)
"""How long a named task may go without a session before the hub starts it."""
AT_ONCE = 3
"""The sessions of this job that work in an organization at the same time."""
BUSY_AGAIN_S = 5.0
"""The pause before the job tries a task again that another writer held."""
STARTED, BUSY, FULL, GONE, NO_RIGHT = "started", "busy", "full", "gone", "no_right"
_DUE = (
    "SELECT t.id, t.org_id FROM (SELECT r.task_id, min(r.assigned_at) AS since FROM hub.entry_repair r"
    " JOIN hub.core_repo c ON c.id = r.repo_id AND c.unlisted_at IS NULL AND c.coordinated"
    " JOIN hub.task k ON k.id = r.task_id AND k.state <> 'closed'"
    " LEFT JOIN hub.core_list_row l ON l.repo_id = r.repo_id AND l.branch = 'develop' AND l.list = r.list"
    " AND l.entry = r.entry AND l.gone_at IS NULL AND l.ignored_until > %(now)s AND l.result IS DISTINCT FROM 'pass'"
    " WHERE (%(task)s::uuid IS NULL OR r.task_id = %(task)s)"
    " AND CASE WHEN r.assigned_at > %(before)s THEN k.request_operation_id = r.operation_id"
    " ELSE l.entry IS NOT NULL END GROUP BY r.task_id) d JOIN hub.task t ON t.id = d.task_id"
    " WHERE t.handling = ANY(%(handlings)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0)"
    " AND NOT EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = t.id AND e.kind = 'prompt')"
    " ORDER BY d.since, t.id"
)
"""The tasks to start with their organizations, the longest assigned first; of `task` alone for the check under its
lock."""
_AT_WORK = (
    "SELECT count(*) FROM hub.session s WHERE s.org_id = %s AND s.depth = 0 AND s.state NOT IN ('stopped', 'failed')"
    " AND s.state NOT IN ('idle', 'suspended', 'stopping') AND EXISTS (SELECT 1 FROM hub.session_transition x"
    " WHERE x.session_id = s.id AND x.seq = 1 AND x.reason = %s)"
)
"""The sessions of this job that start or work; by the index `session_live`."""
WAITING = (
    "s.depth = 0 AND s.state = 'prompt_delivering' AND s.id = (SELECT n.id FROM hub.session n"
    " WHERE n.task_id = s.task_id AND n.depth = 0 ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
    " AND EXISTS (SELECT 1 FROM hub.session f JOIN hub.session_transition x ON x.session_id = f.id AND x.seq = 1"
    f" AND x.reason = '{ROW_REPAIR_REASON}' WHERE f.task_id = s.task_id AND f.depth = 0)"
    " AND NOT EXISTS (SELECT 1 FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working')"
    " AND NOT EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = s.task_id AND e.kind = 'prompt')"
    " AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = s.task_id AND t.state <> 'closed')"
)
"""SQL over `hub.session s`: the newest main session of an open task this job started waits for the order and never had
a turn."""
_TAKERS = (
    "SELECT DISTINCT s.device_id FROM hub.session s"
    f" WHERE s.task_id = ANY(%s) AND s.device_id IS NOT NULL AND {WAITING}"
)
LEFT: Turns[UUID] = Turns(JOB)
"""The tasks another transaction's lock left over."""
_HELD = threading.Event()
"""The last pass left a task that waits for the end of a turn (`AT_ONCE`)."""


def captured() -> None:
    """An entry was assigned to a task its own registration captured, and that is committed."""
    wake(JOB)


def rested() -> None:
    """A turn of a session ended: a task that waits for it is started now."""
    if _HELD.is_set():
        wake(JOB)


def takers(connection: Connection, task_ids: Sequence[UUID]) -> list[UUID]:
    """The devices to tell that a session this job started for one of these tasks waits for its order."""
    return [row[0] for row in connection.execute(_TAKERS, (list(task_ids),)).fetchall()]


def _due(connection: Connection, now: datetime, task: UUID | None = None) -> dict[UUID, UUID]:
    """`_DUE`: the organization of each task, in the order of the starts."""
    named = {"now": now, "before": now - UNSTARTED, "task": task, "handlings": [TODO, SESSION]}
    return dict(connection.execute(_DUE, named).fetchall())


def _step(connection: Connection, context: Any, task_id: UUID, now: datetime, effects: Effects) -> str:
    """Start the task, or why not. The locks come first, so what is read after them holds until the commit, and two
    hubs count the sessions at work one after the other."""
    if not prompt_lock(connection, task_id) or not watch._task_free(connection, task_id, write=True):
        return BUSY
    task = cast(TaskRow, lock_task(connection, task_id))
    if not _due(connection, now, task_id):
        return GONE
    if cast(tuple[int], connection.execute(_AT_WORK, (task.org_id, ROW_REPAIR_REASON)).fetchone())[0] >= AT_ONCE:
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
    _HELD.clear()
    with transaction(context.pool) as connection:
        due = _due(connection, now)
    counted: dict[str, int] = {}
    full: set[UUID] = set()
    with LEFT.round() as pass_:
        for task_id in pass_.turns(due):
            if due[task_id] in full:
                continue
            with pass_.step(task_id) as wait_ms:
                kind = _start(context, task_id, now, wait_ms)
                if kind is not None:
                    counted[kind] = counted.get(kind, 0) + 1
                if kind == FULL:
                    full.add(due[task_id])
    if full:
        _HELD.set()
    if BUSY in counted:
        wake(JOB, after=BUSY_AGAIN_S)
    if counted:
        LOG.info("%s %s", JOB, " ".join(f"{kind}={count}" for kind, count in sorted(counted.items())))
    return counted

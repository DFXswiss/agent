"""The job of the working mode `coordinator` (ADR-1417 section 2): `coordinator.sweep`, every `SWEEP_INTERVAL_SECONDS`,
decides every task with the mode on (`store.candidates`, at most `SWEEP_LIMIT` per pass, going on after the last task
of the pass before), each in a transaction of its own (`store.step`), so it holds no row a request needs longer than
one decision (ADR-1191 section 3). A new job is told to the device of the task's newest main session after the
commit (the hint `notice_now`, ADR-1316 P4); the device fetches it with `GET /v1/device/notices`. A job no session can
take starts a main session (`store.wake`), whose placement hints go out after the same commit. A task whose
decision fails as a whole is logged with its ID, its transaction rolled back and the failure counted on the task
(`store.failed`); the pass goes on with the next task. One pull request that fails stops no other of its task
(`failing`). Each pass
first switches the mode on for the tasks whose open pull requests nobody leads in the workgroups where the hub leads
them (`enrol`, the workgroup's setting `agent_hub.coordinator.hubleads`), so the same pass decides them; each decision
reads that setting of its task's workgroup with the mode's row (`store.STEP_ROW`).

A task whose pull request changed does not wait for the next pass: right after the hub built the facts of the change and
decided on them, `step_pull` takes the same step for the tasks of exactly that pull request (ADR-3487).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects

from . import enrol, nextstore, store, writes

LOG = logging.getLogger("agent_hub.coordinator")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 500
_after: list[UUID] = [store.FIRST]
"""The last task of the pass before: the next pass goes on after it (`store.candidates`), so with more than
`SWEEP_LIMIT` tasks every task is decided in turn. A position of this process only, never a fact: a new process starts
at the first task."""
_TASKS_OF = (
    "SELECT DISTINCT tm.task_id FROM hub.core_pull p"
    " JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id AND ct.number = p.number"
    " JOIN hub.task_mode tm ON tm.task_id = ct.task_id JOIN hub.task t ON t.id = tm.task_id"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.state = 'open'"
    " AND (ct.role = 'created' OR ct.source = 'title') AND tm.mode = %(mode)s AND tm.state = 'on'"
    " AND t.state <> 'closed' AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id"
    " AND i.number = p.number AND i.head_sha = p.head_sha AND i.kind = 'ready' AND i.mode = 'hub'"
    " AND i.recorded_at > %(ready_since)s) ORDER BY tm.task_id"
)
"""The tasks in the mode that drive the open pull request; none right after the hub recorded its own Ready of the head,
which the coordinator would order from the session a second time: the pass decides them once it is written or failed."""


def _step(context: Any, task_id: UUID, now: datetime) -> bool:
    """One task's step in a transaction of its own (module docstring); whether a device was told of a new job. A
    failure is logged with the task's ID and never stops the others' decisions."""
    effects = Effects()  # the hints of a session the wake started (`store.wake`), sent after the commit
    try:
        with transaction(context.pool) as connection:
            stepped = store.step(
                connection,
                task_id,
                now,
                context.config.features,
                online_seconds=context.config.device_online_seconds,
                effects=effects,
            )
    except Exception as error:
        LOG.exception("coordinator.sweep task=%s failed", task_id)
        _failed(context, task_id, now, error)
        return False
    told = stepped is not None and stepped.device is not None
    if stepped is not None and stepped.device is not None:
        effects.hint(stepped.device, NOTICE_HINT, {})
    effects.flush()
    return told


def _failed(context: Any, task_id: UUID, now: datetime, error: Exception) -> None:
    """Count the failure of the whole decision on the task (`store.failed`), so it becomes visible there and not only
    in the log. Where that fails too, as without a database, the log is all there is, and the pass goes on."""
    try:
        with transaction(context.pool) as connection:
            store.failed(connection, task_id, now, error)
    except Exception:
        LOG.exception("coordinator.sweep task=%s failure not counted", task_id)


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of devices told of a new job."""
    now = context.clock()
    enrol.enrol(context)
    with transaction(context.pool) as connection:
        tasks = store.candidates(connection, SWEEP_LIMIT, _after[0])
    _after[0] = tasks[-1] if tasks else store.FIRST
    return sum(_step(context, task_id, now) for task_id in tasks)


def step_pull(context: Any, pull: tuple[UUID, int]) -> int:
    """The step of the tasks that drive the open pull request `pull` (repository, number), right after a build of its
    facts (`agent_hub.automerge.hubfacts`); the number of devices told of a new job. It never raises: a failure is
    logged, the builds go on and the next pass decides the task."""
    now = context.clock()
    ready_since = now - timedelta(seconds=SWEEP_INTERVAL_SECONDS)
    of = {"repo": pull[0], "number": pull[1], "mode": store.MODE, "ready_since": ready_since}
    try:
        with transaction(context.pool) as connection:
            tasks = [row[0] for row in connection.execute(_TASKS_OF, of).fetchall()]
    except Exception:
        LOG.exception("coordinator.step_pull pull=%s#%d failed", *pull)
        return 0
    return sum(_step(context, task_id, now) for task_id in tasks)


JOBS = (Job("coordinator.sweep", SWEEP_INTERVAL_SECONDS, sweep), nextstore.JOB, *writes.JOBS)
"""The decisions of the machine, the next step of every open pull request (`nextstore`), and the hub's own GitHub writes
of the mode (`writes`, owner decision of 2026-12-21); the hub discovers jobs only here."""

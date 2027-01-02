"""The job of the working mode `coordinator` (ADR-1417 section 2): `coordinator.sweep`, every `SWEEP_INTERVAL_SECONDS`,
decides every task with the mode on (`store.candidates`, at most `SWEEP_LIMIT` per pass, going on after the last task
of the pass before), each in a transaction of its own (`store.step`), so it holds no row a request needs longer than
one decision (ADR-1191 section 3). A new job is told to the device of the task's newest main session after the
commit (the hint `notice_now`, ADR-1316 P4); the device fetches it with `GET /v1/device/notices`. A job no session can
take starts a main session (`store.wake`), whose placement hints go out after the same commit. A task whose
decision fails as a whole is logged with its ID, its transaction rolled back and the failure counted on the task
(`store.failed`); the pass goes on with the next task. One pull request that fails stops no other of its task
(`failing`). Each pass first switches the mode on for the tasks whose open pull requests nobody leads in the
workgroups where the hub leads them (`enrol`, the workgroup's setting `agent_hub.coordinator.hubleads`), so the same
pass decides them; each decision reads that setting of its task's workgroup with the mode's row (`store.STEP_ROW`).

A task whose pull request changed, of whose pull request a merge request ended or a link was stopped, or whose session
ended its turn, does not wait for the next pass: the job `coordinator.step` is woken by the event (`noted`) and takes
the same step for the noted tasks, each once per pass, whatever number of its pull requests changed (`step_noted`,
ADR-3487). A task it decided less than `REST_S` ago, or whose row another transaction holds, waits until it is due
(`_waiting`), whatever wakes the job before that. Both jobs record how long their passes take (`passes`).

The same job answers for a pull request the hub no longer leads (ADR-1417, addendum "The way back"). When the mode of a
noted task is off or the task is closed, the other tasks in the mode that share an open pull request with it are decided
too, since one of them drives it now. Where nobody in the mode does, the guard of ADR-1517 tells the session that it
leads the pull request itself (`agent_hub.openpulls.jobs.owed`), before the steps of the pass.
"""

from __future__ import annotations

import logging
import math
import time
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.openpulls import jobs as openpulls
from agent_hub.sessions.effects import Effects

from . import enrol, failing, figurestore, nextstore, noted, passes, readers, store, withdraw, writes

LOG = logging.getLogger("agent_hub.coordinator")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 500
_after: list[UUID] = [store.FIRST]
"""The last task of the pass before: the next pass goes on after it (`store.candidates`), so with more than
`SWEEP_LIMIT` tasks every task is decided in turn. A position of this process only, never a fact: a new process starts
at the first task."""
REST_S = 0.6
"""How long a task `coordinator.step` decided waits for its next decision there: the facts of its pull requests are
built one after another after a push to the base, and each would decide all of them again. With `noted.SETTLE_S` it
stays below one second. That holds for these delays alone: a pass decides its tasks one after another, so with many
noted at once the last ones also wait for the decisions before them."""
HELD_S = 0.2
"""When `coordinator.step` tries a task again whose mode another transaction held (it may have read before the event),
and the notes of a pass that could not read its tasks; each further retry in a row doubles that wait, at most to
`SWEEP_INTERVAL_SECONDS`."""
EARLY_S = 0.002
"""How long before its time a wait of `coordinator.step` counts as over, and so a retry of `_retry_later` as come: the
wake asked for it may come early, and a pass that took nothing then would leave the task without a wake (`_due`,
`_arm`). The event loop of the hub (uvloop) counts its timers in whole milliseconds, so one may end up to about 1.5 ms
before its time."""
_unread = [0]
"""How many retries in a row `coordinator.step` set because it could not read its tasks; only its one running pass uses
it."""
_retry = [-math.inf]
"""When the newest of those retries comes (`_retry_later`); only the job's one running pass uses it."""
_stepped: dict[UUID, float] = {}
"""When `coordinator.step` decided a task within the last `REST_S`; only its one running pass uses it."""
_waiting: dict[UUID, float] = {}
"""The noted tasks the pass left, by when they are due; only the job's one running pass uses it."""
_alarm = [math.inf]
"""When the wake asked for `_waiting` comes, infinite without one (`_arm`); only the job's one running pass uses it."""
_monotonic = time.monotonic
"""The clock of `REST_S` and of the time of a pass (a test replaces it)."""
_NOTED_TASKS = (
    "SELECT tm.task_id FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id"
    " WHERE tm.mode = %(mode)s AND tm.state = 'on' AND t.state <> 'closed' AND tm.task_id IN ("
    "SELECT unnest(%(tasks)s::uuid[]) UNION SELECT ct.task_id"
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]) AS n(repo, number)"
    " JOIN hub.core_pull p ON p.repo_id = n.repo AND p.number = n.number AND p.state = 'open'"
    " JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id AND ct.number = p.number"
    " WHERE ct.role = 'created' OR ct.source = 'title'"
    " UNION SELECT ot.task_id FROM hub.task_mode gm JOIN hub.task g ON g.id = gm.task_id"
    " JOIN hub.core_pull_task gt ON gt.task_id = g.id AND (gt.role = 'created' OR gt.source = 'title')"
    " JOIN hub.core_pull q ON q.repo_id = gt.repo_id AND q.number = gt.number AND q.state = 'open'"
    " JOIN hub.core_pull_task ot ON ot.repo_id = q.repo_id AND ot.number = q.number AND ot.task_id <> g.id"
    " AND (ot.role = 'created' OR ot.source = 'title')"
    " WHERE gm.task_id = ANY(%(tasks)s::uuid[]) AND gm.mode = %(mode)s AND (gm.state = 'off' OR g.state = 'closed'))"
    " ORDER BY tm.task_id"
)
"""Of the noted tasks, of those that drive a noted open pull request and of those that share an open pull request with a
noted task that left the mode or is closed the ones in the mode, each once."""
_FREE = "SELECT 1 FROM hub.task_mode WHERE task_id = %s AND mode = %s AND state = 'on' FOR UPDATE SKIP LOCKED"
"""The mode's row of the task for the transaction, only while the mode is on: whoever switches it on again waits for no
row that is off. None while another transaction holds it, or when the mode went off since the pass read its tasks."""


class _Held(Exception):
    """Another transaction holds the mode's row of the task, or the mode went off since the pass read its tasks: the
    next try finds which (`_NOTED_TASKS` names no task whose mode is off)."""


def _step(context: Any, job: str, task_id: UUID, counted: store.Count, *, by_event: bool = False) -> bool:
    """One task's step in a transaction of its own (module docstring), at the time it begins; whether a device was told
    of a new job. A failure is logged with the `job` and the task's ID and never stops the others' decisions. A step
    `by_event` leaves the pull requests alone whose Ready the hub just recorded (`store.readied`), and raises
    `_Held` while another transaction holds the task."""
    effects = Effects()  # the hints of a session the wake started (`store.wake`), sent after the commit
    decided = counted.tasks
    try:
        now = context.clock()
        with transaction(context.pool) as connection:
            left: frozenset[str] = frozenset()
            if by_event:
                if connection.execute(_FREE, (task_id, store.MODE)).fetchone() is None:
                    raise _Held
                left = store.readied(connection, task_id, now - timedelta(seconds=SWEEP_INTERVAL_SECONDS))
            stepped = store.step(
                connection,
                task_id,
                now,
                context.config.features,
                online_seconds=context.config.device_online_seconds,
                effects=effects,
                left_alone=left,
                counted=counted,
            )
    except _Held:
        raise
    except Exception as error:
        counted.tasks = decided  # rolled back: no completed decision
        LOG.exception("%s task=%s failed", job, task_id)
        _failed(context, job, task_id, error)
        return False
    told = stepped is not None and stepped.device is not None
    if stepped is not None and stepped.device is not None:
        effects.hint(stepped.device, NOTICE_HINT, {})
    effects.flush()
    return told


def _failed(context: Any, job: str, task_id: UUID, error: Exception) -> None:
    """Count the failure of the whole decision on the task (`store.failed`), so it becomes visible there and not only
    in the log. During an outage of the database the log is all there is: no second connection is tried for every
    task. Where the count fails, the pass goes on."""
    if failing.outage(error):
        return
    try:
        with transaction(context.pool) as connection:
            store.failed(connection, task_id, context.clock(), error)
    except Exception:
        LOG.exception("%s task=%s failure not counted", job, task_id)


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of devices told of a new job."""
    began = _monotonic()
    enrol.enrol(context)
    with transaction(context.pool) as connection:
        tasks = store.candidates(connection, SWEEP_LIMIT, _after[0])
    _after[0] = tasks[-1] if tasks else store.FIRST
    counted = store.Count()
    told = sum(_step(context, passes.SWEEP, task_id, counted) for task_id in tasks)
    seconds = _monotonic() - began
    passes.PASSES.ended(passes.SWEEP, seconds, tried=len(tasks), tasks=counted.tasks, pulls=counted.pulls)
    return told


def _retry_later() -> None:
    """Wake the job again after a pass that could not read its tasks, unless a retry set before is still to come and no
    later than the new one would be: during an outage new notes wake further passes, and one timer is enough."""
    now = _monotonic()
    # the exponent has a bound of its own: far beyond the longest wait, and never a number too large for a float
    wait = min(HELD_S * 2 ** min(_unread[0], 16), SWEEP_INTERVAL_SECONDS)
    if now + EARLY_S < _retry[0] <= now + wait:
        return
    _retry[0] = now + wait
    _unread[0] += 1
    wake(noted.JOB, after=wait)


def _arm() -> None:
    """Wake the job when the first task of `_waiting` is due, unless the wake asked for before comes no later: so passes
    other events wake add no timer of their own."""
    at = min(_waiting.values(), default=math.inf)
    if at < _alarm[0]:
        _alarm[0] = at
        wake(noted.JOB, after=max(0.0, at - _monotonic()))


def _due(until: float) -> tuple[list[noted.Key], list[UUID]]:
    """What a pass takes: every note, and of the waiting tasks those that are due `until` then (its beginning and
    `EARLY_S`), as older than the notes. The others stay in `_waiting` until their time, whatever woke the pass."""
    if _alarm[0] <= until:
        _alarm[0] = math.inf  # its wake has come
    pulls, tasks = noted.NOTED.take()
    fresh = dict.fromkeys(tasks)
    ripe = [task_id for task_id, at in _waiting.items() if at <= until]
    for task_id in ripe:
        del _waiting[task_id]
    return pulls, [*(task_id for task_id in ripe if task_id not in fresh), *tasks]


def step_noted(context: Any) -> int:
    """One pass of `coordinator.step` (module docstring); the number of devices told of a new job. It never raises: a
    task whose step fails is logged and left to the sweep, whose next pass takes it only when it is among its at most
    `SWEEP_LIMIT` tasks (`_after`), and when the tasks cannot be read every note is put back and the job woken again
    (`_retry_later`). A pull request another transaction holds while the guard owes its session a word lets its task
    wait for `HELD_S`."""
    began = _monotonic()
    until = began + EARLY_S
    pulls, tasks = _due(until)
    if not pulls and not tasks:
        _arm()
        return 0
    for task_id in [task_id for task_id, at in _stepped.items() if at + REST_S <= until]:
        del _stepped[task_id]
    keys = sorted(pulls)
    named: dict[str, Any] = {"mode": store.MODE, "tasks": sorted(tasks)}
    named |= {"repos": [repo for repo, _ in keys], "numbers": [number for _, number in keys]}
    try:
        with transaction(context.pool) as connection:
            found = [row[0] for row in connection.execute(_NOTED_TASKS, named).fetchall()]
    except Exception:
        LOG.exception("%s reading the tasks failed", noted.JOB)
        noted.NOTED.back(pulls, tasks)
        _retry_later()
        _arm()
        return 0
    _unread[0] = 0
    told = 0
    counted = store.Count()
    # one that waits for its time already is not tried before it, also when it was noted again
    due = [task_id for task_id in found if task_id not in _stepped and task_id not in _waiting]
    _waiting.update({task_id: _stepped[task_id] + REST_S for task_id in found if task_id in _stepped})
    _waiting.update(dict.fromkeys(openpulls.owed(context, tasks), _monotonic() + HELD_S))
    for task_id in due:
        try:
            told += _step(context, noted.JOB, task_id, counted, by_event=True)
        except _Held:
            _waiting[task_id] = _monotonic() + HELD_S
        else:
            _stepped[task_id] = _monotonic()
    _arm()
    seconds = _monotonic() - began
    passes.PASSES.ended(noted.JOB, seconds, tried=len(due), tasks=counted.tasks, pulls=counted.pulls)
    return told


JOBS = (
    Job(passes.SWEEP, SWEEP_INTERVAL_SECONDS, sweep),
    Job(noted.JOB, SWEEP_INTERVAL_SECONDS, step_noted, wakeable=True),
    nextstore.JOB,
    nextstore.SAVED_SETTINGS,
    nextstore.CHANGED_PULLS,
    readers.JOB,
    *writes.JOBS,
    *withdraw.JOBS,
    figurestore.JOB,
)
"""The decisions of the machine, all of them and those an event noted, the next step of every open pull request and the
figures of a setting right after its save and the rows of a pull request right after what holds its merge changed
(`nextstore`), its figures per person after a change of access (`readers`),
the hub's own GitHub writes of the mode (`writes`, owner decision of 2026-12-21), the way back when the hub stops
leading a workgroup (`withdraw`), and the figures somebody asked for (`figurestore`); the hub discovers jobs only
here."""

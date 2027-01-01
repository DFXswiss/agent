"""The jobs of the attention area (ADR-076 section 4, ADR-027 section 4 `<area>/jobs.py:JOBS`).

`attention.backfill` runs every `INTERVAL_SECONDS` and derives the record of every task that has none (the tasks
created before migration 0017, a lost row, a captured task of before ADR-108) with
`agent_hub.attention.store.refresh`, at most `BATCH` tasks per
transaction (each takes the audit lock, so a batch is kept short), until none is left. It is idempotent: a task with
a record is never selected, and a refresh of the same state writes nothing. A backfilled record announces nothing
(no frame, no notification): it describes a state the users already knew, and the clients read it with the lists.

`attention.recheck` re-derives, every `INTERVAL_SECONDS`, the records of the tasks that wait for a device (task state
`scheduling`): their category also depends on the workgroup's device assignments and the device's presence
(`device_missing`, `device_unreachable`, `queued`), which change without a write to the task - and of the tasks whose
record is `github_wait` or `model_retry` with a `wait_until` that has passed (HOT-52, FIX-02 amendment 2026-12-11: a
runner restarted during the wait never reports its end, and nothing else is written when the time passes;
`store.read_inputs_all` takes such a time as none, that of a continuation after `RETRY_STARTS_S`). For the same reason
it looks at every other open record whose next step a device decides (ADR-4783): one that goes on by itself or whose
device is silent, one of a running operation (a test begins on its computer without a write to the task), and one of a
working task with a session on a device that went offline or was retired. A task that waits for model quota or is held
by the urgency rule is not among them: every change of those waits writes to its record. What works beside such a wait,
beside a question or beside a refused operation changes without a write too, and with it `stands_since`: so it also
looks at every record that names no work while something works, and at every record of a standstill whose task has a
running operation or a session with a turn. A changed record is announced like any refresh (frame, notification after
the commit); an unchanged one writes nothing. Each task has its own short transaction (the refresh holds the global
audit lock), and the backfill batches are small for the same reason. It also re-derives, once, the `done/idle` records
of tasks that never had a session: a release before HOT-53 stage 2 derived `done/idle` for them, now `done/unstarted`
(the select finds none once they are re-derived). Then it follows the pull requests of the idle tasks: a review, a
check, a conflict or the hub's decision changes what they lack (`agent_hub.attention.pulls`) without a write to the
task. It reads that for every idle task with an open link whose record rule 6 made, `PULLED` tasks per statement and
every link of each of them, page by page, and re-derives only the tasks whose record names something else, so a pass
without a change takes no lock and writes nothing. A refresh reads a bounded number of links, so the job hands it what
it found. These records follow the events (`follow`, called by the job `openpulls.step`, ADR-1517 section 12): a change,
the close or the merge of a pull request. What `recheck` still corrects of them is what no event brought, so it logs
their tasks as a defect of the event path, except in its first pass of a process. Without an event are the pull requests
outside the core repositories. Last it books the tasks whose agent reported them done while something was still open,
once nothing is (`agent_hub.tasks.completion.recheck_reports`, HOT-53): a late pull-request link, a captured task a
person completed.

Both parts look first without a lock (`store.moved`, `completion.report_holds`) and take the global audit lock only for
a task they would change, each wait for it bounded and a refused one repeated soon (`agent_hub.jobs.turns`, ADR-4716
section 7). A task whose look or refresh fails is logged and holds back no other.

The job is the safety net of the events: a device that comes, goes or is assigned, a placed test that queues, begins or
ends, and the end of a wait's time refresh the records at once (`agent_hub.attention.signals`, KONZEPT E-105). Each
record it still had to correct is a lost event, which it logs (`corrected`); the records of the pull requests are not
among them and have the log line of their own event path.

`attention.waits` derives the records whose `wait_until` has passed. It is woken when a record begins to wait and begins
again when the next time passes, so its interval only finds what a restart of the hub lost
(`agent_hub.attention.signals.follow_times`).

`attention.standstill` counts the tasks that stand still with open work (`agent_hub.attention.standstill`, ADR-4783).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.attention import pulls, signals, standstill, store
from agent_hub.attention.derive import (
    IDLE,
    MERGE,
    NO_AGENT_STEP,
    PULL_LACKS,
    PULLS_UNFINISHED,
    PULLS_UNHEARD,
    QUOTA_CHOICE,
    QUOTA_WAIT,
    RESTS,
    URGENCY_HOLD,
)
from agent_hub.attention.standstill import alone
from agent_hub.jobs import Job
from agent_hub.jobs.turns import REFUSED, Turns, bound
from agent_hub.openpulls import noted
from agent_hub.openpulls.wakes import limited, silent
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion

LOG = logging.getLogger("agent_hub.attention")
INTERVAL_SECONDS = 60.0
BATCH = 20
NAMED = 20
"""The tasks a line of the log names at most."""
PULLED = 5
"""The idle tasks whose pull requests one statement reads (`_moved`): with `pulls.LINKS` links of each, a statement
stays within the bound of ADR-1191."""

RECORDS: Turns[UUID] = Turns("attention.recheck")
"""The records whose refresh another transaction's lock left over."""
REPORTS: Turns[UUID] = Turns("attention.recheck")
"""The reported tasks whose booking another transaction's lock left over."""
FOLLOWED: Turns[UUID] = Turns(noted.JOB)
"""The records whose refresh after an event (`follow`) another transaction's lock left over."""
_caught_up = [False]
"""Whether `recheck` ran once in this process: its first pass corrects what changed while no hub ran."""


def _batch(context: Any) -> int:
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        found = connection.execute(
            "SELECT t.id FROM hub.task t WHERE NOT EXISTS (SELECT 1 FROM hub.task_attention a WHERE a.task_id = t.id)"
            " ORDER BY t.id LIMIT %s",
            (BATCH,),
        ).fetchall()
        for (task_id,) in found:
            store.refresh(connection, task_id, now, Effects())
    return len(found)


def backfill(context: Any) -> int:
    """Derive every missing record (module docstring); how many were derived."""
    total = 0
    while True:
        count = _batch(context)
        total += count
        if count < BATCH:
            return total


_RECHECK = (
    "SELECT t.id, false FROM hub.task t WHERE t.state = 'scheduling'"
    # each part is a query of its own: joined by OR the planner asks the records and sessions of every task there is
    " UNION SELECT a.task_id, false FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.category = 'done'"
    " AND a.reason = 'idle' AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = a.task_id)"
    " UNION SELECT a.task_id, false FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.reason <> ALL(%(told)s)"
    " AND (a.hub_next IN ('continues', 'unknown') OR (a.category = 'working' AND a.reason = 'operation')"
    " OR (a.hub_next = 'works' AND EXISTS (SELECT 1 FROM hub.session s JOIN hub.device d ON d.id = s.device_id"
    " WHERE s.task_id = a.task_id AND s.state NOT IN ('stopped', 'failed')"
    " AND (d.offline_since IS NOT NULL OR d.retired_at IS NOT NULL))))"
    # something works beside what the record names (a question, a refused operation, a wait): it may have gone silent
    " UNION SELECT a.task_id, false FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.stands_since IS NULL"
    " AND a.hub_next <> 'works'"
    # and beside a record that says that nothing works a test may have begun, or a device with a turn come back
    " UNION SELECT a.task_id, false FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.stands_since IS NOT NULL"
    f" AND a.task_id IN (SELECT o.task_id FROM hub.operation o WHERE o.state IN ({store.RUNNING_LIST}))"
    " UNION SELECT a.task_id, false FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.stands_since IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = a.task_id AND s.state = 'working'"
    " AND s.state NOT IN ('stopped', 'failed'))"
    # stored by a release before ADR-4686 moved the reason to `needs_decision`
    " UNION SELECT a.task_id, false FROM hub.task_attention a"
    " WHERE a.category = 'blocked' AND a.reason = 'model_refused'"
    f" UNION SELECT a.task_id, true FROM hub.task_attention a WHERE a.reason = '{PULLS_UNFINISHED[1]}'"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_order o WHERE o.task_id = a.task_id AND o.kind = 'limit')"
    f" AND NOT ({limited('a.task_id', store.person_input('a.task_id'))})"
    f" UNION SELECT a.task_id, true FROM hub.task_attention a WHERE a.reason = '{PULLS_UNHEARD[1]}'"
    f" AND {silent('a.task_id', 'a.ref_id')} IS NULL"
    " ORDER BY 1"
)
"""The tasks, each with whether an event should have brought the change before (module docstring): the records time
alone moves, and those stored as `blocked/model_refused` before that stop became a wait for a person (ADR-4686).

Among them the records that say the wakes of a pull request are used up after that pull request ended or somebody
moved on (`agent_hub.openpulls.wakes.limited`): nothing else is written to the task when its pull request is closed. A
record of the supervision alone (ADR-1490), whose task has no order `limit`, is none of them. And the records of a
silent device whose silence ended (`agent_hub.openpulls.wakes.silent`)."""
TOLD = (QUOTA_WAIT[1], QUOTA_CHOICE[1], URGENCY_HOLD[1], PULLS_UNHEARD[1])
"""The records a look at every device decides nothing of: the waits every change of which writes to the task's record
(`agent_hub.models.outbox`, `agent_hub.urgency`), and the silent device, whose end a part of its own finds."""


_PULLED = (
    "SELECT a.task_id, a.reason FROM hub.task_attention a WHERE a.reason = ANY(%s) AND EXISTS (SELECT 1"
    " FROM hub.pr_link l WHERE l.task_id = a.task_id AND l.session_id IS NOT NULL AND l.outcome IS NULL)"
    " ORDER BY a.task_id"
)
"""The records of rule 6 that name a pull request or could: those of an idle task with an open link."""
_HOLDING = (PULLS_UNFINISHED[1], PULLS_UNHEARD[1])
"""The reasons of rule 6 that come before what a pull request lacks."""
PULL_REASONS = (MERGE[1], *RESTS, *_HOLDING, *PULL_LACKS)
"""The reasons of rule 6: what the status of an idle task says of its pull requests, or that it names none (`RESTS`)."""


def _moved(connection: Any, now: datetime) -> dict[UUID, str]:
    """The idle tasks whose open pull requests lack something else than their record names, and what (module
    docstring)."""
    with connection.transaction():
        stored = connection.execute(_PULLED, (list(PULL_REASONS),)).fetchall()
    found: dict[UUID, str] = {}
    for start in range(0, len(stored), PULLED):
        part = stored[start : start + PULLED]
        try:
            with connection.transaction():
                lacks = pulls.lacks_sent(connection, [task_id for task_id, _reason in part], now, every=True)()
        except Exception:
            if connection.closed:
                raise
            named = ",".join(str(task_id) for task_id, _reason in part)
            LOG.exception("%s pulls tasks=%s failed", RECORDS.job, named)
            continue
        found |= {task_id: lacks.get(task_id, IDLE) for task_id, reason in part if _differs(reason, lacks.get(task_id))}
    return found


def _differs(reason: str, lack: str | None) -> bool:
    """The record's reason no longer says what the pull requests of its task lack; one of `_HOLDING` holds until no
    agent has the next step any more (`NO_AGENT_STEP`), and one of `RESTS` names no pull request, as `IDLE`."""
    if reason in _HOLDING:
        return lack in NO_AGENT_STEP
    return (lack or IDLE) != (IDLE if reason in RESTS else reason)


def recheck(context: Any) -> int:
    """Re-derive the records of the tasks waiting for a device, of the GitHub waits and model continuations whose time
    has passed, of the tasks whose next step a device decides and of the tasks whose pull requests moved (module
    docstring); how many were looked at."""
    with context.pool.connection() as connection:
        with connection.transaction():
            params = {"timed": signals.TIMED_REASONS, "now": context.clock()}
            timed = [task_id for (task_id,) in connection.execute(signals.TIMES_PASSED, params).fetchall()]
            rows = connection.execute(_RECHECK, {"told": list(TOLD)}).fetchall()
        lacking = _moved(connection, context.clock())
        late = {task_id for task_id, by_event in rows if by_event} | set(lacking)
        others = dict.fromkeys([*timed, *(task_id for task_id, _by_event in rows)])
        found = [*lacking, *(task_id for task_id in others if task_id not in lacking)]
        due: list[UUID] = []
        for start in range(0, len(found), BATCH):
            due += _due(connection, found[start : start + BATCH], context, lacking)
        changed = _refreshed(context, connection, RECORDS, due, lacking)
    corrected = [task_id for task_id in changed if task_id not in late]
    if corrected:
        named = ",".join(str(task_id) for task_id in corrected[:NAMED])
        LOG.info("%s corrected=%d tasks=%s", RECORDS.job, len(corrected), named)
    caught = sorted(str(task_id) for task_id in late.intersection(due))
    if caught and _caught_up[0]:
        LOG.warning(
            "attention.recheck caught what no event brought (a defect of the event path): %s", ", ".join(caught)
        )
    _caught_up[0] = True
    return len(found) + _reports(context)


def _due(connection: Any, tasks: list[UUID], context: Any, lacking: Mapping[UUID, str]) -> list[UUID]:
    """The tasks of one batch whose record would change (`store.moved`). A batch that fails is looked at task by task,
    so the one that fails holds back no other."""
    try:
        with connection.transaction():
            return store.moved(connection, tasks, context.clock(), pull_known=lacking)
    except Exception:
        if connection.closed:
            raise
        LOG.warning("%s a batch of %d tasks failed", RECORDS.job, len(tasks), exc_info=True)
    found: list[UUID] = []
    for task_id in tasks:
        with alone(connection, RECORDS.job, "look", task_id), connection.transaction():
            found += store.moved(connection, [task_id], context.clock(), pull_known=lacking)
    return found


def _refreshed(
    context: Any, connection: Any, left: Turns[UUID], tasks: Sequence[UUID], known: Mapping[UUID, str]
) -> list[UUID]:
    """Derive the records of `tasks` anew, each in a transaction of its own with bounded waits (module docstring); those
    that changed. One that fails is logged and stops no other."""
    changed: list[UUID] = []
    with left.round() as pass_:
        for task_id in pass_.turns(tasks):
            effects = Effects()
            with pass_.step(task_id) as wait_ms:
                try:
                    with connection.transaction():
                        bound(connection, wait_ms)
                        written = store.refresh(connection, task_id, context.clock(), effects, pull_known=known)
                    if written:
                        changed.append(task_id)
                    effects.flush()
                except REFUSED:
                    raise
                except Exception:
                    if connection.broken:
                        raise
                    LOG.exception("%s refresh of task %s failed", left.job, task_id)
    return changed


def follow(context: Any, tasks: Collection[UUID]) -> int:
    """Bring the records of `tasks`, whose pull requests changed just now, up to them (module docstring), with those a
    lock left over before; how many would change. The look takes no lock, and a record that says what it should costs
    no more. Of a task with more links than a refresh reads, `recheck` corrects what this one cannot see."""
    ids = sorted({*tasks, *FOLLOWED.left()})
    if not ids:
        return 0
    due: list[UUID] = []
    with context.pool.connection() as connection:
        for start in range(0, len(ids), PULLED):
            with connection.transaction():
                due += store.moved(connection, ids[start : start + PULLED], context.clock())
        _refreshed(context, connection, FOLLOWED, due, {})
    return len(due)


def _reports(context: Any) -> int:
    """Book the reported tasks nothing holds open any more (module docstring); how many were looked at."""
    with context.pool.connection() as connection:
        with connection.transaction():
            waiting = completion.pending_reports(connection)
        due: list[UUID] = []
        for task_id in waiting:
            with alone(connection, REPORTS.job, "report", task_id), connection.transaction():
                if completion.report_holds(connection, task_id):
                    due.append(task_id)
        with REPORTS.round() as pass_:
            for task_id in pass_.turns(due):
                effects = Effects()
                with alone(connection, REPORTS.job, "report", task_id), pass_.step(task_id) as wait_ms:
                    with connection.transaction():
                        bound(connection, wait_ms)
                        completion.recheck_reports(connection, task_id, context.clock(), effects)
                    effects.flush()
    return len(waiting)


JOBS = (
    Job("attention.backfill", INTERVAL_SECONDS, backfill, initial_delay_seconds=5.0),
    Job("attention.recheck", INTERVAL_SECONDS, recheck, initial_delay_seconds=30.0, wakeable=True),
    Job(signals.WAITS, signals.WAITS_INTERVAL_S, signals.follow_times, initial_delay_seconds=10.0, wakeable=True),
    Job(standstill.JOB, INTERVAL_SECONDS, standstill.count, initial_delay_seconds=45.0, wakeable=True),
)

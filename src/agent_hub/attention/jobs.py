"""The jobs of the attention area (ADR-076 section 4, ADR-027 section 4 `<area>/jobs.py:JOBS`).

`attention.backfill` runs every `INTERVAL_SECONDS` and derives the record of every task that has none (the tasks
created before migration 0017, a lost row, a captured task of before ADR-108) with
`agent_hub.attention.store.refresh`, at most `BATCH` tasks per
transaction (each takes the audit lock, so a batch is kept short), until none is left. It is idempotent: a task with
a record is never selected, and a refresh of the same state writes nothing. A backfilled record announces nothing
(no frame, no notification): it describes a state the users already knew, and the clients read it with the lists.

`attention.recheck` re-derives, every `INTERVAL_SECONDS`, the records of the tasks that wait for a device (task state
`scheduling`): their category also depends on the workgroup's device assignments and the device's presence
(`device_missing`, `device_unreachable`, `queued`), which change without a write to the task - and of the tasks with a
record only a hub before ADR-4759 stored (`derive.BEFORE_4759`, or active subagents of a task that does not work;
none is left after the first passes) - and of the tasks whose
record is `blocked/model_retry` with a `wait_until` that has passed (ADR-4686: the time of a continued turn is read
when the record is derived, and no writer of the task runs when it passes, so the state of such a task is settled with
its record, `signals.settle`). Every other wait whose time has passed
is no matter of this job: the task state itself follows (`agent_hub.operations.jobs.settle_lagging`), and the record
with it. It also looks at every other open record whose next step a device decides (ADR-4783): one that goes on by
itself or whose device is silent. A task that waits for model quota or is held by the urgency rule is not among them:
every change of those waits writes to its record (`TOLD`).
A changed record is
announced like any refresh (frame, notification after the commit); an unchanged one writes nothing. Each task
has its own short transaction (the refresh holds the global audit lock), and the backfill batches are small for the
same reason. It also re-derives, once, the `done/idle` records of tasks that never had a session: a release before
HOT-53 stage 2 derived `done/idle` for them, now `done/unstarted` (the select finds none once they are re-derived).
Then it follows the pull requests of the idle tasks: a review, a check, a conflict or the hub's decision changes what
they lack (`agent_hub.attention.pulls`) without a write to the task. It reads that for every idle task with an open link
whose record rule 6 made, `PULLED` tasks per statement and every link of each of them, page by page, and re-derives only
the tasks whose record names something else, so a pass without a change takes no lock and writes nothing. A refresh
reads a bounded number of links, so the job hands it what it found. A failed task whose wakes are used up is read the
same way, whether its record says so or not (`_PULLED`).
These records follow the events (`follow`, called by the job `openpulls.step`, ADR-1517 section 12): a change, the
close or the merge of a pull request. What `recheck` still corrects of them is what no event brought, so it logs their
tasks as a defect of the event path, except in its first pass of a process. Without an event are the pull requests
outside the core repositories.
Last it books the tasks whose agent reported them done while something was still open, once nothing is
(`agent_hub.tasks.completion.recheck_reports`, HOT-53): a late pull-request link, a captured task a person completed.

Both parts look first without a lock (`store.moved`, `completion.report_holds`) and take the global audit lock only for
a task they would change, each wait for it bounded and a refused one repeated soon (`agent_hub.jobs.turns`, ADR-4716
section 7). A task whose look or refresh fails is logged and holds back no other.

The job is the safety net of the events: a device that comes, goes or is assigned, a placed test that is placed, begins
or ends (`agent_hub.sessions.signals`), and the time of a continued turn refresh the records at once
(`agent_hub.attention.signals`, KONZEPT E-105). It logs each record it still had to correct (`corrected`): the change
of a signal that was lost with its process, or that met a held lock and left the record to this job. No such change is
the time that turns one rest into another reason (`_ripened`: the bound of an unread result, the rest after which the
end of a turn is judged): no signal announces it, this job finds it. The records of the pull requests are not among the
logged ones either and have the log line of their own event path.

`attention.waits` derives the records `blocked/model_retry` whose `wait_until` has passed. It is woken when a record
begins to wait and begins again when the next time passes, so its interval only finds what a restart of the hub lost
(`agent_hub.attention.signals.follow_times`).

`attention.standstill` counts the tasks that stand still with open work (`agent_hub.attention.standstill`, ADR-4783).

`attention.organizations` counts the open tasks of each person per organization right after the change that moved them
(`agent_hub.attention.organizations`, KONZEPT E-101).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.attention import organizations, pulls, signals, standstill, store
from agent_hub.attention.derive import (
    BEFORE_4759,
    HUB_CONTINUES,
    HUB_UNKNOWN,
    IDLE,
    MERGE,
    NO_AGENT_STEP,
    PULL_LACKS,
    PULLS_UNFINISHED,
    PULLS_UNHEARD,
    QUOTA_CHOICE,
    QUOTA_WAIT,
    REPAIR_PLACE,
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
"""The tasks whose pull requests one statement reads (`_moved`): with `pulls.LINKS` links of each, a statement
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
    f" AND a.hub_next IN ('{HUB_CONTINUES}', '{HUB_UNKNOWN}')"
    " UNION SELECT a.task_id, false FROM hub.task_attention a"
    " JOIN unnest(%(categories)s::text[], %(reasons)s::text[]) AS k(category, reason)"
    " ON k.category = a.category AND k.reason = a.reason WHERE a.reason <> 'closed'"
    " UNION (SELECT a.task_id, false FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    " WHERE a.reason <> 'closed' AND a.subagents_active > 0 AND t.state NOT IN ('working', 'closed')"
    " ORDER BY 1 LIMIT 100)"
    f" UNION SELECT a.task_id, true FROM hub.task_attention a WHERE '{PULLS_UNFINISHED[1]}' IN (a.reason, a.need)"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_order o WHERE o.task_id = a.task_id AND o.kind = 'limit')"
    f" AND NOT ({limited('a.task_id', store.person_input('a.task_id'))})"
    # the device's report that ends such a conflict derives the record itself (`contexts.watch._standstills`); this is
    # the safety net for one it could not, and for a link that ended or moved otherwise
    f" UNION SELECT a.task_id, false FROM hub.task_attention a WHERE '{PULLS_UNFINISHED[1]}' IN (a.reason, a.need)"
    " AND (SELECT true FROM hub.pr_link_watch rw WHERE rw.remind_limit_task = a.task_id LIMIT 1) IS NOT NULL"
    f" AND NOT ({limited('a.task_id', store.person_input('a.task_id'))})"
    f" UNION SELECT a.task_id, true FROM hub.task_attention a WHERE a.reason = '{PULLS_UNHEARD[1]}'"
    f" AND {silent('a.task_id', 'a.ref_id')} IS NULL"
    " ORDER BY 1"
)
"""The tasks, each with whether an event should have brought the change before (module docstring): the records whose
next step a device decides and those only a hub before ADR-4759 stored; `recheck` adds the times that passed
(`signals.TIMES_PASSED`).

Among them the records with active subagents of a task of which nothing works: a hub before ADR-4759 counted every
subagent that had not ended; at most 100 a pass, none once they are derived again. Then the records that say, as their
reason or of a failed task beside it (`need`), that the wakes of a pull request are used up after that pull request
ended or somebody moved on (`agent_hub.openpulls.wakes.limited`): nothing else is written to the task when its pull
request is closed. A record of the supervision alone (ADR-1490), whose task has no order `limit`, is none of them. The
same for the used-up reminders of a conflict outside the core repositories once that conflict ended
(`agent_hub.openpulls.wakes.reminded_out`). And the records of a silent device whose silence ended
(`agent_hub.openpulls.wakes.silent`). The look without a lock (`store.moved`) decides."""
TOLD = (QUOTA_WAIT[1], QUOTA_CHOICE[1], URGENCY_HOLD[1], PULLS_UNHEARD[1])
"""The records a look at every device decides nothing of: the waits every change of which writes to the task's record
(`agent_hub.models.outbox`, `agent_hub.urgency`), and the silent device, whose end a part of its own finds."""


_UNSAID = ""
"""In `_PULLED` in place of a reason: the record of the failed task does not say that its wakes are used up."""
_PULLED = (
    f"SELECT a.task_id, CASE WHEN a.need = '{PULLS_UNFINISHED[1]}' THEN a.need ELSE a.reason END"
    f" FROM hub.task_attention a WHERE (a.reason = ANY(%s) OR a.need = '{PULLS_UNFINISHED[1]}') AND EXISTS (SELECT 1"
    " FROM hub.pr_link l WHERE l.task_id = a.task_id AND l.session_id IS NOT NULL AND l.outcome IS NULL)"
    # one CASE, so the lookups run for a failed task alone and the last one only for a task with such an order
    f" UNION ALL SELECT a.task_id, '{_UNSAID}' FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    " WHERE a.reason <> 'closed' AND a.need IS NULL AND CASE WHEN t.state = 'failed' AND EXISTS (SELECT 1"
    " FROM hub.core_pull_order o WHERE o.task_id = a.task_id AND o.kind = 'limit')"
    f" THEN {limited('a.task_id', store.person_input('a.task_id'))} ELSE false END"
    " ORDER BY 1"
)
"""The records of rule 6 that name a pull request or could: those of an idle task with an open link. Those of a failed
task that say beside their reason that the wakes are used up are judged by that (`_HOLDING`). Last the failed tasks
whose wakes are used up and whose record does not say so (`_UNSAID`): it stopped while no agent had the next step
(`NO_AGENT_STEP`), and an agent may have it again. Every link is read for both states of a failed task, so the record
of one with more links than a refresh reads does not change from pass to pass."""
_HOLDING = (PULLS_UNFINISHED[1], PULLS_UNHEARD[1])
"""The reasons of rule 6 that come before what a pull request lacks."""
PULL_REASONS = (MERGE[1], *RESTS, *_HOLDING, *PULL_LACKS)
"""The reasons of rule 6: what the status of an idle task says of its pull requests, or that it names none (`RESTS`)."""


def _moved(connection: Any, now: datetime) -> dict[UUID, str]:
    """The tasks of `_PULLED` whose open pull requests lack something else than their record says, and what (module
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
    agent has the next step any more (`NO_AGENT_STEP`), `_UNSAID` until one has it again, and one of `RESTS` names no
    pull request, as `IDLE`."""
    if reason == _UNSAID:
        return lack not in NO_AGENT_STEP
    if reason in _HOLDING:
        return lack in NO_AGENT_STEP
    return (lack or IDLE) != (IDLE if reason in RESTS else reason)


def _recheck_params() -> dict[str, list[str]]:
    """The parameters of `_RECHECK`."""
    old = sorted(BEFORE_4759)
    return {"categories": [entry[0] for entry in old], "reasons": [entry[1] for entry in old], "told": list(TOLD)}


def recheck(context: Any) -> int:
    """Re-derive the records of the tasks waiting for a device, of the continuations whose time has passed, of the tasks
    whose next step a device decides, those of a hub before ADR-4759 and those of the tasks whose pull requests moved
    (module docstring); how many were looked at."""
    with context.pool.connection() as connection:
        with connection.transaction():
            passed = {"timed": signals.TIMED_REASONS, "now": context.clock()}
            timed = [task_id for (task_id,) in connection.execute(signals.TIMES_PASSED, passed).fetchall()]
            rows = connection.execute(_RECHECK, _recheck_params()).fetchall()
        lacking = _moved(connection, context.clock())
        late = {task_id for task_id, by_event in rows if by_event} | set(lacking)
        others = dict.fromkeys([*timed, *(task_id for task_id, _by_event in rows)])
        found = [*lacking, *(task_id for task_id in others if task_id not in lacking)]
        due: list[UUID] = []
        for start in range(0, len(found), BATCH):
            due += _due(connection, found[start : start + BATCH], context, lacking, job=RECORDS.job)
        before = _reasons(connection, due)
        changed = _refreshed(context, connection, RECORDS, due, lacking, timed=set(timed) - set(lacking))
        late_or_ripened = late | _ripened(before, _reasons(connection, changed))
    corrected = [task_id for task_id in changed if task_id not in late_or_ripened]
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


def _reasons(connection: Any, tasks: Sequence[UUID]) -> dict[UUID, str]:
    """The stored reason of each of `tasks`, by the primary key; nothing is read for none."""
    if not tasks:
        return {}
    with connection.transaction():
        rows = connection.execute(
            "SELECT task_id, reason FROM hub.task_attention WHERE task_id = ANY(%b::uuid[])", (list(tasks),)
        ).fetchall()
    return dict(rows)


def _ripened(before: Mapping[UUID, str], after: Mapping[UUID, str]) -> set[UUID]:
    """The tasks whose record left a reason of `RESTS` or the wait for a place of a repair (`REPAIR_PLACE`) for another
    one: every writer of a task derives its record itself and a device changes only the next step of such a record, so
    time alone did that (module docstring)."""
    timed = (*RESTS, REPAIR_PLACE[1])
    return {task_id for task_id, reason in after.items() if before.get(task_id) in timed and before[task_id] != reason}


def _due(connection: Any, tasks: list[UUID], context: Any, lacking: Mapping[UUID, str], *, job: str) -> list[UUID]:
    """The tasks of one batch whose record would change (`store.moved`). A batch that fails is looked at task by task,
    so the one that fails holds back no other."""
    try:
        with connection.transaction():
            return store.moved(connection, tasks, context.clock(), pull_known=lacking)
    except Exception:
        if connection.closed:
            raise
        LOG.warning("%s a batch of %d tasks failed", job, len(tasks), exc_info=True)
    found: list[UUID] = []
    for task_id in tasks:
        with alone(connection, job, "look", task_id), connection.transaction():
            found += store.moved(connection, [task_id], context.clock(), pull_known=lacking)
    return found


def _refreshed(
    context: Any,
    connection: Any,
    left: Turns[UUID],
    tasks: Sequence[UUID],
    known: Mapping[UUID, str],
    *,
    timed: Collection[UUID] = (),
) -> list[UUID]:
    """Derive the records of `tasks` anew, each in a transaction of its own with bounded waits (module docstring); those
    that changed. One that fails is logged and stops no other. `timed`: the tasks whose wait passed its time, each
    settled with its state in the same step, as the job of the times does (`signals.settle`)."""
    changed: list[UUID] = []
    with left.round() as pass_:
        for task_id in pass_.turns(tasks):
            effects = Effects()
            with pass_.step(task_id) as wait_ms:
                try:
                    with connection.transaction():
                        bound(connection, wait_ms)
                        if task_id in timed:
                            written = signals.settle(connection, task_id, context.clock(), effects)
                        else:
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
    no more, and one that fails is logged and holds back no other (`_due`). Of a task with more links than a refresh
    reads, `recheck` corrects what this one cannot see."""
    ids = sorted({*tasks, *FOLLOWED.left()})
    if not ids:
        return 0
    due: list[UUID] = []
    with context.pool.connection() as connection:
        for start in range(0, len(ids), PULLED):
            due += _due(connection, ids[start : start + PULLED], context, {}, job=FOLLOWED.job)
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
    Job(
        organizations.JOB,
        organizations.NET_SECONDS,
        organizations.drain,
        initial_delay_seconds=2.0,
        wakeable=True,
        spacing_seconds=organizations.SPACING_SECONDS,
    ),
)

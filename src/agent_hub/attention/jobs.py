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
`store.read_inputs_all` takes such a time as none). For the same reason it looks at every other open record whose next
step a device decides (ADR-4783): one that goes on by itself or whose device is silent, one of a running operation (a
test begins on its computer without a write to the task), and one of a working task with a session on a device that went
offline or was retired. A task that waits for model quota or is held by the urgency rule is not among them: every change
of those waits writes to its record. What works beside such a wait, beside a question or beside a refused operation
changes without a write too, and with it `stands_since`: so it also looks at every record that names no work while
something works, and at every record of a standstill whose task has a running operation or a session with a turn.
A changed record is
announced like any refresh (frame, notification after the commit); an unchanged one writes nothing. Each task
has its own short transaction (the refresh holds the global audit lock), and the backfill batches are small for the
same reason. It also re-derives, once, the `done/idle` records of tasks that never had a session: a release before
HOT-53 stage 2 derived `done/idle` for them, now `done/unstarted` (the select finds none once they are re-derived).
Then it follows the pull requests of the idle tasks: a review, a check, a conflict or the hub's decision changes what
they lack (`agent_hub.attention.pulls`) without a write to the task. It reads that for every idle task with an open link
whose record rule 6 made, `PULLED` tasks per statement and every link of each of them, page by page, and re-derives only
the tasks whose record names something else, so a pass without a change takes no lock and writes nothing, and a record
is at most one pass behind the hub's state. A refresh reads a bounded number of links, so the job hands it what it
found.
Last it books the tasks whose agent reported them done while something was still open, once nothing is
(`agent_hub.tasks.completion.recheck_reports`, HOT-53): a late pull-request link, a captured task a person completed.

Both parts look first without a lock (`store.moved`, `completion.report_holds`) and take the global audit lock only for
a task they would change, each wait for it bounded and a refused one repeated soon (`agent_hub.jobs.turns`, ADR-4716
section 7).

`attention.standstill` counts the tasks that stand still with open work (`agent_hub.attention.standstill`, ADR-4783).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.attention import pulls, standstill, store
from agent_hub.attention.derive import (
    GITHUB_WAIT,
    IDLE,
    MERGE,
    MODEL_RETRY,
    NO_AGENT_STEP,
    PULL_LACKS,
    PULLS_UNFINISHED,
    PULLS_UNHEARD,
    QUOTA_CHOICE,
    QUOTA_WAIT,
    URGENCY_HOLD,
)
from agent_hub.jobs import Job
from agent_hub.jobs.turns import Turns, bound
from agent_hub.openpulls.wakes import limited, silent
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion

INTERVAL_SECONDS = 60.0
BATCH = 20
PULLED = 5
"""The idle tasks whose pull requests one statement reads (`_moved`): with `pulls.LINKS` links of each, a statement
stays within the bound of ADR-1191."""

RECORDS: Turns[UUID] = Turns("attention.recheck")
"""The records whose refresh another transaction's lock left over."""
REPORTS: Turns[UUID] = Turns("attention.recheck")
"""The reported tasks whose booking another transaction's lock left over."""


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
    "SELECT t.id FROM hub.task t WHERE t.state = 'scheduling'"
    # each part is a query of its own: joined by OR the planner asks the records and sessions of every task there is
    " UNION SELECT a.task_id FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.category = 'done'"
    " AND a.reason = 'idle' AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = a.task_id)"
    " UNION SELECT task_id FROM hub.task_attention WHERE reason = ANY(%(timed)s) AND wait_until <= %(now)s"
    " UNION SELECT a.task_id FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.reason <> ALL(%(told)s)"
    " AND (a.hub_next IN ('continues', 'unknown') OR (a.category = 'working' AND a.reason = 'operation')"
    " OR (a.hub_next = 'works' AND EXISTS (SELECT 1 FROM hub.session s JOIN hub.device d ON d.id = s.device_id"
    " WHERE s.task_id = a.task_id AND s.state NOT IN ('stopped', 'failed')"
    " AND (d.offline_since IS NOT NULL OR d.retired_at IS NOT NULL))))"
    # something works beside what the record names (a question, a refused operation, a wait): it may have gone silent
    " UNION SELECT a.task_id FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.stands_since IS NULL"
    " AND a.hub_next <> 'works'"
    # and beside a record that says that nothing works a test may have begun, or a device with a turn come back
    " UNION SELECT a.task_id FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.stands_since IS NOT NULL"
    f" AND a.task_id IN (SELECT o.task_id FROM hub.operation o WHERE o.state IN ({store.RUNNING_LIST}))"
    " UNION SELECT a.task_id FROM hub.task_attention a WHERE a.reason <> 'closed' AND a.stands_since IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = a.task_id AND s.state = 'working'"
    " AND s.state NOT IN ('stopped', 'failed'))"
    f" UNION SELECT a.task_id FROM hub.task_attention a WHERE a.reason = '{PULLS_UNFINISHED[1]}'"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_order o WHERE o.task_id = a.task_id AND o.kind = 'limit')"
    f" AND NOT ({limited('a.task_id', store.person_input('a.task_id'))})"
    f" UNION SELECT a.task_id FROM hub.task_attention a WHERE a.reason = '{PULLS_UNHEARD[1]}'"
    f" AND {silent('a.task_id', 'a.ref_id')} IS NULL"
    " ORDER BY 1"
)
"""Among them the records that say the wakes of a pull request are used up after that pull request ended or somebody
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


def _moved(connection: Any, now: datetime) -> dict[UUID, str]:
    """The idle tasks whose open pull requests lack something else than their record names, and what (module
    docstring)."""
    with connection.transaction():
        stored = connection.execute(_PULLED, ([MERGE[1], IDLE, *_HOLDING, *PULL_LACKS],)).fetchall()
    found: dict[UUID, str] = {}
    for start in range(0, len(stored), PULLED):
        part = stored[start : start + PULLED]
        with connection.transaction():
            lacks = pulls.lacks_sent(connection, [task_id for task_id, _reason in part], now, every=True)()
        found |= {task_id: lacks.get(task_id, IDLE) for task_id, reason in part if _differs(reason, lacks.get(task_id))}
    return found


def _differs(reason: str, lack: str | None) -> bool:
    """The record's reason no longer says what the pull requests of its task lack; one of `_HOLDING` holds until no
    agent has the next step any more (`NO_AGENT_STEP`)."""
    return lack in NO_AGENT_STEP if reason in _HOLDING else (lack or IDLE) != reason


def recheck(context: Any) -> int:
    """Re-derive the records of the tasks waiting for a device, of the GitHub waits and model continuations whose time
    has passed, of the tasks whose next step a device decides and of the tasks whose pull requests moved (module
    docstring); how many were looked at."""
    with context.pool.connection() as connection:
        with connection.transaction():
            params = {"timed": [GITHUB_WAIT[1], MODEL_RETRY[1]], "told": list(TOLD), "now": context.clock()}
            found = [task_id for (task_id,) in connection.execute(_RECHECK, params).fetchall()]
        lacking = _moved(connection, context.clock())
        found += lacking
        due: list[UUID] = []
        for start in range(0, len(found), BATCH):
            with connection.transaction():
                due += store.moved(connection, found[start : start + BATCH], context.clock(), pull_known=lacking)
        with RECORDS.round() as pass_:
            for task_id in pass_.turns(due):
                effects = Effects()
                with pass_.step(task_id) as wait_ms:
                    with connection.transaction():
                        bound(connection, wait_ms)
                        store.refresh(connection, task_id, context.clock(), effects, pull_known=lacking)
                    effects.flush()
    return len(found) + _reports(context)


def _reports(context: Any) -> int:
    """Book the reported tasks nothing holds open any more (module docstring); how many were looked at."""
    with context.pool.connection() as connection:
        with connection.transaction():
            waiting = completion.pending_reports(connection)
        due: list[UUID] = []
        for task_id in waiting:
            with connection.transaction():
                if completion.report_holds(connection, task_id):
                    due.append(task_id)
        with REPORTS.round() as pass_:
            for task_id in pass_.turns(due):
                effects = Effects()
                with pass_.step(task_id) as wait_ms:
                    with connection.transaction():
                        bound(connection, wait_ms)
                        completion.recheck_reports(connection, task_id, context.clock(), effects)
                    effects.flush()
    return len(waiting)


JOBS = (
    Job("attention.backfill", INTERVAL_SECONDS, backfill, initial_delay_seconds=5.0),
    Job("attention.recheck", INTERVAL_SECONDS, recheck, initial_delay_seconds=30.0, wakeable=True),
    Job(standstill.JOB, INTERVAL_SECONDS, standstill.count, initial_delay_seconds=45.0, wakeable=True),
)

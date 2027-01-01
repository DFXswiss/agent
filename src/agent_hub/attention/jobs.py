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
when the record is derived, and nothing is written to the task when it passes). Every other wait whose time has passed
is no matter of this job: the task state itself follows (`agent_hub.operations.jobs.settle_lagging`), and the record
with it.
A changed record is
announced like any refresh (frame, notification after the commit); an unchanged one writes nothing. Each task
has its own short transaction (the refresh holds the global audit lock), and the backfill batches are small for the
same reason. It also re-derives, once, the `done/idle` records of tasks that never had a session: a release before
HOT-53 stage 2 derived `done/idle` for them, now `done/unstarted` (the select finds none once they are re-derived).
Then it follows the pull requests of the idle tasks: a review, a check, a conflict or the hub's decision changes what
they lack (`agent_hub.attention.pulls`) without a write to the task. It reads that for every idle task with an open link
whose record rule 6 made, `PULLED` tasks per statement and every link of each of them, page by page, and re-derives only
the tasks whose record names something else, so a pass without a change takes no lock and writes nothing. A refresh
reads a bounded number of links, so the job hands it what it found.
These records follow the events (`follow`, called by the job `openpulls.step`, ADR-1517 section 12): a change, the
close or the merge of a pull request. What `recheck` still corrects of them is what no event brought, so it logs their
tasks as a defect of the event path, except in its first pass of a process. Without an event are the pull requests
outside the core repositories.
Last it books the tasks whose agent reported them done while something was still open, once nothing is
(`agent_hub.tasks.completion.recheck_reports`, HOT-53): a late pull-request link, a captured task a person completed.

Both parts look first without a lock (`store.moved`, `completion.report_holds`) and take the global audit lock only for
a task they would change, each wait for it bounded and a refused one repeated soon (`agent_hub.jobs.turns`, ADR-4716
section 7).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.attention import pulls, store
from agent_hub.attention.derive import (
    BEFORE_4759,
    IDLE,
    MERGE,
    MODEL_RETRY,
    NO_AGENT_STEP,
    PULL_LACKS,
    PULLS_UNFINISHED,
    PULLS_UNHEARD,
    RESTS,
)
from agent_hub.jobs import Job
from agent_hub.jobs.turns import REFUSED, Turns, bound
from agent_hub.openpulls import noted
from agent_hub.openpulls.wakes import limited, silent
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion

LOG = logging.getLogger("agent_hub.attention")
INTERVAL_SECONDS = 60.0
BATCH = 20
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
    "SELECT t.id, false FROM hub.task t WHERE t.state = 'scheduling' OR EXISTS (SELECT 1 FROM hub.task_attention a"
    " WHERE a.task_id = t.id AND a.category = 'done' AND a.reason = 'idle')"
    " AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = t.id)"
    " UNION SELECT a.task_id, false FROM hub.task_attention a"
    " JOIN unnest(%(categories)s::text[], %(reasons)s::text[]) AS k(category, reason)"
    " ON k.category = a.category AND k.reason = a.reason"
    f" UNION SELECT task_id, false FROM hub.task_attention WHERE reason = '{MODEL_RETRY[1]}' AND wait_until <= %(now)s"
    " UNION (SELECT a.task_id, false FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    " WHERE a.subagents_active > 0 AND t.state NOT IN ('working', 'closed') ORDER BY 1 LIMIT 100)"
    f" UNION SELECT a.task_id, true FROM hub.task_attention a WHERE '{PULLS_UNFINISHED[1]}' IN (a.reason, a.need)"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_order o WHERE o.task_id = a.task_id AND o.kind = 'limit')"
    f" AND NOT ({limited('a.task_id', store.person_input('a.task_id'))})"
    f" UNION SELECT a.task_id, true FROM hub.task_attention a WHERE a.reason = '{PULLS_UNHEARD[1]}'"
    f" AND {silent('a.task_id', 'a.ref_id')} IS NULL"
    " ORDER BY 1"
)
"""The tasks, each with whether an event should have brought the change before (module docstring): the records time
alone moves and those only a hub before ADR-4759 stored.

Among them the records with active subagents of a task of which nothing works: a hub before ADR-4759 counted every
subagent that had not ended; at most 100 a pass, none once they are derived again. Then the records that say, as their
reason or of a failed task beside it (`need`), that the wakes of a pull request are used up after that pull request
ended or somebody moved on (`agent_hub.openpulls.wakes.limited`): nothing else is written to the task when its pull
request is closed. A record of the supervision alone (ADR-1490), whose task has no order `limit`, is none of them. And
the records of a silent device whose silence ended (`agent_hub.openpulls.wakes.silent`)."""


_PULLED = (
    f"SELECT a.task_id, CASE WHEN a.need = '{PULLS_UNFINISHED[1]}' THEN a.need ELSE a.reason END"
    f" FROM hub.task_attention a WHERE (a.reason = ANY(%s) OR a.need = '{PULLS_UNFINISHED[1]}') AND EXISTS (SELECT 1"
    " FROM hub.pr_link l WHERE l.task_id = a.task_id AND l.session_id IS NOT NULL AND l.outcome IS NULL)"
    " ORDER BY a.task_id"
)
"""The records of rule 6 that name a pull request or could: those of an idle task with an open link. Those of a failed
task that say beside their reason that the wakes are used up are judged by that (`_HOLDING`)."""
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
        with connection.transaction():
            lacks = pulls.lacks_sent(connection, [task_id for task_id, _reason in part], now, every=True)()
        found |= {task_id: lacks.get(task_id, IDLE) for task_id, reason in part if _differs(reason, lacks.get(task_id))}
    return found


def _differs(reason: str, lack: str | None) -> bool:
    """The record's reason no longer says what the pull requests of its task lack; one of `_HOLDING` holds until no
    agent has the next step any more (`NO_AGENT_STEP`), and one of `RESTS` names no pull request, as `IDLE`."""
    if reason in _HOLDING:
        return lack in NO_AGENT_STEP
    return (lack or IDLE) != (IDLE if reason in RESTS else reason)


def recheck(context: Any) -> int:
    """Re-derive the records of the tasks waiting for a device, those of a hub before ADR-4759 and those of the tasks
    whose pull requests moved (module docstring); how many were looked at."""
    with context.pool.connection() as connection:
        with connection.transaction():
            old = sorted(BEFORE_4759)
            params = {
                "categories": [entry[0] for entry in old],
                "reasons": [entry[1] for entry in old],
                "now": context.clock(),
            }
            rows = connection.execute(_RECHECK, params).fetchall()
        lacking = _moved(connection, context.clock())
        late = {task_id for task_id, by_event in rows if by_event} | set(lacking)
        found = [*dict.fromkeys(task_id for task_id, _by_event in rows), *lacking]
        due: list[UUID] = []
        for start in range(0, len(found), BATCH):
            with connection.transaction():
                due += store.moved(connection, found[start : start + BATCH], context.clock(), pull_known=lacking)
        _refreshed(context, connection, RECORDS, due, lacking)
    caught = sorted(str(task_id) for task_id in late.intersection(due))
    if caught and _caught_up[0]:
        LOG.warning(
            "attention.recheck caught what no event brought (a defect of the event path): %s", ", ".join(caught)
        )
    _caught_up[0] = True
    return len(found) + _reports(context)


def _refreshed(
    context: Any, connection: Any, left: Turns[UUID], tasks: Sequence[UUID], known: Mapping[UUID, str]
) -> None:
    """Derive the records of `tasks` anew, each in a transaction of its own with bounded waits (module docstring). One
    that fails is logged and stops no other."""
    with left.round() as pass_:
        for task_id in pass_.turns(tasks):
            effects = Effects()
            with pass_.step(task_id) as wait_ms:
                try:
                    with connection.transaction():
                        bound(connection, wait_ms)
                        store.refresh(connection, task_id, context.clock(), effects, pull_known=known)
                except REFUSED:
                    raise
                except Exception:
                    if connection.broken:
                        raise
                    LOG.exception("%s refresh of task %s failed", left.job, task_id)
                    continue
                effects.flush()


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
)

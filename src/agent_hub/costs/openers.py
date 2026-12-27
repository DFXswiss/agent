"""The opener of the tasks stored without one (`hub.task.opener_id`, `agent_hub.costs.attribution` rule 2, ADR-1010
section 3).

The hub writes the opener with the task. The job `costs.openers` (`run`) enters it for every other task: those stored
before the migration `20261226141110_task_opener`, by the previous hub code or by a restore of an older export. One pass
goes over all tasks in the order of their IDs, `ROWS` per step. Until a task is entered the reader looks the event up,
so every answer is right at any time.

A step reads without a lock which of its tasks lack the opener and who it is (`read`). Only when it found one does it
write, in a transaction of its own (`enter`): first the global audit lock, then the task rows, the one lock order of
`agent_hub.sessions.taskstate`. Every audited write of the hub waits for the audit lock, so the look-ups stay outside
it, and a pass with nothing to enter never takes it.

The opener read before the lock is still right under it: the author of a task's first `task.meta` never changes, since
an event is append-only and takes a higher `scope_seq` than every event of its scope before it, no cleanup removes a
`task.meta` (`hub.refuse_change`) and a task keeps its workgroup. What can change meanwhile is the task's row, so the
write checks again that it has no opener and was not captured by an operation.

The job waits for no lock another transaction holds (ADR-1191). It only tries the audit lock
(`audit.chain.try_audit_lock`); while another transaction holds it the step is rolled back (`AuditHeld`) and tried again
after `RETRY_PAUSE_SECONDS`, at most `RETRIES` times in the whole pass; the pause is no statement and holds no lock or
connection. After that each step tries once. A step that found the lock held to the end is passed over (the log line
`metric agent_costs_openers_held_total`), and so is a task whose row another transaction holds (`SKIP LOCKED`): a later
pass enters them.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld, try_audit_lock
from agent_hub.costs.attribution import first_meta
from agent_hub.db.pool import transaction

LOG = logging.getLogger("agent_hub.costs")
METRIC = "agent_costs_openers_held_total"
INTERVAL_SECONDS = 86_400.0
"""The time between two passes: nothing is left to enter after the first one but what the module docstring names."""
ROWS = 200
"""The tasks one step looks at, and so the most it writes under the audit lock."""
PAUSE_SECONDS = 0.05
"""The pause after a step that had an opener to enter: the job runs in the hub's process beside its requests (as
`costs.kept`). A step that finds nothing to enter only reads `ROWS` rows by their key and needs none."""
RETRY_PAUSE_SECONDS = 0.010
"""The pause before a step whose audit lock was held is tried again (as `operations.expire`)."""
RETRIES = 500
"""How often one pass tries again in all: about 5 s of pauses, so a pass ends however long the lock is held."""
START = UUID(int=0)
READ = (
    "SELECT t.id, CASE WHEN t.opener_id IS NULL AND t.request_operation_id IS NULL"
    f" THEN {first_meta('t.id', 't.wg_id')} END FROM hub.task t WHERE t.id > %s ORDER BY t.id LIMIT %s"
)
ENTER = (
    "WITH held AS MATERIALIZED (SELECT o.id, n.opener_id FROM hub.task o"
    " JOIN unnest(%s::uuid[], %s::uuid[]) AS n (id, opener_id) ON n.id = o.id"
    " WHERE o.opener_id IS NULL AND o.request_operation_id IS NULL ORDER BY o.id FOR NO KEY UPDATE OF o SKIP LOCKED)"
    " UPDATE hub.task t SET opener_id = h.opener_id FROM held h WHERE t.id = h.id"
)


def read(connection: psycopg.Connection[Any], after: UUID) -> tuple[UUID | None, dict[UUID, UUID]]:
    """The `ROWS` tasks after the ID `after`, read without a lock: the last ID, None when no task follows, and the
    opener of each that lacks it and has one."""
    rows = connection.execute(READ, (after, ROWS)).fetchall()
    return rows[-1][0] if rows else None, {task: opener for task, opener in rows if opener is not None}


def enter(connection: psycopg.Connection[Any], found: dict[UUID, UUID]) -> int:
    """Enter the openers `found` in the caller's transaction, after the audit lock (module docstring); how many were
    entered. `AuditHeld`, with nothing changed, while another transaction holds that lock."""
    try_audit_lock(connection)
    return connection.execute(ENTER, (list(found), list(found.values()))).rowcount


def run(context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
    """One pass of the job `costs.openers` over all tasks; how many openers were entered."""
    done, after, retries = 0, START, RETRIES
    while True:
        with transaction(context.pool) as connection:
            last, found = read(connection, after)
        if last is None:
            return done
        after = last
        while found:
            try:
                with transaction(context.pool) as connection:
                    done += enter(connection, found)
            except AuditHeld:
                if retries:
                    retries -= 1
                    sleep(RETRY_PAUSE_SECONDS)
                    continue
                LOG.info("metric %s", METRIC)
            sleep(PAUSE_SECONDS)
            break

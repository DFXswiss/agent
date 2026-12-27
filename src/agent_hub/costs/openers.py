"""The opener of the tasks stored without one (`hub.task.opener_id`, `agent_hub.costs.attribution` rule 2, ADR-1010
section 3).

The hub writes the opener with the task. The job `costs.openers` (`run`) enters it for every other task: those stored
before the migration `20261226141110_task_opener`, by the previous hub code or by a restore of an older export. One pass
goes over all tasks in the order of their IDs, `ROWS` per transaction (`step`). It takes no task that another
transaction holds, so a writer waits at most for one step, and such a task is entered by a later pass. Until then the
reader looks the event up, so every answer is right at any time.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.costs.attribution import first_meta
from agent_hub.db.pool import transaction

INTERVAL_SECONDS = 86_400.0
"""The time between two passes: nothing is left to enter after the first one but what the module docstring names."""
ROWS = 200
"""The tasks one step looks at."""
PAUSE_SECONDS = 0.05
"""The pause after a step that entered an opener: the job runs in the hub's process beside its requests (as
`costs.kept`). A step that finds nothing to enter only reads `ROWS` rows by their key and needs none."""
START = UUID(int=0)
STEP = (
    "WITH part AS MATERIALIZED (SELECT t.id FROM hub.task t WHERE t.id > %(after)s ORDER BY t.id LIMIT %(rows)s),"
    " open AS MATERIALIZED (SELECT t.id, t.wg_id FROM hub.task t WHERE t.id IN (SELECT p.id FROM part p)"
    " AND t.opener_id IS NULL AND t.request_operation_id IS NULL ORDER BY t.id FOR NO KEY UPDATE SKIP LOCKED),"
    f" named AS MATERIALIZED (SELECT o.id, {first_meta('o.id', 'o.wg_id')} AS opener_id FROM open o),"
    " entered AS (UPDATE hub.task t SET opener_id = n.opener_id FROM named n WHERE t.id = n.id"
    " AND n.opener_id IS NOT NULL RETURNING 1)"
    " SELECT (SELECT p.id FROM part p ORDER BY p.id DESC LIMIT 1), (SELECT count(*) FROM entered)"
)


def step(connection: psycopg.Connection[Any], after: UUID) -> tuple[UUID | None, int]:
    """Enter the openers of the `ROWS` tasks after the ID `after` in the caller's transaction: the last ID, None when no
    task follows, and how many were entered."""
    found = connection.execute(STEP, {"after": after, "rows": ROWS}).fetchone()
    return (None, 0) if found is None else (found[0], int(found[1]))


def run(context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
    """One pass of the job `costs.openers` over all tasks; how many openers were entered."""
    done, after = 0, START
    while True:
        with transaction(context.pool) as connection:
            last, entered = step(connection, after)
        done += entered
        if last is None:
            return done
        after = last
        if entered:
            sleep(PAUSE_SECONDS)

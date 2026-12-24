"""The repair after the handover of migration `20261223193552_topic_per_org` (ADR-906 section 1, "A topic's identity";
job `workflows.topic_repair`).

The migration repairs the rows it finds written across organizations (`hub.topic_org_repair()`) and replaces the
trigger functions and adds the guards that keep a topic's rows, a task's status and number and a board's map within
their organization. A transaction of the previous hub code that ran a replaced function, or wrote one of a topic's rows
by its ref alone, before the migration committed may commit after the snapshot of the migration's repair: what it wrote
is in no repair yet. Every statement that starts after the migration committed runs the new functions and guards, so
nothing written later needs one.

So the job waits for those transactions, without taking a lock: its first pass notes every transaction that holds a
lock on a table such a writer touches (`TABLES`; a writer that kept a status of another organization read
`hub.topic_workflow`, one that numbered a task from another organization's counter wrote `hub.topic_key_counter`) - so
every such writer still open, among others -, and once none of the noted transactions is running any more it runs the
repair once more and records it done in `hub.topic_org_handover`. Requests are neither locked nor refused meanwhile,
and a restart of the hub keeps the noted transactions. The job is integrity of stored data: it runs whatever the
feature switch says (ADR-906 section 12, invariant 10).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, cast

import psycopg

from agent_hub.db.pool import transaction

LOG = logging.getLogger("agent_hub.workflows")
Connection = psycopg.Connection[Any]

INTERVAL_SECONDS = 5.0
TABLES = ("hub.topic_workflow", "hub.topic_key_counter", "hub.task_key", "hub.board_column_status")
"""The tables a writer of the previous hub code that left a row across organizations held a lock on until its end."""
LOCKERS_SQL = (
    "SELECT COALESCE(array_agg(DISTINCT l.virtualtransaction ORDER BY l.virtualtransaction), '{}')"
    " FROM pg_catalog.pg_locks l WHERE l.locktype = 'relation' AND l.granted"
    " AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d WHERE d.datname = pg_catalog.current_database())"
    " AND l.relation = ANY(ARRAY(SELECT pg_catalog.to_regclass(n) FROM unnest(%s::text[]) AS n))"
    " AND l.pid IS DISTINCT FROM pg_catalog.pg_backend_pid()"
)
"""The transactions other than the job's own that hold a lock on one of `TABLES` now (fast-path locks included)."""
RUNNING_SQL = (
    "SELECT count(*) FROM pg_catalog.pg_locks l WHERE l.locktype = 'virtualxid'"
    " AND l.virtualtransaction = ANY(%s::text[])"
)
"""How many of the noted transactions still run: a running transaction holds the lock of its own virtual ID."""


def step(connection: Connection, now: datetime) -> int | None:
    """One pass in the caller's transaction (module docstring): None while a noted transaction still runs, else the
    rows the repair changed - 0 also once the repair is recorded."""
    found = connection.execute(
        "SELECT waiting, repaired_at FROM hub.topic_org_handover WHERE id = 1 FOR UPDATE"
    ).fetchone()
    if found is None or found[1] is not None:
        return 0
    waiting = cast(list[str] | None, found[0])
    if waiting is None:
        waiting = list(cast(tuple[list[str]], connection.execute(LOCKERS_SQL, (list(TABLES),)).fetchone())[0])
        connection.execute(
            "UPDATE hub.topic_org_handover SET waiting = %s::text[], noted_at = %s WHERE id = 1", (waiting, now)
        )
    if cast(tuple[int], connection.execute(RUNNING_SQL, (waiting,)).fetchone())[0]:
        return None
    repaired = int(cast(tuple[int], connection.execute("SELECT hub.topic_org_repair()").fetchone())[0])
    connection.execute(
        "UPDATE hub.topic_org_handover SET repaired_at = %s, repaired = %s WHERE id = 1", (now, repaired)
    )
    return repaired


def run(context: Any) -> int:
    """One pass of the job `workflows.topic_repair`; the rows repaired (logged with the end of the wait)."""
    with transaction(context.pool) as connection:
        repaired = step(connection, context.clock())
    if repaired:
        LOG.warning("workflows.topic_repair repaired=%d", repaired)
    return repaired or 0

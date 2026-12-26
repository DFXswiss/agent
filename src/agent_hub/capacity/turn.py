"""The one place where a judgement of a work start takes its lock (V23 of the hub call inventory, ADR-1191).

A judgement counts the devices' work and grants, so it needs the placement lock (`agent_hub.scheduler.occupancy.LOCK`),
as every placement does; that is the global audit lock today. The request only tries it (`taken`), the hub's worker waits
for it briefly (`within`, `agent_hub.capacity.later`). Both take it before any row and bound every later lock wait of
their transaction (`lock_timeout`), so no statement of a judgement lasts as long as another writer's transaction.

The judgement itself appends no audit row: its history is `hub.work_start_history`, and the only row of the request is
that of the write log (`agent_hub.http.writelog`), written after it. So it needs the audit lock for nothing but the count.
"""

from __future__ import annotations

from typing import Any, cast

import psycopg

from agent_hub.audit.chain import AuditHeld, brief_audit_lock
from agent_hub.scheduler import occupancy

Connection = psycopg.Connection[Any]

Missed = AuditHeld
"""`within` waited in vain: the caller rolls its transaction back and tries again."""
ROW_WAIT_MS = 50
"""The longest wait for any other lock in the transaction of `taken`: the hub's usual bound of a lock wait
(`agent_hub.autofix.store.LOCK_WAIT_MS`), so a request keeps its own bound of 100 ms."""
_TRY = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s), pg_catalog.set_config('lock_timeout', %s, true)"


def taken(db: Connection) -> bool:
    """The first statement of a judgement: take the lock without waiting, False when another transaction holds it, and
    bound every later lock wait to `ROW_WAIT_MS`. Inside a savepoint, whose rollback takes both back."""
    return cast(tuple[bool, str], db.execute(_TRY, (occupancy.LOCK, f"{ROW_WAIT_MS}ms")).fetchone())[0]


def within(db: Connection) -> None:
    """The first statements of the worker's transaction: take the lock, waiting in its queue for at most
    `audit.chain.BRIEF_WAIT_MS`, else raise `Missed`."""
    brief_audit_lock(db)

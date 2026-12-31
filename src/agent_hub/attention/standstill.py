"""The count of the standstills with open work, from the hub's own records (ADR-4783).

The job `attention.standstill` (`agent_hub.attention.jobs`) runs every minute, outside every request:

1. it derives, once, the open records written before `hub_next` existed (migration `20261231121500_task_standstill`),
   `BATCH` per transaction, and sends each changed one like any refresh;
2. it counts each task that is not closed, has open work and whose record has named no work for `STANDSTILL_AFTER`, once
   per standstill (`task_attention.standstill_since` keeps the `since` it counted): the audit row `task.standstill
   {reason, named, open, stood_s}` on the task, by the hub. `named` false says that the record's reason does not say why
   the task stands (`derive.UNNAMED_REASONS`); the target is that no such row is written. The rows with `named` true show
   that the count runs and how many standstills there are in all.

Open work (`_OPEN`, the first that holds): a pull request the task opened that is neither merged nor closed (`pull`), an
open to-do (`todo`), an open obligation of a merge (`merge`), or a prompt that came after the standstill began, was not
withdrawn and got no turn for `STANDSTILL_AFTER` (`prompt`).

The count waits only briefly for a lock (`brief_audit_lock`, the audit lock first as every writer of a record): held
longer, the pass ends and the next one counts.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import psycopg

from agent_hub.attention import store
from agent_hub.attention.derive import UNNAMED_REASONS
from agent_hub.audit.chain import AuditHeld, AuditRow, append_audits, brief_audit_lock
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.attention")
AUDIT = "task.standstill"
STANDSTILL_AFTER = timedelta(minutes=10)
BATCH = 20
_UNDERIVED = (
    "SELECT task_id FROM hub.task_attention WHERE hub_next IS NULL AND reason <> 'closed' ORDER BY task_id LIMIT %s"
)
_PROMPTED = (
    "EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id AND e.kind = 'prompt'"
    " AND e.received_at > a.since AND e.received_at <= %(before)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.prompt_withdrawal w WHERE w.event_id = e.id))"
)
_OWED = (
    "EXISTS (SELECT 1 FROM hub.merge_obligation m JOIN hub.merge_obligation_open q ON q.obligation_id = m.id"
    " WHERE m.task_id = t.id)"
)
_OPEN = (
    f"CASE WHEN {store.LINK_OPEN} THEN 'pull' WHEN t.open_todos > 0 THEN 'todo' WHEN {_OWED} THEN 'merge'"
    f" WHEN {_PROMPTED} THEN 'prompt' END"
)
_STANDING = (
    "SELECT a.task_id, a.org_id, a.wg_id, a.reason, a.since, k.open"
    " FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    f" CROSS JOIN LATERAL (SELECT {_OPEN} AS open) k"
    " WHERE a.category <> 'working' AND a.reason <> 'closed' AND a.since <= %(before)s"
    " AND a.standstill_since IS DISTINCT FROM a.since AND k.open IS NOT NULL ORDER BY a.since, a.task_id LIMIT %(limit)s"
)


def _derive_open(context: Any) -> None:
    """Step 1 of the module docstring."""
    while True:
        effects = Effects()
        with context.pool.connection() as connection, connection.transaction():
            found = [task_id for (task_id,) in connection.execute(_UNDERIVED, (BATCH,)).fetchall()]
            if found:
                store.refresh_all(connection, found, context.clock(), effects)
        effects.flush()
        if len(found) < BATCH:
            return


def _count(context: Any) -> int:
    """Count at most `BATCH` standstills (step 2); how many."""
    now = context.clock()
    params = {"before": now - STANDSTILL_AFTER, "limit": BATCH}
    with context.pool.connection() as connection:
        with connection.transaction():
            if connection.execute(_STANDING, params).fetchone() is None:
                return 0
        with connection.transaction():
            brief_audit_lock(connection)
            found = connection.execute(f"{_STANDING} FOR UPDATE OF a", params).fetchall()
            rows = [
                AuditRow(
                    at=now,
                    actor_kind="hub",
                    action=AUDIT,
                    result="ok",
                    org_id=org_id,
                    wg_id=wg_id,
                    task_id=task_id,
                    target_kind="task",
                    target_id=str(task_id),
                    detail={
                        "reason": reason,
                        "named": reason not in UNNAMED_REASONS,
                        "open": work,
                        "stood_s": int((now - since).total_seconds()),
                    },
                )
                for task_id, org_id, wg_id, reason, since, work in found
            ]
            append_audits(connection, rows)
            connection.execute(
                "UPDATE hub.task_attention SET standstill_since = since WHERE task_id = ANY(%b::uuid[])",
                ([row.task_id for row in rows],),
            )
    unnamed = sum(row.detail["named"] is False for row in rows)
    LOG.info("attention.standstill counted=%d unnamed=%d", len(rows), unnamed)
    return len(rows)


def count(context: Any) -> int:
    """The job (module docstring); how many standstills it counted."""
    _derive_open(context)
    total = 0
    try:
        while True:
            counted = _count(context)
            total += counted
            if counted < BATCH:
                return total
    except (AuditHeld, psycopg.errors.LockNotAvailable):
        return total  # another writer holds the lock: the next pass counts the rest

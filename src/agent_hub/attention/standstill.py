"""The count of the standstills with open work, from the hub's own records (ADR-4783).

The job `attention.standstill` (`agent_hub.attention.jobs`) runs every minute, outside every request:

1. it derives the open records without a next step of the hub (written before `hub_next` existed, migration
   `20261231121500_task_standstill`) and those whose next step contradicts their category (a hub of the release before
   wrote the record without it, during a rolling start), `BATCH` per transaction, and sends each changed one like any
   refresh;
2. it counts each task that is not closed, has open work and of which nothing has worked for `STANDSTILL_AFTER`, once
   per standstill (`task_attention.standstill_since` keeps the `since` it counted): the audit row `task.standstill
   {reason, named, open, stood_s}` on the task, by the hub. `named` false says that the record's reason does not say why
   the task stands (`derive.UNNAMED_REASONS`); the target is that no such row is written. The rows with `named` true
   show that the count runs and how many standstills there are in all.

A task stands still while its next step (`hub_next`) is not `works`: a task that waits for a place, for GitHub's quota
or for a continuation is counted too, and named. An open question or step whose task works meanwhile is no standstill.

Open work (`_OPEN`, the first that holds): a pull request the task opened that is neither merged nor closed (`pull`; not
of a record that says `idle`, which the hub derives only once it knows every one of them as merged or closed), an open
to-do (`todo`), an open obligation of a merge (`merge`), or the newest prompt that was not withdrawn, is
`STANDSTILL_AFTER` old and was followed by no turn that could have taken it (`prompt`; as `agent_hub.sessions.prompts`
counts the turns, so one the agent's program refused counts as open).

The search holds no lock. What it found is read again under the audit lock, the first lock of every writer of a record,
by the tasks' keys alone. Both steps wait only briefly for that lock (`brief_audit_lock`, ADR-4716 section 7): held
longer, the step ends and the next pass does the rest.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import psycopg

from agent_hub.attention import store
from agent_hub.attention.derive import IDLE, UNNAMED_REASONS
from agent_hub.audit.chain import AuditHeld, AuditRow, append_audits, brief_audit_lock
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import STEP_SKEW, UNCOUNTED_TURNS

LOG = logging.getLogger("agent_hub.attention")
AUDIT = "task.standstill"
STANDSTILL_AFTER = timedelta(minutes=10)
BATCH = 20
_UNDERIVED = (
    "SELECT task_id FROM hub.task_attention WHERE reason <> 'closed' AND (hub_next IS NULL"
    " OR (hub_next = 'works' AND category <> 'working')"
    " OR (hub_next <> 'works' AND category = 'working' AND reason IN ('working', 'operation', 'subagents'))"
    " OR (hub_next NOT IN ('person', 'continues') AND category = 'needs_decision'))"
    " ORDER BY task_id LIMIT %s"
)
_PROMPTED = (
    "EXISTS (SELECT 1 FROM (SELECT max(e.received_at) AS at FROM hub.event e WHERE e.task_id = t.id"
    " AND e.scope_id = t.wg_id AND e.kind = 'prompt'"
    " AND NOT EXISTS (SELECT 1 FROM hub.prompt_withdrawal w WHERE w.event_id = e.id AND w.withdrawn_at IS NOT NULL)) p"
    " WHERE p.at <= %(before)s AND NOT EXISTS (SELECT 1 FROM hub.session s JOIN hub.session_transition x"
    " ON x.session_id = s.id AND x.state = 'working' AND x.received_at >= p.at - %(skew)s"
    " AND NOT COALESCE(x.reason = ANY(%(uncounted)s), false) WHERE s.task_id = t.id AND s.depth = 0))"
)
_OWED = (
    "EXISTS (SELECT 1 FROM hub.merge_obligation m JOIN hub.merge_obligation_open q ON q.obligation_id = m.id"
    " WHERE m.task_id = t.id)"
)
_OPEN = (
    f"CASE WHEN a.reason <> '{IDLE}' AND {store.LINK_OPEN} THEN 'pull' WHEN t.open_todos > 0 THEN 'todo'"
    f" WHEN {_OWED} THEN 'merge' WHEN {_PROMPTED} THEN 'prompt' END"
)
_STANDING = (
    "SELECT a.task_id, a.org_id, a.wg_id, a.reason, a.since, k.open"
    " FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    f" CROSS JOIN LATERAL (SELECT {_OPEN} AS open) k"
    " WHERE a.hub_next <> 'works' AND NOT (a.category = 'needs_decision' AND t.state = 'working')"
    " AND a.reason <> 'closed' AND a.since <= %(before)s AND a.standstill_since IS DISTINCT FROM a.since"
    " AND k.open IS NOT NULL"
)
_FOUND = f"{_STANDING} ORDER BY a.since, a.task_id LIMIT %(limit)s"
_CONFIRMED = f"{_STANDING} AND a.task_id = ANY(%(tasks)s::uuid[]) ORDER BY a.task_id FOR UPDATE OF a"


def _derive_open(context: Any) -> None:
    """Step 1 of the module docstring; the next pass derives what is left while another writer holds the lock."""
    while True:
        effects = Effects()
        try:
            with context.pool.connection() as connection, connection.transaction():
                found = [task_id for (task_id,) in connection.execute(_UNDERIVED, (BATCH,)).fetchall()]
                if not found:
                    return
                brief_audit_lock(connection)
                changed = store.refresh_all(connection, found, context.clock(), effects)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            return
        effects.flush()
        if len(found) < BATCH or not changed:
            return


def _count(context: Any) -> tuple[int, int]:
    """Count at most `BATCH` standstills (step 2); how many the search found, and how many were counted."""
    now = context.clock()
    params = {
        "before": now - STANDSTILL_AFTER,
        "limit": BATCH,
        "skew": STEP_SKEW,
        "uncounted": list(UNCOUNTED_TURNS),
    }
    with context.pool.connection() as connection:
        with connection.transaction():
            tasks = [row[0] for row in connection.execute(_FOUND, params).fetchall()]
        if not tasks:
            return 0, 0
        with connection.transaction():
            brief_audit_lock(connection)
            found = connection.execute(_CONFIRMED, {**params, "tasks": tasks}).fetchall()
            if not found:  # each of them went on since the search
                return len(tasks), 0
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
    return len(tasks), len(rows)


def count(context: Any) -> int:
    """The job (module docstring); how many standstills it counted."""
    _derive_open(context)
    total = 0
    try:
        while True:
            found, counted = _count(context)
            total += counted
            if found < BATCH or counted == 0:
                return total
    except (AuditHeld, psycopg.errors.LockNotAvailable):
        return total  # another writer holds the lock: the next pass counts the rest

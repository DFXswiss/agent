"""The count of the standstills with open work, from the hub's own records (ADR-4783).

The job `attention.standstill` (`agent_hub.attention.jobs`) runs every minute, outside every request:

1. it derives the open records without a next step of the hub (written before `hub_next` existed, migration
   `20261231121500_task_standstill`) and those whose next step contradicts their category (`_UNDERIVED`; a hub of the
   release before wrote the record without it, during a rolling start), `BATCH` per transaction, and sends each changed
   one like any refresh;
2. it counts each task that is not closed, has open work and of which nothing has worked for `STANDSTILL_AFTER`, once
   per cause (`task_attention.standstill_since` keeps the `cause_since` it counted): the audit row `task.standstill
   {reason, named, open, stood_s}` on the task, by the hub. `named` false says that the record's reason does not say why
   the task stands (`derive.UNNAMED_REASONS`); the target is that no such row is written. The rows with `named` true
   show that the count runs and how many standstills there are in all. `stood_s` is the age of the whole standstill.

A task stands still while nothing of it works, whatever its record says (`stands_since`): one that waits for a place,
for a test machine, for GitHub's quota or for a continuation is counted too, and named; one that asks a person while a
turn or a subagent of it works is not. `cause_since` begins again when the reason starts or stops to say why the task
stands, never when one named reason follows another: a standstill is counted once as named and once as unnamed at most
per such change, and an unnamed one only when it lasted `STANDSTILL_AFTER` itself.

Open work (`_OPEN`, the first that holds), each `STANDSTILL_AFTER` old itself: a pull request the task opened that is
neither merged nor closed nor read as such (`pull`; not of a record that says `idle`, which the hub derives only once it
knows every one of them as ended), an open to-do (`todo`), an open obligation of a merge (`merge`), or a prompt that was
not withdrawn and that no turn took (`prompt`, `agent_hub.sessions.prompts.untaken_sql`; a prompt the agent's program
refused is consumed there and waits no more).

The search holds no lock and reads the standing records by a partial index (`task_attention_standing`). What it found is
read again under the audit lock, the first lock of every writer of a record, by the tasks' keys alone. Both steps wait
only briefly for that lock (`brief_audit_lock`, ADR-4716 section 7): held longer, the step ends and the next pass does
the rest.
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
from agent_hub.sessions.prompts import untaken_sql

LOG = logging.getLogger("agent_hub.attention")
AUDIT = "task.standstill"
STANDSTILL_AFTER = timedelta(minutes=10)
BATCH = 20
LINKS = 50
"""How many of a task's oldest open pull requests one look reads."""
_UNDERIVED = (
    "SELECT task_id FROM hub.task_attention WHERE reason <> 'closed' AND (hub_next IS NULL"
    " OR (category = 'working' AND hub_next NOT IN ('works', 'continues', 'unknown'))"
    " OR (category = 'needs_decision' AND hub_next NOT IN ('person', 'continues', 'unknown'))"
    " OR (category = 'blocked' AND hub_next NOT IN ('person', 'continues', 'unknown'))"
    " OR (category = 'done' AND hub_next = 'works'))"
    " ORDER BY task_id LIMIT %s"
)
"""The open records without a next step, or with one their category never has (`derive.hub_next`)."""
_PULLED = (
    "(SELECT true FROM (SELECT l.wg_id, l.epoch, l.tag FROM hub.pr_link l WHERE l.task_id = t.id"
    " AND l.session_id IS NOT NULL AND l.outcome IS NULL AND l.created_at <= %(before)s"
    f" ORDER BY l.created_at LIMIT {LINKS}) l WHERE NOT EXISTS (SELECT 1 FROM hub.pr_link_watch w"
    " WHERE w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag AND w.state IN ('merged', 'closed')) LIMIT 1)"
)
_TODO = (
    "(SELECT true FROM hub.task_todo_item i WHERE i.task_id = t.id AND i.state = 'open' AND i.created_at <= %(before)s"
    " ORDER BY i.position LIMIT 1)"
)
_OWED = (
    "EXISTS (SELECT 1 FROM hub.merge_obligation m JOIN hub.merge_obligation_open q ON q.obligation_id = m.id"
    " WHERE m.task_id = t.id AND m.opened_at <= %(before)s)"
)
_OPEN = (
    f"CASE WHEN a.reason <> '{IDLE}' AND {_PULLED} THEN 'pull' WHEN t.open_todos > 0 AND {_TODO} THEN 'todo'"
    f" WHEN {_OWED} THEN 'merge' WHEN {untaken_sql('%(before)s')} THEN 'prompt' END"
)
_STANDING = (
    "SELECT a.task_id, a.org_id, a.wg_id, a.reason, a.stands_since, k.open"
    " FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    f" CROSS JOIN LATERAL (SELECT {_OPEN} AS open) k"
    " WHERE a.cause_since IS NOT NULL AND a.reason <> 'closed' AND a.cause_since <= %(before)s"
    " AND a.standstill_since IS DISTINCT FROM a.cause_since AND k.open IS NOT NULL"
)
_FOUND = f"{_STANDING} ORDER BY a.cause_since, a.task_id LIMIT %(limit)s"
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
    params = {"before": now - STANDSTILL_AFTER, "limit": BATCH}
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
                        "stood_s": int((now - stands_since).total_seconds()),
                    },
                )
                for task_id, org_id, wg_id, reason, stands_since, work in found
            ]
            append_audits(connection, rows)
            connection.execute(
                "UPDATE hub.task_attention SET standstill_since = cause_since WHERE task_id = ANY(%b::uuid[])",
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

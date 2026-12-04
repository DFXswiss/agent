"""A warning to the task owner when a task gets expensive (03-api.md section 4.11b; the notification `task.cost` of
`agent_hub.notifications.rules`).

- **Thresholds** per organization (`hub.org_cost_warning`, migration `0079_task_cost_warning`): `usd_micro`, the
  task's USD equivalent (ADR-477 section 7: the tokens' comparison value plus the reservations at market prices,
  `consumption.read.task_totals`), and `requests`, the model requests of all its sessions. NULL or no row: the
  platform's defaults `DEFAULT_USD_MICRO` (150 USD) and `DEFAULT_REQUESTS` (2,000). `limits` reads them, `set_limits`
  stores an admin's choice (`PUT /v1/orgs/{org}/cost-warning`).
- **Check** (`check`, job `consumption.cost_warning` every `INTERVAL_SECONDS` in every hub process, one at a time under
  an advisory lock): every task whose figures can have grown since the last passes (`CANDIDATES`) - its usage counters
  changed in the last `WINDOW_SECONDS` (two intervals); it has a session that has not ended or ended in the last
  `ENDED_SECONDS` (the reservations of its VMs and dedicated Macs and its egress grow without a model request while a
  session holds them, and the day covers a hub that did not run for that long); or it is open and its organization
  changed the thresholds in the last `WINDOW_SECONDS` (a lowered threshold reaches tasks that no longer grow). For each
  measure at or above its threshold the owner gets `task.cost` once per task, measure and threshold
  (`rules.cost_rule`; a raised threshold warns again when it is reached). It only informs: nothing is paused, stopped
  or refused.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption.read import task_totals
from agent_hub.db.pool import transaction
from agent_hub.notifications import rules

Connection = psycopg.Connection[Any]
DEFAULT_USD_MICRO = 150_000_000
DEFAULT_REQUESTS = 2_000
INTERVAL_SECONDS = 300.0
WINDOW_SECONDS = 2 * INTERVAL_SECONDS
ENDED_SECONDS = 86_400.0
LOCK = "consumption.cost_warning"
CANDIDATES = (
    "SELECT t.id, t.org_id FROM hub.task t WHERE t.id IN ("
    "SELECT s.task_id FROM hub.usage_counter u JOIN hub.session s ON s.id = u.session_id"
    " WHERE u.updated_at > %(changed)s"
    " UNION SELECT s.task_id FROM hub.session s WHERE s.ended_at IS NULL OR s.ended_at > %(ended)s"
    " UNION SELECT o.id FROM hub.task o JOIN hub.org_cost_warning w ON w.org_id = o.org_id"
    " WHERE o.state <> 'closed' AND w.updated_at > %(changed)s) ORDER BY t.id"
)
"""The tasks whose figures can have grown since the last passes (module docstring, "Check")."""


@dataclass(frozen=True)
class Limits:
    """The thresholds in force for an organization and whether each is the default."""

    usd_micro: int
    requests: int
    usd_micro_default: bool
    requests_default: bool

    def json(self) -> dict[str, Any]:
        return {
            "usd_micro": self.usd_micro,
            "requests": self.requests,
            "usd_micro_default": self.usd_micro_default,
            "requests_default": self.requests_default,
        }


def limits(connection: Connection, org_id: UUID | str) -> Limits:
    """The thresholds of the organization (module docstring)."""
    found = connection.execute(
        "SELECT usd_micro, requests FROM hub.org_cost_warning WHERE org_id = %s", (org_id,)
    ).fetchone()
    usd, requests = (None, None) if found is None else (found[0], found[1])
    return Limits(
        DEFAULT_USD_MICRO if usd is None else int(usd),
        DEFAULT_REQUESTS if requests is None else int(requests),
        usd is None,
        requests is None,
    )


def set_limits(
    connection: Connection, org_id: UUID, *, usd_micro: int | None, requests: int | None, user: UUID, now: datetime
) -> bool:
    """Store the organization's thresholds (None: the default); whether anything changed. Back to both defaults keeps
    the row with its time, so the job sees the change (`CANDIDATES`: a lower default reaches tasks that no longer
    grow)."""
    before = connection.execute(
        "SELECT usd_micro, requests FROM hub.org_cost_warning WHERE org_id = %s FOR UPDATE", (org_id,)
    ).fetchone()
    if (before is None and usd_micro is None and requests is None) or (
        before is not None and (before[0], before[1]) == (usd_micro, requests)
    ):
        return False
    connection.execute(
        "INSERT INTO hub.org_cost_warning (org_id, usd_micro, requests, updated_at, updated_by)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (org_id) DO UPDATE SET usd_micro = EXCLUDED.usd_micro,"
        " requests = EXCLUDED.requests, updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by",
        (org_id, usd_micro, requests, now, user),
    )
    return True


def warn(connection: Connection, task_id: UUID, org_id: UUID, now: datetime) -> list[rules.Notification]:
    """`task.cost` for each measure of the task at or above its threshold (module docstring)."""
    found = limits(connection, org_id)
    usd_micro, requests = task_totals(connection, task_id)
    written: list[rules.Notification] = []
    if usd_micro >= found.usd_micro:
        written += rules.cost_rule(connection, task_id, f"usd:{found.usd_micro}", now)
    if requests >= found.requests:
        written += rules.cost_rule(connection, task_id, f"requests:{found.requests}", now)
    return written


def check(context: Any) -> int:
    """One pass of the job (module docstring); the number of notifications written."""
    with transaction(context.pool) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (LOCK,))
        now = context.clock()
        tasks = connection.execute(
            CANDIDATES,
            {
                "changed": now - timedelta(seconds=WINDOW_SECONDS),
                "ended": now - timedelta(seconds=ENDED_SECONDS),
            },
        ).fetchall()
        written = [row for task_id, org_id in tasks for row in warn(connection, task_id, org_id, now)]
    rules.publish_rows(written)
    return len(written)

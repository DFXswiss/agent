"""Sprint health (ADR-906 section 4; work package WM-07): a figure set the hub computes over the current tasks of a
sprint that the reader reads, in the unit of the sprint's board. Its one place is the board of the sprint
(`summary.sprint` of the board view, `agent_hub.boards.view`); `GET /v1/orgs/{org}/sprints/{sprint}/health` answers it
alone (`agent_hub.workplan.view`).

- `estimate {total, todo, inProgress, completed}`: the estimate of the tasks in the board's unit
  (`agent_hub.workplan.store.UNIT_SQL`), in all and per category;
- `tasks {total, todo, inProgress, completed}`: their number, in all and per category;
- `days {total, elapsed, remaining}`: the sprint's days, its first and its last day counted, and how many of them have
  begun on the reader's day (the time zone of the request, UTC without one; invariant 15) and how many are left; null
  for a sprint without days.

Every figure counts only tasks of the workgroups the reader reads (invariant 2).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.tasks.fields import STATUSES
from agent_hub.workplan import store

Connection = psycopg.Connection[Any]


def days_of(sprint: store.Sprint, today: date) -> dict[str, int] | None:
    """`{total, elapsed, remaining}` days of a sprint on `today` (module docstring), None without days."""
    if sprint.start_date is None or sprint.end_date is None:
        return None
    total = (sprint.end_date - sprint.start_date).days + 1
    elapsed = min(total, max(0, (today - sprint.start_date).days + 1))
    return {"total": total, "elapsed": elapsed, "remaining": total - elapsed}


def health_of(
    connection: Connection, sprint: store.Sprint, unit: str, readable: Sequence[UUID], today: date
) -> dict[str, Any]:
    """The health of a sprint for a reader of the workgroups `readable` (module docstring)."""
    found = connection.execute(
        f"SELECT t.status, count(*), {store.UNIT_SQL[unit]} FROM hub.task t WHERE t.sprint_id = %s"
        " AND t.wg_id = ANY(%s::uuid[]) GROUP BY t.status",
        (sprint.id, list(readable)),
    ).fetchall()
    counts = dict.fromkeys(STATUSES, 0)
    estimates = dict.fromkeys(STATUSES, 0)
    for status, count, estimate in found:
        counts[status], estimates[status] = int(count), int(estimate)
    return {
        "sprint_id": str(sprint.id),
        "state": sprint.state,
        "unit": unit,
        "estimate": {"total": sum(estimates.values()), **estimates},
        "tasks": {"total": sum(counts.values()), **counts},
        "days": days_of(sprint, today),
    }

"""The query fields of the time area (ADR-906 sections 6 and 9; work package WM-16b), entries of the extension point
`<area>/query_fields.py` (`agent_hub.tasks.query`). Every value is a whole number of seconds - units are
presentation: a client turns `2h` into 7200 before it sends a tree.

- `original_estimate` (alias `originalestimate`) - the task's original estimate, `task.estimate_seconds`; empty without
  one. The list is ordered by it. The rows carry it (`time.original`).
- `remaining_estimate` (alias `remainingestimate`) - the task's remaining estimate, `task.remaining_seconds`; empty
  without one. The list is ordered by it. The rows carry it (`time.remaining`).
- `time_spent` (alias `timespent`) - the time spent on the task, the sum of its live work logs (0 without any; never
  empty), derived when it is asked and stored nowhere, so the list is not ordered by it. The rows carry it
  (`time.spent`).
"""

from __future__ import annotations

from agent_hub.tasks.query import NUMBER, QueryField

SPENT_SOURCE = (
    "ws",
    "SELECT sum(l.seconds) AS spent FROM hub.work_log l WHERE l.task_id = t.id AND l.voided_at IS NULL",
)
"""The derived source of `time_spent`: the sum of the task's live logs (`QueryField.derived`)."""

FIELDS = {
    "original_estimate": QueryField(
        NUMBER,
        "t.estimate_seconds",
        nullable=True,
        row="time.original",
        order=True,
        aliases=("originalestimate",),
    ),
    "remaining_estimate": QueryField(
        NUMBER,
        "t.remaining_seconds",
        nullable=True,
        row="time.remaining",
        order=True,
        aliases=("remainingestimate",),
    ),
    "time_spent": QueryField(
        NUMBER, "COALESCE(ws.spent, 0)", row="time.spent", derived=SPENT_SOURCE, aliases=("timespent",)
    ),
}

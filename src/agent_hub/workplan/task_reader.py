"""The per-reader part of the sprints area (ADR-906 sections 4 and 11; work package WM-07): `points_children` and
`points_total` of the `task_reader` object (`agent_hub.tasks.reader`).

- `points_children`: the sum of the story points of a task's direct children that hold points, null when none does -
  over the children the progress `children` of WM-03 counts.
- `points_total`: the task's own points plus those of its children (null when neither has any), so no client adds them
  up (invariant 7).

A tree lives in one workgroup (invariant 3), so whoever reads a task reads all its children and the figures are the
same for every such reader; they stand in the per-reader object because they are counted at read time over other rows
(ADR-906 section 13). Every task of an answer has both; one statement counts the whole page.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub.tasks.reader import Connection


SUMS = (
    "SELECT t.id, t.points, s.points FROM hub.task t LEFT JOIN (SELECT c.parent_id, c.wg_id, sum(c.points) AS points"
    " FROM hub.task c WHERE c.parent_id = ANY(%s::uuid[]) GROUP BY c.parent_id, c.wg_id) s"
    " ON s.parent_id = t.id AND s.wg_id = t.wg_id WHERE t.id = ANY(%s::uuid[])"
)
"""The own points of each task and the sum of its children's. The children are read once for the whole page, by their
parent alone (the index `task_parent`), and grouped; their workgroup is compared after the grouping. A sub-select per
task that names the workgroup beside the parent let the planner read the workgroup's whole index for every task of the
page (at 100,000 tasks of one workgroup 125 ms for 200 tasks, this statement 1.2 ms; rule E-87)."""


def _sums(connection: Connection, tasks: Sequence[UUID]) -> dict[UUID, tuple[int | None, int | None]]:
    """`(own, children)` points of each task."""
    found: dict[UUID, tuple[int | None, int | None]] = {}
    asked = list(tasks)
    for task, own, children in connection.execute(SUMS, (asked, asked)).fetchall():
        found[task] = (own, None if children is None else int(children))
    return found


def children_points(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> Mapping[UUID, Any]:
    """`points_children` of each task of one answer (module docstring)."""
    return {task: children for task, (_own, children) in _sums(connection, tasks).items()}


def total_points(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> Mapping[UUID, Any]:
    """`points_total` of each task of one answer (module docstring)."""
    return {
        task: None if own is None and children is None else (own or 0) + (children or 0)
        for task, (own, children) in _sums(connection, tasks).items()
    }


FIELDS = {"points_children": children_points, "points_total": total_points}

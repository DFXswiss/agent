"""The per-reader part of the issue types area (ADR-906 sections 2 and 11; work package WM-03): `children` of the
`task_reader` object (`agent_hub.tasks.reader`).

`children {total, todo, inProgress, completed}` is the progress of a task's children, counted by the hub over the
children the caller reads. A tree lives in one workgroup (invariant 3), so whoever reads a task reads all its
children and the figure is the same for every such reader; it stands in the per-reader object because it is a figure
counted at read time over other rows (ADR-906 section 13, "the per-reader object"), and a change of a child would
otherwise have to send its parent's frame. Every task of an answer has it, with zeros for a task without children;
one statement counts the whole page. The children themselves are the task list with the query `parent = <task>`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub.tasks.fields import STATUSES
from agent_hub.tasks.reader import Connection


def children(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> Mapping[UUID, Any]:
    """`children` of each task of one answer (module docstring)."""
    found: dict[UUID, dict[str, int]] = {task: {"total": 0, **dict.fromkeys(STATUSES, 0)} for task in tasks}
    for parent, status, count in connection.execute(
        "SELECT parent_id, status, count(*) FROM hub.task WHERE parent_id = ANY(%s::uuid[]) GROUP BY parent_id, status",
        (list(tasks),),
    ).fetchall():
        found[parent][status] += count
        found[parent]["total"] += count
    return found


FIELDS = {"children": children}

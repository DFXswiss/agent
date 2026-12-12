"""The transition condition over the hierarchy (ADR-906 sections 1 and 2; work package WM-03), an entry of the
condition catalog (`agent_hub.workflows.conditions`).

- `children_done`: every child of the task is completed; a task without children meets it. Nothing of the request can
  satisfy it, so it names no field. A tree lives in one workgroup (invariant 3), so the condition judges exactly the
  children every writer of the task reads, and its refusal tells nothing of a task the writer cannot read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.sessions.taskstate import TaskRow
from agent_hub.workflows.conditions import Condition, Connection

CHILDREN_DONE = "children_done"


def _children_done(connection: Connection, task: TaskRow, after: Mapping[str, Any]) -> bool:
    open_child = connection.execute(
        "SELECT 1 FROM hub.task WHERE parent_id = %s AND status <> 'completed' LIMIT 1", (task.id,)
    ).fetchone()
    return open_child is None


CONDITIONS = {CHILDREN_DONE: Condition(holds=_children_done)}

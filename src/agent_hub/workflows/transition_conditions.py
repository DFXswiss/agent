"""The transition conditions over the data of the base and of this package (ADR-906 section 1; work package WM-02):
the first entries of the condition catalog (`agent_hub.workflows.conditions`).

- `assignee_required`: the task has a person (`assignee_id`).
- `resolution_required`: the move names a resolution of the organization (`resolution_id`); the built-in resolution,
  which a completed task has without one, does not meet it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.sessions.taskstate import TaskRow
from agent_hub.workflows.conditions import Condition, Connection

ASSIGNEE_REQUIRED = "assignee_required"
RESOLUTION_REQUIRED = "resolution_required"


def _assignee(connection: Connection, task: TaskRow, after: Mapping[str, Any]) -> bool:
    return after.get("assignee_id") is not None


def _resolution(connection: Connection, task: TaskRow, after: Mapping[str, Any]) -> bool:
    return after.get("resolution_id") is not None


CONDITIONS = {
    ASSIGNEE_REQUIRED: Condition(holds=_assignee, field="assignee_id"),
    RESOLUTION_REQUIRED: Condition(holds=_resolution, field="resolution_id"),
}

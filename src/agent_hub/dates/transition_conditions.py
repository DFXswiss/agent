"""The transition condition over the dates (ADR-906 sections 1 and 5; work package WM-09), an entry of the condition
catalog (`agent_hub.workflows.conditions`).

- `due_date_required`: the task has a due date once the request is applied (`due_date`, which the same request can
  set). The hub judges a transition's conditions only while the feature `work_management` is on
  (`agent_hub.tasks.fields.update`, `agent_hub.workflows.status.settle`), which is also when `due_date` is a field of
  the request: while it is off nobody could set the date, and the condition is not judged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.dates.task_fields import DUE
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.workflows.conditions import Condition, Connection

DUE_DATE_REQUIRED = "due_date_required"


def _due(connection: Connection, task: TaskRow, after: Mapping[str, Any]) -> bool:
    return after.get(DUE) is not None


CONDITIONS = {DUE_DATE_REQUIRED: Condition(holds=_due, field=DUE)}

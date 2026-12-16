"""The transition condition over the story points (ADR-906 sections 1 and 4; work package WM-07), an entry of the
condition catalog (`agent_hub.workflows.conditions`).

- `points_required`: the task has story points (`points`), given before or with the move. The field `points` of the
  same request can satisfy it. While the feature `work_management` is off no transition is judged (ADR-906 section 11)
  and the field is refused like every field of the feature.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.sessions.taskstate import TaskRow
from agent_hub.workflows.conditions import Condition, Connection

POINTS_REQUIRED = "points_required"


def _points(connection: Connection, task: TaskRow, after: Mapping[str, Any]) -> bool:
    return after.get("points") is not None


CONDITIONS = {POINTS_REQUIRED: Condition(holds=_points, field="points")}

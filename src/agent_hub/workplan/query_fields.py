"""The query fields and the list functions of the sprints area (ADR-906 sections 4 and 6; work package WM-07),
entries of the extension point `<area>/query_fields.py` (`agent_hub.tasks.query`).

- `sprint` - the sprint a task is in, `task.sprint_id`; empty for a task in no sprint (the backlog). Counted per value.
  The rows carry it (`sprint_id`).
- `points` (alias `storypoints`) - the story points of a task, `task.points`, a whole number; empty without points.
  The list is ordered by it. The rows carry it (`points`).
- `openSprints()`, `futureSprints()`, `closedSprints()` - the list functions of the sprints of the reader's
  organizations that are planned or active, planned, and closed (`sprint IN openSprints()`); an archived sprint is in
  none of them. They answer sprints, never tasks, of the organizations of the workgroups the reader reads; the rows
  do not carry them, so only the hub evaluates them.
"""

from __future__ import annotations

from typing import Any

from agent_hub.tasks.query import ID, NUMBER, QueryField, QueryFunction, Reader

FIELDS = {
    "sprint": QueryField(ID, "t.sprint_id", nullable=True, row="sprint_id", group=True),
    "points": QueryField(NUMBER, "t.points", nullable=True, row="points", order=True, aliases=("storypoints",)),
}


def _sprints(states: tuple[str, ...]) -> Any:
    def members(reader: Reader, args: tuple[Any, ...]) -> tuple[str, list[Any]]:
        del args
        sql = (
            "SELECT s.id FROM hub.sprint s WHERE s.state = ANY(%s) AND s.archived_at IS NULL"
            " AND s.org_id IN (SELECT w.org_id FROM hub.wg w WHERE w.id = ANY(%s))"
        )
        return sql, [list(states), reader.readable()]

    return members


FUNCTIONS = {
    "openSprints": QueryFunction(ID, members=_sprints(("planned", "active"))),
    "futureSprints": QueryFunction(ID, members=_sprints(("planned",))),
    "closedSprints": QueryFunction(ID, members=_sprints(("closed",))),
}

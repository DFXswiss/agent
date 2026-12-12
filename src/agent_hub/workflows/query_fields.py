"""The query fields of the workflows area (ADR-906 sections 1 and 6; work package WM-02): the three task columns this
package adds, entries of the extension point `<area>/query_fields.py` (`agent_hub.tasks.query`).

- `workflow_status` - the task's own status, `task.status_id`: a status of the workflow of its topic that is not the
  default status of its category. Its stored form is the one the row answers: empty (null) while the task stands in
  the default status of its category, in an own workflow and in the built-in default workflow alike (ADR-906 section
  1, "The one stored form of a default status"). A default status is therefore asked by its category and the empty
  own status (`status = todo AND workflow_status IS EMPTY`); the clients resolve the name of a status that is no
  default status to its ID through the sealed `workflow.profile` events and never the name of a default status.
- `resolution` - the task's resolution, `task.resolution_id`: empty on a task that is not completed and on a
  completed task with the built-in resolution, which has no row; the clients resolve a name through the sealed
  `resolution.profile` events.
- `status_changed` - the time of the task's last status change, `task.status_at`; the list is ordered by it.

The rows carry all three (`status_id`, `resolution_id`, `status_at` of `task_row`), which the hub answers while it
serves the feature `work_management`; the query itself is a parameter of the feature (section 11), so no request of
a hub with the feature off names these fields. The package adds no function.
"""

from __future__ import annotations

from agent_hub.tasks.query import ID, TIME, QueryField

FIELDS = {
    "workflow_status": QueryField(ID, "t.status_id", nullable=True, row="status_id", group=True),
    "resolution": QueryField(ID, "t.resolution_id", nullable=True, row="resolution_id", group=True),
    "status_changed": QueryField(TIME, "t.status_at", row="status_at", order=True),
}

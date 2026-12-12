"""The task fields of the workflows area (ADR-906 section 1; work package WM-02): `status_id` and `resolution_id` of
`PUT /v1/tasks/{task}/fields`, entries of the task field extension point (`agent_hub.tasks.fields`).

Both belong to the feature `work_management` and are written after the status change of their request
(`after_status`): the trigger of the task's row judges them against the category the row has. What they mean and how
a status change is checked is `agent_hub.workflows.status`, which settles them before they are stored; `status_id`
is checked there against the workflow of the task's topic. A change of either tells the task's watchers (`notifies`,
ADR-906 section 9): `status_id` holds a status and names `task.status` (`notify_kind`) - also for a change within one
category, where the category `status` stays -, `resolution_id` tells `task.changed`. One request tells a watcher once
(`agent_hub.watchers.changes`). The moves of a status that goes are no change of this route
(`agent_hub.workflows.store`) and tell no watcher.
"""

from __future__ import annotations

from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.tasks.fields import Connection, TaskField, optional_id
from agent_hub.watchers.notification_kinds import TASK_STATUS


def _resolution(connection: Connection, task: TaskRow, resolution: UUID | None, pointer: str) -> None:
    """None, or a resolution of the task's organization that is live or that the task holds already (an archived
    resolution stays on its tasks and is offered no more)."""
    if resolution is None:
        return
    found = connection.execute(
        "SELECT 1 FROM hub.resolution r WHERE r.id = %s AND r.org_id = %s AND (r.archived_at IS NULL"
        " OR EXISTS (SELECT 1 FROM hub.task t WHERE t.id = %s AND t.resolution_id = r.id))",
        (resolution, task.org_id, task.id),
    ).fetchone()
    if found is None:
        raise HubError("request_invalid", detail={"pointers": [pointer]})


FIELDS = {
    "status_id": TaskField(
        parse=optional_id, feature=WORK_MANAGEMENT, after_status=True, notifies=True, notify_kind=TASK_STATUS
    ),
    "resolution_id": TaskField(
        parse=optional_id, check=_resolution, feature=WORK_MANAGEMENT, after_status=True, notifies=True
    ),
}

"""The ticket fields of the tasks area (E-41, ADR-107): status, urgency, person and topic, as the first entries of the
task field extension point (`agent_hub.tasks.fields`, `<area>/task_fields.py:FIELDS`; ADR-906, work package WM-01).

Each is always taken (no feature) and behaves as before the extension point. A change of each of them tells the task's
watchers (`notifies`, ADR-906 section 9, work package WM-16a): the status with the kind `task.status`, the others with
`task.changed`; a new assignee is told `task.assigned` (`agent_hub.watchers.changes`). Nobody is told while the
feature `work_management` is off.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.sessions.taskstate import TaskRow
from agent_hub.tasks.fields import (
    STATUSES,
    URGENCIES,
    Connection,
    TaskField,
    check_assignee,
    check_code,
    check_topic,
    optional_id,
)
from agent_hub.watchers.notification_kinds import TASK_STATUS


def _status(value: Any, pointer: str) -> str:
    return check_code(value, STATUSES, pointer)


def _urgency(value: Any, pointer: str) -> str:
    return check_code(value, URGENCIES, pointer)


def _assignee(connection: Connection, task: TaskRow, user: UUID | None, pointer: str) -> None:
    check_assignee(connection, task.org_id, user, pointer)


def _topic(connection: Connection, task: TaskRow, topic: UUID | None, pointer: str) -> None:
    check_topic(connection, task.org_id, topic, pointer)


FIELDS = {
    "status": TaskField(parse=_status, notifies=True, notify_kind=TASK_STATUS),
    "urgency": TaskField(parse=_urgency, notifies=True),
    "assignee_id": TaskField(parse=optional_id, check=_assignee, notifies=True),
    "topic_id": TaskField(parse=optional_id, check=_topic, notifies=True),
}

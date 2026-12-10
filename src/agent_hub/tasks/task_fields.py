"""The ticket fields of the tasks area (E-41, ADR-107): status, urgency, person and topic, as the first entries of the
task field extension point (`agent_hub.tasks.fields`, `<area>/task_fields.py:FIELDS`; ADR-906, work package WM-01).

Each is always taken (no feature) and behaves as before the extension point. None is marked `notifies` yet: the package
that builds the notifications (ADR-906 section 9) marks the fields whose change it tells the watchers.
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


def _status(value: Any, pointer: str) -> str:
    return check_code(value, STATUSES, pointer)


def _urgency(value: Any, pointer: str) -> str:
    return check_code(value, URGENCIES, pointer)


def _assignee(connection: Connection, task: TaskRow, user: UUID | None, pointer: str) -> None:
    check_assignee(connection, task.org_id, user, pointer)


def _topic(connection: Connection, task: TaskRow, topic: UUID | None, pointer: str) -> None:
    check_topic(connection, task.org_id, topic, pointer)


FIELDS = {
    "status": TaskField(parse=_status),
    "urgency": TaskField(parse=_urgency),
    "assignee_id": TaskField(parse=optional_id, check=_assignee),
    "topic_id": TaskField(parse=optional_id, check=_topic),
}

"""`skills.failed` (ADR-433 section 5): the organization's skill source could not be used for a session start.

When the hub stores a runner's audit row `session.skills` with the outcome `failed` (the session then fails
`skills_unavailable`), every admin of the session's organization is notified - the task owner learns it from the task
(`task.failed`, attention `blocked/skills_unavailable`), the admins must fix the source. The row is content-free like
every notification: `ref` = `skills:<settings.skills event ID or empty>:<skill error>` (`reference`), never the source.
An admin gets one row per reference while an earlier one of the same reference is unread, so a broken source that fails
every start of the organization notifies each admin once until it is read.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.notifications.rules import Notification, _write
from agent_hub.notifications.view import SKILLS_PREFIX

Connection = psycopg.Connection[Any]
KIND = "skills.failed"


def reference(detail: dict[str, Any]) -> str:
    """`skills:<setting or empty>:<error>` (split again by `agent_hub.notifications.view`)."""
    return f"{SKILLS_PREFIX}:{detail.get('setting') or ''}:{detail.get('error')}"


def failed_rule(
    connection: Connection, detail: dict[str, Any], at: datetime, *, org: UUID, wg: UUID, task: UUID
) -> list[Notification]:
    """`skills.failed` to the admins of `org` (module docstring)."""
    ref = reference(detail)
    admins = connection.execute(
        "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'"
        " AND removed_seq IS NULL ORDER BY principal_id",
        (org,),
    ).fetchall()
    written: list[Notification] = []
    for (admin,) in admins:
        unread = connection.execute(
            "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND org_id = %s AND ref = %s"
            " AND read_at IS NULL",
            (admin, KIND, org, ref),
        ).fetchone()
        if unread is None:
            written += _write(connection, admin, KIND, at, org_id=org, wg_id=wg, task_id=task, ref=ref)
    return written

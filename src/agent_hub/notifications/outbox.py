"""Outbox items of the notification area (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, an extension after the outbox
area's base handler, ADR-037).

- `audit`: a stored `session.skills` with the outcome `failed` notifies the admins of the session's organization
  (`agent_hub.notifications.skills.failed_rule`, ADR-433 section 5); the rows go into `item.notices`, which the outbox
  publishes after the commit with their recipients' unread counts (`agent_hub.outbox.base`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast
from uuid import UUID

from agent_hub.notifications import skills
from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import AuditBody

ACTION = "session.skills"


def skills_notice(item: ItemContext, body: AuditBody) -> None:
    """Notify the admins of a failed skill set (module docstring)."""
    if body.action != ACTION or body.detail.get("outcome") != "failed" or body.session_id is None:
        return
    row = item.connection.execute(
        "SELECT org_id, wg_id, task_id FROM hub.session WHERE id = %s", (body.session_id,)
    ).fetchone()
    org, wg, task = cast(tuple[UUID, UUID, UUID], row)  # the base handler checked that the session runs on this device
    item.notices.extend(skills.failed_rule(item.connection, body.detail, item.now, org=org, wg=wg, task=task))


HANDLERS: Mapping[str, Handler] = {"audit": skills_notice}

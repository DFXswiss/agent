"""The people of a task, each once with the roles they have (`GET /v1/tasks/{task}/people`,
contracts/changes/LISTS-HUB-PARTS.md): `owner` (`task.owner_id`, who created it), `person` (`task.assignee_id`) and
`starter` (`session.triggered_by` of at least one of its sessions). First the owner, then the person, then the other
starters by their ID; the cursor names the place of the last one, so a page goes on behind it whoever comes meanwhile.

The sessions of the task are read through `session_task`. `total` counts the people up to `TOTAL_MAX` + 1.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.events import paging
from agent_hub.events.totals import TOTAL_MAX, ranked_key

Connection = psycopg.Connection[Any]
OWNER, PERSON, STARTER = "owner", "person", "starter"
ROLES = (OWNER, PERSON, STARTER)
_PEOPLE = (
    "SELECT u.user_id, bool_or(u.role = 0), bool_or(u.role = 1), bool_or(u.role = 2) FROM ("
    "SELECT owner_id AS user_id, 0 AS role FROM hub.task WHERE id = %(task)s"
    " UNION ALL SELECT assignee_id, 1 FROM hub.task WHERE id = %(task)s AND assignee_id IS NOT NULL"
    " UNION ALL SELECT DISTINCT s.triggered_by, 2 FROM hub.session s"
    " WHERE s.task_id = %(task)s AND s.triggered_by IS NOT NULL"
    ") u GROUP BY u.user_id"
)


def place_key(text: str) -> tuple[int, UUID]:
    """The key of a cursor: `<rank>:<user>` with the rank of `ROLES`."""
    rank, user = ranked_key(text)
    if not 0 <= rank < len(ROLES):
        raise ValueError("not a rank")
    return rank, user


def page(connection: Connection, task: UUID, window: paging.Window) -> dict[str, Any]:
    """One page of the people of the task (module docstring)."""
    people = sorted(
        ((flags.index(True), user), [role for role, has in zip(ROLES, flags, strict=True) if has])
        for user, *flags in connection.execute(_PEOPLE, {"task": task}).fetchall()
    )
    behind = people if window.before is None else [item for item in people if item[0] > window.before[1]]
    listed, more = paging.cut(behind, window.limit)
    after = None
    if more:
        rank, user = listed[-1][0]
        after = paging.encode_cursor(paging.EPOCH, f"{rank}:{user}")
    return {
        "people": [{"user_id": str(user), "roles": roles} for (_rank, user), roles in listed],
        "next_before": after,
        "total": min(len(people), TOTAL_MAX + 1),
    }

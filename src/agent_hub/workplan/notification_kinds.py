"""The notification kind of a sprint's start and end (ADR-906 section 9; work package WM-07), registered with the
mechanism of WM-16a (`agent_hub.notifications.kinds`, `<area>/notification_kinds.py:KINDS`).

| kind | to | `ref` | `detail` | preference |
|---|---|---|---|---|
| `sprint.state` | the assignees of a sprint's tasks: the sprint started or was completed | `<by>:<state>:<sprint>` | `{by, state, sprint_id}` | `sprint` |

`<by>` is the person who started or completed the sprint; `<state>` is `started` or `completed`; `<sprint>` the
sprint's ID, whose name the client opens from the sealed `sprint.profile`. A row names the first task of the
recipient in the sprint by rank that the recipient reads, and opening it leads to that task
(`agent_hub.workplan.store._announce`). The kind does not collapse: a start and an end are two facts.
"""

from __future__ import annotations

import re

from agent_hub.crypto.ids import is_uuid7
from agent_hub.notifications.kinds import Detail, NotificationKind

SPRINT_STATE = "sprint.state"
STATES = ("started", "completed")
_REF = re.compile(r"([^:]*):(started|completed):([0-9a-f-]{36})")


def reference(by: object | None, state: str, sprint: object) -> str:
    """The `ref` of a row: the acting person (None: nobody), the state and the sprint."""
    return f"{'' if by is None else by}:{state}:{sprint}"


def _detail(ref: str | None) -> Detail | None:
    found = _REF.fullmatch(ref or "")
    if found is None:
        return None
    by, state, sprint = found.groups()
    if not (by == "" or is_uuid7(by)) or not is_uuid7(sprint):
        return None
    return {"by": by or None, "state": state, "sprint_id": sprint}


KINDS = {SPRINT_STATE: NotificationKind(preference="sprint", detail=_detail)}

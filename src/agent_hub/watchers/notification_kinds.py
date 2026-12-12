"""The notification kinds of the watchers' data (ADR-906 section 9; work package WM-16a), registered with the
mechanism (`agent_hub.notifications.kinds`, `<area>/notification_kinds.py:KINDS`).

| kind | to | `ref` | `detail` | preference |
|---|---|---|---|---|
| `task.assigned` | the person a task was assigned to | `<by>:` | `{by}` | `assigned` |
| `task.status` | the watchers: the status changed | `<by>:<fields>` | `{by, fields}` | `status` |
| `task.changed` | the watchers: another field changed | `<by>:<fields>` | `{by, fields}` | `changed` |
| `task.mentioned` | a person mentioned in a text of the task | `<by>:<event>` | `{by, event}` | `mentioned` |

`<by>` is the person who made the change, empty when no person did (the hub itself, an agent's session, a rule);
`detail.by` is then null. `<fields>` are the names of the changed task fields (`agent_hub.tasks.fields`), at most
`FIELDS_MAX`, separated by commas, in the order of the registry: codes of the hub, never content. `<event>` is the
event that holds the mention. `task.status` and `task.changed` collapse: a task that changes often rings once until
the person has read it.
"""

from __future__ import annotations

import re

from agent_hub.crypto.ids import is_uuid7
from agent_hub.notifications.kinds import Detail, NotificationKind

TASK_ASSIGNED, TASK_STATUS, TASK_CHANGED, TASK_MENTIONED = (
    "task.assigned",
    "task.status",
    "task.changed",
    "task.mentioned",
)
FIELDS_MAX = 32
"""The most field names one reference holds; a change of more fields names the first ones."""
FIELDS_RE = re.compile(rf"[a-z][a-z0-9_]{{0,62}}(?:,[a-z][a-z0-9_]{{0,62}}){{0,{FIELDS_MAX - 1}}}")


def reference(by: object | None, what: str = "") -> str:
    """The `ref` of a row: the acting person (None: nobody) and the kind's own part."""
    return f"{'' if by is None else by}:{what}"


def _parts(ref: str | None) -> tuple[str | None, str] | None:
    """`(by, what)` of a reference, None for another form."""
    by, colon, what = (ref or "").partition(":")
    if not colon or not (by == "" or is_uuid7(by)):
        return None
    return by or None, what


def _assigned(ref: str | None) -> Detail | None:
    parts = _parts(ref)
    return {"by": parts[0]} if parts is not None and parts[1] == "" else None


def _fields(ref: str | None) -> Detail | None:
    parts = _parts(ref)
    if parts is None or FIELDS_RE.fullmatch(parts[1]) is None:
        return None
    return {"by": parts[0], "fields": parts[1].split(",")}


def _mentioned(ref: str | None) -> Detail | None:
    parts = _parts(ref)
    return {"by": parts[0], "event": parts[1]} if parts is not None and is_uuid7(parts[1]) else None


KINDS = {
    TASK_ASSIGNED: NotificationKind(preference="assigned", detail=_assigned),
    TASK_STATUS: NotificationKind(preference="status", detail=_fields, collapse=True),
    TASK_CHANGED: NotificationKind(preference="changed", detail=_fields, collapse=True),
    TASK_MENTIONED: NotificationKind(preference="mentioned", detail=_mentioned),
}

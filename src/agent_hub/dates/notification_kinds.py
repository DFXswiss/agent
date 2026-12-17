"""The notification kind of a due day (ADR-906 section 9; work package WM-09), registered with the mechanism
(`agent_hub.notifications.kinds`, `<area>/notification_kinds.py:KINDS`).

| kind | to | `ref` | `detail` | preference |
|---|---|---|---|---|
| `task.due` | the person the task is assigned to, on its due day | `<day>` | `{day}` | `due` |

`<day>` is the due day that was reached, `YYYY-MM-DD`: the UTC day of the job `dates.due` (ADR-906 section 12,
invariant 15; `agent_hub.dates.due`). The client's sentence names that day itself; a recipient west of UTC is told on
the previous local day (ADR-906 section 9). The kind does not collapse: a task is told once per due day anyway.
"""

from __future__ import annotations

from agent_hub.notifications.kinds import Detail, NotificationKind
from agent_hub.tasks import days

TASK_DUE = "task.due"


def _due(ref: str | None) -> Detail | None:
    """`{day}` of a reference that is a day in the form of the API, None for another form."""
    if ref is None or days.parse_day(ref) is None:
        return None
    return {"day": ref}


KINDS = {TASK_DUE: NotificationKind(preference="due", detail=_due)}

"""The task fields of the dates (ADR-906 section 5; work package WM-09): `start_date` and `due_date` of
`PUT /v1/tasks/{task}/fields`, entries of the task field extension point (`agent_hub.tasks.fields`).

Both belong to the feature `work_management`. A value is a calendar day `YYYY-MM-DD` of the years 1900 to 2999
(`agent_hub.tasks.days.DAY_MIN` and `DAY_MAX`: the one bound of the route, the contract `work_day`, the CHECKs of
`hub.task.start_date` and `due_date`, the query language and the agent tool; a test compares them), or null for none -
a cleared date is a change kept in the history (`task_history_dates`). Anything else - another form, a day the
calendar does not have (`2026-02-31`), a day outside the bound - is `400 request_invalid` at its pointer.

**The start is never after the due date** (ADR-906 section 5). `settle` judges the two dates as they are once the
request is applied - the request's values, the stored ones for a date it does not name -, so a request that moves
both at once is judged by its result, and a start after the due date is `400 request_invalid` at the pointers of the
dates the request names. The CHECK `task_dates_order` keeps the rule for every other writer.

A change of either date tells the task's watchers `task.changed` (`notifies`, WM-16a's rule that the registry says which
changes notify); a move to another topic leaves both as they are.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.tasks import days
from agent_hub.tasks.fields import Connection, TaskField

START, DUE = "start_date", "due_date"


def day(value: Any, pointer: str) -> date | None:
    """A date of a request: null, or a calendar day `YYYY-MM-DD` between `DAY_MIN` and `DAY_MAX`
    (`agent_hub.tasks.days.parse_day`; `400 request_invalid` at the pointer otherwise). The registry lets only a text
    and null reach here (`TaskField.types`)."""
    if value is None:
        return None
    found = days.parse_day(value)
    if found is None:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return found


def _text(value: Any) -> Any:
    """The value in the audit row `task.fields`: the day as `YYYY-MM-DD`, null for none."""
    return None if value is None else value.isoformat()


def settle(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any], on: bool
) -> Mapping[str, Any]:
    """The request unchanged, once the two dates it leaves are in order (module docstring)."""
    named = [name for name in (START, DUE) if name in changes]
    if not named:
        return changes
    start = changes.get(START, current[START])
    due = changes.get(DUE, current[DUE])
    if start is not None and due is not None and start > due:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}" for name in named]})
    return changes


FIELDS = {
    START: TaskField(parse=day, audit=_text, notifies=True, feature=WORK_MANAGEMENT),
    DUE: TaskField(parse=day, audit=_text, notifies=True, feature=WORK_MANAGEMENT),
}

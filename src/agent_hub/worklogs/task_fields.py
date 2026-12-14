"""The task fields of the time area (ADR-906 section 9; work package WM-16b): `estimate_seconds` and
`remaining_seconds` of `PUT /v1/tasks/{task}/fields`, entries of the task field extension point
(`agent_hub.tasks.fields`).

Both belong to the feature `work_management`. A value is a whole number of seconds from 0 to `ESTIMATE_MAX`, or null
for no estimate; anything else - a fraction, a boolean, a text, a negative or a larger number - is `400
request_invalid` at its pointer. The route writes the value as it is: setting the original estimate does not set the
remaining one (a reader takes the original estimate where the remaining one is null, ADR-906 section 9). A change of
either tells the task's watchers `task.changed` (`notifies`, WM-16a's rule that the registry says which changes
notify); a move to another topic leaves both as they are.
"""

from __future__ import annotations

from typing import Any

from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.tasks.fields import TaskField
from agent_hub.worklogs.store import ESTIMATE_MAX

ESTIMATE, REMAINING = "estimate_seconds", "remaining_seconds"


def seconds(value: Any, pointer: str) -> int | None:
    """An estimate of a request: null, or a whole number of seconds from 0 to `ESTIMATE_MAX` (`400 request_invalid`
    at the pointer otherwise). The registry lets only `int` and null reach here (`TaskField.types`)."""
    if value is not None and not 0 <= value <= ESTIMATE_MAX:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return value  # type: ignore[no-any-return]


def _number(value: Any) -> Any:
    """The value in the audit row `task.fields`: the number of seconds, null for none."""
    return value


FIELDS = {
    ESTIMATE: TaskField(parse=seconds, types=(int,), audit=_number, notifies=True, feature=WORK_MANAGEMENT),
    REMAINING: TaskField(parse=seconds, types=(int,), audit=_number, notifies=True, feature=WORK_MANAGEMENT),
}

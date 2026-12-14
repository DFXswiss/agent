"""The task field of the boards area (ADR-906 section 3; work package WM-05): `rank` of `PUT /v1/tasks/{task}/fields`,
an entry of the task field extension point (`agent_hub.tasks.fields`), with its step of a whole request (`settle`) and
the step after it (`after_update`).

`rank` is write-only and names a place, never a rank: `{"before_task_id": <task>}` or `{"after_task_id": <task>}`, the
task the moved task goes before or after (the anchor). The hub computes the new rank (`agent_hub.boards.ranks`) and
stores it in `task.rank`; the task row answers it while the hub serves work management. With `status_id` (or `status`)
in the same request it is the drop of a card on a board: one request, one transaction, the status checked by its
workflow (ADR-906 section 1) and the rank set together, or neither.

- The anchor is a task of the task's organization that the caller reads, not the task itself; anything else is
  `400 request_invalid` at `/rank` (invariant 2: an unreadable task is answered like an unknown one).
- A task that already stands at the named place keeps its rank: the repetition changes nothing.
- A change of the rank tells no watcher (WM-16a's rule, `notifies` false): the order of a list is no change of the
  task a person is told of, and a move into a column tells the watchers through its status already.
- The request holds the organization's lock of its ranks before the task's row (`agent_hub.workitems.store.lock_fields`,
  place 2b of its `LOCK_ORDER`), so its gap is read as the last writer left it.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.attention.read import readable_workgroups
from agent_hub.boards import ranks
from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow
from agent_hub.tasks.fields import ACTING, Connection, TaskField, optional_id

RANK = "rank"
KEYS = {"before_task_id": False, "after_task_id": True}
"""The two forms of a place and whether the task goes after the anchor."""
_PLAN: ContextVar[ranks.Plan | None] = ContextVar("boards_plan", default=None)
"""The neighbours a spread of this request changes, written after the task's own row (`after_update`)."""


def _invalid() -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{RANK}"]})


def parse_anchor(value: Any, pointer: str) -> ranks.Anchor:
    """`{before_task_id}` or `{after_task_id}` with a canonical task ID (`400 request_invalid` at `pointer`)."""
    if not isinstance(value, dict) or len(value) != 1:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    ((key, task),) = value.items()
    if key not in KEYS or task is None:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return ranks.Anchor(cast(UUID, optional_id(task, pointer)), KEYS[key])


FIELDS = {RANK: TaskField(parse=parse_anchor, types=(dict,), feature=WORK_MANAGEMENT)}
"""The one field. A change of the rank notifies nobody (module docstring)."""


def settle(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any], on: bool
) -> dict[str, Any]:
    """The request with the rank its place gives (module docstring); without `rank` it is left as it is. While the
    feature is off the field never reaches here (`agent_hub.tasks.fields.requested`)."""
    result = dict(changes)
    _PLAN.set(None)
    anchor = result.get(RANK)
    if not isinstance(anchor, ranks.Anchor):
        return result
    actor = ACTING.get()
    user = actor.id if actor is not None and actor.kind == "user" else None
    found = None if anchor.task == task.id else ranks.anchor_rank(connection, user, task.org_id, anchor.task)
    if found is None:
        raise _invalid()
    own = str(current[RANK])
    readable = None if user is None else readable_workgroups(connection, task.org_id, user)
    low, high = ranks.gap(connection, task.org_id, found, anchor.after, [task.id], readable=readable)
    if ranks.in_place(low, high, [own]):
        result[RANK] = own
        return result
    planned = ranks.plan(
        connection, task.org_id, low, high, moved=[task.id], current=[own], salted=readable is not None
    )
    if planned.neighbours:
        ranks.defer_uniqueness(connection)
        _PLAN.set(planned)
    result[RANK] = planned.ranks[0]
    return result


def after_update(  # noqa: PLR0917 - the signature of the extension point `agent_hub.tasks.fields.TASK_AFTER`
    connection: Connection, task: TaskRow, changed: Mapping[str, Any], now: datetime, actor: Actor, effects: Effects
) -> None:
    """The neighbours a spread of this request gives new ranks (`agent_hub.boards.ranks.store_neighbours`): their rows,
    audit rows and frames, after the task's own row. A plan stands only when the request changed the task's rank."""
    planned = _PLAN.get()
    _PLAN.set(None)
    if planned is not None:
        ranks.store_neighbours(connection, planned, actor=actor, now=now, effects=effects)

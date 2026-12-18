"""The task field of the boards area (ADR-906 section 3; work package WM-05): `rank` of `PUT /v1/tasks/{task}/fields`,
an entry of the task field extension point (`agent_hub.tasks.fields`), with its step of a whole request (`settle`) and
the step after it (`after_update`).

`rank` is write-only and names a place, never a rank: `{"before_task_id": <task>}` or `{"after_task_id": <task>}`, the
task the moved task goes before or after (the anchor). The hub computes the new rank (`agent_hub.boards.ranks`) and
stores it in `task.rank`, which is hub-internal: no answer, audit detail or frame carries a rank. With `status_id` (or
`status`) in the same request it is the drop of a card on a board: one request, one transaction, the status checked by
its workflow (ADR-906 section 1) and the rank set together, or neither.

- The anchor is a task of the task's organization that the caller reads, not the task itself; anything else is
  `400 request_invalid` at `/rank` (invariant 2: an unreadable task is answered like an unknown one).
- A task that already stands at the named place keeps its rank: the repetition changes nothing.
- The audit row `task.fields` of a move names `rank` `moved` and the anchor (`before_task_id` or `after_task_id`)
  where the anchor stands in the task's own workgroup (`agent_hub.boards.ranks.anchor_detail`).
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

from agent_hub.boards import ranks
from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow
from agent_hub.tasks.fields import ACTING, Connection, TaskField, optional_id

RANK = "rank"
MOVED = "moved"
"""The value of `rank` in the audit row `task.fields`: the rank changed (never the rank itself)."""
KEYS = {"before_task_id": False, "after_task_id": True}
"""The two forms of a place and whether the task goes after the anchor."""
_PLAN: ContextVar[ranks.Plan | None] = ContextVar("boards_plan", default=None)
"""The neighbours a spread of this request changes, written after the task's own row (`after_update`)."""
_SPREAD: ContextVar[tuple[TaskRow, int] | None] = ContextVar("boards_spread", default=None)
"""The moved task and the number of neighbours its spread shifted (0: none), for the request's spread row (`finish`)."""
_ANCHOR: ContextVar[tuple[ranks.Anchor, UUID] | None] = ContextVar("boards_anchor", default=None)
"""The anchor of this request's move and its workgroup, for the detail of the task's audit row (`audit_detail`)."""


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


def _moved(_rank: Any) -> str:
    return MOVED


FIELDS = {RANK: TaskField(parse=parse_anchor, types=(dict,), audit=_moved, feature=WORK_MANAGEMENT)}
"""The one field. A change of the rank notifies nobody, and its audit value is `moved`, never the rank (module
docstring)."""


def settle(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any], on: bool
) -> dict[str, Any]:
    """The request with the rank its place gives (module docstring); without `rank` it is left as it is. While the
    feature is off the field never reaches here (`agent_hub.tasks.fields.requested`)."""
    result = dict(changes)
    _PLAN.set(None)
    _ANCHOR.set(None)
    _SPREAD.set(None)
    anchor = result.get(RANK)
    if not isinstance(anchor, ranks.Anchor):
        return result
    actor = ACTING.get()
    user = actor.id if actor is not None and actor.kind == "user" else None
    if anchor.task == task.id:
        raise _invalid()
    # the workgroups the mover reads, the anchor, its right and the gap beside it in one statement
    # (`agent_hub.boards.ranks.anchor_gap`)
    place = ranks.anchor_gap(connection, user, task.org_id, anchor, excluded=[task.id])
    if place is None:
        raise _invalid()
    _ANCHOR.set((anchor, place.anchor_wg))
    own = str(current[RANK])
    if ranks.in_place(place.low, place.high, [own]):
        result[RANK] = own
        return result
    planned = ranks.plan(
        connection,
        task.org_id,
        place.low,
        place.high,
        moved=[task.id],
        current=[own],
        salted=place.readable is not None,
    )
    if planned.neighbours:
        # the neighbours' rows now, before any audit lock of the request (`ranks.lock_neighbours`); `after_update`
        # writes them after the task's own row, when a drop with a status may hold the audit lock already
        ranks.lock_neighbours(connection, planned)
        ranks.defer_uniqueness(connection)
        _PLAN.set(planned)
    result[RANK] = planned.ranks[0]
    return result


def audit_detail(connection: Connection, task: TaskRow, changed: Mapping[str, Any]) -> dict[str, Any]:
    """The anchor of the request's move in the task's audit row `task.fields`, where it stands in the task's own
    workgroup (`agent_hub.boards.ranks.anchor_detail`); nothing for a request that changed no rank."""
    del connection
    held = _ANCHOR.get()
    _ANCHOR.set(None)
    if held is None or RANK not in changed:
        return {}
    anchor, anchor_wg = held
    return ranks.anchor_detail(anchor, anchor_wg, task)


def after_update(  # noqa: PLR0917 - the signature of the extension point `agent_hub.tasks.fields.TASK_AFTER`
    connection: Connection,
    task: TaskRow,
    changed: Mapping[str, Any],
    now: datetime,
    actor: Actor,
    effects: Effects,
    *,
    previous: Mapping[str, Any],
) -> None:
    """The neighbours a spread of this request gives new ranks (`agent_hub.boards.ranks.store_neighbours`): their rows,
    after the task's own row - no audit row and no frame of theirs; `settle` locked them before any audit lock. A
    request that changed the task's rank keeps the number shifted for its one spread row, which `finish` writes after
    every other row of the request. The values before the request (`previous`) are not needed here."""
    del effects, now, actor, previous
    planned = _PLAN.get()
    _PLAN.set(None)
    if RANK in changed:
        _SPREAD.set((task, 0 if planned is None else ranks.store_neighbours(connection, planned)))


def finish(connection: Connection, now: datetime, actor: Actor) -> None:
    """The request's one spread row (`agent_hub.boards.ranks.audit_spread`), last of all its audit rows - whatever the
    other areas' steps wrote and in whichever order they ran -, for every request that changed a task's rank."""
    held = _SPREAD.get()
    _SPREAD.set(None)
    if held is not None:
        task, shifted = held
        ranks.audit_spread(connection, task, shifted=shifted, actor=actor, now=now)

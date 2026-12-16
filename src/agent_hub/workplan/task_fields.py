"""The task fields of the sprints area (ADR-906 section 4; work package WM-07): `sprint_id` and `points` of
`PUT /v1/tasks/{task}/fields`, entries of the task field extension point (`agent_hub.tasks.fields`), with the check of
a whole request (`settle`), the task's own part of its audit row (`audit_detail`) and the step after it
(`after_update`).

Both belong to the feature `work_management`.

- **`points`**: the story points of the task, a whole number from 0 to `POINTS_MAX`, or null for none (`400
  request_invalid` at `/points` for anything else). Planning a task into a sprint is writing its `sprint_id`.
- **`sprint_id`**: the sprint the task is in, or null for the backlog. A sprint the task enters is a sprint of the
  task's organization that takes tasks - planned or active, not archived - on a board of the topic the task has once
  the request is applied (`400 request_invalid` at `/sprint_id` otherwise; a sprint of another organization is
  answered like an unknown one). An epic is in no sprint (`400` at `/sprint_id` for a sprint named for one; a task that
  becomes an epic leaves its sprint). **A sub-task follows its parent** (ADR-906 section 4): its sprint is the one its
  parent is in while that takes tasks, else none, and a request that names another value for a sub-task is `400` at
  `/sprint_id`; a completed sub-task that stays in a closed sprint keeps it.
- **The unit moves whole**: a task whose sprint changes takes its sub-tasks with it (`after_update`), except a
  completed sub-task that stays in a closed sprint; a sub-task that gets a parent takes its parent's sprint, and a task
  that moves to another topic leaves a sprint of the old topic's board (the trigger `task_tree_sprint`, which holds
  for every writer).
- **A reopened task leaves a closed sprint**: a closed sprint holds only completed tasks, and a task of one whose
  category leaves `completed` - by this route, a prompt, any writer - stands in the backlog after it (a sub-task in the
  sprint its parent is in while that takes tasks; the trigger `task_reopen_sprint`); its audit row names the sprint
  (`audit_detail`, `reopened`).
- **Capacity**: the sprint a request fills holds at most `CAPACITY` tasks after it, the sub-tasks that followed
  counted (`413 quota_exceeded`, scope `sprint`; the request changes nothing then).
- **Locks**: a request that names `sprint_id` or `parent_id` holds the organization's lock of its sprints before the
  task's row (`agent_hub.workitems.store.lock_fields`, place 2c of its `LOCK_ORDER`), so its checks and its count read
  what every earlier planning act committed, and the sub-tasks' rows are locked after the task's.

Every stored change is audited (invariant 5): the task's own row `task.fields` names `sprint_id` and `points` where
they changed - also a sprint the triggers changed without the request naming it -, and every sub-task that followed
gets its row `task.fields {sprint_id, cause: parent_sprint}` under the request's actor and its frame. A change of
either field tells the task's watchers `task.changed` (`notifies`); what followed on a sub-task tells nobody, as a
sub-task that follows its parent's topic tells nobody (`agent_hub.workitems.task_fields`).
"""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.audit.chain import append_audits
from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit_row
from agent_hub.tasks.fields import Connection, TaskField, optional_id
from agent_hub.workitems import store as types
from agent_hub.workitems.codes import CUSTOM, DEFAULT, EPIC, SUBTASK
from agent_hub.workplan import store

SPRINT, POINTS, PARENT, TOPIC = "sprint_id", "points", "parent_id", "topic_id"
PARENT_SPRINT = "parent_sprint"
"""`cause` of the audit row of a sub-task that followed its parent into another sprint (or out of one)."""
_BEFORE: ContextVar[tuple[UUID, UUID | None] | None] = ContextVar("sprints_before", default=None)
"""The task of the request and the sprint it held before, set by `settle` and read by `audit_detail` and
`after_update` (one request runs in one thread from `settle` to `after_update`)."""


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def points(value: Any, pointer: str) -> int | None:
    """The story points of a request: null, or a whole number from 0 to `POINTS_MAX` (`400 request_invalid` at the
    pointer otherwise). The registry lets only `int` and null reach here (`TaskField.types`)."""
    if value is not None and not 0 <= value <= store.POINTS_MAX:
        raise _invalid(pointer)
    return cast(int | None, value)


def _number(value: Any) -> Any:
    """The points in the audit row `task.fields`: the number, null for none."""
    return value


FIELDS = {
    SPRINT: TaskField(parse=optional_id, feature=WORK_MANAGEMENT, notifies=True),
    POINTS: TaskField(parse=points, types=(int,), audit=_number, notifies=True, feature=WORK_MANAGEMENT),
}


def _level(connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any]) -> str:
    """The level of the task as the request leaves it (an unknown type is refused by the area of the types)."""
    kind = changes.get("issue_type", current["issue_type"]) or DEFAULT
    own = changes.get("type_id", current["type_id"] if kind == CUSTOM else None)
    return types.level_of(connection, task.org_id, kind, own) or ""


def followed(connection: Connection, parent: UUID) -> UUID | None:
    """The sprint a sub-task of `parent` is in: the parent's while it takes tasks, else none."""
    found = connection.execute(
        "SELECT s.id FROM hub.task p JOIN hub.sprint s ON s.id = p.sprint_id WHERE p.id = %s"
        " AND s.state IN ('planned', 'active') AND s.archived_at IS NULL",
        (parent,),
    ).fetchone()
    return None if found is None else cast(UUID, found[0])


def reopened(connection: Connection, task: UUID) -> dict[str, Any]:
    """The sprint part of the audit row `task.fields` of a prompt that reopens a closed task
    (`agent_hub.tasks.service`), which is appended before the reopening is written: a task in a closed sprint leaves it
    then (the trigger `task_reopen_sprint`) - for the backlog, a sub-task for the sprint its parent is in while that
    takes tasks -, `{}` for a task in no closed sprint."""
    found = connection.execute(
        "SELECT t.parent_id, hub.task_level(t.issue_type, t.type_id) FROM hub.task t"
        " JOIN hub.sprint s ON s.id = t.sprint_id WHERE t.id = %s AND s.state = 'closed'",
        (task,),
    ).fetchone()
    if found is None:
        return {}
    parent, level = found
    new = followed(connection, parent) if level == SUBTASK and parent is not None else None
    return {SPRINT: None if new is None else str(new)}


def _topic(current: Mapping[str, Any], changes: Mapping[str, Any]) -> Any:
    """The topic of the task as the request leaves it. A sub-task with a parent never asks: it follows its parent's
    sprint (`settle`), whose board is of the parent's topic, which the sub-task shares."""
    return changes.get(TOPIC, current[TOPIC])


def _check(connection: Connection, task: TaskRow, sprint: UUID, topic: Any) -> None:
    """A sprint the task enters: of its organization, taking tasks, on a board of the task's topic."""
    held = store.find(connection, sprint)
    board = None if held is None else store.board_row(connection, held.board_id)
    if held is None or held.org_id != task.org_id or not held.open or board is None or board[1] != topic:
        raise _invalid(f"/{SPRINT}")


def settle(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any], on: bool
) -> dict[str, Any]:
    """The request with its sprint checked (module docstring). While the feature is off neither field reaches here
    and the trigger `task_tree_sprint` keeps a sprint valid on a topic move, as for every writer."""
    result = dict(changes)
    _BEFORE.set((task.id, current.get(SPRINT)))
    if not on or SPRINT not in result:
        return result
    value = result[SPRINT]
    level = _level(connection, task, current, result)
    if level == EPIC and value is not None:
        raise _invalid(f"/{SPRINT}")
    parent = result.get(PARENT, current[PARENT])
    if level == SUBTASK and parent is not None:
        if value not in (current[SPRINT], followed(connection, parent)):
            raise _invalid(f"/{SPRINT}")
        return result
    if value is not None and value != current[SPRINT]:
        _check(connection, task, value, _topic(current, result))
    return result


def _held(connection: Connection, task: UUID) -> UUID | None:
    found = connection.execute("SELECT sprint_id FROM hub.task WHERE id = %s", (task,)).fetchone()
    return None if found is None else cast(UUID | None, found[0])


def audit_detail(connection: Connection, task: TaskRow, changed: Mapping[str, Any]) -> dict[str, Any]:
    """The task's own part of its audit row `task.fields` (`agent_hub.tasks.fields.TASK_DETAIL`): the sprint the
    triggers gave the task with the request where the request's own fields do not name it already - a sub-task that got
    a parent, a task that became an epic or moved to another topic."""
    before = _BEFORE.get()
    if before is None or before[0] != task.id or SPRINT in changed:
        return {}
    now = _held(connection, task.id)
    return {} if now == before[1] else {SPRINT: None if now is None else str(now)}


def _follow(
    connection: Connection,
    before: Mapping[UUID, UUID | None],
    sprint: UUID | None,
    *,
    now: datetime,
    actor: Actor,
    effects: Effects,
) -> None:
    """Move the locked sub-tasks `before` (their sprint before) into `sprint`, with one update, one read of their rows,
    one append of their audit rows and a frame each (ADR-1191, rule E-87: the cost of a statement per sub-task grew
    with the sub-tasks). The trigger `task_tree_sprint` may keep a sub-task where it is (a completed one in a closed
    sprint); only a sub-task whose sprint changed is audited."""
    moved = {
        row[0]: (row[1], TaskRow(*row[2:]))
        for row in connection.execute(
            "UPDATE hub.task SET sprint_id = %s WHERE id = ANY(%s::uuid[]) AND sprint_id IS DISTINCT FROM %s"
            " RETURNING id, sprint_id, id, org_id, wg_id, owner_id, state, state_reason",
            (sprint, list(before), sprint),
        ).fetchall()
        if row[1] != before[row[0]]
    }
    if not moved:
        return
    order = sorted(moved)
    append_audits(
        connection,
        [
            audit_row(
                actor,
                "task.fields",
                moved[child][1],
                now,
                detail={SPRINT: None if moved[child][0] is None else str(moved[child][0]), "cause": PARENT_SPRINT},
            )
            for child in order
        ],
    )
    tasks = rows.tasks_json(connection, order)
    for child in order:
        effects.org_frame(moved[child][1].org_id, "task", tasks[child])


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
    """The sub-tasks that follow the task into its new sprint (or out of one), each with its audit row and frame, and
    the capacity of the sprint the request filled (module docstring). The values before the request are those
    `settle` kept."""
    del previous
    before = _BEFORE.get()
    _BEFORE.set(None)
    if before is None or before[0] != task.id:
        return
    sprint = _held(connection, task.id)
    if sprint == before[1] and PARENT not in changed:
        return
    # the sub-tasks with whether one stays where it is: a completed one in a closed sprint (the trigger keeps it)
    subtasks = connection.execute(
        "SELECT t.id, t.sprint_id, t.status = 'completed' AND s.state IS NOT DISTINCT FROM 'closed' FROM hub.task t"
        " LEFT JOIN hub.sprint s ON s.id = t.sprint_id"
        " WHERE t.parent_id = %s AND hub.task_level(t.issue_type, t.type_id) = 'subtask' ORDER BY t.id FOR UPDATE OF t",
        (task.id,),
    ).fetchall()
    if sprint is not None and sprint != before[1]:
        # before the sub-tasks move: a unit that does not fit is refused without writing them (rule E-87)
        coming = sum(1 for _id, held, stays in subtasks if held != sprint and not stays)
        store.check_capacity(connection, sprint, coming)
    if subtasks:
        _follow(connection, {row[0]: row[1] for row in subtasks}, sprint, now=now, actor=actor, effects=effects)

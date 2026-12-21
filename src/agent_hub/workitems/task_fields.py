"""The task fields of the issue types area (ADR-906 section 2; work package WM-03): `issue_type`, `type_id`,
`parent_id` and `color` of `PUT /v1/tasks/{task}/fields`, entries of the task field extension point
(`agent_hub.tasks.fields`), with the check of a whole request (`settle`) and the step after it (`after_update`).

All four belong to the feature `work_management`. What one request gives them is judged together (`settle`), against
the task as the request leaves it:

- **Type.** `issue_type` is a built-in code or `custom` with `type_id`, an own type of the organization; naming a
  built-in code clears `type_id`. A type the task does not hold yet must be offered by the task's topic (its list, or
  the five built-in and the live own types without one; `agent_hub.workitems.store.offered`): `400 request_invalid`
  at `/issue_type` (or `/type_id`). A type the task holds stays, also when its topic no longer offers it.
- **Hierarchy** (three levels, one workgroup). `parent_id` names a task of the task's own workgroup - one of another
  workgroup is answered like an unknown one, `400 request_invalid` at `/parent_id` (invariant 2) -, never the task
  itself. The parent is exactly one level above (`409 conflict`, `detail.reason` `hierarchy`), so a tree has at most
  three levels and no cycle; a sub-task always has a parent and an epic has none (`409`, `hierarchy`); a task with
  children keeps its level (`409`, `hierarchy`). A parent holds at most `CHILDREN_MAX` children (`413
  quota_exceeded`, scope `task`).
- **Topic.** A sub-task has the topic of its parent: it gets it when it gets the parent, and a request that gives a
  sub-task another topic is `409 conflict`, `hierarchy`. A task that moves to another topic takes its sub-tasks with
  it (the trigger `task_subtask_topic`; `after_update` writes their audit rows and frames).
- **Colour.** `color` is one of the eight label colours, only on an epic (`400 request_invalid` at `/color`); a task
  that leaves the level epic loses it in the same request.

The triggers of the row (`task_tree`, migration `20261212172315_issue_types`) guard the same rules for every writer.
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
from agent_hub.tasks.fields import Connection, TaskField, check_code, optional_id
from agent_hub.workitems import store
from agent_hub.workitems.codes import COLORS, CUSTOM, DEFAULT, EPIC, SUBTASK, TYPES, above

ISSUE_TYPE, TYPE_ID, PARENT_ID, COLOR, TOPIC = "issue_type", "type_id", "parent_id", "color", "topic_id"
CHILDREN_MAX = 500
"""The most children a parent holds (the scope `task` of `detail.quota`, as the links of a task)."""
PARENT_MOVED = "parent_moved"
"""`cause` of the audit row of a sub-task that followed its parent to another topic."""
STATUS, STATUS_ID, RESOLUTION_ID, KEY_NUMBER = "status", "status_id", "resolution_id", "key_number"
SPRINT_ID = "sprint_id"
"""The sprint a task leaves with a move to another topic (the trigger `task_tree_sprint`, ADR-906 section 4, WM-07)."""
_FOLLOWED = (STATUS, STATUS_ID, RESOLUTION_ID, KEY_NUMBER, SPRINT_ID)
_BEFORE: ContextVar[dict[UUID, tuple[Any, ...]]] = ContextVar("workitems_before")
"""What a request that moves a task to another topic found before it is applied, per task (the task and its
sub-tasks): the values of `_FOLLOWED`, compared afterwards by `audit_detail` and `after_update`, so the audit rows
name every value the triggers changed (invariant 5: the workflow of the new topic sets a status and a resolution,
`task_key_assign` ends and gives keys). One request runs in one thread from `settle` to `after_update`."""
_VALUES = (
    "t.status, t.status_id, t.resolution_id,"
    " (SELECT k.number FROM hub.task_key k WHERE k.task_id = t.id AND k.ended_at IS NULL), t.sprint_id"
)
"""The values of `_FOLLOWED` of a task `t`, in their order."""
_STATE = f"SELECT t.id, {_VALUES} FROM hub.task t WHERE t.id = ANY(%s::uuid[])"
_SUBTASK = "t.parent_id = %s AND hub.task_level(t.issue_type, t.type_id) = 'subtask'"
_KEPT = f"SELECT t.id, {_VALUES} FROM hub.task t WHERE t.id = %s OR ({_SUBTASK})"
"""The values of `_FOLLOWED` of a task and its sub-tasks before a move (`settle`), in one read."""
_FOLLOWERS = (
    f"SELECT t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, {_VALUES} FROM hub.task t"
    f" WHERE {_SUBTASK} ORDER BY t.created_at, t.id"
)
"""The sub-tasks of a task with the values of `_FOLLOWED` they hold now, in the order of their creation: one read for
all of them (ADR-1191, rule E-87: `after_update` read them per sub-task before, inventory V39)."""


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def _hierarchy() -> HubError:
    return HubError("conflict", detail={"reason": "hierarchy"})


def _issue_type(value: Any, pointer: str) -> str:
    return check_code(value, TYPES, pointer)


def _color(value: Any, pointer: str) -> str | None:
    return None if value is None else check_code(value, COLORS, pointer)


FIELDS = {
    ISSUE_TYPE: TaskField(parse=_issue_type, feature=WORK_MANAGEMENT, notifies=True),
    TYPE_ID: TaskField(parse=optional_id, feature=WORK_MANAGEMENT, notifies=True),
    PARENT_ID: TaskField(parse=optional_id, feature=WORK_MANAGEMENT, notifies=True),
    COLOR: TaskField(parse=_color, feature=WORK_MANAGEMENT, notifies=True),
}
"""The four fields. A change of any of them through `PUT /v1/tasks/{task}/fields` tells the task's watchers with the
general kind `task.changed` (`notifies`, no `notify_kind`; WM-16a's rule: the registry says which changes notify),
once per request however many of them change. What the triggers change on other tasks - a sub-task that follows its
parent's topic, the epic of a sub-task whose story moved - tells no watcher: it is no change a person made to that
task, as the moves of a status that goes tell none (`agent_hub.workflows.task_fields`)."""


def _parent(connection: Connection, task: TaskRow, parent: UUID) -> tuple[str, UUID | None]:
    """`(level, topic)` of the parent a request names: a task of the task's own workgroup, not the task itself."""
    found = connection.execute(
        "SELECT hub.task_level(issue_type, type_id), topic_id FROM hub.task WHERE id = %s AND wg_id = %s",
        (parent, task.wg_id),
    ).fetchone()
    if found is None or parent == task.id:
        raise _invalid(f"/{PARENT_ID}")
    return str(found[0]), found[1]


def _children(connection: Connection, task: UUID) -> int:
    return cast(
        tuple[int], connection.execute("SELECT count(*) FROM hub.task WHERE parent_id = %s", (task,)).fetchone()
    )[0]


def settle(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any], on: bool
) -> dict[str, Any]:
    """The request as it is applied (module docstring), or its refusal. While the feature is off none of the four
    fields reaches here and a topic is written as before the feature, but for a sub-task (made while it was on), whose
    move to another topic is refused (`409 conflict`, `hierarchy`) because its row keeps its parent's topic. A request
    that moves the task to another topic keeps what the task and its sub-tasks hold before (`_BEFORE`), in both switch
    states: the triggers change their status, resolution and key with the move."""
    result = _settled(connection, task, current, changes, on)
    moved = TOPIC in result and result[TOPIC] != current[TOPIC]
    found = connection.execute(_KEPT, (task.id, task.id)).fetchall() if moved else []
    _BEFORE.set({row[0]: row[1:] for row in found})
    return result


def _settled(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any], on: bool
) -> dict[str, Any]:
    result = dict(changes)
    if not on:
        # integrity stays on (invariant 10): a sub-task made while the feature was on keeps its parent's topic, and
        # the route refuses to move it as it does while on, instead of answering and auditing a move the trigger
        # `task_tree` would not store (invariant 5); every other request is taken as before the feature
        if TOPIC in result and result[TOPIC] != current[TOPIC] and current[PARENT_ID] is not None:
            level = store.level_of(connection, task.org_id, current[ISSUE_TYPE], current[TYPE_ID])
            if level == SUBTASK:
                raise _hierarchy()
        return result
    kind, own, level = _type(connection, task, current, result)
    topic = _tree(connection, task, current, result, level)
    if (kind, own) != (current[ISSUE_TYPE], current[TYPE_ID]):
        if (kind, own) not in store.offered(connection, topic, task.org_id):
            raise _invalid(f"/{TYPE_ID if kind == CUSTOM else ISSUE_TYPE}")
        before = store.level_of(connection, task.org_id, current[ISSUE_TYPE], current[TYPE_ID])
        if before != level and _children(connection, task.id):
            raise _hierarchy()
    if level != EPIC:
        if result.get(COLOR) is not None:
            raise _invalid(f"/{COLOR}")
        if current[COLOR] is not None:
            result[COLOR] = None
    return result


def _type(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], result: dict[str, Any]
) -> tuple[str, UUID | None, str]:
    """`(issue_type, type_id, level)` of the task as the request leaves it; naming a built-in code clears the own
    type."""
    if ISSUE_TYPE in result and result[ISSUE_TYPE] != CUSTOM and TYPE_ID not in result:
        result[TYPE_ID] = None
    kind = result.get(ISSUE_TYPE, current[ISSUE_TYPE]) or DEFAULT
    own = result.get(TYPE_ID, current[TYPE_ID])
    level = None if (kind == CUSTOM) != (own is not None) else store.level_of(connection, task.org_id, kind, own)
    if level is None:
        raise _invalid(f"/{TYPE_ID}")
    return kind, own, level


def _tree(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], result: dict[str, Any], level: str
) -> UUID | None:
    """The task's parent checked against its level, and the topic the task has once the request is applied: a
    sub-task takes its parent's (module docstring)."""
    parent = result.get(PARENT_ID, current[PARENT_ID])
    if parent is None:
        if level == SUBTASK:
            raise _hierarchy()
        return cast(UUID | None, result.get(TOPIC, current[TOPIC]))
    parent_level, parent_topic = _parent(connection, task, parent)
    if above(level) != parent_level:
        raise _hierarchy()
    if parent != current[PARENT_ID]:
        held = _children(connection, parent)
        if held >= CHILDREN_MAX:
            raise HubError("quota_exceeded", detail={"quota": {"scope": "task", "limit": CHILDREN_MAX, "used": held}})
    if level != SUBTASK:
        return cast(UUID | None, result.get(TOPIC, current[TOPIC]))
    if TOPIC in result and result[TOPIC] != parent_topic:
        raise _hierarchy()
    result.pop(TOPIC, None)
    if parent_topic != current[TOPIC]:
        result[TOPIC] = parent_topic
    return parent_topic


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
    """The sub-tasks the request changed with the task: those that followed it to another topic (the trigger
    `task_subtask_topic`) get an audit row `task.fields` with the topic, `cause` `parent_moved` and every other value
    the triggers changed on them with the move - the status code, `status_id` and `resolution_id` (the workflow of the
    new topic, `task_workflow_status`) and `key_number` (`task_key_assign`) -, under the actor of the request; every
    sub-task whose
    epic changed - its parent's topic or parent changed; the epic is derived when a row is read, stored nowhere - gets
    its frame, so no client holds a row with a stale topic or epic. `previous` is not needed: the values of the
    sub-tasks before the move are kept by `settle`.

    The work does not grow in statements with the sub-tasks (ADR-1191, rule E-87; inventory V39): one read of the
    sub-tasks with the values they hold now (`_FOLLOWERS`), one append of all their audit rows - the task's own row
    the request keeps (`agent_hub.audit.chain.held`) first, then theirs in the order of their creation, as one append
    per sub-task wrote them - and one read of their frames. The database moved them in the request's update of the
    task, also per statement: the trigger `task_subtask_topic` moves, keeps and numbers all of them at once (migration
    `20261221202327_task_followers_set_based`); the request takes no lock here beyond the audit lock its first audit
    row takes."""
    del previous
    before = _BEFORE.get({})
    _BEFORE.set({})
    if TOPIC not in changed and PARENT_ID not in changed:
        return
    children = [(TaskRow(*row[:6]), tuple(row[6:])) for row in connection.execute(_FOLLOWERS, (task.id,)).fetchall()]
    if not children:
        return
    if TOPIC in changed:
        topic = changed[TOPIC]
        moved = {TOPIC: None if topic is None else str(topic), "cause": PARENT_MOVED}
        append_audits(
            connection,
            [
                audit_row(actor, "task.fields", child, now, detail={**moved, **_changed(before.get(child.id), after)})
                for child, after in children
            ],
        )
    framed = rows.tasks_json(connection, [child.id for child, _after in children])
    for child, _after in children:
        effects.org_frame(child.org_id, "task", framed.get(child.id) or {})


def _changed(before: tuple[Any, ...] | None, after: tuple[Any, ...]) -> dict[str, Any]:
    """Each value of `_FOLLOWED` - the status code, `status_id`, `resolution_id`, `key_number` - that differs between
    `before` (as the request found it) and `after`, with its new value."""
    return {
        name: value if name in (STATUS, KEY_NUMBER) or value is None else str(value)
        for name, old, value in zip(_FOLLOWED, before or (None,) * len(_FOLLOWED), after, strict=True)
        if old != value
    }


def _followed(connection: Connection, task: UUID, before: tuple[Any, ...] | None) -> dict[str, Any]:
    """What the triggers changed on a task with its topic (`_changed`), read now."""
    after = cast(tuple[Any, ...], connection.execute(_STATE, ([task],)).fetchone())[1:]
    return _changed(before, after)


def audit_detail(connection: Connection, task: TaskRow, changed: Mapping[str, Any]) -> dict[str, Any]:
    """The task's own part of its audit row `task.fields` (`agent_hub.tasks.fields.TASK_DETAIL`), for a move to another
    topic: every value of `_FOLLOWED` the triggers changed on the task and the request's own fields do not name
    already - the number of its key that the move ended or gave (`key_number`, null: none now), a status or resolution
    the workflow of the new topic set without the request naming it."""
    if TOPIC not in changed:
        return {}
    found = _followed(connection, task.id, _BEFORE.get({}).get(task.id))
    return {name: value for name, value in found.items() if name not in changed}

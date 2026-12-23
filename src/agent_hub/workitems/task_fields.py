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
  it after the request: the request answers once the task is written and its follow recorded, and the job
  `workitems.follow` moves the sub-tasks with their audit rows and frames (`agent_hub.workitems.follow`, inventory
  V39). A move whose sub-tasks find no key number left in the new topic is `409 conflict`, `keys_exhausted`, as
  before. While the follow runs, a request that would change a sub-task's topic - its type, its parent - is `409
  conflict`, `follow_running`: the sub-task is moved by the job, never also by a person's write in between; every
  other write of the sub-task lands and leaves its topic to the job. A write does what it names: a write of a
  sub-task that names no field of the hierarchy (`store.HIERARCHY_FIELDS`) never gives it its parent's topic, whatever
  the follow's state (none, running, failed, done) - that is the job's work, or that of a write naming the
  hierarchy, which takes `TREE_LOCK` before the sub-task's row (review of #1957: a plain write that added the topic
  waited for the trees' lock after its row's, and one of a sub-task a failed follow left behind was refused).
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

from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow
from agent_hub.tasks.fields import Connection, TaskField, check_code, optional_id
from agent_hub.workitems import follow, store
from agent_hub.workitems.codes import COLORS, CUSTOM, DEFAULT, EPIC, SUBTASK, TYPES, above

ISSUE_TYPE, TYPE_ID, PARENT_ID, COLOR, TOPIC = "issue_type", "type_id", "parent_id", "color", "topic_id"
CHILDREN_MAX = 500
"""The most children a parent holds (the scope `task` of `detail.quota`, as the links of a task)."""
PARENT_MOVED = follow.PARENT_MOVED
"""`cause` of the audit row of a sub-task that followed its parent to another topic."""
FOLLOW_RUNNING = "follow_running"
"""`detail.reason` of `409 conflict` for a write that would change the topic of a sub-task while its parent's follow
runs."""
STATUS, STATUS_ID, RESOLUTION_ID, KEY_NUMBER = "status", "status_id", "resolution_id", "key_number"
SPRINT_ID = "sprint_id"
"""The sprint a task leaves with a move to another topic (the trigger `task_tree_sprint`, ADR-906 section 4, WM-07)."""
_RETOPIC = frozenset({ISSUE_TYPE, TYPE_ID, PARENT_ID, TOPIC})
"""The fields whose write gives a sub-task a topic (the trigger `task_tree` sets its parent's)."""
_BEFORE: ContextVar[dict[UUID, tuple[Any, ...]]] = ContextVar("workitems_before")
"""What a request that moves a task to another topic found on the task before it is applied: the values of
`follow.FOLLOWED`, compared afterwards by `audit_detail`, so the task's audit row names every value the triggers
changed (invariant 5: the workflow of the new topic sets a status and a resolution, `task_key_assign` ends and gives
keys). One request runs in one thread from `settle` to `after_update`."""
FROM_PARENT = "from_parent_id"
"""The parent a task left, in the audit row `task.fields` of a request that gives it another parent (`audit_detail`)."""
_LEFT: ContextVar[UUID | None] = ContextVar("workitems_left")
"""The parent of the task as the request found it (`settle`), named by `audit_detail` when the request changes it. One
request runs in one thread from `settle` to `audit_detail`."""
_DEFERRED: ContextVar[int] = ContextVar("workitems_deferred", default=0)
"""The sub-tasks a request's move leaves to the job (`settle`), recorded by `after_update`."""
_STATE = f"SELECT t.id, {follow.VALUES} FROM hub.task t WHERE t.id = ANY(%s::uuid[])"
_TOPIC = "SELECT topic_id FROM hub.task WHERE id = %s"
"""The topic of a task as the request left it (the follow of a move under another epic names it)."""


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
    that moves the task to another topic keeps what the task holds before (`_BEFORE`): the triggers change its status,
    resolution and key with the move. Its sub-tasks without the new topic follow after the request (`follow.defer`,
    recorded by `after_update`), in both switch states: the move of a parent answers within the bound however many
    sub-tasks it has (ADR-1191 section 6, a repair is never behind a feature switch)."""
    result = _settled(connection, task, current, changes, on)
    _LEFT.set(current[PARENT_ID])
    moved = TOPIC in result and result[TOPIC] != current[TOPIC]
    found = connection.execute(_STATE, ([task.id],)).fetchall() if moved else []
    _BEFORE.set({row[0]: row[1:] for row in found})
    deferred = follow.subtasks_off_topic(connection, task.id, result[TOPIC]) if moved else 0
    if deferred:
        follow.defer(connection, task.id)
    _DEFERRED.set(deferred)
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
    parent = current[PARENT_ID]
    # a write does what it names (module docstring): only a request that names a field of the hierarchy - and so took
    # `TREE_LOCK` before the task's row (`store.lock_fields`) - may give a sub-task its parent's topic; any other write
    # leaves the topic as it is, whatever its parent's follow, and never takes the trees' lock after its row's
    named = bool(set(changes) & store.HIERARCHY_FIELDS)
    # the sub-task's topic is the job's to give while its parent's follow runs: a write that would change it is
    # refused, and every other hierarchy write leaves it as it is (`_tree`); read under `TREE_LOCK`, which the
    # parent's move holds until its commit, so the follow and the parent's topic are read in one state
    following = named and parent is not None and follow.running(connection, parent)
    retopic = following and any(name in result and result[name] != current[name] for name in _RETOPIC)
    if retopic and store.level_of(connection, task.org_id, current[ISSUE_TYPE], current[TYPE_ID]) == SUBTASK:
        raise HubError("conflict", detail={"reason": FOLLOW_RUNNING})
    kind, own, level = _type(connection, task, current, result)
    topic = _tree(connection, task, current, result, level, retopic=named and not following)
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
    connection: Connection,
    task: TaskRow,
    current: Mapping[str, Any],
    result: dict[str, Any],
    level: str,
    *,
    retopic: bool,
) -> UUID | None:
    """The task's parent checked against its level, and the topic the task has once the request is applied: a
    sub-task takes its parent's (module docstring) when the request may give it (`retopic`: it names a field of the
    hierarchy and its parent's follow does not run); otherwise the request leaves the sub-task's topic as it is, and
    the job, or a write that names the hierarchy, gives it."""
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
    if parent_topic != current[TOPIC] and retopic:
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
    """The sub-tasks of a request that moved the task: a move to another topic leaves them to the job - the request
    records their follow (`follow.record`, refused with `keys_exhausted` when the new topic has no number left for
    them, `follow.room`), and the job moves them with their audit rows and frames (`agent_hub.workitems.follow`); a
    move under another epic changes the epic every sub-task derives when its row is read (stored nowhere), so the
    follow owes their frames (`frames`), which the job sends, and no client keeps a row with a stale epic. `previous`
    and `effects` are not needed: the request sends no frame of a sub-task.

    The request's work does not grow with the sub-tasks (ADR-1191, rule E-87; inventory V39): it writes one row of
    `hub.task_follow`, whatever their number (500 frames read and sent in the request took a move under another epic
    over 100 ms on a work VM)."""
    del previous, effects
    _BEFORE.set({})
    deferred = _DEFERRED.get()
    _DEFERRED.set(0)
    # a move whose sub-tasks follow, or one that finds a follow still running (it names the parent's topic now) or a
    # failed one (the next move starts a new follow: a failed one never stays the answer after a move)
    moved = TOPIC in changed and (deferred > 0 or follow.unfinished(connection, task.id))
    reparented = PARENT_ID in changed and follow.has_subtasks(connection, task.id)
    if not (moved or reparented):
        return
    if moved:
        follow.room(connection, task.org_id, changed[TOPIC], deferred)
    topic = changed[TOPIC] if TOPIC in changed else _topic(connection, task.id)
    follow.record(connection, task, topic, actor, now, frames=reparented)
    if moved and not deferred:
        # nothing is off the new topic: the new follow ends `done` in the request, unless frames are owed
        follow.settled(connection, task.id, now)


def _topic(connection: Connection, task: UUID) -> UUID | None:
    return cast(UUID | None, cast(tuple[Any], connection.execute(_TOPIC, (task,)).fetchone())[0])


def _followed(connection: Connection, task: UUID, before: tuple[Any, ...] | None) -> dict[str, Any]:
    """What the triggers changed on a task with its topic (`follow.changed`), read now."""
    after = cast(tuple[Any, ...], connection.execute(_STATE, ([task],)).fetchone())[1:]
    return follow.changed(before, after)


def audit_detail(connection: Connection, task: TaskRow, changed: Mapping[str, Any]) -> dict[str, Any]:
    """The task's own part of its audit row `task.fields` (`agent_hub.tasks.fields.TASK_DETAIL`). For a new parent: the
    parent the task left (`FROM_PARENT`, null: none), as `settle` read it - so a reader of the audit chain knows whose
    child the task was without reading its history (`agent_hub.automation.engine`, the trigger `children_done`). For a
    move to another topic: every value of `_FOLLOWED` the triggers changed on the task and the request's own fields do
    not name already - the number of its key that the move ended or gave (`key_number`, null: none now), a status or
    resolution the workflow of the new topic set without the request naming it."""
    detail: dict[str, Any] = {}
    if PARENT_ID in changed:
        left = _LEFT.get(None)
        detail[FROM_PARENT] = None if left is None else str(left)
    if TOPIC in changed:
        found = _followed(connection, task.id, _BEFORE.get({}).get(task.id))
        detail.update({name: value for name, value in found.items() if name not in changed})
    return detail

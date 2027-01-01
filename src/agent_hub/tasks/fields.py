"""The ticket fields of a task (E-41, ADR-107 sections 1, 2 and 5): status, urgency, person and topic.

The hub holds IDs and codes only; title, description, GitHub organisation, repository and topic names stay sealed
(`task.meta`, `topic.profile`).

- `status` is `todo`, `inProgress` or `completed`; closed ⇔ completed (the trigger of migration 0044 keeps it on
  every write). `urgency` is `low`, `normal` (the default), `high` or `urgent`.
- `assignee_id` names an active user member of the task's organization (a person or an agent account; ADR-071),
  `topic_id` a topic of the organization: the `ref` of a `topic.profile` event in its org scope. Anything else is
  `400 request_invalid` with the pointer.
- `update` (`PUT /v1/tasks/{task}/fields`, `task:write`): at least one field; the changed values are stored and audited
  (`task.fields`, the new values); a change to `completed` closes the task like `POST /v1/tasks/{task}/close` (live
  sessions stop, audit `task.close`), `todo` or `inProgress` on a closed task reopens it without an agent (state
  `idle`, a transition by the user). A status never starts an agent; the first prompt does
  (`agent_hub.tasks.service.add_prompt`, which moves `todo` to `inProgress`). Repeating the stored values changes
  nothing. A changed status or person refreshes the attention record: a `todo` task without an agent that is
  assigned to another person than its owner waits for that person (`needs_decision/assigned`, ADR-351).

**The fields are an extension point** (ADR-906, work package WM-01; ADR-027 section 4: files are added, lists are never
edited): an area registers the fields of its columns as `agent_hub/<area>/task_fields.py:FIELDS`, a mapping from the
field's name - its key in the request and its column of `hub.task` - to a `TaskField`. The four fields above are the
entries of the tasks area (`agent_hub.tasks.task_fields`). An entry names the JSON types of its value and its form
check (`parse`), its check against the stored data under the task's row lock (`check`), its value in the audit row
`task.fields` (`audit`), whether a change of it notifies the task's watchers and with which kind (`notifies`,
`notify_kind`; while `work_management` is on, `put_fields` compares the stored values before and after its write and
hands the difference to `agent_hub.watchers.changes`, ADR-906 section 9), what a move of the task to another topic
does to it (`topic_move`) and the feature it belongs to (`feature`, `agent_hub.features`).
An entry may also say that it is written after the status change of its request (`after_status`): the two fields of
the workflows area, `status_id` and `resolution_id` (ADR-906 section 1, `agent_hub.workflows.task_fields`), which the
trigger of the task's row judges against its category. With them `status` is the category of a task's status: while
the feature `work_management` is on, `update` settles the status of a request in the workflow of the task's topic
first, with its transition and conditions (`agent_hub.workflows.status`); while it is off a status code is written as
before the feature.
`requested` checks a request body against the registered fields, `update` applies it. The refusals of `requested` are
`400 request_invalid` with these pointers: a name that is no registered field points at the body (`""`: the name of
an unknown field is request text and is never repeated), and so does an empty body; a registered field whose feature
is off in the hub's environment points at the field (`/<name>`), like a value of another JSON type than the field's
and a value its `parse` refuses. So a switched-off field is told apart from an unknown name, not from a malformed
value.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention import store as attention_store
from agent_hub.audit.chain import held, hold
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.features import FEATURES, WORK_MANAGEMENT, Switches
from agent_hub.http.context import HubContext
from agent_hub.orgs import rights
from agent_hub.registry import ExtensionPoint, RegistryError, callables, merge_mappings
from agent_hub.sessions import rows
from agent_hub.sessions.derive import CLOSED, IDLE
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import (
    LINKS_SIGNAL,
    Actor,
    TaskRow,
    audit,
    audit_row,
    close_task,
    lock_task,
    write_state,
)

Connection = psycopg.Connection[Any]
STATUSES = ("todo", "inProgress", "completed")
URGENCIES = ("low", "normal", "high", "urgent")
TODO, IN_PROGRESS, COMPLETED = STATUSES
NONE = "none"
"""The filter value of a list for a task without a person or without a topic."""
STATUS, TOPIC = "status", "topic_id"
"""The two fields `update` itself knows: a status closes or reopens the task, a topic moves it."""
STATUS_ID, STATUS_AT = "status_id", "status_at"
"""The own status of a task in the workflow of its topic and the time of its last status change (ADR-906 section 1):
`update` times a change of either the category or the own status with the hub's clock."""
STATUS_KEPT = "status_kept"
"""The key of a `task.fields` row whose `status_id` is the own status a move to another topic kept, unchanged (always
`true`, else absent): the reports read the status after the move from that `status_id` (ADR-906 section 7), and the
rules see no status change in it (`agent_hub.automation.engine`, ADR-906 section 8)."""
TASK_FIELDS = ExtensionPoint("task_fields", "FIELDS")
TASK_SETTLE = ExtensionPoint("task_fields", "settle")
"""An area's check of a whole request (`settle(connection, task, current, changes, on)`, beside its `FIELDS`): the
fields of one request that only together have a meaning - a type with its parent, a parent with its topic (ADR-906
section 2, `agent_hub.workitems.task_fields`) - and the request as it is then applied; `on` says whether the feature
`work_management` is on."""
TASK_AFTER = ExtensionPoint("task_fields", "after_update")
"""An area's step after a request changed a task (`after_update(connection, task, changed, now, actor, effects, *,
previous)`): the audit rows and frames of the other tasks the triggers of the row changed with it (ADR-906 section 2:
the sub-tasks that follow their parent), and the decision of the access made again for a changed urgency (ADR-1148
section 4 point 3). `changed` holds the new value of every field the request changed, `previous` the stored value of
each of them before the request."""
TASK_FINISH = ExtensionPoint("task_fields", "finish")
"""An area's last step of a request of `PUT /v1/tasks/{task}/fields` (`finish(connection, now, actor)`), after every
other write and audit row of the request, the watchers' included: ADR-906 section 3, the one spread row of a move
(`agent_hub.boards.task_fields`), which so stands after every row a reader can see, whatever order the areas' other
steps ran in."""
TASK_DETAIL = ExtensionPoint("task_fields", "audit_detail")
"""An area's part of the task's own audit row `task.fields` (`audit_detail(connection, task, changed)`, a mapping of
flat values): what the triggers of the row changed on the task itself with the request, which is no field of it (ADR-906
section 2: the number of its key, which `task_key_assign` ends or gives when the task changes its topic), so the row
names every stored change the request made."""
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
"""A field's name: it is written into the statement as the column of `hub.task`."""
ACTING: ContextVar[Actor | None] = ContextVar("task_fields_acting", default=None)
"""Who sends the request `update` applies, for an area's `settle` that judges a value by what the actor may read
(ADR-906 section 3: the anchor of a move, `agent_hub.boards.task_fields`); `update` sets it while the areas settle the
request (`TASK_SETTLE`), None outside."""


def _invalid(*pointers: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": list(pointers)})


def audit_text(value: Any) -> Any:
    """The default value of a field in the audit row `task.fields`: its text, null for none (codes and IDs only)."""
    return None if value is None else str(value)


@dataclass(frozen=True)
class TaskField:
    """One field of `PUT /v1/tasks/{task}/fields` (module docstring).

    A package that adds a field whose value must stay in step with the task's topic states in its pull request which
    mechanism keeps it so: `topic_move` here, which holds only for this route, or a trigger on `hub.task`, which
    holds for every writer (the hub itself, a job, the code of the previous release); a value every writer must keep
    needs the trigger, and `topic_move` is then at most the route's way to audit the change."""

    parse: Callable[[Any, str], Any]
    """The stored value of the request's value, or `400 request_invalid` with the pointer it is given."""
    types: tuple[type, ...] = (str,)
    """The JSON types a value that is not null may have; another one is a form error of the body."""
    check: Callable[[Connection, TaskRow, Any, str], None] | None = None
    """The check of a parsed value against the stored data, on the locked task (`request_invalid` with the pointer)."""
    audit: Callable[[Any], Any] = audit_text
    """The value in the detail of the audit row `task.fields`: codes, IDs and numbers only, never a text."""
    notifies: bool = False
    """A change of the field notifies the task's watchers (ADR-906 section 9, `agent_hub.watchers.changes`)."""
    notify_kind: str | None = None
    """The notification kind that tells the watchers of a change of the field; None: the general kind
    `task.changed`. A field that holds a status names `task.status` (`agent_hub.watchers.notification_kinds`)."""
    topic_move: Callable[[Connection, TaskRow, UUID | None], Any] | None = None
    """The field's value after a move of the task to another topic (or to none) that does not name the field itself;
    None: a move leaves the field as it is."""
    feature: str | None = None
    """The feature of `agent_hub.features.FEATURES` the field belongs to; None: always taken."""
    after_status: bool = False
    """The field is written after the status change of its request, in one statement with the other fields of this
    kind: a trigger of `hub.task` judges it against the category the row has (ADR-906 section 1: `status_id` and
    `resolution_id`, `agent_hub.workflows.task_fields`)."""


_lock = threading.Lock()
_state: dict[str, dict[str, TaskField]] = {}


def configure(found: Mapping[str, TaskField] | None = None) -> dict[str, TaskField]:
    """Set the fields (None discovers `<area>/task_fields.py:FIELDS`, areas in sorted order) and return them."""
    known = dict(merge_mappings(TASK_FIELDS) if found is None else found)
    for name, entry in known.items():
        if not isinstance(name, str) or NAME_RE.fullmatch(name) is None or not isinstance(entry, TaskField):
            raise RegistryError("task_fields.py FIELDS must map column names to TaskField entries")
        if entry.feature is not None and entry.feature not in FEATURES:
            raise RegistryError(f"task_fields.py FIELDS: {name} names no feature of agent_hub.features")
    with _lock:
        _state["fields"] = known
        _hooks["settle"] = [hook for _area, hook in callables(TASK_SETTLE)] if found is None else []
        _hooks["after"] = [hook for _area, hook in callables(TASK_AFTER)] if found is None else []
        _hooks["detail"] = [hook for _area, hook in callables(TASK_DETAIL)] if found is None else []
        _hooks["finish"] = [hook for _area, hook in callables(TASK_FINISH)] if found is None else []
    return known


_hooks: dict[str, list[Callable[..., Any]]] = {}


def registered() -> dict[str, TaskField]:
    """The registered fields by name. The app discovers them when it is built (`agent_hub.app.create_app`), so no
    request imports a module on the event loop; code that runs without an app discovers them on first use."""
    found = _state.get("fields")
    return found if found is not None else configure()


def hooks(name: str) -> list[Callable[..., Any]]:
    """The discovered `settle`, `after`, `detail` or `finish` steps of the areas (`TASK_SETTLE`, `TASK_AFTER`,
    `TASK_DETAIL`, `TASK_FINISH`), found with the fields."""
    registered()
    return _hooks.get(name, [])


def optional_id(value: Any, pointer: str) -> UUID | None:
    """None, or an ID in canonical UUID form (`400 request_invalid` with the pointer otherwise): the body form of
    `agent_hub.events.routes.parse_uuid`, which decides what a canonical ID is; a value that is no text is refused
    here, because a body may carry any JSON type."""
    from agent_hub.events.routes import parse_uuid  # noqa: PLC0415 - the events area imports this module's area

    if value is not None and not isinstance(value, str):
        raise _invalid(pointer)
    try:
        return parse_uuid(value)
    except ValueError:
        raise _invalid(pointer) from None


def _not_taken(entry: TaskField, value: Any, switches: Switches) -> bool:
    """Whether the hub does not take `value` for the field at all: its feature is off here, or the value has another
    JSON type than the field's."""
    if entry.feature is not None and not switches.enabled(entry.feature):
        return True
    return value is not None and type(value) not in entry.types


def requested(body: Mapping[str, Any], switches: Switches) -> dict[str, Any]:
    """The fields a request body names, checked for their form, in the order of the registered fields
    (`400 request_invalid`, the pointers of the module docstring): an empty body and a name that is no registered
    field point at the body (`""`), a value of another JSON type than its field's and a field whose feature is off in
    this hub's environment at the field (`/<name>`), all of them in one refusal; then each value is parsed, and the
    first one out of form is refused with its pointer."""
    known = registered()
    named = [name for name in known if name in body]
    pointers = [f"/{name}" for name in named if _not_taken(known[name], body[name], switches)]
    if not body or len(named) != len(body):
        pointers.append("")
    if pointers:
        raise _invalid(*pointers)
    return {name: known[name].parse(body[name], f"/{name}") for name in named}


def check_code(value: object, allowed: tuple[str, ...], pointer: str) -> str:
    """A code of `allowed` (`400 request_invalid` with the pointer otherwise)."""
    if not isinstance(value, str) or value not in allowed:
        raise _invalid(pointer)
    return value


def check_assignee(connection: Connection, org_id: UUID, user: UUID | None, pointer: str) -> None:
    """None, or an active user member of the organization (an admin or a member, never a device)."""
    if user is not None and rights.org_role(connection, org_id, user) not in ("admin", "member"):
        raise _invalid(pointer)


def topic_known(connection: Connection, org_id: UUID, topic: UUID) -> bool:
    """The organization has the topic: a `topic.profile` event with that `ref` in its org scope."""
    found = connection.execute(
        "SELECT 1 FROM hub.event WHERE kind = 'topic.profile' AND ref = %s AND scope_id = %s LIMIT 1",
        (str(topic), org_id),
    ).fetchone()
    return found is not None


def check_topic(connection: Connection, org_id: UUID, topic: UUID | None, pointer: str) -> None:
    """None, or a topic of the organization."""
    if topic is not None and not topic_known(connection, org_id, topic):
        raise _invalid(pointer)


def stored(connection: Connection, task_id: UUID) -> dict[str, Any]:
    """The stored value of every registered field of a task."""
    names = tuple(registered())
    row = cast(
        tuple[Any, ...],
        connection.execute(f"SELECT {', '.join(names)} FROM hub.task WHERE id = %s", (task_id,)).fetchone(),
    )
    return dict(zip(names, row, strict=True))


def _detail(changes: Mapping[str, Any]) -> dict[str, Any]:
    """The detail of the audit row `task.fields`: each changed field with its entry's audit value."""
    known = registered()
    return {name: known[name].audit(value) for name, value in changes.items()}


def _kept_status(changed: Mapping[str, Any], current: Mapping[str, Any], written: Mapping[str, Any]) -> dict[str, Any]:
    """The own status after a move to another topic the request did not name a status for, for the audit row
    `task.fields`, so the audit alone tells the status after the move (the reports' projection, ADR-906 section 7); a
    move whose row names no `status_id` left the task in the default status of its category. When the move kept the
    status it had before (`agent_hub.workflows.status.Place.keeps`), the row also names `STATUS_KEPT`, so a reader tells
    a kept status from one the move changed - no rule sees a status change in it (ADR-906 section 8)."""
    if TOPIC in changed and STATUS_ID not in changed and written.get(STATUS_ID) is not None:
        found: dict[str, Any] = {STATUS_ID: registered()[STATUS_ID].audit(written[STATUS_ID])}
        if written[STATUS_ID] == current[STATUS_ID]:
            found[STATUS_KEPT] = True
        return found
    return {}


def initial(urgency: str, assignee_id: UUID | None, topic_id: UUID | None) -> dict[str, Any]:
    """The initial ticket fields of a new task for the detail of its audit `task.create`, codes and IDs only (ADR-455
    section 1: the first entry of the task's history; the status of a new task follows from the row itself)."""
    return _detail({"urgency": urgency, "assignee_id": assignee_id, "topic_id": topic_id})


def _after_move(connection: Connection, task: TaskRow, changes: Mapping[str, Any]) -> dict[str, Any]:
    """`changes` of a request that moves the task to another topic, with the value every other registered field takes
    through the move (`TaskField.topic_move`); a field the request names itself keeps the request's value."""
    moved = dict(changes)
    for name, entry in registered().items():
        if entry.topic_move is not None and name not in changes:
            moved[name] = entry.topic_move(connection, task, changes[TOPIC])
    return moved


def _settled(  # noqa: PLR0917 - the parts of one request, as `update` holds them
    connection: Connection,
    task: TaskRow,
    current: Mapping[str, Any],
    changes: Mapping[str, Any],
    workflows: bool,
    actor: Actor,
) -> Mapping[str, Any]:
    """The request as it is applied: its status settled in the workflow of the task's topic while the feature is on
    (`agent_hub.workflows.status.settle`), then each area's check of the whole request (`TASK_SETTLE`), with `ACTING`
    naming the actor."""
    if workflows:
        from agent_hub.workflows.status import settle  # noqa: PLC0415 - the workflows area imports this module

        changes = settle(connection, task, current, changes)
    token = ACTING.set(actor)
    try:
        for step in hooks("settle"):
            changes = step(connection, task, current, changes, workflows)
    finally:
        ACTING.reset(token)
    return changes


def _write_plain(connection: Connection, task_id: UUID, plain: Mapping[str, Any], activity: datetime | None) -> None:
    """The changed fields that are neither the status nor written after it, in one statement - with the task's
    activity at `activity` where it is given (None: `update` writes the activity on its own, after the status)."""
    if not plain:
        return
    assignments = ", ".join(f"{name} = %s" for name in plain)
    values = tuple(plain.values())
    if activity is not None:
        assignments += ", last_activity_at = GREATEST(last_activity_at, %s)"
        values += (activity,)
    connection.execute(f"UPDATE hub.task SET {assignments} WHERE id = %s", (*values, task_id))


def update(
    connection: Connection,
    task: TaskRow,
    changes: Mapping[str, Any],
    *,
    now: datetime,
    actor: Actor,
    effects: Effects,
    current: Mapping[str, Any],
    workflows: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """`PUT /v1/tasks/{task}/fields` on a locked, writable task (module docstring); the caller checked the values'
    form (`requested`), this runs each named field's check against the stored data (person and topic against the
    organization), applies what a move to another topic does to the other fields and stops the sessions of a
    completed task through `stop`. `workflows` (the feature `work_management` is on): the status of the request is
    settled in the workflow of the task's topic first, with its transition and conditions
    (`agent_hub.workflows.status.settle`, ADR-906 section 1); without it a status code is written as before the
    feature and the row's trigger leaves the task in the default status of its category. `current` is the stored value
    of every registered field (`stored`) as the caller read it under the task's row lock. The answer is the task row
    of the request's frame and the stored value of every registered field after the write (`_written`, read once every
    write of the task's row is done), None when the request changed nothing."""
    known = registered()
    for name, value in changes.items():
        check = known[name].check
        if check is not None:
            check(connection, task, value, f"/{name}")
    changes = _settled(connection, task, current, changes, workflows, actor)
    if TOPIC in changes and changes[TOPIC] != current[TOPIC]:
        changes = _after_move(connection, task, changes)
    changed = {name: value for name, value in changes.items() if current[name] != value}
    if not changed:
        unchanged()
        return None
    late = {name: value for name, value in changed.items() if known[name].after_status}
    plain = {name: value for name, value in changed.items() if name != STATUS and name not in late}
    status = changed.get(STATUS)
    # a request of plain fields alone (a move in the rank, a new urgency or topic) writes its activity in the same
    # statement: nothing runs between the two writes then, and no trigger watches `last_activity_at`
    alone = bool(plain) and status is None and not late and "assignee_id" not in changed
    _write_plain(connection, task.id, plain, now if alone else None)
    if status == COMPLETED:
        task = close_task(connection, task, now, actor, effects)
        from agent_hub.tasks.service import stop_sessions  # noqa: PLC0415 - the service imports this module

        stop_sessions(connection, task, now, actor, effects)
        # a person closed it, or a rule acting for the person who saved it (the hub, ADR-906 section 8)
        audit(connection, actor, "task.close", task, now, detail={"by": "hub" if actor.kind == "hub" else "user"})
    elif status is not None:
        if task.state == CLOSED:
            task = write_state(connection, task, IDLE, None, now, actor=actor, effects=effects)
        connection.execute("UPDATE hub.task SET status = %s, status_at = %s WHERE id = %s", (status, now, task.id))
    if late:
        # after the category is written: the row's trigger judges these against it (`TaskField.after_status`)
        # and a changed status is timed with the hub's clock, like the category above
        timed = {**late, STATUS_AT: now} if STATUS_ID in late else late
        assignments = ", ".join(f"{name} = %s" for name in timed)
        connection.execute(f"UPDATE hub.task SET {assignments} WHERE id = %s", (*timed.values(), task.id))
    if status != COMPLETED and (status is not None or "assignee_id" in changed):
        # reopened without an agent the record leaves `done/closed` (ADR-108); a `todo` task of another person than
        # its owner waits for that person (`needs_decision/assigned`, ADR-351), status and person decide it
        attention_store.refresh(connection, task.id, now, effects)
    _signal_person(task, changed, effects)
    if not alone:
        connection.execute(
            "UPDATE hub.task SET last_activity_at = GREATEST(last_activity_at, %s) WHERE id = %s", (now, task.id)
        )
    written = _written(connection, task.id)
    detail = {**_detail(changed), **_kept_status(changed, current, written[1])}
    for step in hooks("detail"):
        detail.update(step(connection, task, changed))
    # kept for the request's next append inside `put_fields` (`agent_hub.audit.chain.held`): a move appends it with its
    # spread row in one append, at its place in the chain
    hold(connection, audit_row(actor, "task.fields", task, now, detail=detail))
    effects.org_frame(task.org_id, "task", written[0])
    previous = {name: current[name] for name in changed}
    for step in hooks("after"):
        step(connection, task, changed, now, actor, effects, previous=previous)
    return written


def _signal_person(task: TaskRow, changed: Mapping[str, Any], effects: Effects) -> None:
    """Another person of the task is another person of its pull request links, in the stored lists and figures too:
    their pass begins after the commit (`agent_hub.contexts.signals`)."""
    if "assignee_id" in changed:
        effects.signal(LINKS_SIGNAL, task_id=task.id)


def _written(connection: Connection, task_id: UUID) -> tuple[dict[str, Any], dict[str, Any]]:
    """The task row in the API form (`rows.task_json`) and the stored value of every registered field (`stored`), in
    one read of the written row (ADR-1191)."""
    names = tuple(registered())
    found = cast(
        tuple[Any, ...],
        connection.execute(
            f"SELECT {rows.TASK_COLUMNS}, {', '.join(f't.{name}' for name in names)} FROM hub.task t WHERE t.id = %s",
            (task_id,),
        ).fetchone(),
    )
    return rows.task_row_json(found[: -len(names)]), dict(zip(names, found[-len(names) :], strict=True))


def put_fields(
    context: HubContext, user: UUID, task_id: UUID, changes: Mapping[str, Any]
) -> tuple[dict[str, Any], Effects]:
    """The route's transaction: the answer `{task}` and the effects to send after the commit."""
    from agent_hub.boards import ranks  # noqa: PLC0415 - the boards area imports this module
    from agent_hub.tasks.service import writable  # noqa: PLC0415 - the service imports this module
    from agent_hub.workitems import store as trees  # noqa: PLC0415 - the hierarchy's area imports this module

    now = context.clock()
    effects = Effects()
    switches = context.config.features
    # a deadlock of a request that moves the task in the rank and touches neither hierarchy nor keys is `409 conflict`
    # with the reason of the rank (`agent_hub.boards.ranks.concurrent`), every other one with that of the hierarchy
    named = set(changes)
    rank_only = trees.RANK_FIELD in named and not named & (trees.HIERARCHY_FIELDS | trees.KEY_FIELDS)
    guard = ranks.concurrent() if rank_only else trees.concurrent()
    with guard, context.pool.connection() as connection, connection.transaction():
        # the right first, without a lock (the answers of `task_for_write`: `404` unknown, `403` without the right), so
        # a caller who may not write the task takes no lock of its workgroup or organization; then the write
        # (`write_checked`). The right is checked once: a second check before the row lock (as `task_for_write` would
        # make it) guards nothing the first does not
        place = writable(connection, user, task_id)
        written = write_checked(
            connection, switches, task_id, place, changes, now=now, actor=Actor("user", user), effects=effects
        )
        # the answer is the row of the frame: what runs after its read writes no column of the task - the areas' after
        # steps write other tasks (`TASK_AFTER`), the watchers their own rows, the finish steps audit rows - so a
        # second read would read the same row (ADR-1191); a request that changed nothing reads it here
        body = {"task": rows.task_json(connection, task_id) if written is None else written[0]}
    return body, effects


def write_checked(
    connection: Connection,
    switches: Switches,
    task_id: UUID,
    place: tuple[UUID, UUID],
    changes: Mapping[str, Any],
    *,
    now: datetime,
    actor: Actor,
    effects: Effects,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The write of `PUT /v1/tasks/{task}/fields` once the right of the actor was checked (`place`, the task's
    `(workgroup, organization)` as that check read it): the fields route for a person, and the action of a rule for
    the person who last saved it (`agent_hub.automation.engine`, ADR-906 section 8: a rule's change goes through the
    same hub functions a person's change goes through). Steps 1, 2 and 2b of `agent_hub.workitems.store.LOCK_ORDER`
    before the task's row and the audit lock - only a write that names a field of the hierarchy, the keys or the rank
    takes them -, then the task's row, `update`, the watchers and the areas' last steps. The answer is that of
    `update`. `actor` is the person of the request (`user`), or the hub for a rule's change, which leaves nobody out of
    the watchers' notifications."""
    from agent_hub.boards import ranks  # noqa: PLC0415 - the boards area imports this module
    from agent_hub.watchers import changes as watched  # noqa: PLC0415 - the watchers area imports this module
    from agent_hub.workitems import store as trees  # noqa: PLC0415 - the hierarchy's area imports this module

    named = set(changes)
    trees.lock_fields(connection, changes, place)
    # a move in the rank writes a key of the task (`task_rank_unique`): its row `FOR UPDATE` from the start, after the
    # audit lock and without waiting (`taskstate.KEY_ROWS`; held by another transaction: `409 conflict`, `rank`, which
    # the web client sends again by itself, at most twice: `withRankResend` of `web/src/core/work/dnd.ts`), never
    # a writer's lock that the update would upgrade while holding it
    key = trees.RANK_FIELD in named
    with ranks.concurrent() if key else nullcontext():
        task = cast(TaskRow, lock_task(connection, task_id, key=key))
    before = watched.snapshot(connection, switches, task_id)
    on = switches.enabled(WORK_MANAGEMENT)
    # the stored values the watchers' snapshot read under the row lock are the ones `update` starts from
    current = stored(connection, task_id) if before is None else before[0]
    # the task's own audit row joins the request's next append, or is appended at the end of the block: one append
    # for it and a move's spread row (`agent_hub.audit.chain.held`)
    with held(connection):
        written = update(
            connection, task, changes, now=now, actor=actor, effects=effects, workflows=on, current=current
        )
        # the watchers hear of the change, and a new assignee watches the task (ADR-906 section 9); they compare
        # with the values `update` read with the frame's row
        after = None if written is None else written[1]
        person = actor.id if actor.kind == "user" else None
        watched.changed(
            connection, switches, task, before, user=person, now=now, effects=effects, after=after, actor=actor
        )
        # the areas' last steps, after every other row of the request (`TASK_FINISH`)
        for step in hooks("finish"):
            step(connection, now, actor)
    return written


def start_progress(connection: Connection, task_id: UUID) -> bool:
    """A captured task got its agent (its first main session): `todo` becomes `inProgress`; whether it changed."""
    found = connection.execute(
        "UPDATE hub.task SET status = 'inProgress' WHERE id = %s AND status = 'todo' RETURNING id", (task_id,)
    ).fetchone()
    return found is not None

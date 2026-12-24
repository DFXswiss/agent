"""The status of a task in the workflow of its topic (ADR-906 section 1; work package WM-02): the hub's enforcement
of a status change and its answer of the moves a task may take.

**What a task's row holds.** `status` is the category (`todo`, `inProgress`, `completed`), `status_id` an own status
of the workflow of the task's topic, and `status_id` null the default status of the category - its one stored form,
in an own workflow and in the built-in default workflow alike. The trigger `task_workflow_status` keeps the row valid
for every writer (migration `20261211180655_workflows`).

**A status change** is part of `PUT /v1/tasks/{task}/fields` (`agent_hub.tasks.fields.update`, which calls `settle`
on the locked task while the feature `work_management` is on):

- `status_id` names a live status of the workflow of the task's topic (`400 request_invalid` at `/status_id`
  otherwise; a default status may be named by its ID and is stored as null); the category follows it, and a `status`
  of the same request that names another category is `400` at `/status`. `status_id` null is the default status of
  the category. `status` alone means "the default status of that category"; a task already in that category keeps
  its status.
- A request that moves the task to another topic settles the move first: a status that is a live status of the
  target topic's workflow in the task's category stays, any other becomes the default status of the category there;
  no transition is checked for the move, because the category stays. A status the same request names is then a
  change in the target workflow.
- Under an own workflow the change needs a live transition from the task's status, or from every status, to the
  target whose conditions all hold for the task as it is once the request is applied: without such a transition
  `409 conflict` with `detail.reason` `transition`, with one whose conditions fail `409 conflict` with `detail.reason`
  `condition` and `detail.conditions`, the codes that fail (of the transition from the task's status where there is
  one, else of the one from every status). Under the built-in default workflow every change is allowed.
- `resolution_id` names a resolution for a task that is completed once the request is applied (`400` at
  `/resolution_id` for any other task); a task that enters a completed status without one has the built-in
  resolution (null), a task that stays completed keeps its resolution unless the request names one, and a task that
  leaves loses it.
- The workflow's row is held `FOR SHARE` until the commit, so the status the task enters is not archived meanwhile.
  While a change of that workflow or of the topic's workflow holds the row, the request is `503 unavailable` with
  `Retry-After` instead of waiting behind a change that locks task rows.

The hub's own status changes - the first prompt of a captured task, a close, a reopening, a task booked as completed -
write the category alone and pass no transition and no condition (open decision D-906-10, built by its
recommendation): the trigger leaves the task in the default status of the target category.

**The moves a task may take** (`transitions`, `GET /v1/tasks/{task}/transitions`): per target status the transition
the hub would take and what blocks it now (`blocked_by`: each failing condition with the field of the fields route
that can satisfy it in the same request), so no client judges a transition. Under the built-in default workflow the
moves are the two other categories, with null IDs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.errors import HubError, busy
from agent_hub.orgs import rights
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.workflows import conditions, store

Connection = psycopg.Connection[Any]
STATUS, STATUS_ID, RESOLUTION_ID, TOPIC = "status", "status_id", "resolution_id", "topic_id"
COMPLETED = store.CATEGORIES[2]
NAMES = (STATUS, STATUS_ID, RESOLUTION_ID, TOPIC)
"""The fields of a request that can change a task's status or resolution."""
_TASK_COLUMNS = "id, org_id, wg_id, owner_id, state, state_reason"


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


@dataclass(frozen=True)
class Place:
    """The workflow of a topic as a status change sees it: its live statuses and its default status per category."""

    workflow: UUID | None = None
    statuses: Mapping[UUID, tuple[str, bool]] = field(default_factory=dict)
    """Live status ID -> (category, whether it is the default status of the category)."""

    def default(self, category: str) -> UUID:
        """The default status of a category of an own workflow. Every workflow the hub wrote has one, never archived;
        stored rows without one (written past the hub) take no move: `409 conflict` with `detail.reason`
        `transition`, never an answer that does not come."""
        for status, found in self.statuses.items():
            if found == (category, True):
                return status
        raise HubError("conflict", detail={"reason": "transition"})

    def effective(self, category: str, status: UUID | None) -> UUID | None:
        """The ID of the status a row names: the default status's where `status_id` is null; null only under the
        built-in default workflow."""
        if self.workflow is None or status is not None:
            return status
        return self.default(category)

    def keeps(self, category: str, status: UUID | None) -> UUID | None:
        """The stored `status_id` of a task that comes to this workflow's topic with it: an own, non-default status
        of the category stays, anything else is the default status (null) - the rule of the row's trigger."""
        return status if status is not None and self.statuses.get(status) == (category, False) else None


def place(connection: Connection, org: UUID, topic: UUID | None, *, hold: bool = False) -> Place:
    """The workflow of `topic` of the organization `org` (None, or a topic without an own workflow: the built-in
    default workflow). `hold` keeps the workflow's row `FOR SHARE` until the commit and answers `503 unavailable` while
    a change of the configuration holds it or has given the topic another workflow meanwhile."""
    workflow = store.topic_workflow(connection, org, topic)
    if workflow is None:
        return Place()
    if hold:
        try:
            connection.execute("SELECT 1 FROM hub.workflow WHERE id = %s FOR SHARE NOWAIT", (workflow,))
        except psycopg.errors.LockNotAvailable:
            raise busy() from None
        if store.topic_workflow(connection, org, topic) != workflow:
            raise busy()
    return Place(workflow, store.live_statuses(connection, workflow))


def _candidates(
    connection: Connection, workflow: UUID, source: UUID, target: UUID | None = None
) -> list[tuple[UUID, UUID, list[str]]]:
    """`(transition, target, condition codes)` of the live transitions of a workflow that lead away from `source` -
    from it or from every status -, to `target` only when one is named; a transition from the status itself before
    one from every status, then by position."""
    only = "" if target is None else " AND to_status_id = %s"
    found = connection.execute(
        "SELECT id, to_status_id, conditions FROM hub.workflow_transition WHERE workflow_id = %s"
        " AND archived_at IS NULL AND (from_status_id = %s OR from_status_id IS NULL) AND to_status_id <> %s"
        f"{only} ORDER BY (from_status_id IS NULL), position, id",
        (workflow, source, source, *(() if target is None else (target,))),
    ).fetchall()
    return [(transition, to, list(codes)) for transition, to, codes in found]


def _judge(
    connection: Connection, task: TaskRow, after: Mapping[str, Any], found: Sequence[tuple[UUID, UUID, list[str]]]
) -> tuple[UUID, list[str]]:
    """Of the transitions to one target (`_candidates`, at least one): the first whose conditions all hold, with no
    failed code; else the first of them with the codes that fail."""
    first: tuple[UUID, list[str]] | None = None
    for transition, _target, codes in found:
        failed = conditions.failed(connection, task, after, codes)
        if not failed:
            return transition, []
        first = first or (transition, failed)
    assert first is not None
    return first


def settle(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any]
) -> dict[str, Any]:
    """The fields of a request on a locked task with its status settled (module docstring): `changes` with the
    category (`status`), the stored `status_id` and the `resolution_id` the task has once the request is applied.
    `current` holds the stored value of every registered field. A request that names none of `NAMES` is returned as
    it is and takes no lock."""
    if not any(name in changes for name in NAMES):
        return dict(changes)
    topic = changes.get(TOPIC, current[TOPIC])
    where = place(connection, task.org_id, topic, hold=True)
    before = current[STATUS]
    # a task whose move a change of configuration left to the job stands in its final status already
    own = store.final_status(connection, task.org_id, current[TOPIC], current[STATUS_ID])
    held = where.keeps(before, own) if topic != current[TOPIC] else own
    category, target = changes.get(STATUS, before), held
    if changes.get(STATUS_ID) is not None:
        found = where.statuses.get(changes[STATUS_ID])
        if found is None:
            raise _invalid(f"/{STATUS_ID}")
        if STATUS in changes and changes[STATUS] != found[0]:
            raise _invalid(f"/{STATUS}")
        category, target = found[0], None if found[1] else changes[STATUS_ID]
    elif STATUS_ID in changes or category != before:
        target = None
    if RESOLUTION_ID in changes:
        resolution = changes[RESOLUTION_ID]
        if resolution is not None and category != COMPLETED:
            raise _invalid(f"/{RESOLUTION_ID}")
    else:
        resolution = current[RESOLUTION_ID] if COMPLETED == category == before else None
    settled = {**changes, STATUS: category, STATUS_ID: target, RESOLUTION_ID: resolution}
    if where.workflow is not None and (category, target) != (before, held):
        source = where.effective(before, held)
        found_transitions = _candidates(connection, where.workflow, cast_id(source), where.effective(category, target))
        if not found_transitions:
            raise HubError("conflict", detail={"reason": "transition"})
        _transition, failed = _judge(connection, task, {**current, **settled}, found_transitions)
        if failed:
            raise HubError("conflict", detail={"reason": "condition", "conditions": failed})
    return settled


def cast_id(value: UUID | None) -> UUID:
    """The effective status of an own workflow, which is never null (`Place.effective`)."""
    assert value is not None
    return value


def transitions(connection: Connection, user: UUID, task_id: UUID) -> dict[str, Any]:
    """`GET /v1/tasks/{task}/transitions` (`task:read`; `404 not_found` for an unknown task and for one the caller
    does not read): the workflow of the task's topic (null: the built-in default workflow), the task's category and
    effective status, and per status the task may move to the transition the hub would take, the target's category
    and what blocks the move now. The targets stand in the order of their transitions; a workflow holds at most
    `store.LIVE_STATUSES` live statuses, so the answer is bounded."""
    from agent_hub.tasks import fields  # noqa: PLC0415 - the tasks area imports this module

    row = connection.execute(f"SELECT {_TASK_COLUMNS} FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if row is None or not rights.can(connection, user, rights.TASK_READ, wg_id=row[2]):
        raise HubError("not_found")
    task = TaskRow(*row)
    current = fields.stored(connection, task_id)
    where = place(connection, task.org_id, current[TOPIC])
    category = current[STATUS]
    # a task whose move waits for the job is answered in its final status, where every move takes it
    source = where.effective(category, store.final_status(connection, task.org_id, current[TOPIC], current[STATUS_ID]))
    moves: list[dict[str, Any]] = []
    if where.workflow is None:
        moves = [
            {"transition_id": None, "to_status_id": None, "category": other, "blocked_by": []}
            for other in store.CATEGORIES
            if other != category
        ]
    else:
        known = conditions.registered()
        by_target: dict[UUID, list[tuple[UUID, UUID, list[str]]]] = {}
        for found in _candidates(connection, where.workflow, cast_id(source)):
            by_target.setdefault(found[1], []).append(found)
        for target, found_transitions in by_target.items():
            to_category, default = where.statuses[target]
            after = {
                **current,
                STATUS: to_category,
                STATUS_ID: None if default else target,
                RESOLUTION_ID: current[RESOLUTION_ID] if COMPLETED == to_category == category else None,
            }
            transition, failed = _judge(connection, task, after, found_transitions)
            blocked = [{"condition": code, "field": known[code].field if code in known else None} for code in failed]
            moves.append(
                {
                    "transition_id": str(transition),
                    "to_status_id": str(target),
                    "category": to_category,
                    "blocked_by": blocked,
                }
            )
    return {
        "task_id": str(task_id),
        "workflow_id": None if where.workflow is None else str(where.workflow),
        "category": category,
        "status_id": None if source is None else str(source),
        "transitions": moves,
    }

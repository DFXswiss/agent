"""Who gets an attempt of a repair, and when an attempt failed (ADR-4983, points 3 to 5 and 10).

`place` finds the task of an attempt under its locks, as the guard of open pull requests does (`agent_hub.openpulls`):
the open task of the one causing pull request, the task of an attempt that only rested, else a new one (`_created`). A
new task gets its main session at once (`openpulls.store.start_main`) and carries no title and no prompt: the hub has no
key, so the order is the notice (`agent_hub.notices.repair`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

from agent_hub.agents import pinning
from agent_hub.attention import store as attention
from agent_hub.boards import ranks
from agent_hub.contexts import watch
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT
from agent_hub.handling import task as handling
from agent_hub.handling.settings import SESSION
from agent_hub.openpulls.store import (
    ENDED,
    GUARD_AFTER,
    PENDING_OPERATIONS,
    REPEAT_AFTER,
    TURN_ENDED,
    prompt_lock,
    start_main,
)
from agent_hub.orgs import rights
from agent_hub.pulls import tasks
from agent_hub.redrepair import settings
from agent_hub.redrepair.case import Attempt, Case, Connection, Hub
from agent_hub.sessions import failover, rows
from agent_hub.sessions.derive import CLOSED, IDLE, STOPPING
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, lock_task
from agent_hub.tasks import fields
from agent_hub.tasks.completion import RUNNING

NO_OWNER, NO_RIGHT, NOT_STARTABLE = "no_owner", "no_right", "not_startable"
NOT_PICKED_UP, TASK_CLOSED, SESSION_ENDED = "not_picked_up", "task_closed", "session_ended"
PULL_CLOSED, STILL_RED, NO_PULL = "pull_closed", "still_red", "no_pull"
RESTED = frozenset({PULL_CLOSED, STILL_RED, NO_PULL})
"""The failures of a task that worked on the repair and is still there: it gets the next attempt too."""
URGENT = "urgent"
BEHIND_MAX = 10
"""The newest pull requests in question whose task may name the owner."""
_NEWEST: LiteralString = (
    "SELECT s.id, s.state, s.device_id, (SELECT max(t.at) FROM hub.session_transition t WHERE t.session_id = s.id),"
    " GREATEST(s.wait_until, s.github_wait_until, s.retry_wait_until) FROM hub.session s"
    " WHERE s.task_id = %s AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
"""The task's newest main session with the time of its newest transition and until when it waits by itself."""
_WORKS: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.session WHERE task_id = %(task)s AND state = ANY(%(running)s))"
    " OR EXISTS (SELECT 1 FROM hub.operation WHERE task_id = %(task)s AND state = ANY(%(pending)s))"
)
_PULLS: LiteralString = (
    "SELECT bool_or(p.state = 'open'), (array_agg(p.state ORDER BY ct.at DESC, ct.id DESC))[1],"
    " (array_agg(COALESCE(p.merged_at, p.closed_at) ORDER BY ct.at DESC, ct.id DESC))[1]"
    " FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " WHERE ct.task_id = %s AND ct.repo_id = %s AND ct.role = ANY(%s) AND ct.at >= %s"
)
"""The pull requests the task worked on since the order: whether one is open, and the state and end of the newest."""


@dataclass(frozen=True)
class Placed:
    """The task of an attempt, and the device to tell when its session ended its turn."""

    task: TaskRow
    device: UUID | None


def place(
    connection: Connection, case: Case, before: Attempt | None, now: datetime, hub: Hub
) -> Placed | str | None:
    """The task of the next attempt after `before`, the reason there is none, or None while another writer holds it."""
    wanted = _culprit(connection, case) if before is None else before.task_id if before.failed in RESTED else None
    if wanted is not None:
        if not prompt_lock(connection, wanted) or not watch._task_free(connection, wanted, write=True):
            return None
        task = cast(TaskRow, lock_task(connection, wanted))
        newest = connection.execute(_NEWEST, (wanted,)).fetchone()
        if newest is not None and newest[1] == STOPPING:
            return None
        stopped = newest is not None and any(failover.held(connection, newest[0]))
        if task.state != CLOSED and not stopped:  # a person's stop is never overruled
            if newest is None or newest[1] in ENDED:
                start_main(connection, task, now, hub.online_seconds, hub.effects)
                return Placed(task, None)
            return Placed(task, newest[2] if newest[1] in TURN_ENDED else None)
    return _new(connection, case, now, hub)


def _culprit(connection: Connection, case: Case) -> UUID | None:
    """The open task of the one pull request that brought the cause, None without exactly one."""
    if case.pulls is None or len(case.pulls) != 1 or case.unnamed:
        return None
    key = (case.repo_id, case.pulls[0])
    found = tasks.responsible(connection, case.org_id, [key]).get(key)
    return None if found is None or found["state"] == CLOSED else UUID(found["task_id"])


def _behind(connection: Connection, case: Case) -> tuple[UUID, UUID] | None:
    """The owner and workgroup of the task behind the newest pull request in question that has one."""
    newest = [(case.repo_id, number) for number in sorted(case.pulls or (), reverse=True)[:BEHIND_MAX]]
    found = tasks.responsible(connection, case.org_id, newest)
    for key in newest:
        task = found.get(key)
        if task is not None:
            row = connection.execute("SELECT owner_id, wg_id FROM hub.task WHERE id = %s", (task["task_id"],))
            return cast(tuple[UUID, UUID], row.fetchone())
    return None


def _new(connection: Connection, case: Case, now: datetime, hub: Hub) -> Placed | str:
    """A new task for the repair (module docstring), or why the hub may not create one."""
    found = settings.owner_of(connection, case.repo_id) or _behind(connection, case)
    if found is None:
        return NO_OWNER
    owner, wg_id = found
    if rights.wg_org(connection, wg_id) != case.org_id or not rights.can(
        connection, owner, rights.WG_WRITE, wg_id=wg_id
    ):
        return NO_RIGHT
    try:
        task = _created(connection, case.org_id, owner, wg_id, now, hub)
    except HubError:  # the program or model of a new task of this person is not available; nothing was written yet
        return NOT_STARTABLE
    start_main(connection, task, now, hub.online_seconds, hub.effects)
    return Placed(task, None)


def _created(connection: Connection, org_id: UUID, owner: UUID, wg_id: UUID, now: datetime, hub: Hub) -> TaskRow:
    """The row of a new task as `POST /v1/tasks` stores it for this person, with the program and model the hub chooses
    for them, and without an event."""
    pinned, model = None, None
    if hub.features.enabled(MULTI_AGENT):
        admin_on = hub.features.enabled(ADMIN_PRIVATE_ACCESSES)
        creator = pinning.Creator(owner, hub.root_key, admin_on=admin_on, now=now, handling=SESSION, starts=True)
        pinned, model = pinning.for_new_task(
            connection, wg_id, pinning.NONE, None, hub.catalog, creator=creator, limited=True
        )
    chosen = handling.start_model(
        connection, org_id, SESSION, model, switches=hub.features, catalog=hub.catalog, pinned=pinned
    )
    task = TaskRow(UUID(uuid7(int(now.timestamp() * 1000))), org_id, wg_id, owner, IDLE, None)
    values: tuple[Any, ...] = (task.id, org_id, wg_id, owner, IDLE, now, now, now, fields.IN_PROGRESS, URGENT)
    with ranks.inserting():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, status,"
            " urgency, handling, model_id, model_by_role)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (*values, SESSION, chosen, chosen != model),
        )
    if pinned is not None:
        pinning.store(connection, task.id, pinned, now)
    connection.execute(
        "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s, 1, %s, NULL, %s, NULL)",
        (task.id, IDLE, now),
    )
    audit(
        connection, HUB, "task.create", task, now, detail={"origin": "hub", **fields.initial(URGENT, None, None)}
    )
    attention.refresh(connection, task.id, now, hub.effects)
    from agent_hub.watchers import changes as watched  # noqa: PLC0415 - the watchers area imports the tasks area

    watched.requested(connection, hub.features, task, actor=HUB, now=now)
    hub.effects.org_frame(org_id, "task", rows.task_json(connection, task.id) or {})
    return task


def failure(connection: Connection, case: Case, order: Attempt, now: datetime) -> str | None:
    """Why the attempt failed, None while it goes on (ADR-4983, point 10)."""
    state, state_at = cast(
        tuple[str, datetime],
        connection.execute("SELECT state, state_at FROM hub.task WHERE id = %s", (order.task_id,)).fetchone(),
    )
    if state == CLOSED:
        return TASK_CLOSED if state_at <= now - GUARD_AFTER else None
    newest = connection.execute(_NEWEST, (order.task_id,)).fetchone()
    if newest is not None and newest[1] in ENDED:
        return SESSION_ENDED if newest[3] <= now - GUARD_AFTER else None
    if order.delivered_at is None:
        return NOT_PICKED_UP if order.ordered_at <= now - REPEAT_AFTER else None
    asked = {"task": order.task_id, "running": list(RUNNING), "pending": list(PENDING_OPERATIONS)}
    works = cast(tuple[bool], connection.execute(_WORKS, asked).fetchone())[0]
    if works or newest is None or (newest[4] is not None and newest[4] > now):
        return None
    return _rested(connection, case, order, max(newest[3], order.delivered_at), now)


def _rested(connection: Connection, case: Case, order: Attempt, since: datetime, now: datetime) -> str | None:
    """Why an attempt whose task rests `since` then failed: by what became of its newest pull request."""
    roles = list(watch.WORKING_ROLES)
    place = (order.task_id, case.repo_id, roles, order.ordered_at)
    is_open, state, ended = cast(tuple[Any, ...], connection.execute(_PULLS, place).fetchone())
    if is_open:
        return None  # the guard of open pull requests wakes the task (ADR-1517)
    if state == "closed":
        return PULL_CLOSED if max(since, ended or since) <= now - GUARD_AFTER else None
    if max(since, ended or since) > now - REPEAT_AFTER:
        return None
    return NO_PULL if state is None else STILL_RED


def session_device(connection: Connection, task_id: UUID) -> UUID | None:
    """The device of the task's newest main session while that one ended its turn."""
    newest = connection.execute(_NEWEST, (task_id,)).fetchone()
    return newest[2] if newest is not None and newest[1] in TURN_ENDED else None

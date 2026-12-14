"""The task a session captures for another person: the operation `person.request` (ADR-351, 03-api.md section 9).

A session reaches a person of its organization only through the platform. The runner registers `person.request` with
the plaintext `person_request` of the registration: the new task's ID, the person (`assignee_id`), the urgency and the
task's title and text as a `task.meta` it sealed and signed itself (a device-authored `task.meta` of the workgroup,
04-crypto.md section 4.3), which the registration stores with the `operation.params` (`check_meta`; a refused request
leaves it without a task, which no reader lists). The hub decides it like `human.question` (only a main session, H4)
and refuses it `params_invalid` when the registration carries no request, names the task owner (that one is asked
with `human.question`; the session asks as the agent of its task, ADR-636), or a person who is no active member of the
organization or does not read the workgroup.

When the hub accepts it (`create`, in the registration's transaction) it captures the task exactly as `POST /v1/tasks`
with one `task.meta` does (ADR-107): state `idle`, status `todo`, no session, the person as `assignee_id`; its owner is
the task owner (ADR-636: the registration's `triggered_by`, the person of the turn, decides nothing here and is named in
the audit only), and `request_operation_id` names the operation, so a reply finds the asking session (`asking_session`).
Audit `task.create {origin: device, captured: true}` with the initial urgency and person (ADR-455 section 1) by the
session on behalf of the owner. Its attention record is
`needs_decision/assigned`, which tells the person at once (`task.attention`). While `work_management` is on the owner
watches the task as its creator and the person as its assignee from that moment (ADR-906 section 9,
`agent_hub.watchers.changes.requested`); nobody is told `task.assigned` beside `task.attention`. The decision
answers the task's ID (`request_task_id`), a repetition the same ID (`request_task`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import psycopg

from agent_hub.attention import store as attention_store
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.boards.ranks import lock_ranks
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.handling.settings import TODO
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.derive import IDLE
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit
from agent_hub.tasks import fields

Connection = psycopg.Connection[Any]
POINTER = "/person_request"


class PersonRequest(Strict):
    """`person_request` of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    task_id: Uuid7
    assignee_id: Uuid7
    urgency: Literal["low", "normal", "high", "urgent"] | None = None
    meta_event: dict[str, Any]


def refusal(connection: Connection, request: PersonRequest | None, task: TaskRow, asker: UUID) -> str | None:
    """The error code of a request the hub refuses (module docstring), None for one it may accept."""
    if request is None:
        return "params_invalid"
    person = UUID(request.assignee_id)
    if person == asker or rights.org_role(connection, task.org_id, person) not in ("admin", "member"):
        return "params_invalid"
    if not rights.can(connection, person, rights.WG_READ, wg_id=task.wg_id):
        return "params_invalid"
    return None


def check_meta(request: PersonRequest, wg_id: UUID, *, connection: Connection, org: UUID) -> None:
    """The sealed `task.meta` names the new task in the workgroup's scope and no session (`400 request_invalid` with
    the pointer otherwise); the registration stores it with its `operation.params`, before any lock of a task. Then the
    organization's lock of its ranks is taken (`RANK_LOCK`, place 2b of `agent_hub.workitems.store.LOCK_ORDER`), before
    the registration's audit lock: the trigger `task_rank_assign` ranks the captured task under it (`create`)."""
    header = request.meta_event.get("header")
    expected = {"kind": "task.meta", "task": request.task_id, "scope": "wg", "scope_id": str(wg_id), "session": ""}
    if not isinstance(header, dict):
        raise HubError("request_invalid", detail={"pointers": [f"{POINTER}/meta_event/header"]})
    for name, value in expected.items():
        if header.get(name) != value:
            raise HubError("request_invalid", detail={"pointers": [f"{POINTER}/meta_event/header/{name}"]})
    lock_ranks(connection, org)


def create(
    connection: Connection,
    task: TaskRow,
    request: PersonRequest,
    *,
    operation: UUID,
    session: UUID,
    device: UUID,
    owner: UUID,
    now: datetime,
    effects: Effects,
    switches: Switches,
) -> UUID:
    """Capture the task of an accepted request (module docstring; its `task.meta` is stored already); its ID."""
    task_id = UUID(request.task_id)
    if connection.execute("SELECT 1 FROM hub.task WHERE id = %s", (task_id,)).fetchone() is not None:
        raise HubError("id_conflict")
    # neither topic nor parent: the triggers `task_tree` and `task_key_assign` take no lock on this insert; the trigger
    # `task_rank_assign` finds `RANK_LOCK` held, which the registration took before its audit lock (place 2b of
    # `agent_hub.workitems.store.LOCK_ORDER`, `agent_hub.operations.register.register`)
    connection.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, status,"
        " urgency, assignee_id, request_operation_id, handling)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            task_id,
            task.org_id,
            task.wg_id,
            owner,
            IDLE,
            now,
            now,
            now,
            fields.TODO,
            request.urgency or "normal",
            UUID(request.assignee_id),
            operation,
            TODO,  # a captured task is a to-do (ADR-1012 section 1); its first prompt makes it a session
        ),
    )
    connection.execute(
        "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s, 1, %s, NULL, %s, %s)",
        (task_id, IDLE, now, owner),
    )
    created = TaskRow(task_id, task.org_id, task.wg_id, owner, IDLE, None)
    audit(
        connection,
        Actor("main_agent", session),
        "task.create",
        created,
        now,
        detail={
            "origin": "device",
            "captured": True,
            **fields.initial(request.urgency or "normal", UUID(request.assignee_id), None),
        },
        session_id=session,
        device_id=device,
        on_behalf_of=owner,
    )
    attention_store.refresh(connection, task_id, now, effects)
    # the owner and the person watch it from that moment; the attention record tells the person (ADR-906 section 9)
    from agent_hub.watchers import changes as watched  # noqa: PLC0415 - the watchers area imports this module

    watched.requested(
        connection, switches, created, UUID(request.assignee_id), actor=Actor("main_agent", session), now=now
    )
    effects.org_frame(task.org_id, "task", rows.task_json(connection, task_id) or {})
    return task_id


def request_task(connection: Connection, operation: UUID) -> UUID | None:
    """The task an accepted request captured, None for any other operation."""
    found = connection.execute("SELECT id FROM hub.task WHERE request_operation_id = %s", (operation,)).fetchone()
    return None if found is None else UUID(str(found[0]))


def asking_session(connection: Connection, task_id: UUID) -> tuple[UUID, UUID | None, UUID] | None:
    """`(session, its device, its task)` of the session that requested the task, while that session is active
    (not `stopping`, `stopped` or `failed`); None for any other task."""
    found = connection.execute(
        "SELECT s.id, s.device_id, s.task_id FROM hub.task t JOIN hub.operation o ON o.id = t.request_operation_id"
        " JOIN hub.session s ON s.id = o.session_id WHERE t.id = %s"
        " AND s.state NOT IN ('stopping', 'stopped', 'failed')",
        (task_id,),
    ).fetchone()
    return None if found is None else (found[0], found[1], found[2])

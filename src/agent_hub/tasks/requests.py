"""The tasks a session captures: the operations `person.request` (ADR-351) and `task.capture` (ADR-2778), 03-api.md
section 9.

A `person.request` is an open step: what only a person can do, for the owner of the session's task or for another
person of its organization (ADR-2911; a session asks no question). The runner registers it with
the plaintext `person_request` of the registration: the new task's ID, the person (`assignee_id`), the urgency and the
task's title and text as a `task.meta` it sealed and signed itself (a device-authored `task.meta` of the workgroup,
04-crypto.md section 4.3), which the registration stores with the `operation.params` (`check_meta`; a refused request
leaves it without a task, which no reader lists). Only a main session may request it (H4), and the hub refuses it
`params_invalid` when the registration carries no request or names a person who is no active member of the
organization or does not read the workgroup.

When the hub accepts it (`create`, in the registration's transaction) it captures the task exactly as `POST /v1/tasks`
with one `task.meta` does (ADR-107): state `idle`, status `todo`, no session, the person as `assignee_id`; its owner is
the task owner (ADR-636: the registration's `triggered_by`, the person of the turn, decides nothing here and is named in
the audit only), and `request_operation_id` names the operation, so a reply finds the asking session (`asking_session`).
Audit `task.create {origin: device, captured: true}` with the initial urgency and person (ADR-455 section 1) by the
session on behalf of the owner. Its attention record is
`needs_decision/assigned` until the step is closed, whatever its owner and its status (`agent_hub.attention.derive`,
rule 1a), which tells the person at once (`task.attention`) and lists it among the person's open steps
(`agent_hub.attention.steps`). While `work_management` is on the owner
watches the task as its creator and the person as its assignee from that moment (ADR-906 section 9,
`agent_hub.watchers.changes.requested`); nobody is told `task.assigned` beside `task.attention`. The decision
answers the task's ID (`request_task_id`), a repetition the same ID (`request_task`).

The captured task takes its agent program like every new task (ADR-1027 section 5): while `multi_agent` is on, it is
pinned to the workgroup's admin-set default with its model, else to what the hub chooses among the accesses of its owner
and the organization for both programs (`combination`, `agent_hub.agents.pinning.for_new_task`), as a task captured
with `POST /v1/tasks` is and with the same checks: a default whose model the catalog no longer has is `400
request_invalid` at `/model_id`, one whose use waits for the owner `409 combination_unavailable`. The registration asks
before it takes the audit lock.

`task.capture` captures its new task through the same `create` (`agent_hub.tasks.repairs`, ADR-2778): in the workgroup
of the asking session's task, for that task's owner, without an assignee. A subagent may ask too: nobody is asked or
told.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import psycopg

from agent_hub.agents import pinning
from agent_hub.agents.combinations import Combination
from agent_hub.attention import store as attention_store
from agent_hub.audit.agents import agent_kind
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.boards import ranks
from agent_hub.errors import HubError
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, Switches
from agent_hub.handling.settings import TODO
from agent_hub.operations.types import PERSON_REQUEST
from agent_hub.orgs import rights
from agent_hub.scheduler import settings
from agent_hub.sessions import rows
from agent_hub.sessions.derive import IDLE
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit
from agent_hub.tasks import fields

Connection = psycopg.Connection[Any]
POINTER = "/person_request"
CAPTURE_POINTER = "/task_capture/new"


class PersonRequest(Strict):
    """`person_request` of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    task_id: Uuid7
    assignee_id: Uuid7
    urgency: Literal["low", "normal", "high", "urgent"] | None = None
    meta_event: dict[str, Any]


class NewTask(Strict):
    """`task_capture.new` of a registration: the task a `task.capture` captures (`agent_hub.tasks.repairs`)."""

    task_id: Uuid7
    meta_event: dict[str, Any]


def refusal(connection: Connection, request: PersonRequest | None, task: TaskRow) -> str | None:
    """The error code of a request the hub refuses (module docstring), None for one it may accept."""
    if request is None:
        return "params_invalid"
    person = UUID(request.assignee_id)
    if rights.org_role(connection, task.org_id, person) not in ("admin", "member"):
        return "params_invalid"
    if not rights.can(connection, person, rights.WG_READ, wg_id=task.wg_id):
        return "params_invalid"
    return None


def check_meta(request: PersonRequest | NewTask, wg_id: UUID) -> None:
    """The sealed `task.meta` names the new task in the workgroup's scope and no session (`400 request_invalid` with
    the pointer otherwise); the registration stores it with its `operation.params`, before any lock of a task."""
    pointer = CAPTURE_POINTER if isinstance(request, NewTask) else POINTER
    header = request.meta_event.get("header")
    expected = {"kind": "task.meta", "task": request.task_id, "scope": "wg", "scope_id": str(wg_id), "session": ""}
    if not isinstance(header, dict):
        raise HubError("request_invalid", detail={"pointers": [f"{pointer}/meta_event/header"]})
    for name, value in expected.items():
        if header.get(name) != value:
            raise HubError("request_invalid", detail={"pointers": [f"{pointer}/meta_event/header/{name}"]})


def combination(
    connection: Connection, asking: UUID, *, root_key: bytes, switches: Switches, now: datetime
) -> tuple[Combination | None, str | None]:
    """The combination and model of a task a session of the task `asking` captures (module docstring), in that task's
    workgroup and for its owner; none while the feature `multi_agent` is off, or before the hub bound its settings
    (`agent_hub.scheduler.settings`)."""
    known = settings.access()
    if known is None or not switches.enabled(MULTI_AGENT):
        return None, None
    row = connection.execute("SELECT wg_id, owner_id FROM hub.task WHERE id = %s", (asking,)).fetchone()
    assert row is not None  # the task of a stored session
    creator = pinning.Creator(row[1], root_key, admin_on=switches.enabled(ADMIN_PRIVATE_ACCESSES), now=now)
    return pinning.for_new_task(connection, row[0], pinning.NONE, None, known.catalog, creator=creator, limited=True)


def create(
    connection: Connection,
    task: TaskRow,
    request: PersonRequest | NewTask,
    *,
    operation: UUID,
    session: UUID,
    device: UUID,
    owner: UUID,
    now: datetime,
    effects: Effects,
    switches: Switches,
    depth: int = 0,
    chosen: tuple[Combination | None, str | None] = (None, None),
) -> UUID:
    """Capture the task of an accepted request (module docstring; its `task.meta` is stored already); its ID. `depth`
    is the asking session's: a `task.capture` may come of a subagent; `chosen`: what the task runs (`combination`)."""
    pinned, model = chosen
    task_id = UUID(request.task_id)
    assignee, urgency = None, "normal"
    if isinstance(request, PersonRequest):
        assignee, urgency = UUID(request.assignee_id), request.urgency or "normal"
    actor = Actor(agent_kind(depth), session)
    if connection.execute("SELECT 1 FROM hub.task WHERE id = %s", (task_id,)).fetchone() is not None:
        raise HubError("id_conflict")
    # neither topic nor parent: the triggers `task_tree` and `task_key_assign` take no lock on this insert, so it
    # needs none of `agent_hub.workitems.store.LOCK_ORDER` before its audit row; the trigger `task_rank_assign` takes
    # its head on the row of its organization's task counter, which the insert locks already (`agent_hub.boards.rank`)
    with ranks.inserting():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, status,"
            " urgency, assignee_id, request_operation_id, handling, model_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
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
                urgency,
                assignee,
                operation,
                TODO,  # a captured task is a to-do (ADR-1012 section 1); its first prompt makes it a session
                model,
            ),
        )
    if pinned is not None:
        pinning.store(connection, task_id, pinned, now)
    connection.execute(
        "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s, 1, %s, NULL, %s, %s)",
        (task_id, IDLE, now, owner),
    )
    created = TaskRow(task_id, task.org_id, task.wg_id, owner, IDLE, None)
    audit(
        connection,
        actor,
        "task.create",
        created,
        now,
        detail={"origin": "device", "captured": True, **fields.initial(urgency, assignee, None)},
        session_id=session,
        device_id=device,
        on_behalf_of=owner,
    )
    attention_store.refresh(connection, task_id, now, effects)
    # the owner and the person watch it from that moment; the attention record tells the person (ADR-906 section 9)
    from agent_hub.watchers import changes as watched  # noqa: PLC0415 - the watchers area imports this module

    watched.requested(connection, switches, created, assignee, actor=actor, now=now)
    effects.org_frame(task.org_id, "task", rows.task_json(connection, task_id) or {})
    return task_id


def request_task(connection: Connection, operation: UUID) -> UUID | None:
    """The task an accepted request captured, None for any other operation."""
    found = connection.execute("SELECT id FROM hub.task WHERE request_operation_id = %s", (operation,)).fetchone()
    return None if found is None else UUID(str(found[0]))


def asking_session(connection: Connection, task_id: UUID) -> tuple[UUID, UUID | None, UUID] | None:
    """`(session, its device, its task)` of the session that requested the task with `person.request`, while that
    session is active (not `stopping`, `stopped` or `failed`); None for any other task."""
    found = connection.execute(
        "SELECT s.id, s.device_id, s.task_id FROM hub.task t JOIN hub.operation o ON o.id = t.request_operation_id"
        " JOIN hub.session s ON s.id = o.session_id WHERE t.id = %s AND o.type = %s"
        " AND s.state NOT IN ('stopping', 'stopped', 'failed')",
        (task_id, PERSON_REQUEST),
    ).fetchone()
    return None if found is None else (found[0], found[1], found[2])

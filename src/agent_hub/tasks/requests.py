"""The tasks a session captures: the operations `person.request` (ADR-351) and `task.capture` (ADR-2778), 03-api.md
section 9.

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

`task.capture` captures the task that repairs an ignored entry of a repository's list of test results or response times
through the same `create`: in the workgroup of the asking session's task, for that task's owner, without an assignee.
Every session may ask, a subagent too: nobody is asked or told. The registration names the entry as its tags, one per
epoch of the workgroup key the device holds (`TaskCapture.entry`, `Tag`), which the hub only compares. `hub.repair_task`
holds the one task of a tag (its primary key). Under the audit lock of the registration `capture` reads whether one of
the tags names an open task (`open_repair`): then it answers that task's ID and captures nothing; else it captures the
task and takes the rows. The row of an epoch no request named before is added on either way, so a rotation of the key
opens no second task. `capture_refusal` refuses a registration without its entry (`params_invalid`) and a new entry
while the asking task has `MAX_OPEN_REPAIRS` open ones (`limit_exceeded`). The asking task never waits for such a task.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

import psycopg
from pydantic import Field

from agent_hub.attention import store as attention_store
from agent_hub.audit.agents import agent_kind
from agent_hub.auth.fields import B64u32, Strict, Uuid7
from agent_hub.boards import ranks
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.handling.settings import TODO
from agent_hub.operations.types import PERSON_REQUEST
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.derive import IDLE
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit
from agent_hub.tasks import fields

Connection = psycopg.Connection[Any]
POINTER = "/person_request"
CAPTURE_POINTER = "/task_capture"
MAX_TAGS = 64
"""The most tags of one entry a registration names (`contracts/api/device-operations.request.json`)."""
MAX_OPEN_REPAIRS = 50
"""The most open tasks the sessions of one task may have captured with `task.capture` (module docstring)."""
_KEYS = "unnest(%(epochs)s::integer[], %(tags)s::text[]) AS k(epoch, tag)"
_OPEN_REPAIR = (
    f"SELECT r.task_id, r.asking_task_id, r.taken_at FROM {_KEYS}"
    " JOIN hub.repair_task r ON r.wg_id = %(wg)s AND r.epoch = k.epoch AND r.tag = k.tag"
    " JOIN hub.task t ON t.id = r.task_id WHERE t.state <> 'closed' ORDER BY r.taken_at DESC, r.task_id LIMIT 1"
)
_LAST_REPAIR = (
    f"SELECT r.task_id FROM {_KEYS}"
    " JOIN hub.repair_task r ON r.wg_id = %(wg)s AND r.epoch = k.epoch AND r.tag = k.tag"
    " ORDER BY r.taken_at DESC, r.task_id LIMIT 1"
)
_TAKE_REPAIR = (
    "INSERT INTO hub.repair_task (wg_id, epoch, tag, task_id, asking_task_id, taken_at)"
    f" SELECT %(wg)s, k.epoch, k.tag, %(task)s, %(asking)s, %(at)s FROM {_KEYS}"
    " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET task_id = EXCLUDED.task_id,"
    " asking_task_id = EXCLUDED.asking_task_id, taken_at = EXCLUDED.taken_at"
    " WHERE repair_task.task_id <> EXCLUDED.task_id"
)
_OPEN_REPAIRS = (
    "SELECT count(DISTINCT r.task_id) FROM hub.repair_task r JOIN hub.task t ON t.id = r.task_id"
    " WHERE r.asking_task_id = %s AND t.state <> 'closed'"
)


class PersonRequest(Strict):
    """`person_request` of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    task_id: Uuid7
    assignee_id: Uuid7
    urgency: Literal["low", "normal", "high", "urgent"] | None = None
    meta_event: dict[str, Any]


class Tag(Strict):
    """The ignored entry under the workgroup key of `epoch` (04-crypto.md section 4.10)."""

    epoch: Annotated[int, Field(ge=1, le=2**31 - 1)]
    tag: B64u32


class TaskCapture(Strict):
    """`task_capture` of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    task_id: Uuid7
    entry: Annotated[list[Tag], Field(min_length=1, max_length=MAX_TAGS)]
    meta_event: dict[str, Any]

    def keys(self, wg_id: UUID) -> dict[str, Any]:
        """The entry as the parameters of the statements over `hub.repair_task`."""
        return {"wg": wg_id, "epochs": [k.epoch for k in self.entry], "tags": [k.tag for k in self.entry]}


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


def check_meta(request: PersonRequest | TaskCapture, wg_id: UUID) -> None:
    """The sealed `task.meta` names the new task in the workgroup's scope and no session (`400 request_invalid` with
    the pointer otherwise); the registration stores it with its `operation.params`, before any lock of a task."""
    pointer = CAPTURE_POINTER if isinstance(request, TaskCapture) else POINTER
    header = request.meta_event.get("header")
    expected = {"kind": "task.meta", "task": request.task_id, "scope": "wg", "scope_id": str(wg_id), "session": ""}
    if not isinstance(header, dict):
        raise HubError("request_invalid", detail={"pointers": [f"{pointer}/meta_event/header"]})
    for name, value in expected.items():
        if header.get(name) != value:
            raise HubError("request_invalid", detail={"pointers": [f"{pointer}/meta_event/header/{name}"]})


def create(
    connection: Connection,
    task: TaskRow,
    request: PersonRequest | TaskCapture,
    *,
    operation: UUID,
    session: UUID,
    device: UUID,
    owner: UUID,
    now: datetime,
    effects: Effects,
    switches: Switches,
    depth: int = 0,
) -> UUID:
    """Capture the task of an accepted request (module docstring; its `task.meta` is stored already); its ID. `depth`
    is the asking session's: a `task.capture` may come of a subagent."""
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
                urgency,
                assignee,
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


def open_repair(connection: Connection, request: TaskCapture, wg_id: UUID) -> tuple[UUID, UUID, datetime] | None:
    """`(task, asking task, taken at)` of the open task of the entry, None without one; by the primary key of
    `hub.repair_task`, one probe per tag."""
    return cast(
        tuple[UUID, UUID, datetime] | None, connection.execute(_OPEN_REPAIR, request.keys(wg_id)).fetchone()
    )


def capture_refusal(connection: Connection, request: TaskCapture | None, task: TaskRow) -> tuple[str, str] | None:
    """The refusal of a `task.capture` (module docstring), None for one the hub accepts: a request for an entry whose
    task is open is answered also at the bound."""
    if request is None or len({key.epoch for key in request.entry}) != len(request.entry):
        return "rejected", "params_invalid"
    count = cast(tuple[int], connection.execute(_OPEN_REPAIRS, (task.id,)).fetchone())[0]
    if count < MAX_OPEN_REPAIRS or open_repair(connection, request, task.wg_id) is not None:
        return None
    return "denied", "limit_exceeded"


def capture(
    connection: Connection,
    task: TaskRow,
    request: TaskCapture,
    *,
    operation: UUID,
    session: UUID,
    device: UUID,
    owner: UUID,
    now: datetime,
    effects: Effects,
    switches: Switches,
    depth: int,
) -> UUID:
    """The open task of an accepted `task.capture`'s entry, else the task it captures (module docstring); its ID."""
    found = open_repair(connection, request, task.wg_id)
    if found is None:
        captured = create(
            connection,
            task,
            request,
            operation=operation,
            session=session,
            device=device,
            owner=owner,
            now=now,
            effects=effects,
            switches=switches,
            depth=depth,
        )
        found = (captured, task.id, now)
    connection.execute(
        _TAKE_REPAIR, {**request.keys(task.wg_id), "task": found[0], "asking": found[1], "at": found[2]}
    )
    return found[0]


def captured_repair(connection: Connection, request: TaskCapture, wg_id: UUID) -> UUID | None:
    """The task a repeated `task.capture` that captured none answers: the entry's open one, else its last."""
    found = open_repair(connection, request, wg_id) or connection.execute(_LAST_REPAIR, request.keys(wg_id)).fetchone()
    return None if found is None else cast(UUID, found[0])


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

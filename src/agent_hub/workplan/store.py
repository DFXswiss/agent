"""Sprints of a board and the tasks they hold (ADR-906 section 4; work package WM-07; `hub.sprint`, migration
`20261216091619_sprints`).

The hub holds IDs, codes, numbers, days and times only; the name and the goal of a sprint are the sealed event
`sprint.profile` of the organization (`ref` the sprint's ID). Reading needs `org:member`; planning - creating, starting,
completing, archiving a sprint - is a member's with write access (`org:member`, `write`; open decision D-906-2, built
by its recommendation: planning stays with everyone who may write the tasks). Nothing is deleted: a planned sprint is
archived, a closed sprint stays.

- **A sprint** belongs to a stored, live board of mode `scrum` (`409 conflict`, `board_not_scrum`, for any other mode,
  `archived` for an archived board), under a client-chosen UUIDv7, with the board's next number (1, 2, ...). It is
  `planned`, `active` or `closed`. Its days are UTC days (invariant 15): a planned sprint may have none, an active or
  closed one has both; the end is not before the start and a sprint spans at most `DAYS_MAX` days (`400
  request_invalid` at `/end_date`), within the years 1900 to 2999.
- **One active sprint per board** (`409 conflict`, `sprint_active`, for a second start; the unique index
  `sprint_active` guards it for every writer). A sprint is started with its days (also an empty one) and only once.
- **Completing** an active sprint leaves no open unit in it (ADR-906 section 4, invariant 1's container rule). A unit
  is a task with the sub-tasks it holds in the sprint; it is open while one of its tasks is open, and an open unit
  leaves whole - a done parent with an open sub-task moves with it. The open units the acting person may write go
  where the request says (`to_sprint_id`: a planned sprint of the same board, else the backlog), within that
  sprint's capacity (`413 quota_exceeded`, scope `sprint`); the open units the person may not write go to the backlog.
  The answer counts `moved` and `to_backlog` over the tasks the person reads, never one the person cannot read
  (invariant 2).
- **Archiving** a planned sprint moves every task in it to the backlog (the container rule); an active or closed sprint
  is not archived (`409 conflict`, `state`). Restoring it needs the live board of mode `scrum` and room among the
  board's live sprints. The answer of an archive counts `to_backlog` over the tasks the person reads.
- **A board that is archived or changed to `kanban`** keeps no planned or active sprint (`settle_board`, called by
  `agent_hub.boards.store` under its configuration lock): it is refused while the board has an active sprint (`409
  conflict`, `sprint_active`), and its planned sprints are archived with their tasks going to the backlog - while they
  hold at most `CAPACITY` tasks together; more is refused (`409 conflict`, `sprint_tasks`: archive some of the sprints
  first, each an act of its own). Restoring the board restores none of them.
- **Capacity**: a sprint holds at most `CAPACITY` tasks, every task of a unit counted (the exception of a bound that
  ADR-906 section 12, invariant 2 decides: the refusal tells that the sprint is full). `LIVE_SPRINTS` planned and
  active sprints per board, `STORED_SPRINTS` sprints per board in all (`413 quota_exceeded`, scope `board`).
- **Locks**: every write takes the organization's lock of its sprints first (`agent_hub.workplan.locks`, place 2c of
  `agent_hub.workitems.store.LOCK_ORDER`), then the rows of the sprint, then the rows of the tasks it moves (all of
  them in one statement, in the order of their IDs, `_members`; the writes then move the parents before their
  sub-tasks, on rows already held), and the audit lock last.

Every stored change is an audit row (invariant 5): `sprint.put`, `sprint.start`, `sprint.complete`, `sprint.archive`
and `sprint.unarchive` of the organization for the sprint, and one `task.fields {sprint_id, cause}` per task whose
sprint an act changed, under the acting person, `cause` `sprint_complete`, `sprint_archived` or the board's
`board_archived` / `board_kanban`. The start and the end of a sprint tell the assignees of its tasks `sprint.state`
(`agent_hub.workplan.notification_kinds`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from random import SystemRandom
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.read import readable_workgroups
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit, append_audits
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import is_uuid7
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, Actor, TaskRow, audit_row
from agent_hub.tasks import days
from agent_hub.workplan.locks import lock_sprints

Connection = psycopg.Connection[Any]
POINTS_MAX = 999
"""The largest story points of a task, a whole number from 0, for every writer: the CHECK `task_points` (migration
`20261216091619_sprints`), the fields route (`agent_hub.workplan.task_fields`), the contract `story_points` of
`contracts/common.json` and the agent tool (`agent_platform.sprints.POINTS_MAX`) hold the same value (a test compares
them). Whole numbers, because the query language compares whole numbers (`agent_hub.tasks.query.NUMBER`)."""
CAPACITY = 50
"""The most tasks one sprint holds (`413 quota_exceeded`, scope `sprint`), sub-tasks counted, and the most tasks one
act on sprints moves (`settle_board`): every moved task costs a row update with its six history triggers, an audit row
and a frame, about 0.5 ms at a volume like production's, so an act that moves `CAPACITY` tasks answers within its
maximum with room for the slowest requests (rule E-87, ADR-1191; the figures are in
`docs/platform/hub-call-inventory.md`, V31: at 100 a parent with 99 sub-tasks and a board's change to Kanban had
requests over 100 ms)."""
LIVE_SPRINTS = 20
"""The most planned and active sprints of one board that are not archived."""
STORED_SPRINTS = 2000
"""The most sprints of one board in all, the highest number of a sprint (the CHECK `sprint_number_range`)."""
DAYS_MAX = 366
"""A sprint spans at most this many days, its first and its last day counted (the CHECK `sprint_days`)."""
PLANNED, ACTIVE, CLOSED = "planned", "active", "closed"
STATES = (PLANNED, ACTIVE, CLOSED)
POINTS, TIME, TASKS = "points", "time", "tasks"
UNITS = (POINTS, TIME, TASKS)
"""The units a board counts in (`hub.board.estimate_unit`)."""
SPRINT_COMPLETE, SPRINT_ARCHIVED, BOARD_ARCHIVED, BOARD_KANBAN = (
    "sprint_complete",
    "sprint_archived",
    "board_archived",
    "board_kanban",
)
"""`cause` of the audit row `task.fields` of a task an act on a container moved to the backlog or another sprint."""
STARTED, COMPLETED = "started", "completed"
"""The two states a `sprint.state` notification tells of."""
LIST_DEFAULT, LIST_MAX = 50, 200
_SPRINT = (
    "id, org_id, board_id, number, state, start_date, end_date, started_at, started_by, completed_at, completed_by,"
    " created_by, created_at, archived_at, archived_by"
)
UNIT_SQL = {
    POINTS: "COALESCE(sum(t.points), 0)",
    TIME: "COALESCE(sum(COALESCE(t.remaining_seconds, t.estimate_seconds)), 0)",
    TASKS: "count(*)",
}
"""The estimate of a set of tasks `t` in a board's unit: the sum of their points, the sum of their remaining estimates
(the original one where a task has no remaining one) in seconds, or their number; a task without a value counts 0."""


@dataclass(frozen=True)
class Sprint:
    """One row of `hub.sprint`."""

    id: UUID
    org_id: UUID
    board_id: UUID
    number: int
    state: str
    start_date: date | None
    end_date: date | None
    started_at: datetime | None
    started_by: UUID | None
    completed_at: datetime | None
    completed_by: UUID | None
    created_by: UUID
    created_at: datetime
    archived_at: datetime | None
    archived_by: UUID | None

    def json(self) -> dict[str, Any]:
        """The sprint in the API form (`sprint` of `contracts/api/objects.json`)."""
        return {
            "sprint_id": str(self.id),
            "board_id": str(self.board_id),
            "number": self.number,
            "state": self.state,
            "start_date": _day(self.start_date),
            "end_date": _day(self.end_date),
            "started_at": _time(self.started_at),
            "started_by": _id(self.started_by),
            "completed_at": _time(self.completed_at),
            "completed_by": _id(self.completed_by),
            "created_at": format_time(self.created_at),
            "created_by": str(self.created_by),
            "archived_at": _time(self.archived_at),
            "archived_by": _id(self.archived_by),
        }

    @property
    def open(self) -> bool:
        """The sprint takes tasks: planned or active, not archived."""
        return self.state in (PLANNED, ACTIVE) and self.archived_at is None


def _day(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _id(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def _invalid(*pointers: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": list(pointers)})


def _conflict(reason: str) -> HubError:
    return HubError("conflict", detail={"reason": reason})


def _quota(scope: str, limit: int, used: int) -> HubError:
    return HubError("quota_exceeded", detail={"quota": {"scope": scope, "limit": limit, "used": used}})


def parse_day(text: str | None, pointer: str) -> date | None:
    """A day of a request: None, or `YYYY-MM-DD` in the years 1900 to 2999 - the bounds `DAY_MIN` and `DAY_MAX` of
    `agent_hub.tasks.days.parse_day`, which the CHECK `sprint_days` repeats (`400 request_invalid` at the pointer)."""
    if text is None:
        return None
    found = days.parse_day(text)
    if found is None:
        raise _invalid(pointer)
    return found


def check_days(start: date | None, end: date | None, *, required: bool) -> None:
    """The days of a sprint: both or neither (both when `required`), the end not before the start and at most
    `DAYS_MAX` days in all (`400 request_invalid` at `/start_date` or `/end_date`)."""
    if (start is None) != (end is None) or (required and start is None):
        raise _invalid("/start_date" if start is None else "/end_date")
    if start is not None and end is not None and not 0 <= (end - start).days < DAYS_MAX:
        raise _invalid("/end_date")


def _audit(connection: Connection, user: UUID, action: str, sprint: Sprint, now: datetime, **detail: Any) -> None:
    """One audit row of the organization for a change of a sprint (IDs, codes, numbers and days only)."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=sprint.org_id,
            target_kind="sprint",
            target_id=str(sprint.id),
            detail={"board_id": str(sprint.board_id), **detail},
        ),
    )


def find(connection: Connection, sprint: UUID, lock: str = "") -> Sprint | None:
    """The stored sprint (None for none), `lock` e.g. ` FOR UPDATE`."""
    found = connection.execute(f"SELECT {_SPRINT} FROM hub.sprint WHERE id = %s{lock}", (sprint,)).fetchone()
    return None if found is None else Sprint(*found)


def of_org(connection: Connection, org: UUID, sprint: UUID, lock: str = "") -> Sprint:
    """The sprint of the organization (`404 not_found` for an unknown one and one of another organization)."""
    found = find(connection, sprint, lock)
    if found is None or found.org_id != org:
        raise HubError("not_found")
    return found


def board_row(connection: Connection, board: UUID) -> tuple[UUID, UUID, str, datetime | None, str] | None:
    """`(org, topic, mode, archived_at, estimate_unit)` of a stored board."""
    found = connection.execute(
        "SELECT org_id, topic_id, mode, archived_at, estimate_unit FROM hub.board WHERE id = %s", (board,)
    ).fetchone()
    return None if found is None else cast(tuple[UUID, UUID, str, datetime | None, str], tuple(found))


def _scrum(connection: Connection, board: UUID) -> None:
    """The board takes sprints: live and of mode `scrum` (`409 conflict`, `archived` or `board_not_scrum`)."""
    held = cast(tuple[UUID, UUID, str, datetime | None, str], board_row(connection, board))
    if held[3] is not None:
        raise _conflict("archived")
    if held[2] != "scrum":
        raise _conflict("board_not_scrum")


def _counts(connection: Connection, board: UUID) -> tuple[int, int, int]:
    """`(live, stored, highest number)` of the board's sprints."""
    return cast(
        tuple[int, int, int],
        connection.execute(
            "SELECT count(*) FILTER (WHERE state <> 'closed' AND archived_at IS NULL), count(*),"
            " COALESCE(max(number), 0) FROM hub.sprint WHERE board_id = %s",
            (board,),
        ).fetchone(),
    )


def _member(connection: Connection, user: UUID, org: UUID) -> None:
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org, write=True)


# --- reading ---


def get_sprint(connection: Connection, user: UUID, org: UUID, sprint: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/sprints/{sprint}`."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    return {"sprint": of_org(connection, org, sprint).json()}


def list_sprints(
    connection: Connection,
    user: UUID,
    org: UUID,
    board: UUID,
    *,
    state: str | None,
    archived: bool,
    before: int | None,
    limit: int,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/boards/{board}/sprints`: the sprints of a stored board, newest number first, those of one
    `state` only when it is named, the archived ones only with `archived`; a page before the number `before`, with
    `total`, the number of all sprints the filters select."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    held = board_row(connection, board)
    if held is None or held[0] != org:
        raise HubError("not_found")
    clauses: list[str] = ["board_id = %s"]
    params: list[Any] = [board]
    if state is not None:
        clauses.append("state = %s")
        params.append(state)
    if not archived:
        clauses.append("archived_at IS NULL")
    where = " AND ".join(clauses)
    total = cast(tuple[int], connection.execute(f"SELECT count(*) FROM hub.sprint WHERE {where}", params).fetchone())[0]
    page = "" if before is None else " AND number < %s"
    found = connection.execute(
        f"SELECT {_SPRINT} FROM hub.sprint WHERE {where}{page} ORDER BY number DESC LIMIT %s",
        (*params, *(() if before is None else (before,)), limit + 1),
    ).fetchall()
    shown = [Sprint(*row) for row in found[:limit]]
    return {
        "sprints": [sprint.json() for sprint in shown],
        "next_before": shown[-1].number if len(found) > limit else None,
        "total": total,
    }


def active_of(connection: Connection, board: UUID) -> Sprint | None:
    """The active sprint of a board, None for none."""
    found = connection.execute(
        f"SELECT {_SPRINT} FROM hub.sprint WHERE board_id = %s AND state = 'active'", (board,)
    ).fetchone()
    return None if found is None else Sprint(*found)


def open_of(connection: Connection, board: UUID) -> list[Sprint]:
    """The board's sprints that take tasks: the active one first, then the planned ones by number."""
    found = connection.execute(
        f"SELECT {_SPRINT} FROM hub.sprint WHERE board_id = %s AND state <> 'closed' AND archived_at IS NULL"
        " ORDER BY state = 'planned', number LIMIT %s",
        (board, LIVE_SPRINTS),
    ).fetchall()
    return [Sprint(*row) for row in found]


def held_by(connection: Connection, sprint: UUID) -> int:
    """The number of tasks a sprint holds, every task counted (the capacity's count)."""
    return cast(
        tuple[int], connection.execute("SELECT count(*) FROM hub.task WHERE sprint_id = %s", (sprint,)).fetchone()
    )[0]


def check_capacity(connection: Connection, sprint: UUID, coming: int = 0) -> None:
    """`413 quota_exceeded`, scope `sprint`, when the sprint holds more than `CAPACITY` tasks with the `coming` tasks
    the caller is about to move into it; the caller holds the organization's lock of its sprints and rolls back what it
    wrote."""
    used = held_by(connection, sprint) + coming
    if used > CAPACITY:
        raise _quota("sprint", CAPACITY, used)


# --- writing ---


def put_sprint(
    connection: Connection,
    user: UUID,
    org: UUID,
    sprint: UUID,
    *,
    board: UUID | None,
    start: date | None,
    end: date | None,
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/sprints/{sprint}` `{board_id?, start_date, end_date}`: a new planned sprint of a board under
    the client-chosen UUIDv7, or the days of a stored planned or active sprint (module docstring). Repeating the stored
    values changes nothing."""
    _member(connection, user, org)
    if not is_uuid7(str(sprint)):
        raise HubError("not_found")
    lock_sprints(connection, org)
    held = find(connection, sprint, " FOR UPDATE")
    if held is not None and held.org_id != org:
        raise HubError("id_conflict")
    if held is None:
        found = None if board is None else board_row(connection, board)
        if board is None or found is None or found[0] != org:
            raise _invalid("/board_id")
        check_days(start, end, required=False)
        _scrum(connection, board)
        live, stored, number = _counts(connection, board)
        if live >= LIVE_SPRINTS:
            raise _quota("board", LIVE_SPRINTS, live)
        if stored >= STORED_SPRINTS:
            raise _quota("board", STORED_SPRINTS, stored)
        connection.execute(
            "INSERT INTO hub.sprint (id, org_id, board_id, number, start_date, end_date, created_by, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (sprint, org, board, number + 1, start, end, user, now),
        )
        created = cast(Sprint, find(connection, sprint))
        _audit(connection, user, "sprint.put", created, now, number=number + 1, **_days(start, end), created=True)
        return {"sprint": created.json()}
    if board is not None and board != held.board_id:
        raise _invalid("/board_id")
    if held.state == CLOSED:
        raise _conflict(CLOSED)
    if held.archived_at is not None:
        raise _conflict("archived")
    check_days(start, end, required=held.state == ACTIVE)
    if (held.start_date, held.end_date) == (start, end):
        unchanged()
        return {"sprint": held.json()}
    connection.execute("UPDATE hub.sprint SET start_date = %s, end_date = %s WHERE id = %s", (start, end, sprint))
    changed = cast(Sprint, find(connection, sprint))
    _audit(connection, user, "sprint.put", changed, now, number=held.number, **_days(start, end), created=False)
    return {"sprint": changed.json()}


def _days(start: date | None, end: date | None) -> dict[str, Any]:
    return {"start_date": _day(start), "end_date": _day(end)}


def start_sprint(
    connection: Connection,
    switches: Switches,
    user: UUID,
    org: UUID,
    sprint: UUID,
    *,
    start: date,
    end: date,
    now: datetime,
    effects: Effects,
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/sprints/{sprint}/start` `{start_date, end_date}` (module docstring): a planned sprint
    becomes the board's active one with its days. Starting the active sprint again with its days changes nothing."""
    _member(connection, user, org)
    check_days(start, end, required=True)
    lock_sprints(connection, org)
    held = of_org(connection, org, sprint, " FOR UPDATE")
    if held.state == ACTIVE and (held.start_date, held.end_date) == (start, end):
        unchanged()
        return {"sprint": held.json()}
    if held.state != PLANNED:
        raise _conflict("state")
    if held.archived_at is not None:
        raise _conflict("archived")
    _scrum(connection, held.board_id)
    if active_of(connection, held.board_id) is not None:
        raise _conflict("sprint_active")
    connection.execute(
        "UPDATE hub.sprint SET state = 'active', start_date = %s, end_date = %s, started_at = %s, started_by = %s"
        " WHERE id = %s",
        (start, end, now, user, sprint),
    )
    started = cast(Sprint, find(connection, sprint))
    _audit(connection, user, "sprint.start", started, now, **_days(start, end))
    _announce(connection, switches, started, STARTED, user=user, now=now, effects=effects)
    return {"sprint": started.json()}


@dataclass(frozen=True)
class _Member:
    """A task of a sprint as an act on the sprint reads it."""

    id: UUID
    wg_id: UUID
    parent_id: UUID | None
    level: str
    status: str


def _members(connection: Connection, sprint: UUID) -> list[_Member]:
    """The tasks of a sprint, held `FOR NO KEY UPDATE` in the order of their IDs after the global audit lock (as
    `taskstate.lock_tasks`, the one order of its module docstring: the act's audit rows follow, `_audit_moves`)."""
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    return [
        _Member(*row)
        for row in connection.execute(
            "SELECT id, wg_id, parent_id, hub.task_level(issue_type, type_id), status FROM hub.task"
            " WHERE sprint_id = %s ORDER BY id FOR NO KEY UPDATE",
            (sprint,),
        ).fetchall()
    ]


def units(members: Sequence[_Member]) -> list[list[_Member]]:
    """The units of a sprint's tasks: each task that is no sub-task of a task in the sprint, with its sub-tasks in the
    sprint after it (a sub-task whose parent is not in the sprint is a unit of its own)."""
    held = {member.id for member in members}
    roots = [m for m in members if not (m.level == "subtask" and m.parent_id in held)]
    found = {root.id: [root] for root in roots}
    for member in members:
        if member.level == "subtask" and member.parent_id in held:
            found[member.parent_id].append(member)
    return [found[root.id] for root in roots]


def _move(
    connection: Connection,
    moved: Sequence[_Member],
    target: UUID | None,
) -> dict[UUID, UUID | None]:
    """Move tasks to `target` (None: the backlog), the parents first, then the sub-tasks (the trigger
    `task_tree_sprint` gives a sub-task its parent's sprint); the sprint each moved task holds after it. The rows are
    held already, after the audit lock (`_members`)."""
    if not moved:
        return {}
    parents = [m.id for m in moved if m.level != "subtask"]
    subtasks = [m.id for m in moved if m.level == "subtask"]
    for ids in (parents, subtasks):
        if ids:
            connection.execute("UPDATE hub.task SET sprint_id = %s WHERE id = ANY(%s::uuid[])", (target, ids))
    return {
        row[0]: row[1]
        for row in connection.execute(
            "SELECT id, sprint_id FROM hub.task WHERE id = ANY(%s::uuid[])", ([m.id for m in moved],)
        ).fetchall()
    }


PAD = "sprint.pad"
"""The audit action of a row that fills the rows of an act under the container rule up to `CAPACITY`
(`_audit_moves`)."""
_ORDER = SystemRandom()
"""The random order of the rows of such an act."""


def _audit_moves(
    connection: Connection,
    user: UUID,
    org: UUID,
    after: dict[UUID, UUID | None],
    *,
    cause: str,
    now: datetime,
    effects: Effects,
) -> None:
    """The audit rows of an act under the container rule (ADR-906 section 12, invariants 1, 2 and 5), appended together
    (one lock, one read of the chain's head and one insert, ADR-1191), and a frame per moved task.

    - One row `task.fields {sprint_id, cause}` per moved task: under the acting person for a task the person reads,
      else under the hub with the person in `by` - a row whose actor is the person is in the person's own actions
      (`agent_hub.audit.query`), which would list the task.
    - Rows `sprint.pad` of no organization (no list answers one) fill the act's rows up to `CAPACITY`, the most tasks
      one act moves, and every row of the act takes a random place among them: the chain numbers every row (`seq`), so
      the places of the rows a reader sees, among a number of rows that depended on the tasks moved, would tell how many
      tasks the reader cannot read. Every act writes its `CAPACITY` rows, also one that moves no task."""
    tasks = rows.tasks_json(connection, list(after)) if after else {}
    held = {
        row[0]: TaskRow(*row)
        for row in connection.execute(
            "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = ANY(%s::uuid[])",
            (list(after),),
        ).fetchall()
    }
    readable = _readable(connection, org, user)
    person = Actor("user", user)
    batch = [
        audit_row(
            person if held[task].wg_id in readable else HUB,
            "task.fields",
            held[task],
            now,
            detail={
                "sprint_id": None if after[task] is None else str(after[task]),
                "cause": cause,
                **({} if held[task].wg_id in readable else {"by": str(user)}),
            },
        )
        for task in sorted(after)
    ]
    batch += [AuditRow(at=now, actor_kind=HUB.kind, action=PAD, result="ok") for _ in range(CAPACITY - len(batch))]
    _ORDER.shuffle(batch)
    append_audits(connection, batch)
    for task in sorted(after):
        effects.org_frame(held[task].org_id, "task", tasks[task])


def _readable(connection: Connection, org: UUID, user: UUID) -> set[UUID]:
    return set(readable_workgroups(connection, org, user))


def complete_sprint(
    connection: Connection,
    switches: Switches,
    user: UUID,
    org: UUID,
    sprint: UUID,
    *,
    to: UUID | None,
    now: datetime,
    effects: Effects,
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/sprints/{sprint}/complete` `{to_sprint_id}` (module docstring): `{sprint, moved,
    to_backlog}`."""
    _member(connection, user, org)
    lock_sprints(connection, org)
    held = of_org(connection, org, sprint, " FOR UPDATE")
    if held.state != ACTIVE:
        raise _conflict("state")
    if to is not None:
        target = find(connection, to, " FOR UPDATE")
        if target is None or target.board_id != held.board_id or target.state != PLANNED or not target.open:
            raise _invalid("/to_sprint_id")
    writable: dict[UUID, bool] = {}
    to_target: list[_Member] = []
    to_backlog: list[_Member] = []
    for unit in units(_members(connection, sprint)):
        if all(member.status == "completed" for member in unit):
            continue
        wg = unit[0].wg_id
        if wg not in writable:
            writable[wg] = rights.can(connection, user, rights.TASK_WRITE, wg_id=wg)
        (to_target if to is not None and writable[wg] else to_backlog).extend(unit)
    if to is not None and to_target:
        used = held_by(connection, to)
        if used + len(to_target) > CAPACITY:
            raise _quota("sprint", CAPACITY, used + len(to_target))
    after = {**_move(connection, to_target, to), **_move(connection, to_backlog, None)}
    connection.execute(
        "UPDATE hub.sprint SET state = 'closed', completed_at = %s, completed_by = %s WHERE id = %s",
        (now, user, sprint),
    )
    closed = cast(Sprint, find(connection, sprint))
    _audit_moves(connection, user, org, after, cause=SPRINT_COMPLETE, now=now, effects=effects)
    _audit(connection, user, "sprint.complete", closed, now, to_sprint_id=None if to is None else str(to))
    _announce(connection, switches, closed, COMPLETED, user=user, now=now, effects=effects, moved=list(after))
    readable = _readable(connection, org, user)
    return {
        "sprint": closed.json(),
        "moved": sum(1 for member in to_target if member.wg_id in readable),
        "to_backlog": sum(1 for member in to_backlog if member.wg_id in readable),
    }


def _empty(
    connection: Connection, user: UUID, sprints: Sequence[Sprint], *, cause: str, now: datetime, effects: Effects
) -> list[_Member]:
    """Every task of the planned `sprints` (of one organization) goes to the backlog (the container rule), audited per
    task in one batch of the act (`_audit_moves`); the moved tasks."""
    moved = [member for held in sprints for member in _members(connection, held.id)]
    after = _move(connection, moved, None)
    if sprints:
        _audit_moves(connection, user, sprints[0].org_id, after, cause=cause, now=now, effects=effects)
    return moved


def archive_sprint(
    connection: Connection,
    user: UUID,
    org: UUID,
    sprint: UUID,
    *,
    archived: bool,
    now: datetime,
    effects: Effects,
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/sprints/{sprint}/archive` and `…/unarchive` (module docstring): `{sprint, to_backlog}`. A
    repetition changes nothing."""
    _member(connection, user, org)
    lock_sprints(connection, org)
    held = of_org(connection, org, sprint, " FOR UPDATE")
    if (held.archived_at is not None) == archived:
        unchanged()
        return {"sprint": held.json(), "to_backlog": 0}
    if held.state != PLANNED:
        raise _conflict("state")
    moved: list[_Member] = []
    if archived:
        moved = _empty(connection, user, [held], cause=SPRINT_ARCHIVED, now=now, effects=effects)
        connection.execute(
            "UPDATE hub.sprint SET archived_at = %s, archived_by = %s WHERE id = %s", (now, user, sprint)
        )
    else:
        _scrum(connection, held.board_id)
        live = _counts(connection, held.board_id)[0]
        if live >= LIVE_SPRINTS:
            raise _quota("board", LIVE_SPRINTS, live)
        connection.execute("UPDATE hub.sprint SET archived_at = NULL, archived_by = NULL WHERE id = %s", (sprint,))
    changed = cast(Sprint, find(connection, sprint))
    _audit(connection, user, "sprint.archive" if archived else "sprint.unarchive", changed, now)
    readable = _readable(connection, org, user)
    return {"sprint": changed.json(), "to_backlog": sum(1 for member in moved if member.wg_id in readable)}


def settle_board(
    connection: Connection, user: UUID, org: UUID, board: UUID, *, cause: str, now: datetime, effects: Effects
) -> None:
    """The sprints' part of archiving a board or changing it to `kanban` (module docstring): `409 conflict`
    (`sprint_active`) while the board has an active sprint, else every planned sprint of it is archived with its tasks
    going to the backlog (`sprint.archive` with `cause`, `task.fields` with `cause` per task) - at most `CAPACITY`
    tasks in all, else `409 conflict` (`sprint_tasks`), so the act answers within its maximum (rule E-87). The bound
    counts every task, also one the person cannot read, as the capacity of a sprint does (the exception of a bound,
    ADR-906 section 12, invariant 2). The caller holds the organization's configuration lock and has taken the lock of
    its sprints before the board's row."""
    if active_of(connection, board) is not None:
        raise _conflict("sprint_active")
    held_tasks = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM hub.task t JOIN hub.sprint s ON s.id = t.sprint_id"
            " WHERE s.board_id = %s AND s.state = 'planned' AND s.archived_at IS NULL",
            (board,),
        ).fetchone(),
    )[0]
    if held_tasks > CAPACITY:
        raise _conflict("sprint_tasks")
    planned = list(open_of(connection, board))
    if not planned:
        return
    _empty(connection, user, planned, cause=cause, now=now, effects=effects)
    for held in planned:
        connection.execute(
            "UPDATE hub.sprint SET archived_at = %s, archived_by = %s WHERE id = %s", (now, user, held.id)
        )
        _audit(connection, user, "sprint.archive", cast(Sprint, find(connection, held.id)), now, cause=cause)


# --- the notification of a sprint's start and end ---


def _announce(
    connection: Connection,
    switches: Switches,
    sprint: Sprint,
    state: str,
    *,
    user: UUID,
    now: datetime,
    effects: Effects,
    moved: Sequence[UUID] = (),
) -> None:
    """`sprint.state` to the assignees of the sprint's tasks (`agent_hub.workplan.notification_kinds`): one row per
    assignee about the first of their tasks in the sprint by rank that they read, so it tells of no task they cannot
    read and nobody hears of a sprint none of whose tasks they read. The acting person is told nothing (`work.notify`
    leaves out its `actor`). For a sprint that is completed, its tasks are those it still holds and those the
    completion just moved out (`moved`)."""
    from agent_hub.notifications import work  # noqa: PLC0415 - the notifications area imports the tasks area
    from agent_hub.workplan.notification_kinds import SPRINT_STATE, reference  # noqa: PLC0415 - imports this module

    found = connection.execute(
        "SELECT t.assignee_id, t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason FROM hub.task t"
        " WHERE t.assignee_id IS NOT NULL AND (t.sprint_id = %s OR t.id = ANY(%s::uuid[]))"
        " ORDER BY t.assignee_id, t.rank",
        (sprint.id, list(moved)),
    ).fetchall()
    if not found:
        return
    # one read of who reads which workgroup, one write of every row and one signal: a statement per assignee grew with
    # the assignees (ADR-1191)
    reading = work.readers_of(connection, {item[3] for item in found}, {item[0] for item in found})
    first: dict[UUID, TaskRow] = {}
    for assignee, *task in found:
        if assignee not in first and (task[2], assignee) in reading:
            first[assignee] = TaskRow(*task)
    ref = reference(user, state, sprint.id)
    pairs = [(task, assignee) for assignee, task in first.items()]
    if work.notify_each(connection, switches, SPRINT_STATE, pairs, actor=user, now=now, ref=ref):
        work.announce_ref(effects, SPRINT_STATE, ref, now)

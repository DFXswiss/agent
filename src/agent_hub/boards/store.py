"""The boards of a topic and their configuration (ADR-906 section 3; work package WM-05).

The hub holds IDs, codes, numbers and times only (`hub.board`, `hub.board_column`, `hub.board_column_status`); the
names of a board and of its columns and its quick filters are the sealed event `board.profile` of the organization
(`ref` the board ID). Reading needs `org:member`, configuring `org:admin` (open decision D-906-2, built by its
recommendation). Nothing is deleted: a board and a column are archived, a status leaves a column by an ended row.

- **A status key** names a status of the topic's workflow the way a board's map stores it: a default status by its
  category code (`todo`, `inProgress`, `completed`), any other status by its ID. A request may name a default status by
  its ID as well; the hub stores and answers its category. So the columns of the default statuses survive every change
  of the topic's workflow, and a board made under the built-in workflow, which has no status IDs, keeps its columns
  when the topic gets an own workflow.
- **The computed default board.** A topic without a live stored board has one board all the same, computed from its
  workflow and stored nowhere: mode `kanban`, no swimlane, one column per live status of the workflow in its order
  (categories `todo`, `inProgress`, `completed`, then the statuses' positions), named by its status, no limit. Its
  address is `default-<topic ID>` (`parse_board`), which every route that names a board takes while the topic has no
  live stored board, and its columns are named by their status keys.
- **A stored board** (`put_board`) is written whole under a client-chosen UUIDv7 with `expected_version` (0 creates
  it, otherwise the stored version: `409 version_conflict` with `detail.expected`). A new board names its topic, which
  never changes (`400 request_invalid` at `/topic_id`), and takes the topic's next position. The body names every
  column in its order with a client-chosen UUIDv7, the status keys it shows and its WIP limit; a stored column the body
  leaves out is refused (`400` at `/columns`), a column is archived by `archived: true` and an archived column stays
  archived (`400` at its `archived`): a new column does whatever a restored one would. A status key stands in at most
  one live column (`400` at its pointer) and must be a live status of the topic's workflow (`400` at its pointer); a
  live status in no column is not on the board, and the answer names such statuses (`unmapped`).
- **A status that goes** (ADR-906 section 1, extended here for boards as the package list's ownership table says): when
  an admin archives a status (`agent_hub.workflows.store.put_workflow`) or gives a topic another workflow
  (`put_topic_workflow`), the same transaction ends every row of a board's map that names the status and, where the
  status that takes over its tasks stands in no column of that board, maps it to the column of the status that went
  (`remap`). So the cards of a status that goes stay in their column, unless the status that takes over shows them in
  another one already; a board never names a status that no longer takes tasks. Each changed board gets its next
  `version` (a `PUT` with the version before is `409 version_conflict`) and an audit row `board.remap` under the admin
  of the change.
- **Archive** (`archive_board`): an archived board keeps its columns and map and shows nothing new; a topic whose last
  live board is archived has the computed default board again. Taking the archive back needs room among the topic's
  live boards.
- **Bounds** (invariant 8): `LIVE_BOARDS` live and `STORED_BOARDS` stored boards per topic (`413 quota_exceeded`, scope
  `topic`, in boards), `LIVE_COLUMNS` live and `STORED_COLUMNS` stored columns per board (scope `board`, in columns), a
  WIP limit from 1 to `WIP_MAX`. The stored bounds keep a board's read, its `PUT` and its `board.profile` bounded.
- **Locks.** Every write of a board, and the remap of a status that goes, takes the organization's lock of its
  configuration first (`CONFIG_LOCK`, the lock of `agent_hub.workflows.store`), then the rows of its board: so a board
  is judged against the workflow of its topic as the last change of either left them, and a status cannot go between
  the check of a board and its commit.
- **The unit a board counts in** (ADR-906 section 4, work package WM-07): `estimate_unit`, `points`, `time` or `tasks`
  (the default of a new board and of every board stored before; the computed default board counts in `tasks`). A
  `PUT` that names none keeps the stored unit.
- **Sprints** (work package WM-07): only a live board of mode `scrum` has planned or active sprints. A `PUT` that
  changes a board from `scrum` to `kanban` and an archive are refused while the board has an active sprint (`409
  conflict`, `sprint_active`), and archive the board's planned sprints with their tasks going to the backlog
  (`agent_hub.workplan.store.settle_board`; refused with `sprint_tasks` while they hold more than `CAPACITY` tasks) -
  the only writes of a board that touch a task. They take the organization's lock of its sprints after the
  configuration lock and before the board's row (place 2c of `agent_hub.workitems.store.LOCK_ORDER`); every other
  write of a board touches no task.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import is_uuid7, uuid7
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.tasks.fields import STATUSES, topic_known
from agent_hub.workplan.locks import lock_sprints

Connection = psycopg.Connection[Any]
MODES = ("scrum", "kanban")
SWIMLANES = ("none", "assignee", "epic", "urgency")
KANBAN, NO_LANE = "kanban", "none"
LIVE_BOARDS, STORED_BOARDS = 10, 50
"""Live and stored boards per topic."""
LIVE_COLUMNS, STORED_COLUMNS = 10, 50
"""Live and stored columns per board."""
WIP_MAX = 9999
"""The largest WIP limit of a column (the CHECK of `hub.board_column.wip_max`, the contract `board_wip`)."""
KEYS_MAX = 103
"""The most status keys one column names: every status a workflow stores (100) and the three categories."""
CONFIG_LOCK = 742180906
"""The organization's lock of its configuration (`agent_hub.workflows.store.CONFIG_LOCK`)."""
DEFAULT = "default-"
"""The prefix of the address of a topic's computed default board (`default-<topic ID>`)."""
STATUS_ARCHIVED, WORKFLOW_CHANGE = "status_archived", "workflow_change"
"""`cause` of the audit row `board.remap`."""
_HEAD = (
    "id, org_id, topic_id, mode, swimlane, position, version, created_by, created_at, updated_by, updated_at,"
    " archived_at, estimate_unit"
)
UNITS = ("points", "time", "tasks")
"""The units a board counts in (`agent_hub.workplan.store.UNITS`)."""
DEFAULT_UNIT = "tasks"


@dataclass(frozen=True)
class BoardRef:
    """A board a route names: a stored one (`board`), or the computed default board of `topic`."""

    board: UUID | None = None
    topic: UUID | None = None


@dataclass(frozen=True)
class ColumnSpec:
    """One column of a `put_board` request."""

    id: UUID
    statuses: tuple[str, ...] = ()
    wip_max: int | None = None
    archived: bool = False


def _invalid(*pointers: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": list(pointers)})


def _quota(scope: str, limit: int, used: int) -> HubError:
    return HubError("quota_exceeded", detail={"quota": {"scope": scope, "limit": limit, "used": used}})


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _audit(
    connection: Connection, user: UUID, action: str, board: UUID, *, org: UUID, now: datetime, **detail: Any
) -> None:
    """One audit row of the organization for a change of a board (codes, IDs and numbers only)."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            target_kind="board",
            target_id=str(board),
            detail=detail,
        ),
    )


def lock_config(connection: Connection, org: UUID) -> None:
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (CONFIG_LOCK, str(org)))


def parse_board(text: str) -> BoardRef:
    """The board of a path: a UUIDv7, or `default-<topic ID>`; anything else is `404 not_found`. Its length is judged
    first, so no text of any length reaches the parser of an ID."""
    from agent_hub.events.routes import parse_uuid  # noqa: PLC0415 - the events area imports the tasks area

    if len(text) > len(DEFAULT) + 36:
        raise HubError("not_found")
    topic = text.startswith(DEFAULT)
    try:
        found = cast(UUID, parse_uuid(text[len(DEFAULT) :] if topic else text))
    except ValueError:
        raise HubError("not_found") from None
    return BoardRef(topic=found) if topic else BoardRef(board=found)


# --- the statuses of a topic ---


def topic_workflow(connection: Connection, org: UUID, topic: UUID) -> UUID | None:
    """The own workflow of the topic of the organization, None for the built-in default workflow (a topic ref is
    unique only within its organization, ADR-906 section 1)."""
    found = connection.execute(
        "SELECT workflow_id FROM hub.topic_workflow WHERE org_id = %s AND topic_id = %s", (org, topic)
    ).fetchone()
    return None if found is None else cast(UUID | None, found[0])


def live_keys(connection: Connection, org: UUID, topic: UUID) -> list[tuple[str, str]]:
    """`(key, category)` of every live status of the topic's workflow in its order (module docstring)."""
    workflow = topic_workflow(connection, org, topic)
    if workflow is None:
        return [(category, category) for category in STATUSES]
    found = connection.execute(
        "SELECT id, category, category_default FROM hub.workflow_status WHERE workflow_id = %s AND archived_at IS NULL"
        " ORDER BY array_position(%s::text[], category), position, id",
        (workflow, list(STATUSES)),
    ).fetchall()
    return [(category if default else str(status), category) for status, category, default in found]


def _key_of(connection: Connection, workflow: UUID | None, text: str) -> str | None:
    """The status key a request names (a category, or a status ID - a default status's ID is its category), None
    when it is no live status of `workflow`."""
    if text in STATUSES:
        return text
    if workflow is None or len(text) != 36:
        return None
    try:
        status = UUID(text)
    except ValueError:
        return None
    found = connection.execute(
        "SELECT category, category_default FROM hub.workflow_status WHERE id = %s AND workflow_id = %s"
        " AND archived_at IS NULL",
        (status, workflow),
    ).fetchone()
    if found is None:
        return None
    return str(found[0]) if found[1] else str(status)


# --- reading ---


def _columns(connection: Connection, board: UUID, lock: str = "") -> list[tuple[Any, ...]]:
    """`(id, position, wip_max, archived_at)` of every stored column of a board in its order."""
    return connection.execute(
        "SELECT id, position, wip_max, archived_at FROM hub.board_column WHERE board_id = %s"
        f" ORDER BY position, id{lock}",
        (board,),
    ).fetchall()


def _mapped(connection: Connection, board: UUID) -> dict[UUID, list[str]]:
    """The live status keys of each column of a board, in the order they were added."""
    found: dict[UUID, list[str]] = {}
    for column, key in connection.execute(
        "SELECT column_id, COALESCE(status_id::text, category) FROM hub.board_column_status"
        " WHERE board_id = %s AND ended_at IS NULL ORDER BY added_at, id",
        (board,),
    ).fetchall():
        found.setdefault(column, []).append(str(key))
    return found


def _head_json(row: Sequence[Any]) -> dict[str, Any]:
    board, _org, topic, mode, swimlane, position, version, created_by, created_at, updated_by, updated_at, archived = (
        row[:12]
    )
    return {
        "board_id": str(board),
        "topic_id": str(topic),
        "computed": False,
        "mode": mode,
        "swimlane": swimlane,
        "estimate_unit": row[12],
        "position": position,
        "version": version,
        "created_by": str(created_by),
        "created_at": format_time(created_at),
        "updated_by": str(updated_by),
        "updated_at": format_time(updated_at),
        "archived_at": _time(archived),
    }


def board_json(connection: Connection, row: Sequence[Any]) -> dict[str, Any]:
    """A stored board with every stored column in its order (archived ones with `archived_at` and no statuses), the
    statuses of a column in the order of the topic's workflow (`live_keys`), and the live statuses of the workflow that
    stand in no live column (`unmapped`)."""
    board, org, topic = row[0], row[1], row[2]
    mapped = _mapped(connection, board)
    live = live_keys(connection, org, topic)
    place = {key: index for index, (key, _category) in enumerate(live)}
    columns = [
        {
            "column_id": str(column),
            "statuses": sorted(mapped.get(column, []), key=lambda key: place.get(key, len(place)))
            if archived is None
            else [],
            "wip_max": wip_max,
            "archived_at": _time(archived),
        }
        for column, _position, wip_max, archived in _columns(connection, board)
    ]
    shown = {key for column in columns if column["archived_at"] is None for key in column["statuses"]}
    unmapped = [key for key, _category in live if key not in shown]
    return {**_head_json(row), "columns": columns, "unmapped": unmapped}


def default_json(connection: Connection, org: UUID, topic: UUID) -> dict[str, Any]:
    """The computed default board of a topic of the organization (module docstring)."""
    columns = [
        {"column_id": key, "statuses": [key], "wip_max": None, "archived_at": None}
        for key, _category in live_keys(connection, org, topic)
    ]
    return {
        "board_id": f"{DEFAULT}{topic}",
        "topic_id": str(topic),
        "computed": True,
        "mode": KANBAN,
        "swimlane": NO_LANE,
        "estimate_unit": DEFAULT_UNIT,
        "position": 0,
        "version": 0,
        "created_by": None,
        "created_at": None,
        "updated_by": None,
        "updated_at": None,
        "archived_at": None,
        "columns": columns,
        "unmapped": [],
    }


def _row(connection: Connection, board: UUID, lock: str = "") -> tuple[Any, ...] | None:
    found: tuple[Any, ...] | None = connection.execute(
        f"SELECT {_HEAD} FROM hub.board WHERE id = %s{lock}", (board,)
    ).fetchone()
    return found


def _live_count(connection: Connection, org: UUID, topic: UUID) -> tuple[int, int]:
    """`(live, stored)` boards of a topic of the organization."""
    return cast(
        tuple[int, int],
        connection.execute(
            "SELECT count(*) FILTER (WHERE archived_at IS NULL), count(*) FROM hub.board"
            " WHERE org_id = %s AND topic_id = %s",
            (org, topic),
        ).fetchone(),
    )


def resolve(connection: Connection, org: UUID, ref: BoardRef) -> dict[str, Any]:
    """The board a route names in the organization: a stored one of `org` (archived ones too), or the computed default
    board of a topic of `org` while the topic has no live stored board; `404 not_found` otherwise."""
    if ref.board is not None:
        row = _row(connection, ref.board)
        if row is None or row[1] != org:
            raise HubError("not_found")
        return board_json(connection, row)
    topic = cast(UUID, ref.topic)
    if not topic_known(connection, org, topic) or _live_count(connection, org, topic)[0]:
        raise HubError("not_found")
    return default_json(connection, org, topic)


def list_boards(connection: Connection, user: UUID, org: UUID, topic: UUID, *, archived: bool) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/{topic}/boards`: the live boards of a topic by position, with `archived` the archived
    ones as well, or the computed default board while it has no live one; `live` and `archived`, the hub's numbers of
    the topic's live and archived stored boards. The stored bound keeps the answer whole."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    shown = "" if archived else " AND archived_at IS NULL"
    found = connection.execute(
        f"SELECT {_HEAD} FROM hub.board WHERE org_id = %s AND topic_id = %s{shown} ORDER BY position, id LIMIT %s",
        (org, topic, STORED_BOARDS),
    ).fetchall()
    live, stored = _live_count(connection, org, topic)
    boards = [board_json(connection, row) for row in found]
    if not live:
        boards.insert(0, default_json(connection, org, topic))
    return {"boards": boards, "live": live, "archived": stored - live}


def get_board(connection: Connection, user: UUID, org: UUID, ref: BoardRef) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/boards/{board}`: one board (`404 not_found` for an unknown one)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    return {"board": resolve(connection, org, ref)}


# --- writing ---


def _check_columns(
    connection: Connection, workflow: UUID | None, columns: Sequence[ColumnSpec], stored: Mapping[UUID, tuple[Any, ...]]
) -> dict[UUID, list[str]]:
    """The status keys each live column of the request shows (module docstring), or the refusal with its pointer."""
    named = [spec.id for spec in columns]
    if set(stored) - set(named):
        raise _invalid("/columns")
    seen: dict[str, int] = {}
    keys: dict[UUID, list[str]] = {}
    for index, spec in enumerate(columns):
        pointer = f"/columns/{index}"
        if named.index(spec.id) != index:
            raise _invalid(f"{pointer}/column_id")
        held = stored.get(spec.id)
        if held is not None and held[3] is not None and not spec.archived:
            raise _invalid(f"{pointer}/archived")
        if spec.archived and (held is None or spec.statuses):
            raise _invalid(f"{pointer}/{'archived' if held is None else 'statuses'}")
        found: list[str] = []
        for place, text in enumerate(spec.statuses):
            key = _key_of(connection, workflow, text)
            if key is None or key in seen:
                raise _invalid(f"{pointer}/statuses/{place}")
            seen[key] = index
            found.append(key)
        if not spec.archived:
            keys[spec.id] = found
    if not keys:
        raise _invalid("/columns")
    return keys


def _held_board(
    connection: Connection, org: UUID, board: UUID, *, expected_version: int, topic: UUID | None
) -> tuple[tuple[Any, ...] | None, UUID]:
    """The stored row of the board a `PUT` names, held `FOR UPDATE` (None for a new board), and its topic: `409
    id_conflict` for a board of another organization, `409 version_conflict` for another version than the stored one
    (0 for a new board), `409 conflict` (`archived`) for an archived board, `400 request_invalid` at `/topic_id` for a
    new board without a topic of the organization and for a stored board named with another topic."""
    held = _row(connection, board, " FOR UPDATE")
    if held is not None and held[1] != org:
        raise HubError("id_conflict")
    version = 0 if held is None else held[6]
    if expected_version != version:
        raise HubError("version_conflict", detail={"expected": version})
    if held is not None and held[11] is not None:
        raise HubError("conflict", detail={"reason": "archived"})
    if held is None:
        if topic is None or not topic_known(connection, org, topic):
            raise _invalid("/topic_id")
        return None, topic
    if topic is not None and topic != held[2]:
        raise _invalid("/topic_id")
    return held, cast(UUID, held[2])


def put_board(
    connection: Connection,
    user: UUID,
    org: UUID,
    board: UUID,
    *,
    topic: UUID | None,
    expected_version: int,
    mode: str,
    swimlane: str,
    columns: Sequence[ColumnSpec],
    now: datetime,
    estimate_unit: str | None = None,
    effects: Effects | None = None,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/boards/{board}` in the caller's transaction (module docstring). Repeating the stored board
    changes nothing; a request without `estimate_unit` keeps the stored unit."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if not is_uuid7(str(board)):
        raise HubError("not_found")
    lock_config(connection, org)
    lock_sprints(connection, org)
    held, topic_id = _held_board(connection, org, board, expected_version=expected_version, topic=topic)
    version = 0 if held is None else held[6]
    unit = estimate_unit or (DEFAULT_UNIT if held is None else held[12])
    stored = {row[0]: row for row in _columns(connection, board, " FOR UPDATE")}
    keys = _check_columns(connection, topic_workflow(connection, org, topic_id), columns, stored)
    new = [spec.id for spec in columns if spec.id not in stored]
    if (
        new
        and connection.execute("SELECT 1 FROM hub.board_column WHERE id = ANY(%s::uuid[]) LIMIT 1", (new,)).fetchone()
    ):
        raise HubError("id_conflict")
    if len(keys) > LIVE_COLUMNS:
        raise _quota("board", LIVE_COLUMNS, len(keys))
    if held is None:
        live, count = _live_count(connection, org, topic_id)
        if live >= LIVE_BOARDS:
            raise _quota("topic", LIVE_BOARDS, live)
        if count >= STORED_BOARDS:
            raise _quota("topic", STORED_BOARDS, count)
    mapped = {} if held is None else _mapped(connection, board)
    same = held is not None and _same(
        held, mode=mode, swimlane=swimlane, columns=columns, stored=stored, keys=keys, mapped=mapped
    )
    if held is not None and same and held[12] == unit:
        unchanged()
        return {"board": board_json(connection, held)}
    if held is None:
        position = cast(
            tuple[int],
            connection.execute(
                "SELECT COALESCE(max(position) + 1, 0) FROM hub.board WHERE org_id = %s AND topic_id = %s",
                (org, topic_id),
            ).fetchone(),
        )[0]
        connection.execute(
            "INSERT INTO hub.board (id, org_id, topic_id, mode, swimlane, position, version, created_by, created_at,"
            " updated_by, updated_at, estimate_unit) VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s)",
            (board, org, topic_id, mode, swimlane, position, user, now, user, now, unit),
        )
    else:
        if held[3] == "scrum" and mode != "scrum":
            from agent_hub.workplan.store import BOARD_KANBAN, settle_board  # noqa: PLC0415 - imports the boards area

            settle_board(connection, user, org, board, cause=BOARD_KANBAN, now=now, effects=effects or Effects())
        connection.execute(
            "UPDATE hub.board SET mode = %s, swimlane = %s, estimate_unit = %s, version = version + 1,"
            " updated_by = %s, updated_at = %s WHERE id = %s",
            (mode, swimlane, unit, user, now, board),
        )
    _write_columns(connection, (board, org), columns, stored, now)
    _write_map(connection, (board, org), keys, mapped, now)
    _audit(
        connection,
        user,
        "board.put",
        board,
        org=org,
        now=now,
        topic_id=str(topic_id),
        version=version + 1,
        mode=mode,
        swimlane=swimlane,
        estimate_unit=unit,
        columns=len(keys),
        created=held is None,
    )
    return {"board": board_json(connection, cast(tuple[Any, ...], _row(connection, board)))}


def _same(
    held: Sequence[Any],
    *,
    mode: str,
    swimlane: str,
    columns: Sequence[ColumnSpec],
    stored: Mapping[UUID, tuple[Any, ...]],
    keys: Mapping[UUID, list[str]],
    mapped: Mapping[UUID, list[str]],
) -> bool:
    """Whether the request names the board as it is stored: mode, swimlane, every column in its place with its limit
    and archive, and the same status keys in each live column."""
    if (held[3], held[4]) != (mode, swimlane) or len(columns) != len(stored):
        return False
    for index, spec in enumerate(columns):
        _id, position, wip_max, archived = stored[spec.id]
        if (position, wip_max, archived is not None) != (index, spec.wip_max, spec.archived):
            return False
    return all(sorted(found) == sorted(mapped.get(column, [])) for column, found in keys.items())


def _write_columns(
    connection: Connection,
    place: tuple[UUID, UUID],
    columns: Sequence[ColumnSpec],
    stored: Mapping[UUID, tuple[Any, ...]],
    now: datetime,
) -> None:
    """Store the columns in their order; a row whose position, limit and archive are the stored ones is left alone, so
    no history row is written for it."""
    board, org = place
    for position, spec in enumerate(columns):
        held = stored.get(spec.id)
        archived = (now if spec.archived else None) if held is None or held[3] is None else held[3]
        if held is None:
            connection.execute(
                "INSERT INTO hub.board_column (id, board_id, org_id, position, wip_max, archived_at)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (spec.id, board, org, position, spec.wip_max, archived),
            )
        elif (held[1], held[2], held[3]) != (position, spec.wip_max, archived):
            connection.execute(
                "UPDATE hub.board_column SET position = %s, wip_max = %s, archived_at = %s WHERE id = %s",
                (position, spec.wip_max, archived, spec.id),
            )


def _write_map(
    connection: Connection,
    place: tuple[UUID, UUID],
    keys: Mapping[UUID, list[str]],
    mapped: Mapping[UUID, list[str]],
    now: datetime,
) -> None:
    """End every live row of the map that the request does not name in the same column, then add the new ones."""
    board, org = place
    wanted = {(column, key) for column, found in keys.items() for key in found}
    held = {(column, key) for column, found in mapped.items() for key in found}
    for column, key in sorted(held - wanted, key=str):
        connection.execute(
            "UPDATE hub.board_column_status SET ended_at = %s WHERE board_id = %s AND column_id = %s"
            " AND COALESCE(status_id::text, category) = %s AND ended_at IS NULL",
            (now, board, column, key),
        )
    for column, key in sorted(wanted - held, key=str):
        _add(connection, (board, org), column, key, now)


def _add(connection: Connection, place: tuple[UUID, UUID], column: UUID, key: str, now: datetime) -> None:
    board, org = place
    category, status = (key, None) if key in STATUSES else (None, UUID(key))
    connection.execute(
        "INSERT INTO hub.board_column_status (id, board_id, column_id, org_id, status_id, category, added_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), board, column, org, status, category, now),
    )


def archive_board(
    connection: Connection,
    user: UUID,
    org: UUID,
    board: UUID,
    *,
    archived: bool,
    now: datetime,
    effects: Effects | None = None,
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/boards/{board}/archive` and `…/unarchive` (module docstring). A repetition changes
    nothing. An archive settles the board's sprints first; an unarchive restores none of them."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    lock_config(connection, org)
    lock_sprints(connection, org)
    held = _row(connection, board, " FOR UPDATE")
    if held is None or held[1] != org:
        raise HubError("not_found")
    if (held[11] is not None) == archived:
        unchanged()
        return {"board": board_json(connection, held)}
    if archived:
        from agent_hub.workplan.store import BOARD_ARCHIVED, settle_board  # noqa: PLC0415 - imports the boards area

        settle_board(connection, user, org, board, cause=BOARD_ARCHIVED, now=now, effects=effects or Effects())
    else:
        live = _live_count(connection, org, held[2])[0]
        if live >= LIVE_BOARDS:
            raise _quota("topic", LIVE_BOARDS, live)
    connection.execute(
        "UPDATE hub.board SET archived_at = %s, version = version + 1, updated_by = %s, updated_at = %s WHERE id = %s",
        (now if archived else None, user, now, board),
    )
    _audit(connection, user, "board.archive" if archived else "board.unarchive", board, org=org, now=now)
    return {"board": board_json(connection, cast(tuple[Any, ...], _row(connection, board)))}


# --- a status that goes ---


def remap(
    connection: Connection,
    org: UUID,
    going: Mapping[UUID, str],
    *,
    cause: str,
    user: UUID,
    now: datetime,
    topic: UUID | None = None,
) -> None:
    """End every live row of a board's map that names a status of `going` (status -> the key of the status that takes
    over its tasks) and map the taking status to the same column where the board shows it in no column (module
    docstring); with `topic` only the boards of that topic. The caller holds the organization's lock of its
    configuration (`CONFIG_LOCK`). Each changed board gets one audit row `board.remap` with its numbers of ended and
    added rows."""
    if not going:
        return
    found = connection.execute(
        "SELECT s.board_id, s.column_id, s.status_id FROM hub.board_column_status s"
        " JOIN hub.board b ON b.id = s.board_id WHERE s.org_id = %s AND s.ended_at IS NULL"
        " AND s.status_id = ANY(%s::uuid[]) AND (%s::uuid IS NULL OR b.topic_id = %s::uuid)"
        " ORDER BY s.board_id, s.added_at, s.id FOR UPDATE OF s",
        (org, list(going), topic, topic),
    ).fetchall()
    changed: dict[UUID, list[int]] = {}
    for board, column, status in found:
        counts = changed.setdefault(board, [0, 0])
        connection.execute(
            "UPDATE hub.board_column_status SET ended_at = %s WHERE board_id = %s AND status_id = %s"
            " AND ended_at IS NULL",
            (now, board, status),
        )
        counts[0] += 1
        target = going[status]
        if target not in {key for keys in _mapped(connection, board).values() for key in keys}:
            _add(connection, (board, org), column, target, now)
            counts[1] += 1
    for board, (ended, added) in changed.items():
        # the stored configuration changed: a `PUT` that still names the version before is `409 version_conflict`
        connection.execute(
            "UPDATE hub.board SET version = version + 1, updated_by = %s, updated_at = %s WHERE id = %s",
            (user, now, board),
        )
        _audit(connection, user, "board.remap", board, org=org, now=now, cause=cause, ended=ended, added=added)


def status_key(connection: Connection, status: UUID, target: UUID | None) -> str:
    """The key of the status that takes over the tasks of `status`: `target`, or the default status of the category of
    `status` when it names none (`agent_hub.workflows.store`)."""
    if target is not None:
        return _key_or_category(connection, target)
    category = cast(
        tuple[str], connection.execute("SELECT category FROM hub.workflow_status WHERE id = %s", (status,)).fetchone()
    )[0]
    return category


def _key_or_category(connection: Connection, status: UUID) -> str:
    found = cast(
        tuple[str, bool],
        connection.execute(
            "SELECT category, category_default FROM hub.workflow_status WHERE id = %s", (status,)
        ).fetchone(),
    )
    return found[0] if found[1] else str(status)


def statuses_gone(
    connection: Connection, org: UUID, going: Mapping[UUID, UUID | None], *, user: UUID, now: datetime
) -> None:
    """The boards' part of archiving statuses of a workflow (`agent_hub.workflows.store.put_workflow`): `going` maps
    each status that goes to the status that takes over (None: the default status of its category)."""
    keys = {status: status_key(connection, status, target) for status, target in going.items()}
    remap(connection, org, keys, cause=STATUS_ARCHIVED, user=user, now=now)


def workflow_changed(
    connection: Connection,
    org: UUID,
    topic: UUID,
    workflow: UUID | None,
    mapping: Mapping[UUID, UUID | None],
    *,
    user: UUID,
    now: datetime,
) -> None:
    """The boards' part of giving a topic another workflow (`agent_hub.workflows.store.put_topic_workflow`): every
    status a board of the topic maps that is not of `workflow` goes to what `mapping` names for it, else to the default
    status of its category."""
    found = connection.execute(
        "SELECT DISTINCT s.status_id FROM hub.board_column_status s JOIN hub.board b ON b.id = s.board_id"
        " JOIN hub.workflow_status w ON w.id = s.status_id"
        " WHERE b.org_id = %s AND b.topic_id = %s AND s.ended_at IS NULL AND w.workflow_id IS DISTINCT FROM %s",
        (org, topic, workflow),
    ).fetchall()
    keys = {row[0]: status_key(connection, row[0], mapping.get(row[0])) for row in found}
    remap(connection, org, keys, cause=WORKFLOW_CHANGE, user=user, now=now, topic=topic)

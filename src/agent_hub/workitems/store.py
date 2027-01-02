"""Issue types, the types a topic offers and the keys of a topic (ADR-906 section 2; work package WM-03).

The hub holds IDs, codes, numbers and times only (`hub.issue_type`, `hub.topic_type`, `hub.topic_key_counter`,
`hub.task_key`); the name of an own type and the key prefix of a topic are sealed in events of the organization
(`type.profile`, `topic.key`). Reading needs `org:member`, configuring `org:admin` (open decision D-906-2, built by its
recommendation). Nothing is deleted: an own type is archived, a type a topic offers is hidden, a key is ended.

- **An own type** (`put_type`) is created under a client-chosen UUIDv7 with its level, its icon code and its colour
  name (null: none); its level never changes, because tasks hold the type (`400 request_invalid` at `/level`), its
  icon and colour may. An archived type stays on the tasks that hold it and is offered no more. Bounds: `LIVE_TYPES`
  live and `STORED_TYPES` stored own types per organization (`413 quota_exceeded`, scope `org`, in types); archiving
  and restoring add no stored type.
- **The types of a topic** (`put_topic_types`) are a full list in its order: each built-in code or own type once, a
  stored entry the body leaves out is refused (`400 request_invalid` at `/types`), a type is taken out of the offer by
  `hidden: true` and comes back by `hidden: false`. A topic without a list offers the five built-in types. At most
  `len(BUILT_IN) + STORED_TYPES` entries: one per type the organization can have.
- **Keys** (`start_keys`): an admin starts the keys of a topic once (`409 conflict`, `detail.reason` `started`, for a
  second start). The start numbers every task the topic has, in every workgroup: first the tasks the request names
  with their numbers (an existing number list being adopted, ADR-455 section 2; each task of the topic, readable by
  the admin, each task and number once, else `400 request_invalid` at the item's pointer and nothing is written),
  then every other task of the topic by creation from the highest named number on. From then on the trigger
  `task_key_assign` numbers every task that enters the topic. The start takes the organization's lock of its keys
  (`KEY_LOCK`), which that trigger takes before it reads the counter, so a start and an insert or a move run one
  wholly before the other and no task of the topic is left without a key. The answer names the number of adopted
  items, never a last number (invariant 2 allows a key to tell how far its topic's numbering has run, not more).
- **The resolution of a key** (`resolve_key`): the task a key names - by its current key or one the task had before
  it left the topic, for good - for a caller who reads the task; anything else is `404 not_found`, like a key that
  names nothing (invariant 2).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.boards.ranks import lock_ranks
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import is_uuid7, uuid7
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.tasks.fields import topic_known
from agent_hub.workitems.codes import BUILT_IN, COLORS, CUSTOM, ICONS, LEVELS
from agent_hub.workplan.locks import lock_sprints

Connection = psycopg.Connection[Any]
LIVE_TYPES, STORED_TYPES = 50, 100
TOPIC_TYPES_MAX = len(BUILT_IN) + STORED_TYPES
"""The most entries the list of a topic's types holds: one per built-in type and per stored own type."""
LIST_VERSION_MAX = 2**31 - 1
"""The highest version of a topic's list (the CHECK of `hub.topic_type_list.version`): a list there is changed no more
by this hub - a PUT that would change it is `409 conflict` `version_exhausted` before its first row is written, one that
changes nothing still answers (`put_topic_types`); the trigger keeps a write of the previous hub code there at it."""
START_ITEMS_MAX = 2000
"""The most tasks one start of keys names with their numbers."""
KEY_NUMBER_MAX = 999_999_999
"""The highest number of a key, for every writer: the CHECK of `hub.task_key.number` and `hub.topic_key_counter.last`
and the trigger `task_key_assign` (migration `20261212172315_issue_types`), the route's path and body
(`agent_hub.workitems.routes`), the contracts (`task_key_number` of `contracts/common.json`) and the agent tool
(`agent_platform.taskkeys.NUMBER_MAX`) hold the same value (a test compares them). Nine digits: a key is read and typed
by people (`SEC-999999999`), every adopted number list of a tracker fits far below it, and it stays within a 32-bit
integer, so every client and the database agree on it; the base's `2^53 - 1` of IDs and counters would let a start
that adopts a number near it push the next numbers beyond what any reader takes (ADR-906 section 2)."""
KEYS_EXHAUSTED = "keys_exhausted"
"""`detail.reason` of `409 conflict` when a topic has no key number left: a start whose numbers would pass
`KEY_NUMBER_MAX`, or a task that enters a topic whose counter reached it (the trigger refuses, `concurrent`)."""
CONFIG_LOCK = 742180906
"""The advisory lock per organization under which its configuration is counted (`agent_hub.workflows.store`)."""
KEY_LOCK = 906002
"""The advisory lock per organization of its keys (see `LOCK_ORDER`)."""
TREE_LOCK = 906003
"""The advisory lock per workgroup of its trees (see `LOCK_ORDER`)."""
HIERARCHY_FIELDS = frozenset({"parent_id", "issue_type", "type_id", "topic_id", "color"})
"""The fields whose write fires the trigger `task_tree` (its `UPDATE OF` columns that a request can name; `wg_id` is
never written): only a request that names one of them takes `TREE_LOCK`."""
RANK_FIELD = "rank"
"""The field whose write moves the task in the order of its organization: only a request that names it takes
`RANK_LOCK` (`agent_hub.boards.ranks`)."""
KEY_FIELDS = frozenset({"topic_id", "parent_id"})
"""The fields whose write can give the task another topic - its own, or its parent's that a sub-task follows - and so
end or assign a key (the trigger `task_key_assign`): only a request that names one of them takes `KEY_LOCK`."""
SPRINT_FIELDS = frozenset({"sprint_id", "parent_id", "issue_type", "type_id"})
"""The fields whose write can put a task into a sprint - its own sprint, the parent whose sprint a sub-task follows, or
the type that makes a task with a parent a sub-task (ADR-906 section 4, WM-07): only a request that names one of them
takes `SPRINT_LOCK` (`agent_hub.workplan.locks`). A reopen puts no task into a sprint (the trigger
`task_reopen_sprint` takes a sub-task too to the backlog), so a write of the status takes no lock of the sprints."""
LOCK_ORDER = """The one order of the locks of every writer of a task's hierarchy and keys (ADR-906 section 2,
"Concurrent writes"); the routes, the triggers and the migration cite it here.

1. `TREE_LOCK` of the task's workgroup - only for a write of a field of `HIERARCHY_FIELDS` (no insert of this release
   names a parent, `lock_create`);
2. `KEY_LOCK` of the task's organization - only for a write of a field of `KEY_FIELDS`, an insert with a topic, and a
   start of keys;
2b. `RANK_LOCK` of the task's organization (`agent_hub.boards.ranks`, ADR-906 section 3) - only for a move: a write of
   `rank` and a move of many tasks (`POST /v1/tasks/rank`, before the rows it moves); no insert takes it (the trigger
   `task_rank_assign` ranks a new task on its organization's task counter row, which the insert locks already);
2c. `SPRINT_LOCK` of the task's organization (`agent_hub.workplan.locks`, ADR-906 section 4) - only for a write of a
   field of `SPRINT_FIELDS` and for every act on a sprint (create, start, complete, archive, unarchive: before the
   sprint's row and the rows of the tasks it moves); a board write that settles its board's sprints takes it after the
   configuration lock (`CONFIG_LOCK`) and before the board's row; no insert of a task takes it;
3. the base's own order of `agent_hub.events.store.append_events`: organization rows (`FOR KEY SHARE`), the creation
   lock of a task, the global audit lock (4), `scope_head` rows;
4. the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`): `append_events` takes it before the `scope_head` rows,
   so no writer waits for it while it holds a head, `append_audit` for every audit row, and
   `taskstate.lock_tasks` right before the rows of tasks; then the rows of tasks (`taskstate.ROW_LOCK`, the
   task first, the sub-tasks the trigger `task_subtask_topic` moves after it) - the one order of audit lock and task
   rows of `agent_hub.sessions.taskstate` (module docstring), so no writer waits for the audit lock while it holds a
   task's row.

A path takes 1, 2, 2b and 2c first in its transaction, before anything of 3 and 4 (a sprint act's own rows: the
sprint's row, then the global audit lock and the rows of the tasks it moves in the order of their IDs, as in 4): the
fields route (`lock_fields`, before
the task's row), the create of a task with a topic (`lock_create`, before `append_events`), a start of keys
(`lock_keys`, before its reads and its audit row), a move of many tasks (`agent_hub.boards.ranks.move_many`, before
the rows it moves) and a step of the job `workitems.follow` (`agent_hub.workitems.follow.step`: 1 and 2, then the
parent's row of `hub.task_follow`, then the audit lock and the sub-tasks' rows in the order of their IDs; the fields
route that moved the parent wrote that row after the parent's row, under 1, so the two never wait in a circle), and a
retry of a failed follow (`agent_hub.workitems.follow.retry`: 1, then the follow's row, then the audit lock). The
triggers `task_tree` and `task_key_assign` take 1 and 2 as well, for every writer; for a path
of this release they hold already (advisory locks are re-entrant), so the trigger takes nothing new after 3 or 4. The
trigger `task_rank_assign` takes no lock. A write that names none of these fields, and an insert without a topic (a
captured task of a person request, a task created without one), takes none of the three locks. The writes of types,
topic offers and boards take only the configuration lock (`CONFIG_LOCK`), the rows of their own objects and the audit
lock, never 1, 2 or 2b. The dates (ADR-906 section 5) add no lock: their write is a field of the fields route (its
task's row, 3), and the due-day job (`agent_hub.dates.due`) locks no task row - it inserts the keys of its own table
`hub.task_due_day` (a second run waits there for the first one's commit) and its notifications, then takes the audit
lock (4). The projection job of the reports (`agent_hub.reports.projection`, ADR-906 section 7) takes none of these
locks: it reads the audit rows after their commit and writes only its own tables under its own advisory lock, which it
only tries. A run of an automation rule (`agent_hub.automation.engine`, ADR-906 section 8) takes the row of
`hub.automation_cursor` first, before every lock of this order - no request takes that row, so it closes no circle -,
then carries out its actions through the write of the fields route (`agent_hub.tasks.fields.write_checked`: 1, 2, 2b
and 2c, the task's row, 4). So the advisory locks of this order never close a circle between two writers of this release
(`test_lock_order.py` records the order of every path); a spread of ranks (`agent_hub.boards.ranks`) locks the rows of
neighbours after the moved task's row, under the audit lock and without waiting (`taskstate.KEY_ROWS`), so it waits
for no row there and answers a held one `409 conflict`. The previous hub code, during a rollout or after
a rollback, takes `TREE_LOCK` and `KEY_LOCK` in the triggers after its own audit row or its task's row. No path
relies on the order alone: a deadlock or a serialization failure is `409 conflict`, never a failure - `rank` for a
move (`agent_hub.boards.ranks.concurrent`: the fields route for a request that names `rank` and no field of the
hierarchy or the keys, and the route of many), `hierarchy` for every other path of this release that takes a lock of
this order or inserts a task (`concurrent`: the fields route, a start of keys, `POST /v1/tasks` with or without a
topic and the registration of a `person.request`), and the previous code answers it as that code does. The previous
code never meets `RANK_LOCK`, which only moves take."""
_TYPE = "id, level, icon, color, created_by, created_at, archived_at"


@dataclass(frozen=True)
class OfferedType:
    """One entry of the list of a topic's types (`issue_type` a built-in code, or `custom` with `type_id`)."""

    issue_type: str
    type_id: UUID | None = None
    hidden: bool = False


def _invalid(*pointers: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": list(pointers)})


def _quota(scope: str, limit: int, used: int) -> HubError:
    return HubError("quota_exceeded", detail={"quota": {"scope": scope, "limit": limit, "used": used}})


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _audit(
    connection: Connection,
    user: UUID,
    action: str,
    target: tuple[str, UUID],
    *,
    org: UUID,
    now: datetime,
    **detail: Any,
) -> None:
    """One audit row of the organization for a change of its configuration (codes, IDs and numbers only)."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            target_kind=target[0],
            target_id=str(target[1]),
            detail=detail,
        ),
    )


def _lock_config(connection: Connection, org: UUID) -> None:
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (CONFIG_LOCK, str(org)))


def _count(connection: Connection, statement: str, params: Sequence[Any]) -> int:
    return cast(tuple[int], connection.execute(statement, params).fetchone())[0]


# --- own types ---


def _type_json(row: Sequence[Any]) -> dict[str, Any]:
    type_id, level, icon, color, created_by, created_at, archived_at = row
    return {
        "type_id": str(type_id),
        "level": level,
        "icon": icon,
        "color": color,
        "created_by": str(created_by),
        "created_at": format_time(created_at),
        "archived_at": _time(archived_at),
    }


def built_in() -> list[dict[str, Any]]:
    """The built-in types with their levels and icons (their names are the clients')."""
    return [{"issue_type": code, "level": level, "icon": code} for code, level in BUILT_IN.items()]


def list_types(
    connection: Connection,
    user: UUID,
    org: UUID,
    *,
    archived: bool,
    before: UUID | None = None,
    limit: int = STORED_TYPES,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/issue-types`: the built-in types and the live own types of the organization, with
    `archived` the archived ones as well, newest first (by ID); `icons` and `colors` are the closed lists a type
    takes. Without `limit` the stored bound keeps the answer whole; with it, or `before` (the types after this one), a
    page. `total` is the number of own types the list holds, whatever the page."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    live = "" if archived else " AND archived_at IS NULL"
    # the whole list, at most `STORED_TYPES` rows: the page and its total come from the same statement
    found = connection.execute(
        f"SELECT {_TYPE} FROM hub.issue_type WHERE org_id = %s{live} ORDER BY id DESC LIMIT %s", (org, STORED_TYPES)
    ).fetchall()
    rest = [row for row in found if before is None or row[0] < before]
    return {
        "built_in": built_in(),
        "types": [_type_json(row) for row in rest[:limit]],
        "total": len(found),
        "icons": list(ICONS),
        "colors": list(COLORS),
    }


def _lock_type(connection: Connection, type_id: UUID) -> tuple[Any, ...] | None:
    found: tuple[Any, ...] | None = connection.execute(
        f"SELECT org_id, {_TYPE} FROM hub.issue_type WHERE id = %s FOR UPDATE", (type_id,)
    ).fetchone()
    return found


def put_type(
    connection: Connection,
    user: UUID,
    org: UUID,
    type_id: UUID,
    *,
    level: str,
    icon: str,
    color: str | None,
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/issue-types/{type}` `{level, icon, color}`: a new own type under the client-chosen UUIDv7,
    or the new icon and colour of a stored one (module docstring). Repeating the stored values changes nothing."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if not is_uuid7(str(type_id)):
        raise HubError("not_found")
    pointers = [
        pointer
        for pointer, wrong in (
            ("/level", level not in LEVELS),
            ("/icon", icon not in ICONS),
            ("/color", color is not None and color not in COLORS),
        )
        if wrong
    ]
    if pointers:
        raise _invalid(*pointers)
    _lock_config(connection, org)
    held = _lock_type(connection, type_id)
    if held is not None and held[0] != org:
        raise HubError("id_conflict")
    if held is not None and held[2] != level:
        raise _invalid("/level")
    if held is not None and (held[3], held[4]) == (icon, color):
        unchanged()
        return {"type": _type_json(held[1:])}
    if held is None:
        live, stored = cast(
            tuple[int, int],
            connection.execute(
                "SELECT count(*) FILTER (WHERE archived_at IS NULL), count(*) FROM hub.issue_type WHERE org_id = %s",
                (org,),
            ).fetchone(),
        )
        if live >= LIVE_TYPES:
            raise _quota("org", LIVE_TYPES, live)
        if stored >= STORED_TYPES:
            raise _quota("org", STORED_TYPES, stored)
        connection.execute(
            "INSERT INTO hub.issue_type (id, org_id, level, icon, color, created_by, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (type_id, org, level, icon, color, user, now),
        )
    else:
        connection.execute("UPDATE hub.issue_type SET icon = %s, color = %s WHERE id = %s", (icon, color, type_id))
    _audit(
        connection,
        user,
        "issue_type.put",
        ("issue_type", type_id),
        org=org,
        now=now,
        level=level,
        icon=icon,
        color=color,
        created=held is None,
    )
    return {"type": _type_json(cast(tuple[Any, ...], _lock_type(connection, type_id))[1:])}


def archive_type(
    connection: Connection, user: UUID, org: UUID, type_id: UUID, *, archived: bool, now: datetime
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/issue-types/{type}/archive` and `…/unarchive`. An archived type stays on the tasks that
    hold it and is offered no more: archiving changes no task. Taking the archive back needs room among the live own
    types. A repetition changes nothing."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    _lock_config(connection, org)
    held = _lock_type(connection, type_id)
    if held is None or held[0] != org:
        raise HubError("not_found")
    if (held[7] is not None) == archived:
        unchanged()
        return {"type": _type_json(held[1:])}
    if not archived:
        live = _count(
            connection, "SELECT count(*) FROM hub.issue_type WHERE org_id = %s AND archived_at IS NULL", (org,)
        )
        if live >= LIVE_TYPES:
            raise _quota("org", LIVE_TYPES, live)
    connection.execute("UPDATE hub.issue_type SET archived_at = %s WHERE id = %s", (now if archived else None, type_id))
    action = "issue_type.archive" if archived else "issue_type.unarchive"
    _audit(connection, user, action, ("issue_type", type_id), org=org, now=now)
    return {"type": _type_json(cast(tuple[Any, ...], _lock_type(connection, type_id))[1:])}


def own_level(connection: Connection, org: UUID, type_id: UUID) -> tuple[str, bool] | None:
    """`(level, live)` of an own type of the organization, None for one it does not have."""
    found = connection.execute(
        "SELECT level, archived_at IS NULL FROM hub.issue_type WHERE id = %s AND org_id = %s", (type_id, org)
    ).fetchone()
    return None if found is None else (str(found[0]), bool(found[1]))


def level_of(connection: Connection, org: UUID, issue_type: str, type_id: UUID | None) -> str | None:
    """The level of a type: fixed for a built-in code, stored for an own type (None: no own type of the org)."""
    if issue_type != CUSTOM:
        return BUILT_IN.get(issue_type)
    found = None if type_id is None else own_level(connection, org, type_id)
    return None if found is None else found[0]


# --- the types of a topic ---


def _topic_rows(connection: Connection, org: UUID, topic: UUID, lock: str = "") -> list[tuple[Any, ...]]:
    """The list of the types of a topic of the organization (a topic ref is unique only within its organization,
    ADR-906 section 1)."""
    return connection.execute(
        f"SELECT id, issue_type, type_id, position, hidden_at FROM hub.topic_type WHERE org_id = %s AND topic_id = %s"
        f" ORDER BY position, id LIMIT %s{lock}",
        (org, topic, TOPIC_TYPES_MAX),
    ).fetchall()


def offered(connection: Connection, topic: UUID | None, org: UUID) -> set[tuple[str, UUID | None]]:
    """The types a task of `topic` may be given: the entries of the topic's list that are not hidden, an own type
    only while it is live; without a list (or without a topic) the five built-in types and the live own types. A list
    whose every offered entry is an own type that was archived since offers like no list (ADR-906 section 2): a list
    is written with at least one entry not hidden, and archiving a type never leaves a topic offering nothing."""
    rows = [] if topic is None else _topic_rows(connection, org, topic)
    live = {
        row[0]
        for row in connection.execute(
            "SELECT id FROM hub.issue_type WHERE org_id = %s AND archived_at IS NULL", (org,)
        ).fetchall()
    }
    listed = {
        (issue_type, type_id)
        for _id, issue_type, type_id, _position, hidden_at in rows
        if hidden_at is None and (type_id is None or type_id in live)
    }
    return listed or {(code, None) for code in BUILT_IN} | {(CUSTOM, type_id) for type_id in live}


def _list_version(connection: Connection, org: UUID, topic: UUID) -> int:
    """The version of the list of the topic of the organization (`hub.topic_type_list`, counted by its trigger once per
    transaction that changed the list; a topic ref is unique only within its organization, ADR-906 section 1): 0 for a
    topic without a list."""
    found = connection.execute(
        "SELECT version FROM hub.topic_type_list WHERE org_id = %s AND topic_id = %s", (org, topic)
    ).fetchone()
    return 0 if found is None else int(found[0])


def _topic_list(connection: Connection, org: UUID, topic: UUID) -> tuple[list[tuple[Any, ...]], int]:
    """The rows of the list of the topic of the organization in their order and its version, read in ONE statement and
    so from one snapshot also outside a transaction: a write committed meanwhile is wholly in the answer or wholly out
    of it, never its rows with the version of another list (`get_topic_types`). Both by organization and topic, so a
    version is never paired with the rows of another organization's topic of the same ref. Without a list: no rows and
    0."""
    found = connection.execute(
        "SELECT COALESCE((SELECT version FROM hub.topic_type_list WHERE org_id = %s AND topic_id = %s), 0),"
        " t.id, t.issue_type, t.type_id, t.position, t.hidden_at FROM (SELECT 1) AS one LEFT JOIN LATERAL"
        " (SELECT id, issue_type, type_id, position, hidden_at FROM hub.topic_type WHERE org_id = %s AND topic_id = %s"
        " ORDER BY position, id LIMIT %s) AS t ON true ORDER BY t.position, t.id",
        (org, topic, org, topic, TOPIC_TYPES_MAX),
    ).fetchall()
    return [tuple(row[1:]) for row in found if row[1] is not None], int(found[0][0])


def _checked_version(connection: Connection, org: UUID, topic: UUID, expected: int | None) -> int:
    """The stored version of the list of the topic of the organization, read under the writer's locks; another one than
    `expected` (when named) is `409 version_conflict` with the stored one (`put_topic_types`)."""
    version = _list_version(connection, org, topic)
    if expected is not None and expected != version:
        raise HubError("version_conflict", detail={"expected": version})
    return version


def _topic_types_json(
    topic: UUID, rows: Sequence[tuple[Any, ...]], version: int, limit: int = TOPIC_TYPES_MAX
) -> dict[str, Any]:
    if not rows:
        items = [{"issue_type": code, "type_id": None, "hidden": False} for code in BUILT_IN]
    else:
        items = [
            {
                "issue_type": issue_type,
                "type_id": None if type_id is None else str(type_id),
                "hidden": hidden_at is not None,
            }
            for _id, issue_type, type_id, _position, hidden_at in rows
        ]
    hidden = sum(1 for item in items if item["hidden"])
    return {
        "topic_id": str(topic),
        "listed": bool(rows),
        "types": items[:limit],
        "offered": len(items) - hidden,
        "hidden": hidden,
        "version": version,
    }


def get_topic_types(
    connection: Connection, user: UUID, org: UUID, topic: UUID, *, limit: int = TOPIC_TYPES_MAX
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/{topic}/types`: the list of the topic's types in its order (`listed` false: the
    topic has none and offers the five built-in types), with the hub's numbers of the types it offers and hides, and
    the list's version from the same snapshot as its rows (`_topic_list`). `limit` answers only the first entries; the
    numbers stay those of the whole list."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    rows, version = _topic_list(connection, org, topic)
    return {"topic": _topic_types_json(topic, rows, version, limit)}


def _check_offered(
    connection: Connection,
    org: UUID,
    stored: Mapping[tuple[str, UUID | None], tuple[Any, ...]],
    items: Sequence[OfferedType],
) -> None:
    """The entries of a written list (`put_topic_types`): each a built-in code or an own type of the organization (a
    new entry only a live one), each once, every stored entry named and at least one not hidden; else
    `400 request_invalid` at the first entry out of form."""
    seen: set[tuple[str, UUID | None]] = set()
    for index, item in enumerate(items):
        key = (item.issue_type, item.type_id)
        pointer = f"/types/{index}"
        if key in seen or (item.issue_type == CUSTOM) != (item.type_id is not None):
            raise _invalid(pointer)
        if item.issue_type != CUSTOM and item.issue_type not in BUILT_IN:
            raise _invalid(f"{pointer}/issue_type")
        if item.type_id is not None:
            found = own_level(connection, org, item.type_id)
            if found is None or (key not in stored and not found[1]):
                raise _invalid(f"{pointer}/type_id")
        seen.add(key)
    if set(stored) - seen:
        raise _invalid("/types")
    if all(item.hidden for item in items):
        raise _invalid("/types")


def put_topic_types(
    connection: Connection,
    user: UUID,
    org: UUID,
    topic: UUID,
    *,
    items: Sequence[OfferedType],
    now: datetime,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/topics/{topic}/types` `{types: [{issue_type, type_id, hidden}], expected_version?}` (module
    docstring): each entry a built-in code or an own type of the organization (a new entry only a live one), each once,
    at least one not hidden; the stored entries all named. Repeating the stored list changes nothing.

    `expected_version`, as the workflows and boards take it: the version of the list the caller read (0: no list yet);
    another one is `409 version_conflict` with `detail.expected`, the stored version, and nothing is written. It is
    read under the organization's configuration lock and the list's row locks, so of two saves that read the same list
    the second finds the first one's version. Without it the list is written as before (a page or an agent tool of
    before the version, during a rolling deploy and until they send it). A list at `LIST_VERSION_MAX` is changed no
    more: a PUT that would change it is `409 conflict` `version_exhausted`, with or without `expected_version`, before
    any row or audit is written."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    _lock_config(connection, org)
    rows = _topic_rows(connection, org, topic, " FOR UPDATE")
    version = _checked_version(connection, org, topic, expected_version)
    stored = {
        (issue_type, type_id): (row_id, position, hidden_at)
        for row_id, issue_type, type_id, position, hidden_at in rows
    }
    _check_offered(connection, org, stored, items)
    same = len(rows) == len(items) and all(
        stored[(item.issue_type, item.type_id)][1] == index
        and (stored[(item.issue_type, item.type_id)][2] is not None) == item.hidden
        for index, item in enumerate(items)
    )
    if same:
        unchanged()
        return {"topic": _topic_types_json(topic, rows, version)}
    if version >= LIST_VERSION_MAX:
        raise HubError("conflict", detail={"reason": "version_exhausted"})
    for index, item in enumerate(items):
        held = stored.get((item.issue_type, item.type_id))
        if held is None:
            connection.execute(
                "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position, hidden_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uuid7(), topic, org, item.issue_type, item.type_id, index, now if item.hidden else None),
            )
            continue
        hidden_at = held[2] if (held[2] is not None) == item.hidden else (now if item.hidden else None)
        if (held[1], held[2]) != (index, hidden_at):
            connection.execute(
                "UPDATE hub.topic_type SET position = %s, hidden_at = %s WHERE id = %s", (index, hidden_at, held[0])
            )
    # the trigger of `hub.topic_type` counted the version once for this transaction's writes
    answer = _topic_types_json(topic, *_topic_list(connection, org, topic))
    _audit(
        connection,
        user,
        "topic.types",
        ("topic", topic),
        org=org,
        now=now,
        offered=answer["offered"],
        hidden=answer["hidden"],
    )
    return {"topic": answer}


# --- keys ---


@contextmanager
def concurrent() -> Iterator[None]:
    """The answer of a write of a task's hierarchy or keys that a concurrent writer made impossible, never a failure:
    a deadlock or a serialization failure the database chose this transaction for (no two writers of this release
    reach one, `LOCK_ORDER`; only the previous hub code during a rollout or after a rollback takes the triggers' locks
    after its audit row or its task's row), and the refusal of the trigger `task_tree` (the guard of last resort), are
    `409 conflict` with `detail.reason` `hierarchy`; the refusal of the trigger `task_key_assign` for a topic whose key
    counter reached `KEY_NUMBER_MAX` is `409 conflict` with `detail.reason` `keys_exhausted`. The transaction is rolled
    back, and the request may be sent again (after a topic change, for an exhausted topic). Used by the fields route,
    a start of keys and every inserter of a task - `POST /v1/tasks`, with or without a topic, and the registration of a
    `person.request` after its one retry of a deadlock (`agent_hub.operations.routes`)."""
    try:
        yield
    except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
        raise HubError("conflict", detail={"reason": "hierarchy"}) from None
    except psycopg.errors.CheckViolation as error:
        name = error.diag.constraint_name or ""
        if name == "task_key_exhausted":
            raise HubError("conflict", detail={"reason": KEYS_EXHAUSTED}) from None
        if name == "task_sprint_closed":
            # the guard of last resort of the trigger `task_tree_sprint` (ADR-906 section 4, WM-07): a sprint that
            # takes no tasks; the routes refuse it before, under the organization's lock of its sprints
            raise HubError("conflict", detail={"reason": "state"}) from None
        if name.startswith("task_tree"):
            raise HubError("conflict", detail={"reason": "hierarchy"}) from None
        raise


def lock_fields(connection: Connection, names: Iterable[str], place: tuple[UUID, UUID]) -> None:
    """Steps 1 and 2 of `LOCK_ORDER` for a write of a task's fields, before the task's row: `TREE_LOCK` of its
    workgroup when the request names a field of `HIERARCHY_FIELDS`, then `KEY_LOCK` of its organization when it names
    one of `KEY_FIELDS`. Under them the checks of the request read what every earlier change committed. A request of
    other fields (status, urgency, assignee, resolution, ...) takes neither and waits for no tree. The caller checked
    first that the task exists and that it may write it (`agent_hub.tasks.service.writable`; a task is never deleted),
    so no caller without the right takes a lock of a foreign workgroup or organization. `place` is the task's
    `(workgroup, organization)` as that check read it (`writable`; neither ever changes), not read again."""
    named = set(names)
    if not named & (HIERARCHY_FIELDS | {RANK_FIELD} | SPRINT_FIELDS):
        return
    wg, org = place
    if named & HIERARCHY_FIELDS:
        lock_tree(connection, wg)
    if named & KEY_FIELDS:
        lock_keys(connection, org)
    if RANK_FIELD in named:
        lock_ranks(connection, org)
    if named & SPRINT_FIELDS:
        lock_sprints(connection, org)


def lock_create(connection: Connection, org: UUID, topic: UUID | None) -> None:
    """Step 2 of `LOCK_ORDER` for the insert of a task, before `append_events` takes the audit lock: `KEY_LOCK` for a
    task with a topic (the trigger `task_key_assign` numbers it). No insert of this release names a parent
    (`POST /v1/tasks` takes none; type and parent are set by the fields route, WM-18), so the trigger `task_tree` takes
    no lock on an insert and step 1 is never needed here; a task without a topic takes no lock. The trigger
    `task_rank_assign` takes none either (step 2b is the moves' alone)."""
    if topic is not None:
        lock_keys(connection, org)


def lock_tree(connection: Connection, wg: UUID) -> None:
    """The workgroup's lock of its trees (`TREE_LOCK`, step 1 of `LOCK_ORDER`), held to the end of the transaction."""
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (TREE_LOCK, str(wg)))


def lock_keys(connection: Connection, org: UUID) -> None:
    """The organization's lock of its keys (`KEY_LOCK`, step 2 of `LOCK_ORDER`), held to the end of the transaction."""
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (KEY_LOCK, str(org)))


def topic_keys(connection: Connection, org: UUID, topic: UUID) -> dict[str, Any] | None:
    """Whether and when the keys of a topic of the organization were started (`keys` of a topic's configuration),
    None before."""
    found = connection.execute(
        "SELECT started_by, started_at, adopted FROM hub.topic_key_counter WHERE org_id = %s AND topic_id = %s",
        (org, topic),
    ).fetchone()
    if found is None:
        return None
    return {"started_by": str(found[0]), "started_at": format_time(found[1]), "adopted": found[2]}


def start_keys(
    connection: Connection,
    user: UUID,
    org: UUID,
    topic: UUID,
    *,
    items: Sequence[tuple[UUID, int]],
    now: datetime,
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/topics/{topic}/keys/start` `{items: [{task_id, number}]}` (module docstring)."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    lock_keys(connection, org)  # step 2 of `LOCK_ORDER`: before every read of tasks and before the audit row
    if topic_keys(connection, org, topic) is not None:
        raise HubError("conflict", detail={"reason": "started"})
    tasks = [task for task, _number in items]
    numbers = [number for _task, number in items]
    held = {
        row[0]: row[1]
        for row in connection.execute(
            "SELECT id, wg_id FROM hub.task WHERE id = ANY(%s::uuid[]) AND org_id = %s AND topic_id = %s",
            (tasks, org, topic),
        ).fetchall()
    }
    readable: dict[UUID, bool] = {}
    for index, (task, number) in enumerate(items):
        wg = held.get(task)
        if wg is not None and wg not in readable:
            readable[wg] = rights.can(connection, user, rights.TASK_READ, wg_id=wg)
        if wg is None or not readable[wg] or tasks.index(task) != index:
            raise _invalid(f"/items/{index}/task_id")
        if numbers.index(number) != index:
            raise _invalid(f"/items/{index}/number")
    first = max(numbers, default=0)
    others = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM hub.task WHERE org_id = %s AND topic_id = %s AND NOT (id = ANY(%s::uuid[]))",
            (org, topic, tasks),
        ).fetchone(),
    )[0]
    if first + others > KEY_NUMBER_MAX:
        # the other tasks are numbered from the highest named number on: none may pass the highest key number, else
        # the topic's keys would end at once (a start happens once and numbers are never reused)
        raise HubError("conflict", detail={"reason": KEYS_EXHAUSTED})
    connection.execute(
        "INSERT INTO hub.topic_key_counter (topic_id, org_id, last, adopted, started_by, started_at)"
        " VALUES (%s, %s, 0, %s, %s, %s)",
        (topic, org, len(items), user, now),
    )
    if items:
        connection.execute(
            "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at)"
            " SELECT %s, n, id, %s, %s FROM unnest(%s::uuid[], %s::bigint[]) AS named(id, n)",
            (topic, org, now, tasks, numbers),
        )
    connection.execute(
        "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at)"
        " SELECT %s, %s + row_number() OVER (ORDER BY t.created_at, t.id), t.id, %s, %s FROM hub.task t"
        " WHERE t.org_id = %s AND t.topic_id = %s AND NOT (t.id = ANY(%s::uuid[]))",
        (topic, first, org, now, org, topic, tasks),
    )
    connection.execute(
        "UPDATE hub.topic_key_counter"
        " SET last = COALESCE((SELECT max(number) FROM hub.task_key WHERE org_id = %s AND topic_id = %s), 0)"
        " WHERE org_id = %s AND topic_id = %s",
        (org, topic, org, topic),
    )
    _audit(
        connection, user, "topic.keys_start", ("topic", topic), org=org, now=now, adopted=len(items), numbered=others
    )
    return {"keys": {"topic_id": str(topic), **cast(dict[str, Any], topic_keys(connection, org, topic))}}


def resolve_key(connection: Connection, user: UUID, org: UUID, topic: UUID, number: int) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/{topic}/keys/{number}` (module docstring): `{task_id, current}`, `current` false for
    a key the task had before it left the topic."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    found = connection.execute(
        "SELECT k.task_id, k.ended_at IS NULL, t.wg_id FROM hub.task_key k JOIN hub.task t ON t.id = k.task_id"
        " WHERE k.topic_id = %s AND k.number = %s AND k.org_id = %s",
        (topic, number, org),
    ).fetchone()
    if found is None or not rights.can(connection, user, rights.TASK_READ, wg_id=found[2]):
        raise HubError("not_found")
    return {"task_id": str(found[0]), "current": bool(found[1])}

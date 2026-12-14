"""Moving tasks in the one order of their organization (ADR-906 section 3; work package WM-05).

Every task has a rank (`agent_hub.boards.rank`), set by the trigger `task_rank_assign` when the task is inserted. A
person moves a task before or after another one - the anchor - and the hub computes the new rank: the midpoint of the
gap the task moves into. Two ways move tasks, both behind the feature `work_management`:

- `rank {before_task_id | after_task_id}` of `PUT /v1/tasks/{task}/fields` moves one task, alone or with the other
  fields of the request - a drop on a board names the status and the rank in one request
  (`agent_hub.boards.task_fields`).
- `POST /v1/tasks/rank` (`move_many`) moves up to `MOVE_MAX` tasks of one organization in the order they are named.

**Rights.** A moved task needs `task:write` on it (invariant 1 of ADR-906 section 12): a task the caller reads but may
not write is `403 forbidden`, a task the caller cannot read `404 not_found`, like an unknown one (invariant 2); the
anchor needs `task:read` - an anchor the caller cannot read, of another organization or unknown is `400
request_invalid` at the anchor's pointer for the fields route and `404 not_found` for the route of many. Nothing is
moved then.

**Concurrent writers.** Every move holds the organization's advisory lock of its ranks (`RANK_LOCK`, place 2b of the
one lock order `agent_hub.workitems.store.LOCK_ORDER`) from before the rows of the tasks to the end of its transaction:
the fields route for a request that names `rank` (`agent_hub.workitems.store.lock_fields`) and the route of many before
the rows it moves. So every gap is read as the previous move left it, and two moves never take the same rank. An insert
takes no lock: the trigger `task_rank_assign` gives a new task the next value of the sequence `hub.task_rank_seq`
(`agent_hub.boards.rank.inserted`), which no other insert takes and no move takes either - a move never takes a rank
of that form and never goes beyond the rank the next new task takes (`bound`, `agent_hub.boards.rank.clear`). A write of
other fields takes no rank lock.

**A spread.** When the midpoint of a gap would be longer than `agent_hub.boards.rank.MAX`, the hub gives the moved tasks
and a run of their neighbours - `SPREAD_START` on each side of the gap, doubled up to `SPREAD_MAX` until the ranks fit -
new ranks spread evenly over the wider gap around them (`plan`). The order of the neighbours stays as it was. Each
neighbour whose rank changes - also one the caller cannot read or write: an integrity change of the order, like the
container rule of invariant 1 - gets an audit row `task.rank` with `cause` `spread` under the actor of the request and
its frame; the answer names none of them (invariant 2). The uniqueness of the ranks is checked at the commit for such a
transaction (`SET CONSTRAINTS ... DEFERRED`), because the ranks change in more than one statement. A run that finds no
room within `SPREAD_MAX` neighbours - an organization would need thousands of moves into one gap - is `409 conflict`
with `detail.reason` `rank`, and nothing is moved; a deadlock with a write that holds a neighbour's row and waits for a
row this move holds is answered the same way.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.boards import rank
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit

Connection = psycopg.Connection[Any]
RANK_LOCK = 906005
"""The advisory lock per organization of its moves (place 2b of `agent_hub.workitems.store.LOCK_ORDER`); no insert
takes it."""
EXHAUSTED = "task_rank_exhausted"
"""The constraint name with which the trigger `task_rank_assign` refuses an insert once the sequence has no rank
left (`agent_hub.boards.rank.INSERTS`)."""
MOVE_MAX = 100
"""The most tasks one request of `POST /v1/tasks/rank` moves."""
SPREAD_START, SPREAD_MAX = 50, 1600
"""The neighbours on each side of a gap a spread gives new ranks first and at most (doubled in between)."""
SPREAD, MOVED = "spread", "moved"
"""`cause` of the audit row `task.rank`: a neighbour whose rank a spread changed; a task the route of many moved."""
RANK_REASON = "rank"
"""`detail.reason` of `409 conflict` when a move finds no room or meets a concurrent writer of a neighbour."""
_ROW = "id, org_id, wg_id, owner_id, state, state_reason"


def lock_ranks(connection: Connection, org: UUID) -> None:
    """The organization's lock of its ranks (`RANK_LOCK`), held to the end of the transaction."""
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (RANK_LOCK, str(org)))


@dataclass(frozen=True)
class Anchor:
    """The place of a move: before or after the task `task`."""

    task: UUID
    after: bool


@dataclass
class Plan:
    """What a move stores: the new rank of each moved task in the order they are named, and the neighbours a spread
    changes (`(task, rank before, rank after)`)."""

    ranks: list[str]
    neighbours: list[tuple[UUID, str, str]] = field(default_factory=list)


def conflict() -> HubError:
    return HubError("conflict", detail={"reason": RANK_REASON})


@contextmanager
def concurrent() -> Iterator[None]:
    """A deadlock or a serialization failure of a move (module docstring) is `409 conflict`, `rank`; the transaction
    is rolled back and the request may be sent again."""
    try:
        yield
    except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
        raise conflict() from None


@contextmanager
def inserting() -> Iterator[None]:
    """The answer of an insert of a task once the sequence of new ranks has none left (`EXHAUSTED`): `409 conflict`
    with `detail.reason` `rank`, never a failure. Used by every inserter of `hub.task` (`agent_hub.tasks.service`,
    `agent_hub.tasks.requests`)."""
    try:
        yield
    except psycopg.errors.CheckViolation as error:
        if error.diag.constraint_name == EXHAUSTED:
            raise conflict() from None
        raise


def bound(connection: Connection) -> str:
    """The rank the next new task takes (`agent_hub.boards.rank.bound`), read from the sequence without taking a
    value: every move stays below it."""
    found = cast(
        tuple[int],
        connection.execute(
            "SELECT CASE WHEN is_called THEN last_value + %s ELSE last_value END FROM hub.task_rank_seq",
            (rank.INSERT_STEP,),
        ).fetchone(),
    )
    return rank.bound(int(found[0]))


def _next(connection: Connection, org: UUID, mark: str, *, above: bool, excluded: Sequence[UUID]) -> str | None:
    """The rank of the organization next above (or below) `mark` that is no rank of the `excluded` tasks."""
    op, order = (">", "ASC") if above else ("<", "DESC")
    found = connection.execute(
        f"SELECT rank FROM hub.task WHERE org_id = %s AND rank {op} %s AND NOT (id = ANY(%s::uuid[]))"
        f" ORDER BY rank {order} LIMIT 1",
        (org, mark, list(excluded)),
    ).fetchone()
    return None if found is None else str(found[0])


def gap(connection: Connection, org: UUID, anchor_rank: str, after: bool, excluded: Sequence[UUID]) -> tuple[str, str]:
    """`(low, high)`: the gap the moved tasks go into, beside the anchor - `low` "" at the start of all ranks, `high`
    the rank the next new task takes (`bound`) after the last one -, the ranks of the moved tasks left out."""
    if after:
        return anchor_rank, _next(connection, org, anchor_rank, above=True, excluded=excluded) or bound(connection)
    return _next(connection, org, anchor_rank, above=False, excluded=excluded) or "", anchor_rank


def fill(low: str, high: str, count: int) -> list[str]:
    """`count` ranks in ascending order inside the gap: before the first rank the heads before it, inside a gap the
    even spread of its midpoints (`agent_hub.boards.rank`); none of the form of a new task's rank (`rank.clear`)."""
    if not low:
        found = [rank.before(high)]
        while len(found) < count:
            found.insert(0, rank.before(found[0]))
        return rank.clear(found, high)
    return rank.clear(rank.spread(low, high, count), high)


def _fits(ranks: Sequence[str]) -> bool:
    return all(len(found) <= rank.MAX for found in ranks)


def _run(
    connection: Connection,
    org: UUID,
    mark: str | None,
    *,
    above: bool,
    inclusive: bool,
    excluded: Sequence[UUID],
    limit: int,
) -> list[tuple[UUID, str]]:
    """Up to `limit` tasks `(id, rank)` next to `mark` on one side (ascending above, descending below), `mark` itself
    included when `inclusive`; the `excluded` tasks left out."""
    if mark is None:
        return []
    op = (">=" if inclusive else ">") if above else ("<=" if inclusive else "<")
    order = "ASC" if above else "DESC"
    found = connection.execute(
        f"SELECT id, rank FROM hub.task WHERE org_id = %s AND rank {op} %s AND NOT (id = ANY(%s::uuid[]))"
        f" ORDER BY rank {order} LIMIT %s",
        (org, mark, list(excluded), limit),
    ).fetchall()
    return [(row[0], str(row[1])) for row in found]


def plan(
    connection: Connection, org: UUID, low: str, high: str, *, moved: Sequence[UUID], current: Sequence[str]
) -> Plan:
    """The ranks of `moved` (their `current` ranks beside them) in the gap `(low, high)`: the ranks of `fill` when they
    fit, else a spread with the neighbours (module docstring). A planned rank never equals the current rank of the same
    task when neighbours change, so the move is a stored change of every task whose rank changes."""
    count = len(moved)
    ranks = fill(low, high, count)
    if _fits(ranks):
        return Plan(ranks)
    width = SPREAD_START
    while width <= SPREAD_MAX:
        below = _run(connection, org, low or None, above=False, inclusive=True, excluded=moved, limit=width + 1)
        above = _run(connection, org, high, above=True, inclusive=True, excluded=moved, limit=width + 1)
        outer_low = below[width][1] if len(below) > width else ""
        outer_high = above[width][1] if len(above) > width else bound(connection)
        window = [*reversed(below[:width]), *[(task, "") for task in moved], *above[:width]]
        found = _spread_window(window, outer_low, outer_high, start=len(below[:width]), current=current)
        if found is not None:
            return found
        width *= 2
    raise conflict()


def _spread_window(
    window: Sequence[tuple[UUID, str]], low: str, high: str, *, start: int, current: Sequence[str]
) -> Plan | None:
    """New ranks for the `window` (neighbours with their ranks, the moved tasks from `start` on with none) spread over
    the gap `(low, high)`, or None when they do not fit. A planned rank equal to a moved task's current one would leave
    that task unchanged while its neighbours change: then the spread is taken with one or two slots more, cut at its
    end and at its start, until no moved task keeps its rank."""
    size, count = len(window), len(current)
    for extra in range(3):
        full = fill(low, high, size + extra)
        if not _fits(full):
            return None
        for spread in (full[:size], full[extra:]):
            mine = spread[start : start + count]
            if all(new != old for new, old in zip(mine, current, strict=True)):
                neighbours = [
                    (task, old, new) for (task, old), new in zip(window, spread, strict=True) if old and old != new
                ]
                return Plan(mine, neighbours)
    return None


def store_neighbours(connection: Connection, plan_: Plan, *, actor: Actor, now: datetime, effects: Effects) -> None:
    """Write the ranks a spread gives the neighbours, with an audit row `task.rank` (`cause` `spread`) and the frame of
    each (module docstring). Their rows are locked in the order of their IDs."""
    if not plan_.neighbours:
        return
    ids = sorted(task for task, _old, _new in plan_.neighbours)
    with concurrent():
        connection.execute("SELECT id FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id FOR UPDATE", (ids,))
        connection.execute(
            "UPDATE hub.task t SET rank = n.rank FROM unnest(%s::uuid[], %s::text[]) AS n(id, rank) WHERE t.id = n.id",
            ([task for task, _old, _new in plan_.neighbours], [new for _task, _old, new in plan_.neighbours]),
        )
    for task_id, old, new in plan_.neighbours:
        task = TaskRow(
            *cast(
                tuple[Any, ...], connection.execute(f"SELECT {_ROW} FROM hub.task WHERE id = %s", (task_id,)).fetchone()
            )
        )
        audit(connection, actor, "task.rank", task, now, detail={"rank": new, "from_rank": old, "cause": SPREAD})
        effects.org_frame(task.org_id, "task", rows.task_json(connection, task.id) or {})


def defer_uniqueness(connection: Connection) -> None:
    """Check the uniqueness of the ranks at the commit of this transaction, which changes ranks in more than one
    statement (a spread)."""
    connection.execute("SET CONSTRAINTS hub.task_rank_unique DEFERRED")


def anchor_rank(connection: Connection, user: UUID | None, org: UUID, anchor: UUID) -> str | None:
    """The rank of the anchor, None when it is no task of `org` that `user` reads (None: any task of `org`)."""
    found = connection.execute("SELECT org_id, wg_id, rank FROM hub.task WHERE id = %s", (anchor,)).fetchone()
    if found is None or found[0] != org:
        return None
    if user is not None and not rights.can(connection, user, rights.TASK_READ, wg_id=found[1]):
        return None
    return str(found[2])


def _held(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> list[tuple[UUID, UUID, UUID, str]]:
    """`(id, org, wg, rank)` of each task (in the order named), checked for `task:write` without a lock: `404` for one
    the caller cannot read or that does not exist, `403` for one it reads but may not write."""
    found = {
        row[0]: (row[0], row[1], row[2], str(row[3]))
        for row in connection.execute(
            "SELECT id, org_id, wg_id, rank FROM hub.task WHERE id = ANY(%s::uuid[])", (list(tasks),)
        ).fetchall()
    }
    readable: dict[UUID, bool] = {}
    writable: dict[UUID, bool] = {}
    for task in tasks:
        held = found.get(task)
        if held is None:
            raise HubError("not_found")
        wg = held[2]
        if wg not in readable:
            readable[wg] = rights.can(connection, user, rights.TASK_READ, wg_id=wg)
            writable[wg] = rights.can(connection, user, rights.TASK_WRITE, wg_id=wg)
        if not readable[wg]:
            raise HubError("not_found")
        if not writable[wg]:
            raise HubError("forbidden")
    return [found[task] for task in tasks]


def move_many(
    connection: Connection, user: UUID, tasks: Sequence[UUID], anchor: Anchor, *, now: datetime, effects: Effects
) -> dict[str, Any]:
    """`POST /v1/tasks/rank` `{task_ids, before_task_id | after_task_id}` (module docstring): the tasks in the order
    named, before or after the anchor, in one transaction; each moved task whose rank changes gets an audit row
    `task.rank` (`cause` `moved`) and its frame. `{ranks: [{task_id, rank}]}`."""
    if len(set(tasks)) != len(tasks) or anchor.task in tasks:
        raise HubError("request_invalid", detail={"pointers": ["/task_ids"]})
    held = _held(connection, user, tasks)
    orgs = {org for _task, org, _wg, _rank in held}
    if len(orgs) != 1:
        raise HubError("request_invalid", detail={"pointers": ["/task_ids"]})
    org = orgs.pop()
    lock_ranks(connection, org)  # place 2b of `LOCK_ORDER`: before the rows of the tasks and the audit lock
    found = anchor_rank(connection, user, org, anchor.task)
    if found is None:
        raise HubError("not_found")
    locked = [
        TaskRow(*row)
        for row in connection.execute(
            f"SELECT {_ROW} FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id FOR UPDATE", (list(tasks),)
        ).fetchall()
    ]
    by_id = {task.id: task for task in locked}
    current = [
        str(row[1])
        for row in sorted(
            connection.execute("SELECT id, rank FROM hub.task WHERE id = ANY(%s::uuid[])", (list(tasks),)).fetchall(),
            key=lambda row: tasks.index(row[0]),
        )
    ]
    low, high = gap(connection, org, found, anchor.after, tasks)
    if in_place(low, high, current):
        unchanged()
        return {"ranks": [{"task_id": str(task), "rank": old} for task, old in zip(tasks, current, strict=True)]}
    planned = plan(connection, org, low, high, moved=tasks, current=current)
    actor = Actor("user", user)
    with concurrent():
        defer_uniqueness(connection)
        connection.execute(
            "UPDATE hub.task t SET rank = n.rank FROM unnest(%s::uuid[], %s::text[]) AS n(id, rank) WHERE t.id = n.id",
            (list(tasks), planned.ranks),
        )
    store_neighbours(connection, planned, actor=actor, now=now, effects=effects)
    for task_id, old, new in zip(tasks, current, planned.ranks, strict=True):
        if old == new:
            # a moved task that already stood where the plan puts it (inside the gap, beside another moved task that
            # comes in) keeps its rank: no stored change, so no audit row and no frame
            continue
        task = by_id[task_id]
        audit(connection, actor, "task.rank", task, now, detail={"rank": new, "from_rank": old, "cause": MOVED})
        effects.org_frame(task.org_id, "task", rows.task_json(connection, task.id) or {})
    return {"ranks": [{"task_id": str(task), "rank": new} for task, new in zip(tasks, planned.ranks, strict=True)]}


def in_place(low: str, high: str, current: Sequence[str]) -> bool:
    """Whether the moved tasks, with their `current` ranks in the order named, already stand in the gap `(low, high)`
    in that order: a repetition of the move changes nothing. The gap was read without the moved tasks (`gap`), so no
    other task stands between them then."""
    inside = all(low < found < high for found in current)
    return inside and list(current) == sorted(current)

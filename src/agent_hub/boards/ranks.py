"""Moving tasks in the one order of their organization (ADR-906 section 3; work package WM-05).

Every task has a rank (`agent_hub.boards.rank`), set by the trigger `task_rank_assign` when the task is inserted. A
person moves a task before or after another one - the anchor - and the hub computes the new rank: the midpoint of the
gap the task moves into. The rank is hub-internal: no answer, audit detail, frame or cursor names one; a client reads
the order (a list ordered by rank) and moves by anchor. Two ways move tasks, both behind the feature
`work_management`:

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
takes no lock of a move: the trigger `task_rank_assign` gives a new task a head from the row of its organization's task
counter, which the insert holds already (`agent_hub.boards.rank`). A move cannot see a new task that has not committed,
so it never takes a rank at or above the next head above the lower end of its gap (`agent_hub.boards.rank.limit`): the
moved task stands right after the task before it, and every new task whose head lies above that task - committed or
still in flight - stays after it. The gap is the one between the tasks the mover reads (`gap`), so where a moved task
stands among the tasks the mover reads depends on no task of another workgroup. A write of other fields takes no rank
lock.

**A spread.** When the midpoint of a gap would be longer than `agent_hub.boards.rank.MAX`, the hub shifts a run of
neighbours by the one distance `agent_hub.boards.rank.SHIFT` (`spread`): first the tasks from the next one above the gap
upwards, as far as the first of them whose shifted rank stays below the next task (or the band's upper end); where the
band has no such room, the tasks from the gap's lower end downwards the same way. The run stays inside the band of the
gap's lower end between two neighbouring ranks of a new task's form (`agent_hub.boards.rank.floor`, `ceiling`): no task
holding such a rank is shifted and none is passed, so a spread beside a create in flight never puts a task after it.
The order of every task stays as it was, and the moved tasks then take their ranks in the gap the mover reads, widened
by the shift (`plan`). Which tasks the run takes, and whether a move needs a spread at all, depends on every task of
the band, readable or not - a readable task further up is shifted exactly when the tasks before it, of any workgroup,
stand packed -, so nothing a reader can fetch depends on it (invariant 2): a neighbour whose rank changes - also one
the caller cannot read or write: an integrity change of the order, like the container rule of invariant 1 - gets no
audit row and no frame, its overwritten rank is kept by the history trigger `task_history_rank`, and the answer names
none of them. Every move request that changes a rank writes exactly one spread row (`audit_spread`) as its last audit
row, spread or not, so the number of the audit chain's rows a move writes depends on the moved tasks alone; no list
answers that row (`agent_hub.audit.query.HIDDEN`). The uniqueness of the ranks is checked at the commit for such a
transaction (`SET CONSTRAINTS ... DEFERRED`), because the ranks change in more than one statement. Moves into one
place need a spread after about 150 of them (the midpoints grow by a digit about every five moves) and then about every
80 (the shift opens 16 digits); a move of several tasks into a gap that holds as many ranks always fits (`fill`). A
spread is refused only when `SPREAD_MAX` neighbours on each side of the gap stand packed, each closer than the shift to
the next - more than 1600 distinct tasks moved into the same place on each side -: then the move is `409 conflict` with
`detail.reason` `rank`, and nothing is moved - a bound the hub accepts (ADR-906 section 3), which can tell of unseen
tasks packed there; a deadlock with a write that holds a neighbour's row and waits for a row
this move holds is answered the same way.

**Lock order.** A move takes its rows like every writer of a task (`agent_hub.sessions.taskstate`, module docstring):
the global audit lock first (`taskstate.WAIT_AUDIT_LOCK`), then the rows of the moved tasks and of a spread's
neighbours `FOR UPDATE` in the order of their IDs - without waiting (`taskstate.KEY_ROWS`): under the audit lock the
only holder of such a row is an insert that names the task, whose `FOR KEY SHARE` waits for the audit lock next, so a
wait there would be a deadlock. The move is then `409 conflict` with `detail.reason` `rank` (`concurrent`) and nothing
is moved; the web client sends it again by itself, at most twice (`withRankResend` of `web/src/core/work/dnd.ts`), and
then says the refusal in its own words (03-api.md, the rank of a task).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention.read import READABLE, readable_workgroups
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit, append_audits
from agent_hub.audit.recorder import unchanged
from agent_hub.boards import rank
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import KEY_ROWS, Actor, TaskRow, audit_row

Connection = psycopg.Connection[Any]
RANK_LOCK = 906005
"""The advisory lock per organization of its moves (place 2b of `agent_hub.workitems.store.LOCK_ORDER`); no insert
takes it."""
EXHAUSTED = "task_rank_exhausted"
"""The constraint name with which the trigger `task_rank_assign` refuses an insert once its organization has no head
left (`agent_hub.boards.rank.HEADS`, also when the stored last value reached the type's maximum)."""
UNIQUE = "task_rank_unique"
"""The constraint of one rank per organization."""
MOVE_MAX = 100
"""The most tasks one request of `POST /v1/tasks/rank` moves."""
SPREAD_MAX = 1600
"""The most neighbours one spread shifts (on the side it shifts)."""
SPREAD, MOVED = "spread", "moved"
"""`cause` of the audit row `task.rank`: the one spread row of a move request (`audit_spread`); a task the route of many
moved."""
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
    """A deadlock, a serialization failure or a row of a move another transaction holds (`taskstate.KEY_ROWS`, module
    docstring) is `409 conflict`, `rank`; the transaction is rolled back and the request may be sent again."""
    try:
        yield
    except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure, psycopg.errors.LockNotAvailable):
        raise conflict() from None
    except psycopg.errors.UniqueViolation as error:
        # a rank a writer from outside the hub's moves stored meanwhile (an explicit rank of a statement)
        if error.diag.constraint_name == UNIQUE:
            raise conflict() from None
        raise


@contextmanager
def inserting() -> Iterator[None]:
    """The answer of an insert of a task once its organization has no head left (`EXHAUSTED`), or whose head another
    task holds (`UNIQUE`): `409 conflict` with `detail.reason` `rank`, never a failure. Used by every inserter of
    `hub.task` (`agent_hub.tasks.service`, `agent_hub.tasks.requests`)."""
    try:
        yield
    except (psycopg.errors.CheckViolation, psycopg.errors.UniqueViolation) as error:
        # `UNIQUE`: a head written from outside without the counter row raised (a statement that bypassed the
        # trigger); the request may be sent again and takes the next value
        if error.diag.constraint_name in (EXHAUSTED, UNIQUE):
            raise conflict() from None
        raise


def _next(
    connection: Connection,
    org: UUID,
    mark: str,
    *,
    above: bool,
    excluded: Sequence[UUID],
    readable: Sequence[UUID] | None,
) -> str | None:
    """The rank next above (or below) `mark` of a task of the organization in the workgroups `readable` (None: any)
    that is no rank of the `excluded` tasks."""
    op, order = (">", "ASC") if above else ("<", "DESC")
    found = connection.execute(
        f"SELECT rank FROM hub.task WHERE org_id = %s AND rank {op} %s AND NOT (id = ANY(%s::uuid[]))"
        " AND (%s::uuid[] IS NULL OR wg_id = ANY(%s::uuid[]))"
        f" ORDER BY rank {order} LIMIT 1",
        (org, mark, list(excluded), readable, readable),
    ).fetchone()
    return None if found is None else str(found[0])


def gap(
    connection: Connection,
    org: UUID,
    anchor_rank: str,
    after: bool,
    excluded: Sequence[UUID],
    *,
    readable: Sequence[UUID] | None = None,
) -> tuple[str, str | None]:
    """`(low, high)`: the gap between the tasks the mover sees beside the anchor - the tasks of the workgroups
    `readable` (None: every task of the organization) -, `low` "" at the start of all ranks, `high` None after the
    last one, the ranks of the moved tasks left out. A task the mover cannot read never bounds the gap, so the rank a
    move takes depends on nothing the mover cannot read; a move takes its ranks only below `rank.limit(low, high)` and
    never one a task already holds (`plan`)."""
    if after:
        return anchor_rank, _next(connection, org, anchor_rank, above=True, excluded=excluded, readable=readable)
    below = _next(connection, org, anchor_rank, above=False, excluded=excluded, readable=readable)
    return below or "", anchor_rank


def fill(low: str, high: str, count: int) -> list[str]:
    """`count` ranks in ascending order inside the gap (`high` already limited, `rank.limit`): the even spread of its
    midpoints (`agent_hub.boards.rank`); none of the form of a new task's rank (`rank.clear`). Where a midpoint is a
    prefix of the rank above it and leaves the next ones no room within `rank.MAX`, the ranks of `rank.place`: then
    they fit whenever the gap holds `count` ranks at all (`rank.room`), and a plan that does not fit means no room."""
    found = rank.clear(rank.spread(low, high, count), high)
    if _fits(found):
        return found
    placed = rank.place(low, high, count)
    return found if placed is None else placed


def _taken(
    connection: Connection,
    org: UUID,
    planned: Sequence[str],
    moved: Sequence[UUID],
    shifted: Sequence[tuple[UUID, str, str]] = (),
) -> list[str]:
    """The planned ranks another task of the organization holds (one the mover cannot read, which did not bound the
    gap) - after the `shifted` tasks `(task, rank before, rank after)` of a spread took their new ranks."""
    found = connection.execute(
        "SELECT rank FROM hub.task WHERE org_id = %s AND rank = ANY(%s::text[]) AND NOT (id = ANY(%s::uuid[]))",
        (org, list(planned), [*moved, *(task for task, _old, _new in shifted)]),
    ).fetchall()
    return [str(row[0]) for row in found] + [new for _task, _old, new in shifted if new in planned]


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
    band: str,
) -> list[tuple[UUID, str]]:
    """Up to `limit` tasks `(id, rank)` next to `mark` on one side (ascending above, descending below), `mark` itself
    included when `inclusive`; the `excluded` tasks left out, and only inside the band: below strictly above `band`
    (`rank.floor`, "" for none), above strictly below it (`rank.ceiling`)."""
    if mark is None:
        return []
    op = (">=" if inclusive else ">") if above else ("<=" if inclusive else "<")
    edge = "<" if above else ">"
    order = "ASC" if above else "DESC"
    found = connection.execute(
        f"SELECT id, rank FROM hub.task WHERE org_id = %s AND rank {op} %s AND rank {edge} %s"
        f" AND NOT (id = ANY(%s::uuid[])) ORDER BY rank {order} LIMIT %s",
        (org, mark, band, list(excluded), limit),
    ).fetchall()
    return [(row[0], str(row[1])) for row in found]


def salt(task: UUID) -> str:
    """Three base-36 digits of the task's own ID (the last never `0`): what a move of a person appends to the midpoint
    of its gap, so two tasks moved to the same place by readers of different workgroups take different ranks without
    either move reading the other's task."""
    digest = hashlib.sha256(task.bytes).digest()
    return rank.DIGITS[digest[0] % rank.BASE] + rank.DIGITS[digest[1] % rank.BASE] + rank.DIGITS[1:][digest[2] % 35]


def _fitting(candidate: str, upper: str) -> bool:
    return candidate < upper and len(candidate) <= rank.MAX and not rank.insert_form(candidate)


def with_salt(planned: Sequence[str], low: str, top: str, moved: Sequence[UUID]) -> list[str]:
    """`planned` (ascending, inside the gap `(low, top)`) with each rank followed by the `salt` of its task. Where the
    salted rank would pass the next one - the midpoint is a prefix of it, as between two neighbouring heads - the
    midpoint moves down towards the rank before it until the salted rank fits; where none fits within `MAX`, the rank
    stays unsalted. The order is kept, and no salted rank is a head."""
    found: list[str] = []
    for index, (value, task) in enumerate(zip(planned, moved, strict=True)):
        lower = found[-1] if found else low
        upper = planned[index + 1] if index + 1 < len(planned) else top
        middle = value
        while not _fitting(middle + salt(task), upper) and len(middle) < rank.MAX:
            middle = rank.between(lower, middle)
        candidate = middle + salt(task)
        found.append(candidate if _fitting(candidate, upper) else value)
    return found


def plan(
    connection: Connection,
    org: UUID,
    low: str,
    high: str | None,
    *,
    moved: Sequence[UUID],
    current: Sequence[str],
    salted: bool = False,
) -> Plan:
    """The ranks of `moved` (their `current` ranks beside them) in the gap `(low, high)` below `rank.limit`: the ranks
    of `fill` when they fit, else the same after a spread of the neighbours (`spread`, module docstring), in the gap
    `(low, high)` as the spread left it. A spread stays inside the band of `low` - strictly between `rank.floor(low)`
    and `rank.ceiling(low)` -, so it never changes a task that holds a head and never takes a task across one. A plan
    whose rank for a moved task is its current one while neighbours change is `409 conflict` (`rank`), so the move is a
    stored change of every task whose rank changes.

    A move of a person (`salted`) read its gap over the tasks the person reads (`gap`) and appends each moved task's
    `salt` to its midpoint: a task of another workgroup moved to the same place holds the midpoint itself or another
    salt, so the rank it takes depends on nothing the person cannot read. Only where a planned rank is held all the
    same (three digits of two IDs alike) does the gap narrow below it (`_taken`)."""
    count = len(moved)

    def placed(lower: str, upper: str | None, shifted: Sequence[tuple[UUID, str, str]]) -> list[str]:
        top = rank.limit(lower, upper)
        while True:
            found = fill(lower, top, count)
            found = with_salt(found, lower, top, moved) if salted else found
            taken = _taken(connection, org, found, moved, shifted) if _fits(found) else []
            if not taken:
                return found
            top = min(taken)

    ranks = placed(low, high, ())
    if _fits(ranks):
        return Plan(ranks)
    shifted = spread(connection, org, low, moved=moved)
    if shifted is None:
        raise conflict()
    renamed = {old: new for _task, old, new in shifted}
    ranks = placed(renamed.get(low, low), None if high is None else renamed.get(high, high), shifted)
    if not _fits(ranks) or any(new == old for new, old in zip(ranks, current, strict=True)):
        raise conflict()
    return Plan(ranks, shifted)


def spread(connection: Connection, org: UUID, low: str, *, moved: Sequence[UUID]) -> list[tuple[UUID, str, str]] | None:
    """The neighbours a spread beside the gap above `low` shifts, `(task, rank before, rank after)`, or None where the
    band of `low` has no room within `SPREAD_MAX` of them on either side (module docstring). Up: the tasks from the next
    one above `low` (of any workgroup, the `moved` ones left out) up to the band's upper end (`rank.ceiling`); down: the
    tasks from `low` itself down to the band's lower end (`rank.floor`), a task holding a head never among them."""
    upper = _next(connection, org, low, above=True, excluded=moved, readable=None)
    ceiling = rank.limit(low, None)
    above = _run(connection, org, upper, above=True, inclusive=True, excluded=moved, limit=SPREAD_MAX + 1, band=ceiling)
    found = _shifted(above, ceiling, rank.SHIFT)
    if found is not None:
        return found
    floor = rank.floor(low)
    below = _run(
        connection, org, low or None, above=False, inclusive=True, excluded=moved, limit=SPREAD_MAX + 1, band=floor
    )
    return _shifted(below, floor, -rank.SHIFT)


def _shifted(run: Sequence[tuple[UUID, str]], bound: str, step: int) -> list[tuple[UUID, str, str]] | None:
    """The tasks of `run` (in the order walked away from the gap) moved by `step`, up to and with the first one whose
    moved rank stays strictly before the next task of the run - or before `bound`, the band's end, after the last one;
    None when none of the first `SPREAD_MAX` does."""
    edge = rank.value(bound)
    for index, (_task, old) in enumerate(run[:SPREAD_MAX]):
        following = rank.value(run[index + 1][1]) if index + 1 < len(run) else edge
        if (rank.value(old) + step - following) * step < 0:
            return [(task, found, rank.text(rank.value(found) + step)) for task, found in run[: index + 1]]
    return None


def lock_neighbours(connection: Connection, plan_: Plan) -> None:
    """The rows of the neighbours a spread shifts, `FOR UPDATE` in the order of their IDs (their `rank` is a key, so
    their update takes that lock anyway), taken when the spread is planned, after the audit lock and without waiting
    (module docstring, "Lock order"; `psycopg.errors.LockNotAvailable`, which `concurrent` answers). The fields route
    writes the neighbours only after its own row (`agent_hub.boards.task_fields.after_update`); waited for there, under
    the audit lock, a neighbour's row would wait for an insert that names the neighbour, holds it `FOR KEY SHARE` and
    waits for the audit lock (`agent_hub.sessions.taskstate.KEY_LOCK`)."""
    if plan_.neighbours:
        with concurrent():
            connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            connection.execute(
                f"SELECT id FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id {KEY_ROWS}",
                (sorted(task for task, _old, _new in plan_.neighbours),),
            )


def store_neighbours(connection: Connection, plan_: Plan) -> int:
    """Write the ranks a spread gives the neighbours, their rows locked in the order of their IDs (already held where
    the caller locked them when it planned the spread, `lock_neighbours`); the number of them.
    Each overwritten rank is kept by the history trigger `task_history_rank` in `hub.row_history`, in this transaction;
    the request's one spread row (`audit_spread`) records the act. No audit row per neighbour and no frame: how many
    neighbours a spread shifts depends on tasks the mover may not read, so it must not show in the number of the chain's
    rows a request writes (module docstring)."""
    if not plan_.neighbours:
        return 0
    ids = sorted(task for task, _old, _new in plan_.neighbours)
    with concurrent():
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        connection.execute(f"SELECT id FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id {KEY_ROWS}", (ids,))
        connection.execute(
            "UPDATE hub.task t SET rank = n.rank FROM unnest(%s::uuid[], %s::text[]) AS n(id, rank) WHERE t.id = n.id",
            ([task for task, _old, _new in plan_.neighbours], [new for _task, _old, new in plan_.neighbours]),
        )
    return len(plan_.neighbours)


def audit_spread(connection: Connection, task: TaskRow, *, shifted: int, actor: Actor, now: datetime) -> None:
    """The one spread row of a move request: an audit row `task.rank` with `cause` `spread` on the request's (first)
    moved task, `shifted` the number of neighbours the request's spread shifted - 0 without a spread. Every move request
    that changes a rank writes exactly one, as its last audit row, whether a spread happened or not, so the number of
    the chain's rows a move writes, and where they stand, depend on the moved tasks alone (ADR-906 section 12,
    invariant 2); no list answers the row (`agent_hub.audit.query.HIDDEN`)."""
    append_audit(connection, spread_row(task, shifted=shifted, actor=actor, now=now))


def spread_row(task: TaskRow, *, shifted: int, actor: Actor, now: datetime) -> AuditRow:
    """The row `audit_spread` appends, for a request that appends it together with its other rows (`move_many`)."""
    return audit_row(actor, "task.rank", task, now, detail={"cause": SPREAD, "shifted": shifted})


def anchor_detail(anchor: Anchor, anchor_wg: UUID, task: TaskRow) -> dict[str, str]:
    """The anchor of a move in the detail of the moved task's audit row: named only when it stands in the task's own
    workgroup, so every reader of the row reads it (invariant 2); else the row names no anchor."""
    if anchor_wg != task.wg_id:
        return {}
    return {"after_task_id" if anchor.after else "before_task_id": str(anchor.task)}


def defer_uniqueness(connection: Connection) -> None:
    """Check the uniqueness of the ranks at the commit of this transaction, which changes ranks in more than one
    statement (a spread)."""
    connection.execute("SET CONSTRAINTS hub.task_rank_unique DEFERRED")


def _reads(connection: Connection, user: UUID, wg: UUID, readable: Sequence[UUID] | None) -> bool:
    """`task:read` of `user` on `wg`. A workgroup of `readable` (`readable_workgroups`: the user's own access rows)
    is read without asking again - `rights.can` answers it from the same access row -; any other one is asked
    (`rights.can`: also the support release of ADR-096)."""
    return (readable is not None and wg in readable) or rights.can(connection, user, rights.TASK_READ, wg_id=wg)


def anchor_rank(
    connection: Connection, user: UUID, org: UUID, anchor: UUID, readable: Sequence[UUID]
) -> tuple[str, UUID] | None:
    """`(rank, workgroup)` of the anchor, None when it is no task of `org` that `user` reads; `readable` the
    workgroups of `org` the user reads, as the caller read them for its gap (`_reads`)."""
    found = connection.execute("SELECT org_id, wg_id, rank FROM hub.task WHERE id = %s", (anchor,)).fetchone()
    if found is None or found[0] != org or not _reads(connection, user, found[1], readable):
        return None
    return str(found[2]), found[1]


@dataclass(frozen=True)
class Place:
    """Where a move of one task goes (`anchor_gap`): the anchor's workgroup, the gap `(low, high)` beside it and the
    workgroups of the organization the mover reads (None: a move of no person, which reads every task)."""

    anchor_wg: UUID
    low: str
    high: str | None
    readable: list[UUID] | None


def anchor_gap(
    connection: Connection, user: UUID | None, org: UUID, anchor: Anchor, *, excluded: Sequence[UUID]
) -> Place | None:
    """`readable_workgroups`, `anchor_rank` and `gap` of a move in one statement (ADR-1191), None when the anchor is no
    task of `org` that `user` reads (None: any task of `org`). The rank next to the anchor is read with the anchor's
    row - over the tasks of the workgroups the user reads (`READABLE`; every task for no user), the `excluded` ones
    left out, as `gap` reads it - and used only once the anchor is known readable (`_reads`)."""
    op, order = (">", "ASC") if anchor.after else ("<", "DESC")
    found = connection.execute(
        # no access row of the user is an empty list, never NULL: NULL stands for every task (a move of no person)
        "WITH r AS (SELECT CASE WHEN %s::uuid IS NULL THEN NULL::uuid[] ELSE COALESCE("
        f"(SELECT array_agg(x.wg_id ORDER BY x.wg_id) FROM ({READABLE}) x), '{{}}'::uuid[]) END AS wgs)"
        " SELECT a.org_id, a.wg_id, a.rank, (SELECT n.rank FROM hub.task n WHERE n.org_id = a.org_id"
        f" AND n.rank {op} a.rank AND NOT (n.id = ANY(%s::uuid[])) AND (r.wgs IS NULL OR n.wg_id = ANY(r.wgs))"
        f" ORDER BY n.rank {order} LIMIT 1), r.wgs FROM hub.task a, r WHERE a.id = %s",
        (user, org, user, list(excluded), anchor.task),
    ).fetchone()
    readable = None if found is None or found[4] is None else list(found[4])
    if found is None or found[0] != org or (user is not None and not _reads(connection, user, found[1], readable)):
        return None
    rank_, next_ = str(found[2]), None if found[3] is None else str(found[3])
    low, high = (rank_, next_) if anchor.after else (next_ or "", rank_)
    return Place(found[1], low, high, readable)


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
    `task.rank` (`cause` `moved`, the anchor where it stands in the task's workgroup: `anchor_detail`) and its frame.
    `{tasks: [task row]}` in the order named - no rank (the rank is hub-internal)."""
    if len(set(tasks)) != len(tasks) or anchor.task in tasks:
        raise HubError("request_invalid", detail={"pointers": ["/task_ids"]})
    held = _held(connection, user, tasks)
    orgs = {org for _task, org, _wg, _rank in held}
    if len(orgs) != 1:
        raise HubError("request_invalid", detail={"pointers": ["/task_ids"]})
    org = orgs.pop()
    lock_ranks(connection, org)  # place 2b of `LOCK_ORDER`: before the rows of the tasks and the audit lock
    # the workgroups the mover reads, once: for the anchor's right (`_reads`) and for the gap
    readable = readable_workgroups(connection, org, user)
    place = anchor_rank(connection, user, org, anchor.task, readable)
    if place is None:
        raise HubError("not_found")
    found, anchor_wg = place
    # the rows locked with their ranks as the organization's lock of its ranks leaves them (one read, not two), after
    # the audit lock and without waiting (module docstring, "Lock order")
    with concurrent():
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        locked = {
            row[0]: (TaskRow(*row[:-1]), str(row[-1]))
            for row in connection.execute(
                f"SELECT {_ROW}, rank FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id {KEY_ROWS}", (list(tasks),)
            ).fetchall()
        }
    by_id = {task_id: task for task_id, (task, _rank) in locked.items()}
    current = [locked[task_id][1] for task_id in tasks]
    low, high = gap(connection, org, found, anchor.after, tasks, readable=readable)
    if in_place(low, high, current):
        unchanged()
        return _answer(rows.tasks_json(connection, tasks), tasks)
    planned = plan(connection, org, low, high, moved=tasks, current=current, salted=True)
    actor = Actor("user", user)
    with concurrent():
        defer_uniqueness(connection)
        connection.execute(
            "UPDATE hub.task t SET rank = n.rank FROM unnest(%s::uuid[], %s::text[]) AS n(id, rank) WHERE t.id = n.id",
            (list(tasks), planned.ranks),
        )
    shifted = store_neighbours(connection, planned)
    # a moved task that already stood where the plan puts it (inside the gap, beside another moved task that comes
    # in) keeps its rank: no stored change, so no audit row and no frame
    changed = [by_id[task_id] for task_id, old, new in zip(tasks, current, planned.ranks, strict=True) if old != new]
    audits = [
        audit_row(actor, "task.rank", task, now, detail={"cause": MOVED, **anchor_detail(anchor, anchor_wg, task)})
        for task in changed
    ]
    # the request's one spread row, last: spread or not (`spread_row`); all rows in one append (one lock, one read of
    # the chain's head, one insert)
    append_audits(connection, [*audits, spread_row(by_id[tasks[0]], shifted=shifted, actor=actor, now=now)])
    # every row is final now: the frames and the answer from one read
    read = rows.tasks_json(connection, tasks)
    for task in changed:
        effects.org_frame(task.org_id, "task", read.get(task.id) or {})
    return _answer(read, tasks)


def _answer(found: dict[UUID, dict[str, Any]], tasks: Sequence[UUID]) -> dict[str, Any]:
    """The answer of a move of many: the task rows of the moved tasks (`rows.tasks_json`) in the order named."""
    return {"tasks": [found.get(task) for task in tasks]}


def in_place(low: str, high: str | None, current: Sequence[str]) -> bool:
    """Whether the moved tasks, with their `current` ranks in the order named, already stand in the gap `(low, high)`
    (`high` None: after the last task) in that order: a repetition of the move changes nothing. The gap was read
    without the moved tasks (`gap`), so no other task the mover sees stands between them then."""
    inside = all(low < found and (high is None or found < high) for found in current)
    return inside and list(current) == sorted(current)

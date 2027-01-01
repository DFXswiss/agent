"""The one repair of each cause of a red branch (ADR-4983): its rule.

`due` names the causes to decide on: every open one, and every ended one whose repair is still open. `step` decides one
of them in the caller's transaction, under the advisory lock of its repository, which it only tries: of two hubs at once
one decides and the other leaves the cause to its next pass. The states of a repair:

- `waiting`: no order, for the reason it names: `cancelled`, `waits_for_release`, `rerun_held`, or why the hub may create
  no task (`no_owner`, `no_right`, `not_startable`); each is looked at again with every pass.
- `rerun`: the hub runs the failed light checks again (`reruns`).
- `measuring`: a measuring run covers the expired rows (`run_id`).
- `ordered`: a task has the order of the attempt (`orders`); `paused`: the attempt failed for the reason it names, and
  the next one begins at `next_at`.
- `shared`: the repair of another branch covers it (`shares_id`).
- `person`: the last attempt failed (`gave_up`), and only the end of the cause ends this state.
- `ended`: the cause is over.

Each change of the state writes the row and one audit row `branch.repair` with its reason; the same facts decided twice
write nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.ids import uuid7
from agent_hub.pulls.redbranch import rules
from agent_hub.pulls.redbranch import store as red
from agent_hub.redrepair import orders, reruns
from agent_hub.redrepair.case import (
    ATTEMPTS,
    DEVELOP,
    ENDED,
    MEASURING,
    ORDERED,
    PAUSED,
    PERSON,
    RERUN,
    SHARED,
    WAITING,
    Attempt,
    Case,
    Connection,
    Hub,
    Repair,
    attempt_of,
    case_of,
    repair_of,
)
from agent_hub.workflowruns.routes import switches

AUDIT = "branch.repair"
PAUSE = timedelta(minutes=30)
"""The pause between two attempts."""
SETTLE = timedelta(minutes=30)
"""How long after the merge of a measuring run's pull request the hub may take to read the renewed list."""
BUSY, LEFT = "busy", "left"
CANCELLED, WAITS_FOR_RELEASE, RERUN_HELD = "cancelled", "waits_for_release", "rerun_held"
DUE: LiteralString = (
    "SELECT c.id, b.repo_id, p.id IS NULL OR c.ended_at IS NOT NULL FROM hub.core_branch_red_cause c"
    " JOIN hub.core_branch_red e ON e.id = c.red_id JOIN hub.core_branch b ON b.id = e.branch_id"
    " LEFT JOIN hub.core_branch_repair p ON p.cause_id = c.id"
    " WHERE c.id IN (SELECT o.id FROM hub.core_branch_red_cause o WHERE o.ended_at IS NULL"
    " UNION ALL SELECT q.cause_id FROM hub.core_branch_repair q WHERE q.ended_at IS NULL)"
    " ORDER BY c.ended_at IS NULL, b.name <> 'develop', c.since, c.id LIMIT 500"
)
"""The causes to decide on with their repository and whether the change of the cause is not taken over yet. The ended
ones come first and `develop` before the other branches, so a branch that shares a repair finds it as it is now."""
LOCK: LiteralString = "SELECT pg_try_advisory_xact_lock(hashtextextended('core_branch_repair:' || %s::text, 4983))"
_OTHERS: LiteralString = (
    "SELECT p.id, p.state, b.name, c.entries, c.checks FROM hub.core_branch_repair p"
    " JOIN hub.core_branch_red_cause c ON c.id = p.cause_id AND c.ended_at IS NULL AND c.kind = %s"
    " JOIN hub.core_branch_red e ON e.id = c.red_id JOIN hub.core_branch b ON b.id = e.branch_id"
    " WHERE p.org_id = %s AND p.repo_id = %s AND p.ended_at IS NULL AND p.state <> 'shared' AND p.cause_id <> %s"
    " ORDER BY b.name <> 'develop', p.id"
)
_RUN: LiteralString = (
    "SELECT m.id, m.state FROM hub.measuring_run m LEFT JOIN hub.core_pull p ON p.repo_id = m.repo_id"
    " AND p.number = m.number WHERE m.repo_id = %(repo)s AND (m.ended_at IS NULL OR (m.state = 'done'"
    " AND (p.state = 'open' OR COALESCE(p.merged_at, CASE WHEN p.state IS NULL THEN m.ended_at END) > %(since)s)))"
    " ORDER BY m.created_at DESC LIMIT 1"
)
"""The newest measuring run that still goes on, or whose pull request is open or was merged a moment ago."""
_COVERED: LiteralString = (
    "SELECT count(*) FROM hub.measuring_row w JOIN unnest(%s::text[], %s::text[]) AS n(list, entry)"
    " ON n.list = w.list AND n.entry = w.entry WHERE w.run_id = %s AND w.verdict IS DISTINCT FROM 'fail'"
)
_WRITE: LiteralString = (
    "INSERT INTO hub.core_branch_repair (id, org_id, repo_id, cause_id, state, reason, attempt, shares_id, run_id,"
    " head_sha, since, next_at, ended_at) VALUES (%(id)s, %(org)s, %(repo)s, %(cause)s, %(state)s, %(reason)s,"
    " %(attempt)s, %(shares)s, %(run)s, %(head)s, %(since)s, %(next)s, %(ended)s) ON CONFLICT (cause_id) DO UPDATE SET"
    " state = EXCLUDED.state, reason = EXCLUDED.reason, attempt = EXCLUDED.attempt, shares_id = EXCLUDED.shares_id,"
    " run_id = EXCLUDED.run_id, head_sha = EXCLUDED.head_sha, since = EXCLUDED.since, next_at = EXCLUDED.next_at,"
    " ended_at = EXCLUDED.ended_at RETURNING id"
)
_ORDER: LiteralString = (
    "INSERT INTO hub.core_branch_repair_order (id, org_id, repair_id, kind, attempt, task_id, ordered_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s)"
)


@dataclass(frozen=True)
class Step:
    """What a pass did with a cause: the state it wrote, `left` or `busy`, the device to tell of a notice, and the
    organization whose page shows it."""

    kind: str
    device: UUID | None = None
    org: UUID | None = None


@dataclass(frozen=True)
class _Turn:
    """One decision: the cause, its repair before it and the time."""

    connection: Connection
    case: Case
    held: Repair | None
    now: datetime
    hub: Hub

    @property
    def attempt(self) -> int:
        return 0 if self.held is None else self.held.attempt

    def to(
        self,
        state: str,
        reason: str,
        *,
        attempt: int | None = None,
        shares: UUID | None = None,
        run: UUID | None = None,
        next_at: datetime | None = None,
        task: Any = None,
    ) -> tuple[UUID, bool]:
        """Write the state with its audit row; the repair and whether that changed anything. A new head of the branch
        alone keeps `since` and writes no audit row."""
        held, number = self.held, self.attempt if attempt is None else attempt
        head, since = self.case.head_sha, self.now
        wanted = (state, reason, number, shares, run)
        same = held is not None and (held.state, held.reason, held.attempt, held.shares_id, held.run_id) == wanted
        if held is not None and same:
            if held.head_sha == head:
                return held.id, False
            since = held.since
        values = {
            "id": _new_id(self.now),
            "org": self.case.org_id,
            "repo": self.case.repo_id,
            "cause": self.case.id,
            "state": state,
            "reason": reason,
            "attempt": number,
            "shares": shares,
            "run": run,
            "head": head,
            "since": since,
            "next": next_at,
            "ended": self.now if state == ENDED else None,
        }
        ident = cast(tuple[UUID], self.connection.execute(_WRITE, values).fetchone())[0]
        if not same:
            self.audit(ident, state, reason, number, task=task)
        return ident, True

    def audit(self, repair: UUID, step: str, reason: str, attempt: int, *, task: Any = None) -> None:
        append_audit(
            self.connection,
            AuditRow(
                at=self.now,
                actor_kind="hub",
                action=AUDIT,
                result="ok",
                org_id=self.case.org_id,
                wg_id=None if task is None else task.wg_id,
                task_id=None if task is None else task.id,
                target_kind="core_branch",
                target_id=str(self.case.branch_id),
                detail={"step": step, "reason": reason, "repair_id": str(repair), "attempt": attempt},
            ),
        )


def _new_id(now: datetime) -> UUID:
    return UUID(uuid7(int(now.timestamp() * 1000)))


def due(connection: Connection) -> list[tuple[UUID, UUID, bool]]:
    """The causes to decide on (`DUE`)."""
    return [(row[0], row[1], bool(row[2])) for row in connection.execute(DUE).fetchall()]


def step(connection: Connection, cause: UUID, repo_id: UUID, now: datetime, hub: Hub) -> Step:
    """Decide on one cause (module docstring)."""
    if not cast(tuple[bool], connection.execute(LOCK, (repo_id,)).fetchone())[0]:
        return Step(BUSY)
    case = case_of(connection, cause)
    if case is None:
        return Step(LEFT)
    return replace(_decided(_Turn(connection, case, repair_of(connection, cause), now, hub)), org=case.org_id)


def _decided(turn: _Turn) -> Step:
    """The step the state of the repair asks for."""
    held, now = turn.held, turn.now
    if turn.case.ended_at is not None:
        return _over(turn)
    if held is None or held.state in (WAITING, RERUN, MEASURING, SHARED):
        return _begin(turn)
    if held.state == PAUSED and held.next_at is not None and held.next_at <= now:
        return _order(turn)
    return _follow(turn, held) if held.state == ORDERED else Step(LEFT)


def _over(turn: _Turn) -> Step:
    """The cause ended: so does its repair, and the task that got its newest order is told once while it is open."""
    held = turn.held
    if held is None or held.state == ENDED:
        return Step(LEFT)
    turn.to(ENDED, "cause_ended")
    told = attempt_of(turn.connection, held.id)
    if told is None or told.delivered_at is None:
        return Step(ENDED)
    row = turn.connection.execute("SELECT state FROM hub.task WHERE id = %s", (told.task_id,)).fetchone()
    if row is None or row[0] == "closed":
        return Step(ENDED)
    place = (_new_id(turn.now), turn.case.org_id, held.id, "ended", told.attempt, told.task_id, turn.now)
    turn.connection.execute(_ORDER, place)
    return Step(ENDED, orders.session_device(turn.connection, told.task_id))


def _begin(turn: _Turn) -> Step:
    """A cause without an attempt: what can end it without a task comes first."""
    case, held = turn.case, turn.held
    if case.reason == rules.CANCELLED:
        return _state(turn, WAITING, CANCELLED)
    parent = _shared(turn)
    if parent is not None:
        return _state(turn, SHARED, "same_cause", shares=parent)
    if held is not None and not case.own and _repaired(turn, held):
        return _state(turn, WAITING, WAITS_FOR_RELEASE)
    if case.kind == rules.INFRASTRUCTURE and case.reason != rules.UNFINISHED:
        again = _again(turn)
        if again is not None:
            return again
    run = _measured(turn) if case.kind == rules.ROWS else None  # the check of the list names an expired row as well
    if run is not None:
        return _state(turn, MEASURING, "run_covers", run=run)
    return _order(turn)


def _state(turn: _Turn, state: str, reason: str, **named: Any) -> Step:
    return Step(state if turn.to(state, reason, **named)[1] else LEFT)


def _shared(turn: _Turn) -> UUID | None:
    """The open repair of another branch of the repository with the same kind of cause and a common check or row. On
    `develop` only one that has an order already: every other one is better decided there."""
    case = turn.case
    others = turn.connection.execute(_OTHERS, (case.kind, case.org_id, case.repo_id, case.id)).fetchall()
    for ident, state, branch, entries, checks in others:
        if case.own and state not in (ORDERED, PAUSED):
            continue
        if not case.own and branch != DEVELOP:
            continue
        rows = {(str(row["list"]), str(row["entry"])) for row in entries}
        if case.rows & rows or set(case.checks) & set(checks):
            return cast(UUID, ident)
    return None


def _repaired(turn: _Turn, held: Repair) -> bool:
    """Whether the cause of another branch than `develop` only waits for the next release: the repair it shared is over,
    or it waited for it already at this head."""
    if held.reason == WAITS_FOR_RELEASE:
        return held.head_sha == turn.case.head_sha
    if held.shares_id is None:
        return False
    asked = "SELECT state = 'ended' FROM hub.core_branch_repair WHERE id = %s"
    return cast(tuple[bool], turn.connection.execute(asked, (held.shares_id,)).fetchone())[0]


def _again(turn: _Turn) -> Step | None:
    """The one re-run of the failed light checks; None when a repair is due."""
    if reruns.asked(turn.connection, turn.case):
        return Step(LEFT) if reruns.going(turn.connection, turn.case, turn.now) else None
    asked = reruns.begin(turn.connection, turn.case, switches=switches(turn.hub.features), now=turn.now)
    if asked:
        return _state(turn, RERUN, "failed_run")
    since = turn.held.since if turn.held is not None and turn.held.reason == RERUN_HELD else turn.now
    if asked is None and since > turn.now - reruns.HELD_FOR:
        return _state(turn, WAITING, RERUN_HELD)
    return None


def _measured(turn: _Turn) -> UUID | None:
    """The measuring run that covers the rows of the cause while all of them only expired."""
    case = turn.case
    found = red.standings(turn.connection, turn.now, branch=case.branch_id)
    failing = [row for one in found for row in one.facts.entries if row.key in case.rows]
    if not failing or any(row.expired_at is None for row in failing):
        return None
    run = turn.connection.execute(_RUN, {"repo": case.repo_id, "since": turn.now - SETTLE}).fetchone()
    if run is None:
        return None
    if run[1] != "listing":  # before that the run does not name its rows yet, and it renews all of them
        lists, entries = [row.list for row in failing], [row.entry for row in failing]
        covered = cast(tuple[int], turn.connection.execute(_COVERED, (lists, entries, run[0])).fetchone())[0]
        if covered < len(failing):
            return None
    return cast(UUID, run[0])


def _order(turn: _Turn) -> Step:
    """Order the next attempt from a task, or say why there is none."""
    case = turn.case
    if turn.attempt >= ATTEMPTS:  # the last one rested until a release that did not turn the branch green
        return _state(turn, PERSON, "gave_up")
    before = None if turn.held is None else attempt_of(turn.connection, turn.held.id)
    placed = orders.place(turn.connection, case, before, turn.now, turn.hub)
    if placed is None:
        return Step(BUSY)
    if isinstance(placed, str):
        return _state(turn, WAITING, placed)
    number = turn.attempt + 1
    ident, _changed = turn.to(ORDERED, case.reason, attempt=number, task=placed.task)
    row = (_new_id(turn.now), case.org_id, ident, "order", number, placed.task.id, turn.now)
    turn.connection.execute(_ORDER, row)
    return Step(ORDERED, placed.device)


def _follow(turn: _Turn, held: Repair) -> Step:
    """An ordered attempt goes on, or it failed: then a pause, the wait for a release, or the end of the attempts."""
    order = cast(Attempt, attempt_of(turn.connection, held.id))  # written in the transaction of the state
    failed = orders.failure(turn.connection, turn.case, order, turn.now)
    if failed is None:
        return Step(LEFT)
    turn.connection.execute(
        "UPDATE hub.core_branch_repair_order SET failed_at = %s, failed = %s WHERE id = %s",
        (turn.now, failed, order.id),
    )
    if not turn.case.own and failed in orders.RESTED and _develop_green(turn):
        return _state(turn, WAITING, WAITS_FOR_RELEASE)
    if held.attempt >= ATTEMPTS:
        return _state(turn, PERSON, "gave_up")
    return _state(turn, PAUSED, failed, next_at=turn.now + PAUSE)


def _develop_green(turn: _Turn) -> bool:
    asked = "SELECT light_state = 'green' FROM hub.core_branch WHERE repo_id = %s AND name = %s"
    row = turn.connection.execute(asked, (turn.case.repo_id, DEVELOP)).fetchone()
    return row is not None and row[0] is True

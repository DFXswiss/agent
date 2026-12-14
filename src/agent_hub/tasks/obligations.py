"""A merge never waives Review 2 or its fixes (owner decision of 2026-12-14, ADR-1153; migration
`20261214132141_merge_obligation`).

The owner's words: "stelle sicher dass dieser fehler nicht nochmals passiert!" `github.merge` and auto-merge refuse a
head whose A38 reviews are not complete and clean (`agent_runner.github.review_rule`). A merge outside the platform -
on GitHub, by a person - passes no such check, so the hub notices every merge of a task's pull request: the device that
reports what became of it (`POST /v1/device/pr-outcomes`, `agent_hub.tasks.completion`) reports with `merged` the review
facts at the merged head (`reviews`: `review1` and `review2`, the words of `review_rule`). Whoever merged does not
matter: the facts decide.

**Opened** (`observe`): a merged link of a task (`hub.pr_link` with a session) whose facts are not complete and clean -
`review1` other than `ok`, or `review2` other than `clean` or `waived` - opens an obligation (`hub.merge_obligation`;
the append-only rows with their times are its record). A merge whose reviews were complete and clean opens none; a
merged link
reported without facts (an older device) opens none either. Facts that differ from the newest ones are appended
(`hub.merge_obligation_step` `facts`).

**State** (`state_of`), from the newest facts and the steps:

- `review` ("merged, review pending"): Review 1 or Review 2 of the merged head is missing, stale, unread or of another
  model than the rules name;
- `fix` ("merged, fix pending"): both reviews are there and Review 2 found a defect - now or in any earlier facts -,
  and no fix pull request merged yet;
- `met`: both reviews are there and, when Review 2 found a defect, a fix pull request merged (`fixed`).

A fix pull request is a later pull request of the same task (a link with a session created after the obligation
opened) whose outcome is `merged`; the task's pull requests target the base branch (CONTRIBUTING.md). The obligation
closes (`met`) only in that state; it is never removed.

**The task** (`open_for`): a task with an obligation that is not `met` is not done - the system does not book it as
completed (`completion.complete_if_done`, waiting `obligation`), and its own `task.complete` does not close it
(`completion.agent_done`).

**The instruction** (`answer`): the answer of the report names the obligation of each item's link with its state and
`instruct` while no `instructed` step exists; the device then hands the task's session the platform's instruction to
run the missing reviews at the merged head, post them on the merged pull request and fix every defect in a follow-up
pull request into the base branch (`agent_runner.contexts.obligations`), and names the obligation as `instructed` in its
next report (`instructed`).

**Visible** (`views`): the pull-request list of a workgroup (`GET /v1/workgroups/{wg}/pr-links`) shows each link's
obligation - its state, when it opened and the fix pull request's link - and `?state=obligation` lists the links whose
obligation is open.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7

Connection = psycopg.Connection[Any]

REVIEW1 = ("ok", "missing", "stale", "unread")
REVIEW2 = ("clean", "defects", "missing", "stale", "waived", "model", "unread")
"""The words of the review facts (`agent_runner.github.review_rule`)."""
REVIEWED2 = ("clean", "waived", "defects")
"""Review 2 is there (with or without a defect)."""
PASSING2 = ("clean", "waived")
REVIEW, FIX, MET = "review", "fix", "met"
OPEN_STATES = (REVIEW, FIX)


@dataclass(frozen=True)
class Facts:
    """The review facts at a merged head, as a report carries them."""

    review1: str
    review2: str

    @property
    def clean(self) -> bool:
        return self.review1 == "ok" and self.review2 in PASSING2

    @property
    def reviewed(self) -> bool:
        return self.review1 == "ok" and self.review2 in REVIEWED2


@dataclass(frozen=True)
class Link:
    """A pull-request link of a task: `(org, workgroup, task)` and `(epoch, tag)`."""

    org_id: UUID
    wg_id: UUID
    task_id: UUID
    epoch: int
    tag: str


@dataclass(frozen=True)
class Obligation:
    """One obligation with the steps that decide its state (`state_of`)."""

    id: UUID
    link: Link
    opened_at: datetime
    facts: Facts
    defect_seen: bool
    fix: tuple[int, str] | None
    instructed: bool
    met: bool
    seq: int

    @property
    def state(self) -> str:
        return state_of(self.facts, defect_seen=self.defect_seen, fixed=self.fix is not None, met=self.met)


def state_of(facts: Facts, *, defect_seen: bool, fixed: bool, met: bool) -> str:
    """The state of an obligation (module docstring, "State")."""
    if met:
        return MET
    if not facts.reviewed:
        return REVIEW
    if (defect_seen or facts.review2 == "defects") and not fixed:
        return FIX
    return MET


_OBLIGATION = (
    "SELECT o.id, o.org_id, o.wg_id, o.task_id, o.epoch, o.tag, o.opened_at FROM hub.merge_obligation o"
    " WHERE {where} ORDER BY o.opened_at, o.id"
)


def _steps(connection: Connection, obligation: UUID) -> list[tuple[Any, ...]]:
    return connection.execute(
        "SELECT seq, kind, review1, review2, fix_epoch, fix_tag FROM hub.merge_obligation_step"
        " WHERE obligation_id = %s ORDER BY seq",
        (obligation,),
    ).fetchall()


def _built(connection: Connection, row: Sequence[Any]) -> Obligation:
    steps = _steps(connection, row[0])
    facts = [Facts(str(step[2]), str(step[3])) for step in steps if step[1] == "facts"]
    fix = next(((int(step[4]), str(step[5])) for step in steps if step[1] == "fixed"), None)
    return Obligation(
        id=cast(UUID, row[0]),
        link=Link(row[1], row[2], row[3], int(row[4]), str(row[5])),
        opened_at=row[6],
        facts=facts[-1],
        defect_seen=any(found.review2 == "defects" for found in facts),
        fix=fix,
        instructed=any(step[1] == "instructed" for step in steps),
        met=any(step[1] == "met" for step in steps),
        seq=int(steps[-1][0]),
    )


def find(connection: Connection, wg_id: UUID, epoch: int, tag: str) -> Obligation | None:
    """The obligation of a link, None without one."""
    row = connection.execute(
        _OBLIGATION.format(where="o.wg_id = %s AND o.epoch = %s AND o.tag = %s"), (wg_id, epoch, tag)
    ).fetchone()
    return None if row is None else _built(connection, row)


def of_task(connection: Connection, task_id: UUID) -> list[Obligation]:
    """Every obligation of a task, oldest first."""
    rows = connection.execute(_OBLIGATION.format(where="o.task_id = %s"), (task_id,)).fetchall()
    return [_built(connection, row) for row in rows]


def open_for(connection: Connection, task_id: UUID) -> bool:
    """Whether the task has an obligation that is not `met` (module docstring, "The task")."""
    return any(found.state in OPEN_STATES for found in of_task(connection, task_id))


def _step(connection: Connection, obligation: Obligation | UUID, seq: int, now: datetime, kind: str, **values: Any) -> None:
    ident = obligation.id if isinstance(obligation, Obligation) else obligation
    connection.execute(
        "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, review1, review2, fix_epoch, fix_tag)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            ident,
            seq,
            now,
            kind,
            values.get("review1"),
            values.get("review2"),
            values.get("fix_epoch"),
            values.get("fix_tag"),
        ),
    )


def observe(connection: Connection, link: Link, facts: Facts | None, now: datetime) -> Obligation | None:
    """The review facts a report carried with `merged` for a task's link (module docstring, "Opened"): the obligation
    it opened or that the link has, None when it has none. Its task is locked."""
    found = find(connection, link.wg_id, link.epoch, link.tag)
    if found is None:
        if facts is None or facts.clean:
            return None
        ident = UUID(uuid7(int(now.timestamp() * 1000)))
        connection.execute(
            "INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, opened_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (ident, link.org_id, link.wg_id, link.task_id, link.epoch, link.tag, now),
        )
        _step(connection, ident, 1, now, "facts", review1=facts.review1, review2=facts.review2)
        return find(connection, link.wg_id, link.epoch, link.tag)
    if found.met or facts is None or facts == found.facts:
        return found
    _step(connection, found, found.seq + 1, now, "facts", review1=facts.review1, review2=facts.review2)
    return find(connection, link.wg_id, link.epoch, link.tag)


_FIX = (
    "SELECT epoch, tag FROM hub.pr_link WHERE task_id = %s AND session_id IS NOT NULL AND outcome = 'merged'"
    " AND created_at > %s AND NOT (wg_id = %s AND epoch = %s AND tag = %s) ORDER BY outcome_at, epoch, tag LIMIT 1"
)
"""The fix pull request of an obligation: a later pull request of the same task that merged (module docstring)."""


def settle(connection: Connection, task_id: UUID, now: datetime) -> list[Obligation]:
    """Close what the task's obligations now meet (module docstring, "State"): a fix pull request that merged is
    recorded (`fixed`), and an obligation in the state `met` closes (`met`). The task's obligations after it; its task
    is locked."""
    found = []
    for obligation in of_task(connection, task_id):
        current = obligation
        if current.met:
            found.append(current)
            continue
        if current.state == FIX:
            link = current.link
            fix = connection.execute(
                _FIX, (task_id, current.opened_at, link.wg_id, link.epoch, link.tag)
            ).fetchone()
            if fix is not None:
                _step(connection, current, current.seq + 1, now, "fixed", fix_epoch=int(fix[0]), fix_tag=str(fix[1]))
                current = cast(Obligation, find(connection, link.wg_id, link.epoch, link.tag))
        if current.state == MET:
            _step(connection, current, current.seq + 1, now, "met")
            current = cast(Obligation, find(connection, current.link.wg_id, current.link.epoch, current.link.tag))
        found.append(current)
    return found


def instructed(connection: Connection, link: Link, obligation_id: UUID, now: datetime) -> bool:
    """The device handed the instruction of the link's obligation to the task's session (module docstring, "The
    instruction"); False when the link has no such obligation or it was recorded before."""
    found = find(connection, link.wg_id, link.epoch, link.tag)
    if found is None or found.id != obligation_id or found.instructed:
        return False
    _step(connection, found, found.seq + 1, now, "instructed")
    return True


def answer(obligation: Obligation | None) -> dict[str, Any] | None:
    """The obligation of an item's link as the answer of the report names it (module docstring, "The
    instruction")."""
    if obligation is None:
        return None
    state = obligation.state
    return {"id": str(obligation.id), "state": state, "instruct": state in OPEN_STATES and not obligation.instructed}


def view(obligation: Obligation) -> dict[str, Any]:
    """The obligation of a link as the pull-request list shows it (module docstring, "Visible")."""
    fix = obligation.fix
    return {
        "state": obligation.state,
        "opened_at": format_time(obligation.opened_at),
        "fix": None if fix is None else {"epoch": fix[0], "tag": fix[1]},
    }


def views(connection: Connection, wg_id: UUID, keys: Iterable[tuple[int, str]]) -> Mapping[tuple[int, str], Any]:
    """`view` of every listed link of the workgroup that has an obligation; None for the others."""
    wanted = sorted(set(keys))
    found: dict[tuple[int, str], Any] = dict.fromkeys(wanted)
    if not wanted:
        return found
    rows = connection.execute(
        _OBLIGATION.format(
            where="o.wg_id = %s AND (o.epoch, o.tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))"
        ),
        (wg_id, [epoch for epoch, _tag in wanted], [tag for _epoch, tag in wanted]),
    ).fetchall()
    for row in rows:
        found[(int(row[4]), str(row[5]))] = view(_built(connection, row))
    return found


OPEN_FILTER = (
    " AND EXISTS (SELECT 1 FROM hub.merge_obligation o WHERE o.wg_id = pr_link.wg_id AND o.epoch = pr_link.epoch"
    " AND o.tag = pr_link.tag AND NOT EXISTS (SELECT 1 FROM hub.merge_obligation_step s WHERE s.obligation_id = o.id"
    " AND s.kind = 'met'))"
)
"""The links whose obligation is open (`GET .../pr-links?state=obligation`)."""

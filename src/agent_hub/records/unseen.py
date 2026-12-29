"""The confirmation of a review record given for a head the hub did not keep yet (ADR-4405, migration
`20261229201500_unseen_review`).

Such a record is stored under a kind of its own (`lists.UNSEEN`, `store.NewRecord.unseen`). Every statement that decides
something names the kinds it counts and none names this one, so the record decides nothing: no blocker, no review
column, no carry-over, no start, no Ready and no merge, and no read of GitHub follows from it (KONZEPT E-93).

It counts from the moment the hub keeps its head. Whoever moves the kept head calls this module in the same transaction,
with the pull request's row held, and the module writes the `review` with the facts, the time, the giver and the
findings of the unseen record beside it (`hub.pull_record` is append-only, so no row changes):

- a core pull request: `confirm`, called by the two writers of `hub.core_pull.head_sha`, the reader
  (`agent_hub.pulls.store.write_pull`) and the hand-off of a webhook delivery (`agent_hub.pulls.handoff.write_pull`).
  While the records decide it writes the rows of `hub.core_review` as well (`store.write_review_row`), and the writer
  computes the review columns with them;
- one outside the core repositories: `confirm_outside`, called after each of the three statements that move the head of
  its row - a registration of the platform (`outside.note`), the hub's own read (`outside_read.read_due`) and the read
  of a session (`outside.seen`).

A confirmation asks for no read and sends no signal: the head came with one. A to-do a finding opened when the record
was given stays the same one, so nothing is opened or counted twice. A `review` of the run that stands at the head
already stays, and the unseen record beside it goes on counting for nothing.

Statements: the unseen records of one head (at most one per run, one range of `pull_record_unseen` or
`pull_record_outside_unseen`); only when there is one, its findings by their primary key and the counts of the row.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.records import store

_COPIED: LiteralString = (
    "org_id, wg_id, repo_id, number, head_sha, session_id, task_id, at, run, passes, models, blockers, todos, hints,"
    " automerge_class, pull_id"
)
_FROM: LiteralString = (
    "r.org_id, r.wg_id, r.repo_id, r.number, r.head_sha, r.session_id, r.task_id, r.at, r.run, r.passes, r.models,"
    " r.blockers, r.todos, r.hints, r.automerge_class, r.pull_id"
)
_WRITE: LiteralString = (
    "INSERT INTO hub.pull_record (id, kind, "
    + _COPIED
    + ") SELECT CASE r.run WHEN 1 THEN %(first)s::uuid ELSE %(second)s::uuid END, 'review', "
    + _FROM
    + " FROM hub.pull_record r"
)
_ONCE: LiteralString = " AND r.kind = 'unseen_review' ON CONFLICT DO NOTHING RETURNING " + store.READ_COLUMNS
CONFIRM: LiteralString = (
    _WRITE + " WHERE r.repo_id = %(repo)s AND r.number = %(number)s AND r.head_sha = %(head)s" + _ONCE
)
"""The `review` of every unseen record of the head (`pull_record_unseen`); none for a run whose `review` stands there
already (`pull_record_review`)."""
CONFIRM_OUTSIDE: LiteralString = (
    _WRITE
    + " JOIN hub.pull_record_pull p ON p.id = r.pull_id AND p.head_sha = r.head_sha WHERE p.id = %(pull)s"
    + _ONCE
)
"""`CONFIRM` outside the core repositories, at the head the row keeps now (`pull_record_outside_unseen`,
`pull_record_outside_review`)."""
_FINDINGS: LiteralString = (
    "INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm, todo_id)"
    " SELECT n.id, f.position, f.org_id, f.class, f.harm, f.todo_id FROM hub.pull_record n JOIN hub.pull_record r ON "
)
_OF: LiteralString = (
    " AND r.head_sha = n.head_sha AND r.run = n.run AND r.kind = 'unseen_review'"
    " JOIN hub.pull_finding f ON f.record_id = r.id WHERE n.id = ANY(%s)"
)
FINDINGS: LiteralString = _FINDINGS + "r.repo_id = n.repo_id AND r.number = n.number" + _OF
FINDINGS_OUTSIDE: LiteralString = _FINDINGS + "r.pull_id = n.pull_id" + _OF
"""The findings of the confirmed records, each with the to-do it opened when it was given (at most two records by their
primary keys, their unseen ones by the unique indexes above, the findings by the primary key)."""


def _ids(now: datetime) -> dict[str, UUID]:
    at = int(now.timestamp() * 1000)
    return {"first": UUID(uuid7(at)), "second": UUID(uuid7(at))}


def confirm(connection: Any, repo: UUID, number: int, head: str, *, decides: bool, now: datetime) -> list[store.Record]:
    """Make the unseen review records of `head` of a core pull request count, whose row the caller holds and moves to
    that head in this transaction (module docstring); the confirmed records. While the records decide (`decides`) their
    rows of `hub.core_review` are written with them. The caller writes the counts (`count`) after the head."""
    params = {"repo": repo, "number": number, "head": head, **_ids(now)}
    records = [store.record_of(row) for row in connection.execute(CONFIRM, params).fetchall()]
    if not records:
        return []
    connection.execute(FINDINGS, ([record.id for record in records],))
    if decides:
        for record in records:
            store.write_review_row(connection, record, now)
    return records


def count(connection: Any, repo: UUID, number: int, head: str) -> None:
    """The merge blockers of the core pull request at `head`, which its row keeps now, after a confirmation
    (`store.PULL_COUNTS`); the to-dos were counted when the records were given."""
    connection.execute(store.PULL_COUNTS, {"repo": repo, "number": number, "head": head, "opened": 0})


def confirm_outside(connection: Any, pull: UUID, *, now: datetime) -> list[store.Record]:
    """`confirm` and `count` of a pull request outside the core repositories, at the head its row `pull` keeps after a
    statement that may have moved it, in the caller's transaction, which holds the row."""
    rows = connection.execute(CONFIRM_OUTSIDE, {"pull": pull, **_ids(now)}).fetchall()
    records = [store.record_of(row) for row in rows]
    if records:
        connection.execute(FINDINGS_OUTSIDE, ([record.id for record in records],))
        params = {"repo": pull, "head": records[0].head, "opened": 0, "now": now}
        connection.execute(store.OUTSIDE_COUNTS, params)
    return records

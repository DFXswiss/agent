"""The confirmation of a review record given for a head the hub did not keep yet (ADR-4405, migration
`20261229201500_unseen_review`).

Such a record is stored under a kind of its own (`lists.UNSEEN`, `store.NewRecord.unseen`). Every statement that decides
something names the kinds it counts and none names this one, so the record decides nothing: no blocker, no review
column, no carry-over, no release of a start, no Ready and no merge, and no read of GitHub follows from it (KONZEPT
E-93).

It counts from the moment the hub keeps its head, and only when a verdict of that moment would be accepted there: the
rule is `agent_hub.records.guard`, the same for both, asked of the pull request's row as the observation left it.
Whoever moves the kept head calls this module in the same transaction after the row was written, and the module writes the
`review` with the facts, the giver and the findings of the unseen record beside it, at the time of the confirmation, as
a carried review has the time of its carry (`hub.pull_record` is append-only, so no row changes):

- a core pull request: `confirm`, called by the two writers of `hub.core_pull.head_sha`, the reader
  (`agent_hub.pulls.store.write_pull`) and the hand-off of a webhook delivery (`agent_hub.pulls.handoff.write_pull`).
  While the records decide it writes the rows of `hub.core_review` and the review columns as well, by the functions of a
  verdict (`store.write_review_row`, `agent_hub.pulls.records.write_reviews`);
- one outside the core repositories: `confirm_outside`, called after each of the three statements that move the head of
  its row - a registration of the platform (`outside.note`), the hub's own read (`outside_read.read_due`) and the read
  of a session (`outside.seen`).

A record the rule refuses stays as it is, history that counts for nothing. A later read that only finds the same head
again does not ask anew, so a review of a head that changed nothing never begins to count because its base moved on.
Such a record does not hold its run: at a kept head a verdict asks only for the records that count.

A confirmation asks for no read, moves no row's turn and sends no signal: the head came with a read or a registration. A
to-do a finding opened when the record was given stays the same one and enters the count of the pull request's row now
(`OPENED`), so nothing is opened or counted twice.

Statements: the unseen records of one head (at most one per run, one range of `pull_record_unseen` or
`pull_record_outside_unseen`); only when there is one, the row and the rule by keys, then the record by its key, its
findings and to-dos by their primary keys and the counts of the row.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.records import guard, store

_COPIED: LiteralString = (
    "org_id, wg_id, repo_id, number, head_sha, session_id, task_id, run, passes, models, blockers, todos, hints,"
    " automerge_class, pull_id"
)
_FROM: LiteralString = (
    "r.org_id, r.wg_id, r.repo_id, r.number, r.head_sha, r.session_id, r.task_id, r.run, r.passes, r.models,"
    " r.blockers, r.todos, r.hints, r.automerge_class, r.pull_id"
)
WAITING: LiteralString = (
    "SELECT r.id, r.run, r.task_id, r.org_id FROM hub.pull_record r WHERE r.repo_id = %(repo)s"
    " AND r.number = %(number)s AND r.head_sha = %(head)s AND r.kind = 'unseen_review' ORDER BY r.run"
)
"""The unseen records of a head of a core pull request (`pull_record_unseen`)."""
WAITING_OUTSIDE: LiteralString = (
    "SELECT r.id, r.run, r.task_id, r.org_id FROM hub.pull_record_pull p JOIN hub.pull_record r ON r.pull_id = p.id"
    " AND r.head_sha = p.head_sha WHERE p.id = %(pull)s AND r.kind = 'unseen_review' ORDER BY r.run"
)
"""`WAITING` outside the core repositories, at the head the row keeps now (`pull_record_outside_unseen`)."""
CONFIRM: LiteralString = (
    "INSERT INTO hub.pull_record (id, kind, at, "
    + _COPIED
    + ") SELECT %(id)s, 'review', %(now)s, "
    + _FROM
    + " FROM hub.pull_record r WHERE r.id = %(record)s AND r.kind = 'unseen_review' ON CONFLICT DO NOTHING RETURNING "
    + store.READ_COLUMNS
)
"""The `review` of one unseen record (primary key) at the time of the confirmation."""
FINDINGS: LiteralString = (
    "INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm, todo_id)"
    " SELECT %(id)s, f.position, f.org_id, f.class, f.harm, f.todo_id FROM hub.pull_finding f"
    " WHERE f.record_id = %(record)s"
)
"""The findings of the confirmed record, each with the to-do it opened when it was given (primary key)."""
OPENED: LiteralString = (
    "SELECT count(*) FROM hub.pull_finding f JOIN hub.task_todo_item t ON t.id = f.todo_id"
    " AND t.record_id = f.record_id WHERE f.record_id = ANY(%s)"
)
"""How many new to-dos the unseen records opened when they were given (the findings and the to-dos by their primary
keys): the pull request's row counts them now."""


def _write(connection: Any, record: UUID, now: datetime) -> list[store.Record]:
    """The `review` of the unseen record `record` with its findings."""
    values = {"id": UUID(uuid7(int(now.timestamp() * 1000))), "record": record, "now": now}
    rows = connection.execute(CONFIRM, values).fetchall()
    if rows:
        connection.execute(FINDINGS, values)
    return [store.record_of(row) for row in rows]


def _opened(connection: Any, records: list[UUID]) -> int:
    return int(connection.execute(OPENED, (records,)).fetchone()[0])


def confirm(connection: Any, repo: UUID, number: int, head: str, *, decides: bool, now: datetime) -> list[store.Record]:
    """Make the unseen review records of `head` of a core pull request count, whose row this transaction moved to that
    head, where the rule holds (module docstring); the confirmed records. While the records decide (`decides`) the rows
    of `hub.core_review` and the review columns are written with them."""
    from agent_hub.pulls import records as columns  # noqa: PLC0415 - the pulls area imports this module

    confirmed: list[store.Record] = []
    given: list[UUID] = []
    waiting = connection.execute(WAITING, {"repo": repo, "number": number, "head": head}).fetchall()
    for record, run, task, org in waiting:
        asked = {"repo": repo, "number": number, "org": org, "task": task}
        pull = connection.execute(guard.PULL, asked).fetchone()
        if pull is None or guard.core(connection, pull, repo, number, head=head, run=run) is not None:
            continue
        confirmed += _write(connection, record, now)  # the rule found no review of the run, so it writes one
        given.append(record)
    if not confirmed:
        return []
    counts = {"repo": repo, "number": number, "head": head, "opened": _opened(connection, given)}
    connection.execute(store.PULL_COUNTS, counts)
    if decides:
        for made in confirmed:
            store.write_review_row(connection, made, now)
        columns.write_reviews(connection, repo, number, now)
    return confirmed


def confirm_outside(connection: Any, pull: UUID, *, now: datetime) -> list[store.Record]:
    """`confirm` of a pull request outside the core repositories, at the head its row `pull` keeps after a statement
    that may have moved it, in the caller's transaction."""
    from agent_hub.records import outside  # noqa: PLC0415 - it calls this module

    confirmed: list[store.Record] = []
    given: list[UUID] = []
    waiting = connection.execute(WAITING_OUTSIDE, {"pull": pull}).fetchall()
    held = outside.held_by_id(connection, pull) if waiting else None
    if held is None:
        return []
    for record, run, task, org in waiting:
        giver = guard.giver(connection, held, org=org, task=task)
        if guard.outside(connection, held, giver, held.head, run) is None:
            confirmed += _write(connection, record, now)
            given.append(record)
    if confirmed:
        connection.execute(store.OUTSIDE_RECOUNTED, {"repo": pull, "opened": _opened(connection, given)})
    return confirmed

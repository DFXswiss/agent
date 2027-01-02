"""The hub's own Ready of a finished draft outside the core repositories (docs/platform/pull-request-records.md, "The
hub acts outside the core repositories"), as `agent_hub.operations.readying.ordered` is for a core pull request: no
session and no person asks for it.

The job `records.outside_write` looks for such drafts at the start of each pass (`CANDIDATES`, one range of
`pull_record_pull_drafts`), holds each row, asks everything again (`refused`) and marks it (`ask`) as check H3e marks a
session's Ready. The same pass then carries the mark out with the steps of every Ready: the claim, the write, the
comparison of the head and the way back to draft. Before its write the writer asks `refused` once more.

A draft is taken only while all of this holds (`refused`):

- everything a session's Ready needs (`outside_ready.reason`, for no account: a person's draft hold stands whoever set
  it, and a head without any check is `no_checks`), which includes that the repository's guard does not set Ready
  itself;
- its head is a branch of the repository itself and not one of the release path (`outside_merge.STAND_IN_PATH`);
- its base is allowed (`base_allowed`) and never a release base;
- the author rule of the hub's merge holds (`admins.OUTSIDE`, `owners.OUTSIDE`) and no link of it is set `off`
  (`requests.OUTSIDE_OFF`).

So the hub never takes a pull request out of draft whose merge it leaves to a person for one of these. Only a protected
path is not known here, since the read names no files: such a pull request leaves draft, and the merge then holds it for
a person (`agent_hub.records.outside_merge`).

**A fresh read.** Nothing is decided on a read older than `outside_ready.FRESH`, nor on green checks of a head at which
one started or failed since the read (`outside_checks.STALE`, asked again by the claim). A draft that lacks nothing else
(`unread`), for example once a person takes an `off` back or becomes an admin, makes its row due for the reader's next
pass (`outside_ready.DUE_NOW`), and that read wakes the job again after its commit (`outside_hold.wake_ready`), which
then decides. So no such draft waits for the interval of the reads.

**Attempts.** The operation of such a Ready is made from the row, the head and the number of the attempt
(`operation_of`), so the row itself tells the hub's own Ready from a session's and counts it (`attempt`), without a
column. Each head gets one, and another one only after an outcome that says nothing against it (`AGAIN`), after a wait
that doubles (`plan.unsent_wait`), at most `MAX_ATTEMPTS` in a row. A Ready GitHub carried out (`done`) and a refusal
for good are final for the head.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID, uuid5

from agent_hub.automerge import admins, hubfacts, owners
from agent_hub.merging import requests
from agent_hub.prflow import plan, store
from agent_hub.records import outside, outside_merge, outside_read, outside_ready

MAX_ATTEMPTS = 3
"""The most Readies of its own the hub asks for in a row at one head, as `readying.MAX_ATTEMPTS`."""
READIES = UUID("6f0f3c0e-6c53-4d0b-9f43-5a0d3c1be2a7")
"""The name space of the operations of the hub's own Readies (`operation_of`)."""
ENDED = ("expired", "stale", "unwritten")
"""The outcomes after which the same head may be tried again: nothing was written, and nobody refused it."""
AGAIN = re.compile(f"^({'|'.join(ENDED)})$|{store.READY_PASSES}")
"""`ENDED` and the refusals that pass by themselves (`store.READY_PASSES`)."""
BASE, NOT_ADMIN = "base_not_allowed", "not_admin"
CANDIDATES: LiteralString = (
    "SELECT p.id, p.read_at FROM hub.pull_record_pull p WHERE p.state = 'open' AND (p.facts ->> 'draft') = 'true'"
    " AND (p.facts ->> 'checks') = 'success' AND (p.facts ->> 'mergeable') = 'clean'"
    " AND (p.read_at, p.id) > (%s, %s) AND (p.facts ->> 'head_sha') = p.head_sha AND p.open_blockers = 0"
    " AND (p.facts ->> 'auto_ready') = 'false' AND (p.facts -> 'ready_hold' ->> 'state') = 'none'"
    " AND CASE WHEN p.ready_head IS NULL THEN true"
    " WHEN p.ready_outcome IS NULL OR p.ready_outcome IN ('claimed', 'unconfirmed', 'compare', 'reverting') THEN false"
    " WHEN p.ready_head <> p.head_sha THEN true ELSE p.ready_outcome IN ('expired', 'stale', 'unwritten')"
    " OR p.ready_outcome ~ '"
    + store.READY_PASSES
    + "' END AND "
    + outside.BLOCKERS_1
    + " = 0 AND "
    + outside.BLOCKERS_2
    + " = 0 ORDER BY p.read_at, p.id LIMIT %s"
)
"""The next page of the finished drafts after a position (the time of the read, the ID), the oldest read first; the pass
starts at the oldest read that still counts (`outside_ready.FRESH`), then looks at the older ones. One range of
`pull_record_pull_drafts` (migration `20270102150000_pull_record_pull_drafts`), each record by its unique index
(`outside.BLOCKERS_1`)."""
ALLOWED: LiteralString = (
    "SELECT ("
    + admins.OUTSIDE
    + " OR "
    + owners.OUTSIDE
    + "), "
    + requests.OUTSIDE_OFF
    + " FROM hub.pull_record_pull p WHERE p.id = %s"
)
"""Whether the author rule of the hub's merge admits the pull request and whether a link of it is set `off`, by the
row's primary key."""


def operation_of(row_id: UUID, head: str, number: int) -> UUID:
    """The operation of the hub's own Ready `number` (from 1) of the row at `head`."""
    return uuid5(READIES, f"{row_id}:{head}:{number}")


def attempt(row: outside_ready.Kept) -> int:
    """Which of the hub's own Readies the row keeps, from 1; 0 for a session's and without one."""
    numbers = range(1, MAX_ATTEMPTS + 1)
    head = str(row.ready_head)
    return next((number for number in numbers if row.ready_operation == operation_of(row.id, head, number)), 0)


def due(row: outside_ready.Kept, now: datetime) -> bool:
    """Whether the hub may ask for a Ready of the row's head now (module docstring, "Attempts"): never beside a Ready
    that still runs."""
    if row.ready_head is None or row.ready_at is None:
        return True
    if row.ready_outcome is None or row.ready_outcome in outside_ready.IN_FLIGHT:
        return False
    if row.ready_head != row.head_sha:
        return True
    made = attempt(row)
    if AGAIN.search(row.ready_outcome) is None or made >= MAX_ATTEMPTS:
        return False
    return row.ready_at + plan.unsent_wait(max(made, 1)) <= now


def base_allowed(facts: Mapping[str, Any]) -> bool:
    """Whether the hub may merge into the base the read names: one the trusted `.github/pr-guard.json` of the default
    branch allows (`outside_read.BASES`), `develop` where the repository has no such file, and never a release base. A
    file that does not read allows none."""
    base = facts.get("base_ref")
    if not isinstance(base, str) or outside_merge.released(base):
        return False
    exists = facts.get("guard_file")
    found = facts.get(outside_read.BASES) if exists is True else hubfacts.DEFAULT_BASES if exists is False else None
    return isinstance(found, list | tuple) and base in found


def _own_feature(facts: Mapping[str, Any]) -> bool:
    """The head is a branch of the repository itself, not a fork's, and none of the release path."""
    head = facts.get("head_ref")
    if head is None:
        return facts.get(outside_read.OWN_BRANCH) is True
    return all(head not in pair for pair in outside_merge.STAND_IN_PATH)


def refused(connection: Any, row: outside_ready.Kept, now: datetime) -> str | None:
    """Why the hub does not take the held row out of draft by itself (module docstring), None when it does."""
    found = outside_ready.reason(row, head_sha=row.head_sha, task=row.task_id, own=None, now=now)
    facts = outside_ready.fresh(row, now)
    if found is not None or facts is None:
        return found or outside_ready.FACTS_UNAVAILABLE
    if not base_allowed(facts) or not _own_feature(facts):
        return BASE
    allowed, off = connection.execute(ALLOWED, (row.id,)).fetchone()
    if allowed is not True:
        return NOT_ADMIN
    return outside_merge.OPT_OUT if off is True else None


def unread(connection: Any, row: outside_ready.Kept, now: datetime) -> bool:
    """Whether the held row lacks nothing but a new read: its last read is too old (`outside_ready.FRESH`) or the green
    checks it named no longer count (`outside_checks.STALE`), and with what it named the hub would take the row out of
    draft (`refused`). A draft that stays one for another reason orders no read, so drafts left to a person use none of
    the reader's budget."""
    lacking = row.stale or outside_ready.fresh(row, now) is None
    return lacking and refused(connection, replace(row, read_at=now, stale=False), now) is None


def ask(connection: Any, row: outside_ready.Kept, now: datetime) -> bool:
    """Mark the hub's own Ready of the row's head (`outside_ready.mark`), for no account; whether it was marked."""
    number = attempt(row) + 1 if row.ready_head == row.head_sha else 1
    operation = operation_of(row.id, row.head_sha, number)
    return outside_ready.mark(connection, row, head=row.head_sha, operation=operation, actor=None, now=now)

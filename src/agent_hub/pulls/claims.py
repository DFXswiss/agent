"""The claims and responsible tasks a route left to a job (ADR-3826, fifth amendment, migration
`20270102101500_core_pull_claim_due`).

A link of a task, a closed or reopened task and a new one change `claimed` and `responsible_task` of core pull requests.
The trigger `hub.core_pull_claimed()` stores them in the transaction of the change where the row and the claim lock of
its repository are free. Where another transaction holds one of them - a push, a reconciliation, a read
(`agent_hub.pulls.locks`) or this job -, the route does not wait: the trigger leaves a mark in
`hub.core_pull_claim_due`, and the job `pulls.claims` (`drain`) stores them.

A step takes the lock of the repository's heads first, so it waits for the holder's end while it holds nothing, and
then the claim lock, so nobody stores an older value after it. It reads the marks before it asks the rule: a mark
commits with its change, so the rule sees every change whose mark the step removes, and a mark written meanwhile stays.
It never waits for a row, since the writers of titles wait for the claim lock: a row somebody still holds gets a new
mark (`hub.core_pull_claim_store()`), whose commit is the next pass.

Until then the row keeps the value from before the change, for about as long as the route waited before. Lists, filters
and notices read it so and follow with the frame below. Whoever decides by the responsible task reads
`agent_hub.pulls.responsible.NOW`, the rule itself while a mark stands.

**No timer brings a value** (CONTRIBUTING E-105): the trigger wakes the job in every hub process with the commit of the
change (`hub_job_wake`), and after the commit of a step the open pages of the organization get the frame `pulls`. A pass
that fails looks again after `AGAIN_SECONDS`. `NET_SECONDS` is only the safety net: marks that a pass finds with no wake
are logged as a defect of the event path (`LOST`)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, next_pass, wakes
from agent_hub.pulls import frames, locks, tasks
from agent_hub.stream.bus import CLAIMS_JOB

LOG = logging.getLogger("agent_hub.pulls")
NAME = CLAIMS_JOB
Connection = psycopg.Connection[Any]
NET_SECONDS = 60.0
"""The interval of the job: the safety net alone (module docstring)."""
SPACING_SECONDS = 0.25
"""The least time between the beginnings of two passes: the wakes of a burst of commits are one pass, and a row that is
still held is tried again only after it."""
AGAIN_SECONDS = 1.0
"""When a pass looks again after one that failed."""
LOST = "pulls.claims: the timed pass found %d mark(s), no event woke the job (a defect of the event path)"
MARKS_MAX = 50
"""The marks one step settles, so that it holds the claim lock, for which a read waits and beside which
routes leave marks, for a moment only."""
_NEWEST: LiteralString = "SELECT max(id) FROM hub.core_pull_claim_due"
_REPOS: LiteralString = (
    "SELECT r.id, r.org_id FROM hub.core_repo r WHERE r.id IN (SELECT d.repo_id FROM hub.core_pull_claim_due d"
    " WHERE d.id <= %s) ORDER BY r.id"
)
_MARKS: LiteralString = (
    "SELECT id, number FROM hub.core_pull_claim_due WHERE repo_id = %s AND id <= %s ORDER BY id LIMIT %s"
)
_STORE: LiteralString = (
    "SELECT hub.core_pull_claim_store(array_agg(n.id), array_agg(n.claimed), array_agg(n.task))"
    " FROM (SELECT q.id, q.claimed AS was, q.responsible_task AS had,"
    " hub.core_pull_claimed_now(q.repo_id, q.number, q.org_id) AS claimed,"
    " hub.core_pull_responsible_now(q.repo_id, q.number, q.org_id, q.title) AS task"
    " FROM hub.core_pull q WHERE q.repo_id = %s AND q.number = ANY(%s)) n"
    " WHERE (n.claimed, n.task) IS DISTINCT FROM (n.was, n.had)"
)
"""Store what the rule says of the marked pull requests, or mark those anew whose row is held."""
_SETTLED: LiteralString = "DELETE FROM hub.core_pull_claim_due WHERE id = ANY(%s::bigint[])"


@dataclass
class _Passes:
    """How the passes of the job in this process began, so a lost event is a defect somebody sees (as
    `agent_hub.release.totals`): what a timed pass found is judged when the next one begins, since a wake may have been
    on its way; nothing is judged of the first pass and of one after a pass that did not come through."""

    seen: int = -1
    owed: bool = False
    late: int = 0

    def begin(self) -> bool:
        """A pass begins; whether its interval began it, and no event."""
        found = wakes(NAME)
        if self.late and found == self.seen:
            LOG.warning(LOST, self.late)
        timed = found == self.seen and not self.owed
        self.seen, self.owed, self.late = found, True, 0
        return timed

    def ended(self, late: int) -> None:
        """The pass came through."""
        self.owed, self.late = False, late


_PASSES = _Passes()


def step(connection: Connection, repo: UUID, newest: int) -> int:
    """Settle up to `MARKS_MAX` marks of the repository up to the mark `newest`, in the caller's transaction; how
    many."""
    locks.lock_heads(connection, repo)
    tasks.lock_claims(connection, repo)
    marks = connection.execute(_MARKS, (repo, newest, MARKS_MAX)).fetchall()
    if marks:
        connection.execute(_STORE, (repo, sorted({number for _id, number in marks})))
        connection.execute(_SETTLED, ([mark for mark, _number in marks],))
    return len(marks)


def drain(context: Any) -> int:
    """One pass of the job: settle the marks there are now and tell the open pages (module docstring); how many."""
    timed = _PASSES.begin()
    next_pass(NAME, AGAIN_SECONDS)  # holds only for a pass that does not come through: the last call of a pass counts
    settled = 0
    with transaction(context.pool) as connection:
        [(newest,)] = connection.execute(_NEWEST).fetchall()
        repos = [] if newest is None else connection.execute(_REPOS, (newest,)).fetchall()
    for repo, org in repos:
        while True:
            with transaction(context.pool) as connection:
                marks = step(connection, repo, newest)
            if marks:
                frames.counted([org])
            settled += marks
            if marks < MARKS_MAX:
                break
    next_pass(NAME, NET_SECONDS)
    _PASSES.ended(settled if timed else 0)
    return settled


JOB = Job(NAME, NET_SECONDS, drain, wakeable=True, spacing_seconds=SPACING_SECONDS)

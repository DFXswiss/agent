"""The checks of a head outside the core repositories, as the webhook deliveries of GitHub name them
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories"): the first one of a head, each one
that ended, and each one that takes a green state back.

The hub keeps no checks of such a repository: its own read says whether the head has any (`outside_read`). While that
read names none, the page may say that the hub merges nothing without a check (`outside_merge.UNCHECKED`), and a
delivery is what ends that first (KONZEPT E-105). So the hand-off of a `check_run` or `status` delivery
(`agent_hub.pulls.handoff`) looks for the rows at that head whose read names none or that are held for that (`NAMED`,
without a lock on them, in the transaction of the feed), and hands them to the job `records.outside_follow` after its
commit (`Told`). The job writes each row (`outside_merge.appeared`), so the relay of the deliveries waits for no row. A
delivery a stopped hub did not write is made up for by the next read, which the schedule of `outside_read` makes anyway.

One check does not say how the others of the head stand, so a check that ended decides nothing itself: it makes the row
due for the read that names the state of all of them (`outside_merge.CHECK_ENDED`), unless the last read found them
green already and nothing took that back since. The read then wakes the hub's own Ready (`outside_own`), so green checks
take a finished draft out of draft without waiting for an interval.

**A green state that no longer holds** (`STALE`). A check that starts or does not succeed after the read, and a workflow
that does (`workflow_run`, which GitHub names before its first check), takes the green state of that read back at once.
The delivery says so in its own transaction (`TELL`, table `hub.pull_record_check`), for every head of a repository of
which the hub keeps an open pull request: a read under way may bring the head into the row only later. A read that is
stored keeps when it began (`outside_read.WRITE`), so one that asked GitHub before such a delivery never counts as green
again, whichever of the two is stored first. The start of the light checks the hub itself was asked for does the same
from the record on, before GitHub knows of it. Whatever decides on the kept read asks this with the row
(`outside_ready.HELD`): a Ready a session asks for, the hub's own mark, and the writer right before its claim. Nothing
of it is in memory, so a restart loses none; the order of the next read is, and the job `records.outside_write` gives it
again (`outside_own.unread`).

A `check_suite` alone is no check: GitHub opens one for every App at each push, also where nothing runs.
"""

from __future__ import annotations

import threading
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.records import outside_hold

EVENTS = frozenset({"check_run", "status"})
"""The deliveries that name a check of a head."""
RUN = "workflow_run"
"""The delivery that names a workflow of a head: no check, so it only takes a green state back."""
_STARTING: LiteralString = (
    "COALESCE(p.light_head = p.head_sha AND CASE WHEN p.light_outcome IS NULL"
    " THEN (p.facts -> 'light_workflows') <> '[]'::jsonb AND (p.facts ->> 'head_ref') IS NOT NULL"
    " ELSE p.light_outcome = 'claimed' OR (p.light_outcome = 'done' AND p.light_at >= p.read_at) END, false)"
)
"""The hub was asked to start the light checks of the head of the row `p` and has not sent the start yet, is sending it,
or sent it after the last read began (`light_at` of `outside_light.OUTCOME` and `outside_read.WRITE`)."""
STALE: LiteralString = (
    "(" + _STARTING + " OR EXISTS (SELECT 1 FROM hub.pull_record_check k WHERE k.org_id = p.org_id"
    " AND k.repo = p.repo AND k.head_sha = p.head_sha AND k.told_at > COALESCE(k.seen_at, '-infinity')))"
)
"""Whether a green state the last read of the row `p` named no longer holds (module docstring): by the row itself and
one row of `pull_record_check` by its primary key."""
TELL: LiteralString = (
    "INSERT INTO hub.pull_record_check AS k (org_id, repo, head_sha, told_at)"
    " SELECT o.id, %(repo)s::text, %(head)s::text, %(now)s::timestamptz FROM unnest(%(orgs)s::uuid[]) AS o(id)"
    " WHERE EXISTS (SELECT 1 FROM hub.pull_record_pull p WHERE p.org_id = o.id AND p.repo = %(repo)s"
    " AND COALESCE(p.state, 'open') = 'open')"
    " ON CONFLICT (org_id, repo, head_sha) DO UPDATE SET told_at = GREATEST(k.told_at, EXCLUDED.told_at)"
)
"""A check or a workflow at a head started or did not succeed: one row per organization that keeps an open pull request
of the repository, by the primary key. Besides the relay, which is one at a time, only the short write of a read
changes such a row (`outside_read.WRITE`), in a transaction without a call, so the relay waits for no long one."""
NAMED: LiteralString = (
    "SELECT p.id, p.head_sha FROM hub.pull_record_pull p WHERE p.org_id = ANY(%(orgs)s) AND p.repo = %(repo)s"
    " AND p.head_sha = %(head)s AND p.state = 'open' AND ((%(check)s AND ((p.facts ->> 'checks') = 'none'"
    " OR (p.merge_failure = 'held:no_checks' AND p.merge_facts = '{}'::jsonb)"
    " OR (%(ended)s AND (p.facts ->> 'checks') IS DISTINCT FROM 'success')))"
    " OR ((p.facts ->> 'checks') = 'success' AND (NOT %(passed)s OR " + STALE + "))) ORDER BY p.id"
)
"""The open pull requests of a repository at a head for which the hub's last read names no check, or which is held for
that although the last read failed or could not tell; for a check that `ended` also those whose last read did not find
the checks green; and those whose last read found them green, where this delivery takes that back or an earlier one did
(one range of `pull_record_pull_head` per organization)."""

Row = tuple[UUID, str]
"""A row of `hub.pull_record_pull` and the head the check is of."""


@dataclass(frozen=True)
class Said:
    """What a delivery says of a check, or of a workflow (`check` false), at a head: whether it has its result
    (`ended`) and whether that counts as green (`passed`)."""

    head: str
    ended: bool
    passed: bool
    check: bool = True


def delivered(connection: Any, orgs: Sequence[UUID], repo: str, said: Said, now: datetime) -> list[Row]:
    """Take the green state of the head back where the delivery does (`TELL`); the rows the job brings up to date for
    it (`NAMED`)."""
    if not orgs:
        return []
    asked = {
        "orgs": list(orgs),
        "repo": repo,
        "head": said.head,
        "now": now,
        "check": said.check,
        "ended": said.ended,
        "passed": said.passed,
    }
    if not said.passed:
        connection.execute(TELL, asked)
    found = connection.execute(NAMED, asked).fetchall()
    return [(row_id, str(sha)) for row_id, sha in found]


class Told[T: (UUID, Row)]:
    """The rows the job still has to bring up to date, in this process alone: each once, however many checks of its
    head arrive or reads find it locked (`outside_merge.OWN`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: set[T] = set()

    def add(self, rows: Collection[T]) -> None:
        with self._lock:
            self._rows.update(rows)

    def take(self) -> list[T]:
        """The rows told since the last call."""
        with self._lock:
            rows, self._rows = self._rows, set()
        return sorted(rows)


TOLD: Told[Row] = Told()
"""The rows of the hub process."""


def tell(rows: Collection[Row]) -> None:
    """Let the job bring `rows` up to date now, after the commit of the delivery."""
    if rows:
        TOLD.add(rows)
        outside_hold.wake()

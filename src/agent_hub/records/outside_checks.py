"""The checks of a head outside the core repositories, as the webhook deliveries of GitHub name them
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories"): the first one of a head, and
each one that ended.

The hub keeps no checks of such a repository: its own read says whether the head has any (`outside_read`). While that
read names none, the page may say that the hub merges nothing without a check (`outside_merge.UNCHECKED`), and a
delivery is what ends that first (KONZEPT E-105). So the hand-off of a `check_run` or `status` delivery
(`agent_hub.pulls.handoff`) looks for the rows at that head whose read names none or that are held for that (`NAMED`,
without a lock, in the transaction of the feed), and hands them to the job `records.outside_follow` after its commit
(`Told`). The job writes each row (`outside_merge.appeared`), so the relay of the deliveries waits for no row. A
delivery a stopped hub did not write is made up for by the next read, which the schedule of `outside_read` makes anyway.

One check does not say how the others of the head stand, so a check that ended decides nothing itself: it makes the row
due for the read that names the state of all of them (`outside_merge.CHECK_ENDED`), unless the last read found them
green already. The read then wakes the hub's own Ready (`outside_own`), so green checks take a finished draft out of
draft without waiting for an interval.

A `check_suite` alone is no check: GitHub opens one for every App at each push, also where nothing runs.
"""

from __future__ import annotations

import threading
from collections.abc import Collection, Sequence
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.records import outside_hold

EVENTS = frozenset({"check_run", "status"})
"""The deliveries that name a check of a head."""
NAMED: LiteralString = (
    "SELECT id, head_sha FROM hub.pull_record_pull WHERE org_id = ANY(%(orgs)s) AND repo = %(repo)s"
    " AND head_sha = %(head)s AND state = 'open' AND ((facts ->> 'checks') = 'none'"
    " OR (merge_failure = 'held:no_checks' AND merge_facts = '{}'::jsonb)"
    " OR (%(ended)s AND (facts ->> 'checks') IS DISTINCT FROM 'success')) ORDER BY id"
)
"""The open pull requests of a repository at a head for which the hub's last read names no check, or which is held for
that although the last read failed or could not tell, and for a check that `ended` also those whose last read did not
find the checks green (one range of `pull_record_pull_head` per organization)."""

Row = tuple[UUID, str]
"""A row of `hub.pull_record_pull` and the head the check is of."""


def named(connection: Any, orgs: Sequence[UUID], repo: str, head: str, *, ended: bool) -> list[Row]:
    """The rows a delivery of a check at `head` of `repo` brings up to date (`NAMED`); `ended`: the check has its
    result."""
    if not orgs:
        return []
    asked = {"orgs": list(orgs), "repo": repo, "head": head, "ended": ended}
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

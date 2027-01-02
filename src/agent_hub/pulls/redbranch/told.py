"""The repositories whose branches an event changed, for the job `pulls.red_branches` (ADR-4679).

Whoever writes a head, a check, a workflow run, a merge or a list of a listed branch, or lists or unlists a branch, says
so here after its commit (`announce`, `ended` for the mirror of GitHub), and the job judges the branches of these
repositories at once and ends the red phases of those no longer listed. Where a verdict only waits for a known time,
`Told.remind` wakes the job then. All of it lives in the hub process only and decides nothing: what it loses with a
restart, the job's own sweep judges all the same. The mirror process, which reconciles the branches and projects the
deliveries without that job (ADR-4716), sends what it announces to the hub (`relay`, `agent_hub.mirror.link`); after a
connection on which such a message may have been lost, `again` lets the job sweep at once.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.jobs import wake

JOB = "pulls.red_branches"
"""The job `announce` wakes."""
LISTS = "pulls.lists"
"""The signal in the hub process after the commit of a list of `develop` (`announce`): a row in it may be what a task
waits for (`agent_hub.tasks.repair_starts`, ADR-5456)."""
BRANCHES = "pulls.branches"
"""The signal in the hub process after every announcement: the check of a merge result goes on with it
(`agent_hub.merging.signals`)."""
MARGIN = 0.1
"""Seconds a reminder wakes the job after its time, so that the pass does not come just before it."""
HEADS: LiteralString = (
    "SELECT DISTINCT r.id FROM unnest(%s::bigint[], %s::text[], %s::text[]) AS a(github, owner, head)"
    " JOIN hub.core_repo r ON r.github_id = a.github AND lower(split_part(r.full_name, '/', 1)) = a.owner"
    " AND r.unlisted_at IS NULL"
    " JOIN hub.core_branch b ON b.repo_id = r.id AND b.unlisted_at IS NULL AND (b.head_sha = a.head"
    " OR b.merge_check ->> 'commit' = a.head OR EXISTS"
    " (SELECT 1 FROM hub.core_branch_head h WHERE h.branch_id = b.id AND h.head_sha = a.head))"
)
"""The listed repositories with one of the commits as a head of a listed branch, also an earlier one - its merge may
name a pull request of an open cause -, or as the merge result that is checked for it (`agent_hub.merging.mergecheck`),
each commit by the repository and the GitHub owner that delivered it (`agent_hub.ghmirror.store`, "The binding")."""


class Told:
    """The announced repositories (`hub.core_repo.id`) and those with a time to judge them again; called on any
    thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._repos: set[UUID] = set()
        self._later: set[tuple[datetime, UUID]] = set()
        self._lost = False

    def tell(self, repos: Iterable[UUID]) -> None:
        with self._lock:
            self._repos.update(repos)

    def take(self) -> set[UUID]:
        """Every announced repository; each is announced anew by its next change."""
        with self._lock:
            found, self._repos = self._repos, set()
            return found

    def lose(self) -> None:
        with self._lock:
            self._lost = True

    def lost(self) -> bool:
        """Whether announcements may have been lost since the last look."""
        with self._lock:
            found, self._lost = self._lost, False
            return found

    def remind(self, repo: UUID, at: datetime, now: datetime) -> None:
        """Judge the branches of `repo` again at `at`; asked for the same time again it wakes the job once."""
        with self._lock:
            if (at, repo) in self._later:
                return
            self._later.add((at, repo))
        wake(JOB, max((at - now).total_seconds(), 0.0) + MARGIN)

    def due(self, now: datetime) -> set[tuple[datetime, UUID]]:
        """The times that have come, each with its repository: no event announced these."""
        with self._lock:
            found = {item for item in self._later if item[0] <= now}
            self._later -= found
            return found


TOLD = Told()
"""The set of the hub process."""
_RELAY: list[Callable[..., object] | None] = [None]


def relay(to: Callable[..., object] | None) -> None:
    """In a process without the job `JOB` - the mirror process (`agent_hub.mirror.link`, ADR-4716) - `announce` tells
    `to`, called like it, which reaches the hub; None: this process's own set again."""
    _RELAY[0] = to


def announce(repos: Iterable[UUID], *, lists: bool = False) -> None:
    """A listed branch of each of `repos` changed; without one nothing is woken. `lists`: a list of its `develop` was
    stored anew, or the repository came to the listed ones with the lists it had (`LISTS`)."""
    found = set(repos)
    if not found:
        return
    if (to := _RELAY[0]) is not None:
        to(found, lists=lists)
        return
    TOLD.tell(found)
    wake(JOB)
    signals.emit(BRANCHES)
    if lists:
        signals.emit(LISTS)


def again() -> None:
    """Announcements of another process may have been lost: the job judges every branch at once."""
    TOLD.lose()
    wake(JOB)
    signals.emit(BRANCHES)
    signals.emit(LISTS)


class Commit(NamedTuple):
    """A commit a delivery of the GitHub owner `owner` (in lower case) named: a workflow run of it ended, or a merge
    gave it."""

    repository_id: int
    owner: str
    sha: str


def ended(pool: Any, commits: Sequence[Commit]) -> None:
    """Announce the repositories in which one of `commits` is a head of a listed branch (`HEADS`), once their deliveries
    are committed; one statement, and none without a commit."""
    found = sorted(set(commits))
    if not found:
        return
    with transaction(pool) as connection:
        rows = connection.execute(
            HEADS, ([one.repository_id for one in found], [one.owner for one in found], [one.sha for one in found])
        ).fetchall()
    announce(row[0] for row in rows)

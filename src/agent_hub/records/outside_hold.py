"""The hold of a pull request outside the core repositories as its page shows it: kept in its row of
`hub.pull_record_pull` by the trigger of migration `20261231183000_pull_record_pull_hold` in the write that changes it
(KONZEPT E-101), and announced to the open pages right after the commit of that write (KONZEPT E-105).

The trigger marks the rows whose hold a transaction changed with the start of that transaction (`hold_moved_at`). So
every writer asks the same one question at the end of its transaction (`moved`), whatever statement changed the row and
however many rows it changed, and sends the live frame `pulls` of the organizations after the commit
(`agent_hub.pulls.frames`): the page reads the stored hold again. `announced` does both for a writer with a transaction
of its own; a request hands the frames to its other effects (`tell`), which go out after its commit.

A hold follows the links and persons of its pull request as well (`agent_hub.records.outside_follow`): who changes a
name, a mark, an outcome or the tasks of a link wakes that job after the commit (`wake`), and so does a write that
changed a shown hold, since a hidden one does not follow (`announced`).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import wake as wake_job
from agent_hub.pulls import frames

FOLLOW_JOB = "records.outside_follow"
"""The job that lets the holds follow what changed without a write of its own (`records.outside_merge.JOBS`)."""
FOLLOW_SIGNAL = "records.outside_worked"
"""The signal of a change inside another transaction that wakes that job after the commit (`records.signals`)."""
TAKEOVER_JOB = "records.takeover"
"""The job that hands the open pull requests of a repository that became a core repository over (`records.takeover`)."""
MOVED: LiteralString = "SELECT DISTINCT org_id FROM hub.pull_record_pull WHERE hold_moved_at = transaction_timestamp()"
"""The organizations of the rows whose hold this transaction changed (one range of `pull_record_pull_hold_moved`)."""
WOKEN: list[float] = []
"""When the first `wake` came that the job has not seen yet (`monotonic`), nothing without one (`first_wake`)."""
_WOKEN_LOCK = threading.Lock()


def moved(connection: Any) -> list[UUID]:
    """The organizations whose pages show another hold once this transaction commits."""
    return [UUID(str(row[0])) for row in connection.execute(MOVED).fetchall()]


def tell(connection: Any, effects: Any) -> None:
    """Hand the frames of the holds this transaction changed to `effects` (`sessions.effects.Effects`)."""
    for org in moved(connection):
        effects.org_frame(org, frames.FRAME, {"org_id": str(org)})


def wake() -> None:
    """Let the holds follow now (`outside_follow.settle`), after the commit of a change of a link, a role or a task that
    may end one or change who can merge. The take-over looks again as well (`wake_takeover`): an `off` of a link without
    a name holds it back, and a pull request written for the first time is one of these changes."""
    with _WOKEN_LOCK:
        if not WOKEN:
            WOKEN.append(monotonic())
    wake_job(FOLLOW_JOB)
    wake_takeover()


def wake_takeover() -> None:
    """Let the core take over what the hub kept of a pull request outside it (`records.takeover`), after a commit that
    changed the list of the core repositories or what is known of a repository's identity: GitHub's ID of the core
    repository (the reader, `pulls.store.write_repo`) or of the covered one (`pulls.covered`)."""
    wake_job(TAKEOVER_JOB)


def first_wake() -> float | None:
    """When the first wake came since the last call, None without one: what a pass of the job asks as it begins. A wake
    that is noted afterwards has a later time and counts for the next pass."""
    with _WOKEN_LOCK:
        return WOKEN.pop() if WOKEN else None


@contextmanager
def announced(pool: Any, *, follow: bool = True) -> Iterator[Any]:
    """A transaction of its own whose changes of a hold are announced after its commit; nothing after a rollback. The
    holds follow right after it (`wake`): a hold that was hidden, as of a pull request closed meanwhile, did not follow
    its links and persons until now. `follow` false is for the job that lets them follow itself."""
    with transaction(pool) as connection:
        yield connection
        orgs = moved(connection)
    frames.send(orgs)
    if orgs and follow:
        wake()

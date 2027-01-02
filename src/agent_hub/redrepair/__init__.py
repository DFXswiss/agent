"""The hub orders the repair of a red branch and follows it until the branch is green (ADR-4983).

- `store`: the one repair of each cause (`hub.core_branch_repair`) and its rule (`step`); `read`: what a page shows.
- `reruns`: the one re-run of the failed light checks before a cause `infrastructure` gets a repair.
- `orders`: who gets an attempt - the task of the causing pull request or a new one -, and when an attempt failed.
- `settings`, `routes`: who owns the tasks the hub creates for a repository, `PUT /v1/orgs/{org}/repair-owner`.
- `jobs`: `redrepair.sweep`, woken by `announce` after each change of a cause or of what a repair waits for, and
  `redrepair.tell`, woken by `free`.
- `signals`: a session that can take its order now, and a measuring run that moved on or ended.

The notices to the sessions are `agent_hub.notices.repair`; the causes come from `agent_hub.pulls.redbranch`.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from uuid import UUID

from agent_hub.jobs.runner import wake

JOB = "redrepair.sweep"
TELL_JOB = "redrepair.tell"
SETTLE_S = 0.3
"""How long the first task of `free` waits for others, so that many sessions at once cost one statement."""
NOTES_MAX = 4096
"""The most tasks noted for `redrepair.tell`, and the most it keeps after a failed read
(`tests/platform/fixed_limits.json`). Beyond it a task is left out, and its device finds the order when it asks by
itself."""
_LOCK = threading.Lock()
_ANNOUNCED: set[UUID] = set()
_FREE: set[UUID] = set()


def announce(causes: Iterable[UUID] = ()) -> None:
    """Something a repair waits for is committed: the job runs now. `causes` are those the judge of the branches began,
    changed or ended; none where the change was another one, such as the start of a session."""
    with _LOCK:
        _ANNOUNCED.update(causes)
    wake(JOB)


def taken() -> set[UUID]:
    """The causes announced since the last call."""
    with _LOCK:
        found = set(_ANNOUNCED)
        _ANNOUNCED.clear()
    return found


def free(task_id: UUID) -> None:
    """A session of the task can take a message now: its device is told when an order waits for it. One entry in memory,
    on the thread of the event."""
    with _LOCK:
        first = not _FREE
        if len(_FREE) < NOTES_MAX:
            _FREE.add(task_id)
    if first:
        wake(TELL_JOB, after=SETTLE_S)


def freed() -> list[UUID]:
    """The tasks of `free` since the last call."""
    with _LOCK:
        found = sorted(_FREE)
        _FREE.clear()
    return found

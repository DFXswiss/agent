"""What the job `coordinator.step` has to decide next (ADR-3487 amendment "The step runs in a job of its own").

A build that kept the facts of a changed pull request (`agent_hub.automerge.hubfacts`) notes that pull request, and so
do the end of a merge request (`agent_hub.merging.requests.note_ended`) and a decision that took the outcome of an
attempt or stopped a link (`agent_hub.automerge.hubdecide.note_end`). The end of a session's turn, of a task's last
operation and of the task note the task (`agent_hub.coordinator.signals`), and so does whoever switches its mode
`coordinator` off (`agent_hub.coordinator.withdraw`, `agent_hub.modes`). The flow notes a pull request whose start of
the light checks is lost for good, once it recorded the question `ci_lost` (`agent_hub.prflow.jobs`): no build follows
that record. A note is one entry in memory: it reads and decides nothing, so the few workers that build the facts wait
for no step. The first note after a pass took them wakes the job `SETTLE_S` later; every further one until then joins
the same pass, so the pull requests of a task whose facts one push to the base changes within that time are one decision
of that task.

The notes live in the hub process only. One lost with a restart, or dropped at the bound, costs the time until
`coordinator.sweep` reaches its task: a pass of it decides at most `jobs.SWEEP_LIMIT` tasks, the first of a new process
the first ones, and each further pass goes on after the last. A pull request the hub no longer leads waits until
`openpulls.sweep` reaches it, which goes through the open pull requests in the same way. Every function is called on
any thread, after the commit of what the step is to read.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from typing import Final
from uuid import UUID

from agent_hub.jobs import wake

JOB = "coordinator.step"
"""The job a note wakes (`agent_hub.coordinator.jobs.step_noted`)."""
SETTLE_S = 0.3
"""How long the first note waits for others of the same event; with each further wait of the job
(`agent_hub.coordinator.jobs.REST_S`, `HELD_S`) it stays below one second. That is the delay of the job alone, not the
time of its pass."""
NOTES_MAX = 4096
"""The most pull requests and the most tasks kept (`tests/platform/fixed_limits.json`), the oldest dropped first."""
Key = tuple[UUID, int]
"""A pull request: `hub.core_repo.id` and its number."""


def _bounded[T](kept: dict[T, None]) -> None:
    """Drop the oldest entries beyond `NOTES_MAX`."""
    while len(kept) > NOTES_MAX:
        del kept[next(iter(kept))]


def _put_back[T](kept: dict[T, None], older: Iterable[T]) -> None:
    """Put `older` in front of the entries of `kept`, which it changes in place."""
    whole = dict.fromkeys(item for item in older if item not in kept) | kept
    kept.clear()
    kept.update(whole)
    _bounded(kept)


class Noted:
    """The notes since the last pass (module docstring). Its two dictionaries are changed under the lock and never
    replaced: a note names its one before it holds the lock (`_put`), and one replaced meanwhile would lose the note."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pulls: Final[dict[Key, None]] = {}
        self._tasks: Final[dict[UUID, None]] = {}
        self._called = False
        """A note since the last `take` woke the job; notes put back (`back`) do not count."""

    def _put[T](self, kept: dict[T, None], item: T) -> bool:
        with self._lock:
            first = not self._called
            self._called = True
            kept.pop(item, None)  # noted again it is the newest note, also when it was put back
            kept[item] = None
            _bounded(kept)
            return first

    def pull(self, key: Key) -> bool:
        """Note a pull request; whether it is the first note since the last `take`."""
        return self._put(self._pulls, key)

    def task(self, task_id: UUID) -> bool:
        """Note a task; whether it is the first note since the last `take`."""
        return self._put(self._tasks, task_id)

    def take(self) -> tuple[list[Key], list[UUID]]:
        """Every noted pull request and task, each once and the oldest first, which are forgotten."""
        with self._lock:
            found = list(self._pulls), list(self._tasks)
            self._pulls.clear()
            self._tasks.clear()
            self._called = False
        return found

    def back(self, pulls: Iterable[Key], tasks: Iterable[UUID]) -> None:
        """Note again what a pass took and could not read, in its order and as older than every note since; one noted
        again since keeps the place of that newer note. The pass wakes the job for them itself, and the next new note
        still wakes it as the first one."""
        with self._lock:
            _put_back(self._pulls, pulls)
            _put_back(self._tasks, tasks)


NOTED = Noted()
"""The notes of the hub process."""


def note_pull(key: Key) -> None:
    """The facts of the pull request changed, a merge of it ended or its start was lost: the tasks that drive it are
    due."""
    if NOTED.pull(key):
        wake(JOB, after=SETTLE_S)


def note_task(task_id: UUID) -> None:
    """The task is due: the turn of one of its sessions ended, nobody of it works any more, or its mode went off."""
    if NOTED.task(task_id):
        wake(JOB, after=SETTLE_S)

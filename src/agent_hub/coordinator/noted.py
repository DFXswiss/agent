"""What the job `coordinator.step` has to decide next (ADR-3487 amendment "The step runs in a job of its own").

A build that kept the facts of a changed pull request (`agent_hub.automerge.hubfacts`) notes that pull request, and the
end of a session's turn notes its task (`agent_hub.coordinator.signals`). A note is one entry in memory: it reads and
decides nothing, so the few workers that build the facts wait for no step. The first note after a pass took them wakes
the job `SETTLE_S` later; every further one until then joins the same pass, so one push to the base that changes the
facts of ten pull requests of a task is one decision of that task.

The notes live in the hub process only. One lost with a restart, or dropped at the bound, costs the time until the next
pass of `coordinator.sweep`, which decides every task. Every function is called on any thread, after the commit of what
the step is to read.
"""

from __future__ import annotations

import threading
from uuid import UUID

from agent_hub.jobs import wake

JOB = "coordinator.step"
"""The job a note wakes (`agent_hub.coordinator.jobs.step_noted`)."""
SETTLE_S = 0.5
"""How long the first note waits for others of the same event."""
NOTES_MAX = 4096
"""The most pull requests and the most tasks kept (`tests/platform/fixed_limits.json`), the oldest dropped first."""
Key = tuple[UUID, int]
"""A pull request: `hub.core_repo.id` and its number."""


class Noted:
    """The notes since the last pass (module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pulls: dict[Key, None] = {}
        self._tasks: dict[UUID, None] = {}

    def _put[T](self, kept: dict[T, None], item: T) -> bool:
        with self._lock:
            first = not self._pulls and not self._tasks
            kept[item] = None
            if len(kept) > NOTES_MAX:
                del kept[next(iter(kept))]
            return first

    def pull(self, key: Key) -> bool:
        """Note a pull request; whether it is the first note since the last `take`."""
        return self._put(self._pulls, key)

    def task(self, task_id: UUID) -> bool:
        """Note a task; whether it is the first note since the last `take`."""
        return self._put(self._tasks, task_id)

    def take(self) -> tuple[set[Key], set[UUID]]:
        """Every noted pull request and task, which are forgotten."""
        with self._lock:
            found = set(self._pulls), set(self._tasks)
            self._pulls.clear()
            self._tasks.clear()
        return found


NOTED = Noted()
"""The notes of the hub process."""


def note_pull(key: Key) -> None:
    """The facts of the pull request changed: the tasks that drive it are due."""
    if NOTED.pull(key):
        wake(JOB, after=SETTLE_S)


def note_task(task_id: UUID) -> None:
    """The task is due: the turn of one of its sessions ended."""
    if NOTED.task(task_id):
        wake(JOB, after=SETTLE_S)

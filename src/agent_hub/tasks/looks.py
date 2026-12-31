"""The tasks an event names for the next pass of a job (ADR-4681 section 4).

The passes of `contexts.pulls_done` and `supervision.todos` read only the tasks of which a time or a row of their own
changed. An event elsewhere - a decision of the early-stop check, the end of a pull request the task pushed to, the
return of its device, a report of its rest - names its tasks here after its commit and wakes the job, whose next pass
looks at them whatever changed.

A name decides nothing: the pass reads the task as it is. It is kept in this process only; what a restart loses is found
by the hourly look of the job, which logs what it alone finds (`Hourly`)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from datetime import datetime, timedelta
from uuid import UUID

from agent_hub.jobs import wake

LOG = logging.getLogger("agent_hub.tasks")


class Looks:
    """The tasks named for the job `job` (module docstring); every method is called on any thread."""

    def __init__(self, job: str) -> None:
        self.job = job
        self._lock = threading.Lock()
        self._tasks: set[UUID] = set()

    def add(self, tasks: Iterable[UUID]) -> None:
        """Name `tasks`, after the commit of the event, and begin the job's next pass; none begins no pass."""
        named = set(tasks)
        if named:
            with self._lock:
                self._tasks |= named
            wake(self.job)

    def keep(self, task: UUID) -> None:
        """Name a task a pass could not decide for the pass after its interval; it begins none at once."""
        with self._lock:
            self._tasks.add(task)

    def take(self, limit: int) -> list[UUID]:
        """At most `limit` named tasks, no longer named then; the next pass begins at once while more are left."""
        with self._lock:
            taken = sorted(self._tasks)[:limit]
            self._tasks.difference_update(taken)
            more = bool(self._tasks)
        if more:
            wake(self.job)
        return taken

    def clear(self) -> None:
        with self._lock:
            self._tasks.clear()


MAKE_UP = timedelta(hours=1)
"""How long after its first pass a process makes up for the time no hub ran: every task had its hourly look then."""


class Hourly:
    """Which finds of a job's hourly look are lost events. A task is looked at without an event only as a safety net, so
    what that look alone finds is logged as a defect (KONZEPT E-105), except while the process makes up for the time
    before it (`MAKE_UP`)."""

    def __init__(self, job: str) -> None:
        self.job = job
        self.began: datetime | None = None

    def begins(self, now: datetime) -> None:
        """A pass begins; the first one of the process counts."""
        if self.began is None:
            self.began = now

    def found(self, task: UUID, what: str, now: datetime) -> None:
        """Log that the hourly look alone found `what` of the task."""
        if self.began is not None and now - self.began > MAKE_UP:
            LOG.error("%s task=%s %s by the hourly look alone: its event was lost", self.job, task, what)


CLOSES = Looks("contexts.pulls_done")
"""For the close of a task whose result is delivered (`agent_hub.tasks.delivered`)."""
TODOS = Looks("supervision.todos")
"""For the wake of a task with open to-dos (`agent_hub.supervision.todos`)."""

"""The figures per responsible person after a change of who reads which workgroup (ADR-1516 section 16, KONZEPT E-105):
the job `coordinator.readers`.

These figures are stored per set of workgroups that members read (`agent_hub.pulls.persons`). A committed entry of an
organization's membership log can give a member a set nobody had before. So the signal `log.appended` asks for the
organization (`ask`, `agent_hub.coordinator.signals`), which wakes the job, and its pass counts the figures of every
such set from the rows the job `coordinator.next_steps` stored, under the lock of that job (`nextstore.written`). It
never waits for that job's pass over every pull request.

After its commit it always tells the browsers of the organization (the frame `pulls`): a member who now has the set of
another one gets figures that are stored already, so nothing was written and their page still has to read them.

An organization whose figures another writer holds, or whose count failed, is asked for again after `AGAIN_SECONDS`.
What is asked for lives in this process only. One lost with a restart is counted by the next pass of
`coordinator.next_steps`, the safety net."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake
from agent_hub.pulls import frames, shown

from . import nextstore

LOG = logging.getLogger("agent_hub.coordinator")
NAME = "coordinator.readers"
INTERVAL_SECONDS = 60.0
"""A pass without a wake finds nothing asked for, unless a wake was lost."""
AGAIN_SECONDS = 0.2


class Asked:
    """The organizations asked for since the last pass."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._orgs: set[UUID] = set()

    def add(self, orgs: Iterable[UUID]) -> None:
        with self._lock:
            self._orgs.update(orgs)

    def take(self) -> list[UUID]:
        """Every organization asked for, which is forgotten."""
        with self._lock:
            found, self._orgs = sorted(self._orgs), set()
        return found


ASKED = Asked()


def ask(org_id: UUID) -> None:
    """Count the figures of the organization now; on any thread, after the commit of the change."""
    ASKED.add([org_id])
    wake(NAME)


def _count(context: Any, org: UUID) -> bool:
    """The figures of one organization; whether they are those of the present access."""
    try:
        nextstore.written(context, [org], lambda connection: shown.refigure_persons(connection, org, context.clock()))
    except shown.Contended:
        return False
    except Exception:
        LOG.exception("%s could not count the figures of organization %s", NAME, org)
        return False
    return True


def run_job(context: Any) -> int:
    """One pass (module docstring); the number of organizations it counted."""
    asked = ASKED.take()
    if not asked:
        return 0
    try:
        with transaction(context.pool) as connection:
            paged = {row[0] for row in connection.execute(nextstore.ORGS).fetchall()}
    except Exception:
        ASKED.add(asked)
        wake(NAME, after=AGAIN_SECONDS)
        raise
    counted: list[UUID] = []
    left: list[UUID] = []
    for org in asked:
        if org in paged:
            (counted if _count(context, org) else left).append(org)
    frames.counted(counted)
    if left:
        ASKED.add(left)
        wake(NAME, after=AGAIN_SECONDS)
    return len(counted)


JOB = Job(NAME, INTERVAL_SECONDS, run_job, wakeable=True)

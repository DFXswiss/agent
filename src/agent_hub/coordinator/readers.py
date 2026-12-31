"""The figures per responsible person after a change of who reads which workgroup (ADR-1516 section 16, KONZEPT E-105):
the job `coordinator.readers`.

These figures are stored per set of workgroups that members read (`agent_hub.pulls.persons`). A committed entry of an
organization's membership log can give a member a set nobody had before. So the signal `log.appended` asks for the
organization (`ask`, `agent_hub.coordinator.signals`), which wakes the job, and its pass counts the figures of every
such set from the rows the job `coordinator.next_steps` stored, under the lock of that job (`nextstore.written`). It
never waits for that job's pass over every pull request.

After its commit it always tells the browsers of the organization (the frame `pulls`): a member who now has the set of
another one gets figures that are stored already, so nothing was written and their page still has to read them.

An organization whose figures another writer holds is asked for again after `AGAIN_SECONDS`. After a failure that wait
doubles with each further failed pass, at most to `INTERVAL_SECONDS`, so an outage is not tried without a pause. What is
asked for lives in this process only. One lost with a restart is counted by the next pass of `coordinator.next_steps`,
the safety net, which logs it as a lost event (`agent_hub.pulls.persons.keep`)."""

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
_failed = [0]
"""How many passes in a row met a failure; only the job's one running pass uses it."""


class Asked:
    """The organizations asked for since the last pass, and those the present one counts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._orgs: set[UUID] = set()
        self._taken: set[UUID] = set()

    def add(self, orgs: Iterable[UUID]) -> None:
        with self._lock:
            self._orgs.update(orgs)

    def take(self) -> list[UUID]:
        """Every organization asked for, which the pass counts now."""
        with self._lock:
            self._taken, self._orgs = self._orgs, set()
            return sorted(self._taken)

    def end(self) -> None:
        """The pass that took them ended."""
        with self._lock:
            self._taken = set()

    def open(self, org: UUID) -> bool:
        """Whether a change of its access is noted and not counted yet."""
        with self._lock:
            return org in self._orgs or org in self._taken


ASKED = Asked()


def ask(org_id: UUID) -> None:
    """Count the figures of the organization now; on any thread, after the commit of the change."""
    ASKED.add([org_id])
    wake(NAME)


COUNTED, HELD, FAILED = "counted", "held", "failed"


def _count(context: Any, org: UUID) -> str:
    """Count the figures of one organization for the present access: `COUNTED`, `HELD` by another writer or `FAILED`."""
    try:
        nextstore.written(context, [org], lambda connection: shown.refigure_persons(connection, org, context.clock()))
    except shown.Contended:
        return HELD
    except Exception:
        LOG.exception("%s could not count the figures of organization %s", NAME, org)
        return FAILED
    return COUNTED


def _after_failure() -> float:
    """The wait after one more failed pass (module docstring)."""
    # the exponent has a bound of its own: far beyond the longest wait, and never a number too large for a float
    wait: float = min(AGAIN_SECONDS * 2 ** min(_failed[0], 16), INTERVAL_SECONDS)
    _failed[0] += 1
    return wait


def run_job(context: Any) -> int:
    """One pass (module docstring); the number of organizations it counted."""
    asked = ASKED.take()
    if not asked:
        return 0
    try:
        return _pass(context, asked)
    finally:
        ASKED.end()


def _pass(context: Any, asked: Iterable[UUID]) -> int:
    try:
        with transaction(context.pool) as connection:
            paged = {row[0] for row in connection.execute(nextstore.ORGS).fetchall()}
    except Exception:
        ASKED.add(asked)
        wake(NAME, after=_after_failure())
        raise
    found = {org: _count(context, org) for org in asked if org in paged}
    counted = [org for org, how in found.items() if how == COUNTED]
    frames.counted(counted)
    waits = [AGAIN_SECONDS] if HELD in found.values() else []
    if FAILED in found.values():
        waits.append(_after_failure())
    else:
        _failed[0] = 0
    if waits:
        ASKED.add(org for org, how in found.items() if how != COUNTED)
        wake(NAME, after=min(waits))
    return len(counted)


JOB = Job(NAME, INTERVAL_SECONDS, run_job, wakeable=True)

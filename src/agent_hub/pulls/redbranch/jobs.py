"""The job `pulls.red_branches` (ADR-4679): judges the listed branches from what the hub stores.

An event is the trigger: a pass the announcement of a push, a check, the end of a workflow run, a merge or a list woke
(`told`) judges the branches of these repositories alone, and so does one a time woke that a verdict waited for. Behind
it, every `SWEEP_SECONDS` a pass judges every branch the hub follows, because a row of a list expires and a run stays
open too long without any event.

**The sweep is a net and no way to the page** (E-105): what it finds although an event brought it is a defect of the
event's path, and it logs one warning for it with the IDs of the repository, the branch and the commit. It logs nothing
for what time alone brings (`store.by_time`), nothing at the first sweep after a start - the announcements before it
were lost with the process - and nothing for an event whose announcement was only still on its way: a find is kept for
`QUEUED` and dropped when the repository is announced in that time.

A pass reads all its branches in the same few statements without a lock and judges them in the process. Only a branch
whose verdict differs from what is stored is judged again under its lock and written, in a transaction of its own. One
that fails is logged and the pass goes on; the next sweep judges it again.

At its end the pass stores which of these repositories are blocked (`store.block`), so a request only reads it: one
statement without a lock finds those whose stored value differs, and each is written in a transaction of its own.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls import frames
from agent_hub.pulls.redbranch import rules, store, told

LOG = logging.getLogger("agent_hub.pulls")
SWEEP_SECONDS = 60.0
QUEUED = timedelta(seconds=10)
"""How long an announcement may follow the commit it announces before the sweep's find counts as missed."""


class Find(NamedTuple):
    """A verdict the sweep found first: the repository, the head and when."""

    repo: UUID
    head: str
    at: datetime


class Passes:
    """The passes of the hub process, with the time of the last sweep and what it found first."""

    def __init__(self) -> None:
        self.swept_at: datetime | None = None
        self.finds: dict[UUID, Find] = {}

    def run(self, context: Any) -> int:
        """One pass (module docstring); the number of branches judged."""
        now = context.clock()
        announced = told.TOLD.take() | told.TOLD.due(now)
        self._report(announced, now)
        first = self.swept_at is None
        sweep = self.swept_at is None or now - self.swept_at >= timedelta(seconds=SWEEP_SECONDS)
        changed: set[UUID] = set()
        found: list[store.Standing] = []
        if sweep:
            self.swept_at = now
            with transaction(context.pool) as connection:
                changed |= store.close_unlisted(connection, now)
        if sweep or announced:
            with transaction(context.pool) as connection:
                found = store.standings(connection, now, None if sweep else sorted(announced))
        for one in found:
            try:
                verdict = rules.decide(one.facts, now)
                if isinstance(verdict, rules.Wait) and verdict.until is not None:
                    told.TOLD.remind(one.repo_id, verdict.until, now)
                if not store.news(one, verdict):
                    continue
                with transaction(context.pool) as connection:
                    org = store.step(connection, one.id, context.clock())
            except Exception:
                LOG.exception("pulls.red_branches branch=%s not judged", one.id)
                continue
            if org is not None:
                changed.add(org)
            missed = isinstance(verdict, rules.Verdict) and not store.by_time(one, verdict)
            if sweep and missed and not first and one.repo_id not in announced:
                self.finds[one.id] = Find(one.repo_id, one.head, now)
        changed |= self._block(context, None if sweep else sorted(announced))
        if changed:
            frames.send(sorted(changed, key=str))
        return len(found)

    def _block(self, context: Any, repos: list[UUID] | None) -> set[UUID]:
        """Store which of `repos`, or of all, are blocked; the organizations whose page shows it differently now."""
        orgs: set[UUID] = set()
        if repos is not None and not repos:
            return orgs
        with transaction(context.pool) as connection:
            differ = store.unsettled(connection, repos)
        for repo in differ:
            try:
                with transaction(context.pool) as connection:
                    org = store.block(connection, repo)
            except Exception:
                LOG.exception("pulls.red_branches repo=%s not stored as blocked or free", repo)
                continue
            if org is not None:
                orgs.add(org)
        return orgs

    def _report(self, announced: set[UUID], now: datetime) -> None:
        """Log what the sweep found and no event announced since; an announcement in time clears its repository."""
        for branch, find in list(self.finds.items()):
            if now - find.at > QUEUED:
                LOG.warning(
                    "pulls.red_branches repo=%s branch=%s head=%s judged by the sweep, no event announced it",
                    find.repo,
                    branch,
                    find.head,
                )
            elif find.repo not in announced:
                continue
            del self.finds[branch]


PASSES = Passes()


def run_job(context: Any) -> int:
    return PASSES.run(context)


JOB = Job(told.JOB, SWEEP_SECONDS, run_job, initial_delay_seconds=SWEEP_SECONDS, wakeable=True)

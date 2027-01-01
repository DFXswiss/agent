"""The job `pulls.red_branches` (ADR-4679): judges the listed branches from what the hub stores.

An event is the trigger: a pass the announcement of a push, a check, the end of a workflow run, a merge, a list or a
change of the listed branches woke (`told`) judges the branches of these repositories alone, and so does one a time woke
that a verdict waited for. It first ends the red phases of those the hub no longer follows (`store.close_unlisted`).
Behind it, every `SWEEP_SECONDS` a pass does both for every repository, because a row of a list expires and a run stays
open too long without any event.

**The sweep is a net and no way to the page** (E-105): what it finds although an event brought it is a defect of the
event's path, and it logs one warning for it with the IDs of the repository, the branch and the commit. It logs nothing
for what time alone brought since the last sweep (`store.by_time`), nothing at the first sweep after a start - the
announcements before it were lost with the process - and nothing for an event whose announcement was only still on its
way: a find is kept for `QUEUED` and dropped when the repository is announced in that time.

A pass reads all its branches in the same few statements without a lock and judges them in the process. Only a branch
whose verdict differs from what is stored is judged again under its lock and written, in a transaction of its own. One
that fails is logged and the pass goes on; the next sweep judges it again.

At its end the pass stores which of these repositories are blocked (`store.block`), so a request only reads it: one
statement without a lock finds those whose stored value differs, and each is written in a transaction of its own. One
that fails is left to the next pass, and so is every announced one where a read of the pass fails; a sweep that failed
so is done again by that pass. A value the sweep corrects although none of its branches changed with it is a missed
event as well, and it logs that in the same way.

What a pass committed goes to the pages in any case, also where a later part of it fails. Behind that a pass that
changed something sends the notices of the phases that began or ended (`notices.deliver`, ADR-4979), and a sweep those
left over.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls import frames
from agent_hub.pulls.redbranch import notices, rules, store, told

LOG = logging.getLogger("agent_hub.pulls")
SWEEP_SECONDS = 60.0
QUEUED = timedelta(seconds=10)
"""How long an announcement may follow the commit it announces before the sweep's find counts as missed."""


class Find(NamedTuple):
    """A verdict, or the end of one, the sweep found first: the repository, the head and when. `blocked`: not a verdict
    but whether the repository is blocked."""

    repo: UUID
    head: str | None
    at: datetime
    blocked: bool = False


class Passes:
    """The passes of the hub process, with the time of the last sweep and what it found first."""

    def __init__(self) -> None:
        self.swept_at: datetime | None = None
        self.finds: dict[UUID, Find] = {}
        self.owed: set[UUID] = set()
        """The repositories announced to a pass, or found by it, of which it could not store whether they are blocked:
        the next pass takes them as announced."""

    def run(self, context: Any) -> int:
        """One pass (module docstring); the number of branches judged."""
        changed: set[UUID] = set()
        if told.TOLD.lost():  # as after a start: a sweep now, which names nothing, nor does what was found before
            self.swept_at = None
            self.finds.clear()
        before, swept = self.swept_at, False
        try:
            found = self._pass(context, changed)
            swept = self.swept_at != before
            return found
        except Exception:
            swept, self.swept_at = self.swept_at != before, before  # the next pass does the sweep again
            raise
        finally:
            if changed:
                frames.send(sorted(changed, key=str))
            if changed or swept:
                notices.deliver(context.pool, context.clock())

    def _pass(self, context: Any, changed: set[UUID]) -> int:
        """`run`, which adds the organizations whose page shows something differently to `changed` as it commits."""
        now = context.clock()
        announced = told.TOLD.take() | told.TOLD.due(now)
        self._report(announced, now)
        announced |= self.owed
        self.owed |= announced  # until `_block` read them: a read that fails before forgets none
        before = self.swept_at
        sweep = before is None or now - before >= timedelta(seconds=SWEEP_SECONDS)
        moved: set[UUID] = set()
        found: list[store.Standing] = []
        if sweep:
            self.swept_at = now
        if sweep or announced:
            asked = None if sweep else sorted(announced)
            with transaction(context.pool) as connection:
                ended = store.close_unlisted(connection, now, asked)
            changed |= {gone.org_id for gone in ended if gone.red}
            moved |= {gone.repo_id for gone in ended}
            if sweep and before is not None:
                missed = [gone for gone in ended if gone.repo_id not in announced]
                self.finds |= {gone.id: Find(gone.repo_id, gone.head, now) for gone in missed}
            with transaction(context.pool) as connection:
                found = store.standings(connection, now, asked)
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
                moved.add(one.repo_id)
            if not sweep or before is None or one.repo_id in announced or isinstance(verdict, rules.Wait):
                continue
            if not store.by_time(one, verdict, before, now):
                self.finds[one.id] = Find(one.repo_id, one.head, now)
        stored = self._block(context, None if sweep else sorted(announced), changed)
        if sweep and before is not None:
            self.finds |= {repo: Find(repo, None, now, blocked=True) for repo in stored - moved - announced}
        return len(found)

    def _block(self, context: Any, repos: list[UUID] | None, changed: set[UUID]) -> set[UUID]:
        """Store which of `repos`, or of all, are blocked; those whose stored value was another."""
        stored: set[UUID] = set()
        if repos is not None and not repos:
            return stored
        with transaction(context.pool) as connection:
            differ = store.unsettled(connection, repos)
        self.owed = set(differ)
        for repo in differ:
            try:
                with transaction(context.pool) as connection:
                    org = store.block(connection, repo)
            except Exception:
                LOG.exception("pulls.red_branches repo=%s not stored as blocked or free", repo)
                continue
            self.owed.discard(repo)
            if org is not None:
                changed.add(org)
                stored.add(repo)
        return stored

    def _report(self, announced: set[UUID], now: datetime) -> None:
        """Log what the sweep found and no event announced since; an announcement in time clears its repository."""
        for branch, find in list(self.finds.items()):
            if now - find.at > QUEUED and find.blocked:
                LOG.warning(
                    "pulls.red_branches repo=%s stored as blocked or free by the sweep, no event announced it",
                    find.repo,
                )
            elif now - find.at > QUEUED:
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

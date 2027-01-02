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
way: a find is kept for `QUEUED` and dropped when the repository is announced in that time. A time that came is no
announcement: it drops no find, and it explains only the verdict of a branch that waited for it.

A branch another transaction holds is not waited for, neither to end its red phase nor to judge it. That transaction may
end without a change and so without an announcement, so its repository is taken again after each of `RETRIES`, and then
with the sweep.

A pass reads all its branches in the same few statements without a lock and judges them in the process. Only a branch
whose verdict differs from what is stored is judged again under its lock and written, in a transaction of its own. One
that fails is logged and the pass goes on; the next sweep judges it again.

At its end the pass stores which of these repositories are blocked (`store.block`), so a request only reads it: one
statement without a lock finds those whose stored value differs, and each is written in a transaction of its own. One
that fails is left to the next pass, and so is every announced one where a read of the pass fails; a sweep that failed
so is done again by that pass. A repository another transaction holds is not waited for, as a branch is not: it is taken
again after each of `RETRIES`. What the pass wrote it looks at once more after the commit, because another hub may have
committed a verdict beside it and read the value of before; whoever commits last sees both. A value the sweep corrects
although none of its branches changed with it is a missed event as well, and it logs that in the same way.

What a pass committed goes to the pages in any case, also where a later part of it fails. Behind that a pass that
changed something wakes the job that orders the repairs, with the causes it wrote (`agent_hub.redrepair`, ADR-4983),
and sends the notices of the phases that began or ended (`notices.deliver`, ADR-4979), and a sweep those left over.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub import redrepair
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls import frames
from agent_hub.pulls.redbranch import notices, rules, store, told

LOG = logging.getLogger("agent_hub.pulls")
SWEEP_SECONDS = 60.0
QUEUED = timedelta(seconds=10)
"""How long an announcement may follow the commit it announces before the sweep's find counts as missed."""
RETRIES = tuple(timedelta(seconds=seconds) for seconds in (1, 2, 4, 8, 16))
"""How long after each try a repository is taken again that another transaction held, itself or a branch of it."""
LOOKS = 2
"""How often a pass writes whether a repository is blocked and looks at it again after the commit."""


class Find(NamedTuple):
    """A verdict, or the end of one, the sweep found first: the repository, the head and when. `blocked`: not a verdict
    but whether the repository is blocked."""

    repo: UUID
    head: str | None
    at: datetime
    blocked: bool = False


class Judged(NamedTuple):
    """A branch with something new: what the judge said, the organization whose page shows it differently now, and the
    notices and causes written with it."""

    said: rules.Verdict | rules.Wait
    org: UUID | None
    written: Collection[notices.Key] = ()
    causes: Collection[UUID] = ()


@dataclass(frozen=True)
class Made:
    """What a pass committed so far: the organizations whose page shows something differently, the notices it wrote,
    and the causes it began, changed or ended."""

    orgs: set[UUID] = field(default_factory=set)
    notices: set[notices.Key] = field(default_factory=set)
    causes: set[UUID] = field(default_factory=set)


class Passes:
    """The passes of the hub process, with the time of the last sweep and what it found first."""

    def __init__(self) -> None:
        self.swept_at: datetime | None = None
        self.finds: dict[UUID, Find] = {}
        self.owed: set[UUID] = set()
        """The repositories announced to a pass, or found by it, of which it could not store whether they are blocked:
        the next pass takes them as announced."""
        self.due: set[tuple[datetime, UUID]] = set()
        """The times that came (`told.Told.due`) for passes that did not come to their end; no announcement."""
        self.busy: dict[UUID, tuple[int, datetime]] = {}
        """The repositories another transaction held, themselves or a branch of theirs, with the number and the time of
        the newest try asked for (`_retry`). The next pass takes them as announced: what the sweep found there is a find
        already."""

    def run(self, context: Any) -> int:
        """One pass (module docstring); the number of branches judged."""
        made = Made()
        if told.TOLD.lost():  # as after a start: a sweep now, which names nothing, nor does what was found before
            self.swept_at = None
            self.finds.clear()
        before, swept, now = self.swept_at, False, context.clock()
        try:
            found = self._pass(context, now, made)
            swept = self.swept_at != before
            return found
        except Exception:
            swept, self.swept_at = self.swept_at != before, before  # the next pass does the sweep again
            raise
        finally:
            if made.orgs:
                frames.send(sorted(made.orgs, key=str))
                redrepair.announce(made.causes)
            if made.orgs or swept:
                notices.deliver(context.pool, context.clock, made.notices)

    def _pass(self, context: Any, now: datetime, made: Made) -> int:
        """`run` from `now`, which adds to `made` what it commits as it does."""
        announced = told.TOLD.take()
        self._report(announced, now)
        announced |= self.owed | set(self.busy)
        # until `_block` read them: a read that fails before forgets none
        self.owed |= announced
        self.due |= told.TOLD.due(now)
        before = self.swept_at
        sweep = before is None or now - before >= timedelta(seconds=SWEEP_SECONDS)
        asked = None if sweep else sorted(announced | {repo for _at, repo in self.due})
        if sweep:
            self.swept_at = now
        if asked is not None and not asked:
            return 0
        # a branch no longer followed writes no notice
        with store.collecting() as causes, transaction(context.pool) as connection:
            ended = store.close_unlisted(connection, now, asked)
            held = store.unclosed(connection, asked)
        made.orgs.update(gone.org_id for gone in ended if gone.red)
        made.causes.update(causes)
        moved = {gone.repo_id for gone in ended}
        busy = {gone.repo_id for gone in held}
        since = before if sweep else None  # None: what this pass finds is no find of the sweep
        if since is not None:
            missed = [gone for gone in (*ended, *held) if gone.repo_id not in announced]
            self.finds |= {gone.id: Find(gone.repo_id, gone.head, now) for gone in missed}
        with transaction(context.pool) as connection:
            found = store.standings(connection, now, asked)
        for one in found:
            judged = self._judge(context, one, now, busy)
            if judged is None:
                continue
            made.notices.update(judged.written)
            made.causes.update(judged.causes)
            if judged.org is not None:
                made.orgs.add(judged.org)
                moved.add(one.repo_id)
            if since is None or one.repo_id in announced:
                continue
            due = [at for at, repo in self.due if repo == one.repo_id]
            if not store.by_time(one, judged.said, since, now, due):
                self.finds[one.id] = Find(one.repo_id, one.head, now)
        try:
            stored = self._block(context, asked, made.orgs, busy)
        finally:
            self._retry(busy, now)
        if since is not None:
            self.finds |= {repo: Find(repo, None, now, blocked=True) for repo in stored - moved - announced}
        return len(found)

    def _judge(self, context: Any, one: store.Standing, now: datetime, busy: set[UUID]) -> Judged | None:
        """Judge one branch and write what is new; None where nothing is, or where it failed. The repository of one
        another transaction holds joins `busy`."""
        try:
            said = rules.decide(one.facts, now)
            if isinstance(said, rules.Wait) and said.until is not None:
                told.TOLD.remind(one.repo_id, said.until, now)
            if not store.news(one, said):
                return None
            with (
                notices.collecting() as written,
                store.collecting() as causes,
                transaction(context.pool) as connection,
            ):
                if store.take(connection, one.id):
                    return Judged(said, store.step(connection, one.id, context.clock()), written, causes)
        except Exception:
            LOG.exception("pulls.red_branches branch=%s not judged", one.id)
            return None
        busy.add(one.repo_id)
        return Judged(said, None)

    def _retry(self, busy: set[UUID], now: datetime) -> None:
        """Keep the repositories another transaction held, themselves or a branch of theirs, and wake the job for
        each after the next of `RETRIES`; after the last one only the sweep and other events bring it."""
        kept = {}
        for repo in busy:
            tries, at = self.busy.get(repo, (0, now))
            if at <= now and tries < len(RETRIES):
                at, tries = now + RETRIES[tries], tries + 1
                told.TOLD.remind(repo, at, now)
            kept[repo] = (tries, at)
        self.busy = kept

    def _block(self, context: Any, repos: list[UUID] | None, changed: set[UUID], busy: set[UUID]) -> set[UUID]:
        """Store which of `repos`, or of all, are blocked; those whose stored value was another. One another transaction
        holds joins `busy`, and so does one that differs again after `LOOKS`."""
        found: set[UUID] = set()
        left: set[UUID] = set()  # held, or not written
        with transaction(context.pool) as connection:
            differ = store.unsettled(connection, repos)
        self.owed, self.due = set(differ), set()
        for _look in range(LOOKS):
            wrote = []
            for repo in differ:
                try:
                    with transaction(context.pool) as connection:
                        held = not store.hold(connection, repo)
                        org = None if held else store.block(connection, repo)
                except Exception:
                    LOG.exception("pulls.red_branches repo=%s not stored as blocked or free", repo)
                    left.add(repo)
                    continue
                if held:
                    left.add(repo)
                    busy.add(repo)
                    found.add(repo)
                elif org is not None:
                    changed.add(org)
                    wrote.append(repo)
            found |= set(wrote)
            self.owed = left | set(wrote)
            if not wrote:
                return found
            # after the commits: another hub whose verdict is not in such a value has read the one of before
            with transaction(context.pool) as connection:
                differ = store.unsettled(connection, wrote)
            self.owed = left | set(differ)
        busy |= set(differ)
        return found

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

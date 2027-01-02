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
announcement: it drops no find, and it explains only the verdict of a branch that waited for it. A pass between two
sweeps may judge a repository only because of such a time or of a lock (below): what it finds there counts in the same
way, since no later sweep finds it again.

A branch another transaction holds is not waited for, neither to end its red phase nor to judge it. That transaction may
end without a change and so without an announcement, so its repository is taken again after each of `RETRIES`, and then
with the sweep. This is no announcement of the repository: what a pass finds meanwhile on another branch of it counts
as any other find. Nor is the turn waited for in which the notices of a branch are written and ended (`notices._ORDER`):
the verdict of a branch without it is taken again the first time after the first of `SOON`, and a notice after each of
`SOON`, the last one repeated, until it got its turn.

A pass reads all its branches in the same few statements without a lock and judges them in the process. Only a branch
whose verdict differs from what is stored is judged again under its lock and written, in a transaction of its own. One
that fails is logged and the pass goes on; the next sweep judges it again.

At its end the pass stores which of these repositories are blocked (`store.block`), so a request only reads it: one
statement without a lock finds those whose stored value differs, and each is written in a transaction of its own. One
that fails is left to the next pass, and so is every announced one where a read of the pass fails; a sweep that failed
so is done again by that pass. A repository another transaction holds is not waited for, as a branch is not: it is taken
again after each of `RETRIES`. What the pass wrote it looks at once more after the commit, because another hub may have
committed a verdict beside it and read the value of before; whoever commits last sees both. A value corrected without an
event is a missed one as well and is logged in the same way, unless every branch that began or ceased to block the
repository since the last look explains itself (`Passes._unexplained`): another branch that is held explains nothing.

What a pass committed goes to the pages in any case, also where a later part of it fails. Whether a repository is
blocked goes there with its own commit (`frames.tell_org`), which brings the verdicts before it along: no later pass
finds that change again, so a process that stops right after the commit must not lose it. Behind that a pass that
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
from agent_hub.jobs import Job, next_pass
from agent_hub.pulls import frames
from agent_hub.pulls.redbranch import notices, rules, store, told

LOG = logging.getLogger("agent_hub.pulls")
SWEEP_SECONDS = 60.0
QUEUED = timedelta(seconds=10)
"""How long an announcement may follow the commit it announces before the sweep's find counts as missed."""
RETRIES = tuple(timedelta(seconds=seconds) for seconds in (1, 2, 4, 8, 16))
"""How long after each try a repository is taken again that another transaction held, itself or a branch of it."""
SOON = (0.25, 0.5, 1.0, 2.0, 4.0)
"""The seconds after which what lacked only the turn of its branch (`notices.TurnTaken`) is done again. Each is shorter
than `notices.OWN`, for which other hubs leave such a notice to this one."""
LOOKS = 2
"""How often a pass writes whether a repository is blocked and looks at it again after the commit."""
Busy = dict[UUID, set[UUID]]
"""The repositories another transaction holds, each with the branches of it that one does."""


class Find(NamedTuple):
    """A verdict, or the end of one, a pass found that no event announced: the repository, the head and when. `blocked`:
    not a verdict but whether the repository is blocked."""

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
    """What a pass committed so far: the organizations whose page shows something differently, those of them a commit
    that answered told of all of it (`told`), the notices it wrote, the causes it began, changed or ended, the branches
    whose state it changed, and the repositories whose wrong `blocked` no branch explains (`Passes._unexplained`)."""

    orgs: set[UUID] = field(default_factory=set)
    told: set[UUID] = field(default_factory=set)
    notices: set[notices.Key] = field(default_factory=set)
    causes: set[UUID] = field(default_factory=set)
    branches: set[UUID] = field(default_factory=set)
    figures: set[UUID] = field(default_factory=set)


class Passes:
    """The passes of the hub process, with the time of the last sweep and what no event announced."""

    def __init__(self) -> None:
        self.swept_at: datetime | None = None
        self.finds: dict[UUID, Find] = {}
        self.heard: set[UUID] = set()
        """The repositories announced to this pass, or to one before that did not come to its end."""
        self.owed: set[UUID] = set()
        """The repositories announced to a pass, or found by it, of which it could not store whether they are blocked:
        the next pass takes them, and that figure is no new find."""
        self.due: set[tuple[datetime, UUID]] = set()
        """The times that came (`told.Told.due`) for passes that did not come to their end; no announcement."""
        self.busy: dict[UUID, tuple[int, datetime]] = {}
        """The repositories another transaction held, themselves or a branch of theirs, with the number and the time of
        the newest try asked for (`_retry`). The next pass takes them."""
        self.held: set[UUID] = set()
        """The branches another transaction held: what a pass found there is a find already, and only there."""
        self.turns: set[UUID] = set()
        """The repositories with a branch whose verdict lacked only the turn of its notices in this pass."""
        self.blocking: dict[UUID, dict[UUID, bool]] = {}
        """The branches that blocked each repository when a pass looked last (`store.blockers`)."""
        self.back: set[notices.Key] = set()
        """The notices the last round stepped back from, or had to send when it failed; the next pass takes them."""
        self.backs = 0
        """How many rounds one after the other stepped back from a notice or failed."""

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
                frames.send(made.orgs - made.told)
                redrepair.announce(made.causes)
            if made.orgs or swept or self.back:
                self._deliver(context, made.notices)

    def _deliver(self, context: Any, written: Collection[notices.Key]) -> None:
        """Send the notices `written` by this pass and those left over; the next pass comes soon for one it stepped back
        from, because whoever had the turn of its branch announces nothing. It is asked for as the one next pass and not
        as a wake of its own: a pass an event brings meanwhile asks anew, and no second row of tries begins. A round
        that fails counts as one that stepped back from all of them: one it sent already is not open, so it is not sent
        again."""
        self.back = {*written, *self.back}
        try:
            self.back = notices.deliver(context.pool, context.clock, self.back)
        finally:
            if self.back:
                next_pass(told.JOB, SOON[min(self.backs, len(SOON) - 1)])
            self.backs = self.backs + 1 if self.back else 0

    def _pass(self, context: Any, now: datetime, made: Made) -> int:
        """`run` from `now`, which adds to `made` what it commits as it does."""
        announced = told.TOLD.take()
        self._report(announced, now)
        # until `_block` read them: a read that fails before forgets none
        self.heard |= announced
        self.owed |= self.heard
        expected = set(self.owed)
        self.due |= told.TOLD.due(now)
        before = self.swept_at
        sweep = before is None or now - before >= timedelta(seconds=SWEEP_SECONDS)
        asked = None if sweep else sorted(expected | set(self.busy) | {repo for _at, repo in self.due})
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
        made.branches.update(gone.id for gone in ended)
        busy: Busy = {}
        for gone in held:
            busy.setdefault(gone.repo_id, set()).add(gone.id)
        since = before  # None at the first sweep: what it finds, no event had to announce to this process
        if since is not None:
            missed = [gone for gone in (*ended, *held) if not self._known(gone.repo_id, gone.id)]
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
                made.branches.add(one.id)
            if since is None or self._known(one.repo_id, one.id):
                continue
            due = [at for at, repo in self.due if repo == one.repo_id]
            if not store.by_time(one, judged.said, since, now, due):
                self.finds[one.id] = Find(one.repo_id, one.head, now)
        try:
            self._block(context, asked, made, busy)
        finally:
            self._retry(busy, now)
            if since is not None:
                figures = made.figures - expected
                self.finds |= {repo: Find(repo, None, now, blocked=True) for repo in figures}
        return len(found)

    def _known(self, repo: UUID, branch: UUID) -> bool:
        """Whether what a pass finds on `branch` of `repo` is no find of its own: an event announced the repository, or
        another transaction held this very branch before."""
        return repo in self.heard or branch in self.held

    def _unexplained(
        self, differ: Collection[UUID], blocking: dict[UUID, dict[UUID, bool]], made: Made, busy: Busy
    ) -> set[UUID]:
        """Those of the repositories `differ`, whose stored `blocked` is wrong, where no branch says why, or one that
        began or ceased to block since the last look (`blocking` is this one) does not explain itself. One does that
        this pass changed, one that is a find of its own, and one another transaction holds or held at the pass before
        (`held`), which may have brought its verdict - but not one that blocks by its CI alone, or did at the last look:
        an event of the CI brings and ends that, and announces it."""
        found = set()
        for repo in differ:
            before, after = self.blocking.get(repo, {}), blocking.get(repo, {})
            by_ci = {branch for look in (before, after) for branch, alone in look.items() if alone}
            held = (self.held | busy.get(repo, set())) - by_ci
            turned = set(before) ^ set(after)
            if not turned or turned - made.branches - set(self.finds) - held:
                found.add(repo)
        return found

    def _judge(self, context: Any, one: store.Standing, now: datetime, busy: Busy) -> Judged | None:
        """Judge one branch and write what is new; None where nothing is, or where it failed. One another transaction
        holds joins `busy`, and so does one whose notice has to wait for its turn."""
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
        except notices.TurnTaken:  # rolled back whole: the verdict and its notice come together, soon
            self.turns.add(one.repo_id)
        except Exception:
            LOG.exception("pulls.red_branches branch=%s not judged", one.id)
            return None
        busy.setdefault(one.repo_id, set()).add(one.id)
        return Judged(said, None)

    def _retry(self, busy: Busy, now: datetime) -> None:
        """Keep the repositories another transaction held, themselves or a branch of theirs, and wake the job for
        each after the next of `RETRIES`; after the last one only the sweep and other events bring it. The first try is
        sooner where a verdict lacked only the turn of its notices."""
        kept = {}
        for repo in busy:
            tries, at = self.busy.get(repo, (0, now))
            if at <= now and tries < len(RETRIES):
                wait = timedelta(seconds=SOON[0]) if not tries and repo in self.turns else RETRIES[tries]
                at, tries = now + wait, tries + 1
                told.TOLD.remind(repo, at, now)
            kept[repo] = (tries, at)
        self.busy, self.held = kept, {branch for branches in busy.values() for branch in branches}
        self.turns = set()

    def _block(self, context: Any, repos: list[UUID] | None, made: Made, busy: Busy) -> None:
        """Store which of `repos`, or of all, are blocked; `made.figures` gets those whose stored value was another one
        without an explanation (`_unexplained`), but none another hub put right meanwhile. One another transaction holds
        joins `busy`, and so does one that differs again after `LOOKS`.

        A commit whose answer is lost may have held and sent its frame, or not. Its organization stays out of
        `made.told`, so the page hears of a verdict of this pass at least once, and twice where that commit held: a
        second frame only makes it read again, a missing one leaves it wrong. The next look cannot decide it: the value
        may also be right because a verdict beside this pass brought it back, and then no frame went out."""
        left: set[UUID] = set()  # held, or not written
        with transaction(context.pool) as connection:
            differ = store.unsettled(connection, repos)
            blocking = store.blockers(connection, repos)
        self.heard, self.owed, self.due = set(), set(differ), set()
        made.figures.update(self._unexplained(differ, blocking, made, busy))
        others = {} if repos is None else {repo: one for repo, one in self.blocking.items() if repo not in repos}
        self.blocking = others | blocking
        for look in range(LOOKS):
            wrote = []
            for repo in differ:
                try:
                    with transaction(context.pool) as connection:
                        held = not store.hold(connection, repo)
                        org = None if held else store.block(connection, repo)
                        if org is not None:
                            frames.tell_org(connection, org)
                except Exception:
                    LOG.exception("pulls.red_branches repo=%s not stored as blocked or free", repo)
                    left.add(repo)
                    continue
                if held:
                    left.add(repo)
                    busy.setdefault(repo, set())
                elif org is not None:
                    made.orgs.add(org)
                    made.told.add(org)
                    wrote.append(repo)
                elif look == 0:
                    made.figures.discard(repo)
            self.owed = left | set(wrote)
            if not wrote:
                return
            # after the commits: another hub whose verdict is not in such a value has read the one of before
            with transaction(context.pool) as connection:
                differ = store.unsettled(connection, wrote)
            self.owed = left | set(differ)
        for repo in differ:
            busy.setdefault(repo, set())

    def _report(self, announced: set[UUID], now: datetime) -> None:
        """Log what a pass found and no event announced since; an announcement in time clears its repository."""
        for branch, find in list(self.finds.items()):
            if now - find.at > QUEUED and find.blocked:
                LOG.warning(
                    "pulls.red_branches repo=%s stored as blocked or free by the timer, no event announced it",
                    find.repo,
                )
            elif now - find.at > QUEUED:
                LOG.warning(
                    "pulls.red_branches repo=%s branch=%s head=%s judged by the timer, no event announced it",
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

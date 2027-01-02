"""The reader of the covered repositories (ADR-4518): the only part that asks GitHub for them.

The job `pulls.covered_read` runs every `PASS_SECONDS` (`run_job`) with a read client of its own
(`agent_hub.github_access.covered_client_for`). A pass

1. reconciles the repositories that are due: the pages of open pull requests, compared with the stored ones. A stored
   one that differs, or that GitHub no longer lists, is due for a full read; one the hub does not hold is read in full
   before the reconciliation counts as complete (`Waiting`), so no count of a repository lacks a pull request. The row
   says so meanwhile (`store.write_incomplete`): its count is not current, also when a list of before made it so and
   also after a restart, and it is current again only with a complete reconciliation (`repos.COUNTABLE`);
2. reads the pull requests that are due in full (`agent_hub.pulls.covered.store`). An answer that is older than what a
   delivery stored meanwhile writes nothing (`store.write_read`, `store.write_gone`).

Of a repository without an owner webhook the hub keeps only the pull requests the platform created (ADR-4675): its turn
asks for no list and makes those due (`recheck`), in the same lanes, bounds and budget. No event says there that a
closed one is open again: at its end a pass asks for at most `created.REOPENED_MAX` of those closed within
`created.REOPENED_WINDOW` (`_read_ended`), each at the pace of the lane `QUIET` and only on an installation with at
least `FLOOR` points left (`Budget.spare`), so it takes nothing from any other read. A failed one moves
`asked_at` alone, which is written before GitHub is asked; one that is open again by the time GitHub would be asked is
left to the read that is due for it (`store.claim_ended`).

**A read belongs to one repository.** GitHub gives the name of a renamed or deleted repository to another one, and the
job `pulls.covered_repos` or a reconciliation writes the new ID of the name while reads of the one before are on their
way. Every read keeps GitHub's ID the row had when it was claimed and writes nothing where the row keeps another one
by then (`store.Claim.github_id`); a reconciliation that still waits for pull requests of the repository before is
dropped at the start of the next pass (`Waiting.github_id`) and never completes the one that has the name now. Each
of these writes takes the repository's row before the rows of its pull requests (`store.hold`).

**A failure** stays where it happened. One of a repository's list is recorded there, and the pass goes on with the next
repository (`_guarded`). One of a single pull request leaves its repository current: the pull request keeps its stored
state, or gets what the list says of it, marked as not current (`_read`, `store.write_unread`); one the hub holds as
ended that GitHub lists as open again gets the list's state as well, unless a delivery ended it after the list was
asked for (`Waiting.mark`): then the delivery's state stays and the repository is compared anew with the next pass.

**The lanes** (`lane`), the time from one reconciliation of a repository to the next. Webhook deliveries bring every
change at once; the reconciliation finds what they missed.

- `FAST` 60 s: a pull request changed within the last hour, on an installation without a core repository that has at
  least `FLOOR` GraphQL points left;
- `STEADY` 300 s: every other repository with open pull requests;
- `QUIET` 1,800 s: no open pull request, or refused by GitHub.

**The budget** (`Budget`). GitHub counts per installation. On an installation that reads a core repository this reader
stops below `FLOOR` remaining GraphQL points, far above the 1,000 at which the core reader slows down and the 200
at which it stops (`agent_hub.pulls.github_app`), so the core reader is never held by it. On every installation it stops
while the rate guard holds. An installation that waits holds no other. A pass ends after `PASS_LIMIT_SECONDS`; what is
left stays due. A repository that waits for its first complete reconciliation is marked as held by the budget
(`store.write_paused`), so the page can name why it is not counted yet (`repos.pending`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.pulls import shown
from agent_hub.pulls.covered import created, store
from agent_hub.pulls.covered import repos as covered
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, RateGuard
from agent_hub.pulls.graphql import (
    GUARD_FILE,
    PULL_QUERY,
    AnswerInvalid,
    Check,
    Comment,
    Listed,
    Page,
    Pull,
    parse_page,
    parse_pull,
    pull_of,
    reconcile_query,
    repository_error,
    variables,
)
from agent_hub.pulls.reader import classes_on

LOG = logging.getLogger("agent_hub.pulls")
PASS_SECONDS = 5.0
PASS_LIMIT_SECONDS = 20.0
RECONCILE_MAX = 20
"""Repositories a pass reconciles at most."""
DUE_MAX = 30
"""Known pull requests a pass reads at most."""
NEW_MAX = 30
"""Pull requests the hub does not hold yet a pass reads at most."""
FAST, STEADY, QUIET = 60, 300, 1800
ACTIVE = timedelta(hours=1)
FLOOR = 2000
"""The remaining GraphQL points of an installation below which this reader stops beside core repositories, and below
which it leaves the fast lane on any other one."""
HOLDING = frozenset({"throttled", "rate_limited"})


def lane(newest: datetime | None, *, fast: bool, now: datetime) -> int:
    """The seconds to the next reconciliation (module docstring); `newest` is the last change of an open pull request,
    None without an open one, and `fast` whether the installation has the points for the fast lane (`Budget.fast`)."""
    if newest is None:
        return QUIET
    return FAST if fast and now - newest < ACTIVE else STEADY


def held(error: GitHubAppError) -> bool:
    """Whether the budget refused the request: nothing is wrong with the repository. A further installation says so in
    its message (`dfx_app.reader_app`)."""
    if error.code in HOLDING:
        return True
    return error.code == "unavailable" and str(error.message or "") in {f"dfx_app {code}" for code in HOLDING}


@dataclass(frozen=True)
class Budget:
    """Which installations this pass may ask."""

    app: GitHubApp
    core: tuple[RateGuard, ...]
    """The guards of the installations that read a core repository."""

    @classmethod
    def of(cls, app: GitHubApp, listed: Iterable[str]) -> Budget:
        guards = {id(guard): guard for guard in (app.guard_on(name) for name in listed)}
        return cls(app, tuple(guards.values()))

    def serves_core(self, repo: str) -> bool:
        guard = self.app.guard_on(repo)
        return any(guard is found for found in self.core)

    def _low(self, repo: str, now: datetime) -> bool:
        at = now.timestamp()
        return self.app.guard_on(repo).reading("graphql", at).below(FLOOR, at)

    def admits(self, repo: str, now: datetime) -> bool:
        if not self.app.guard_on(repo).admits(now.timestamp()):
            return False
        return not (self.serves_core(repo) and self._low(repo, now))

    def fast(self, repo: str, now: datetime) -> bool:
        return not self.serves_core(repo) and not self._low(repo, now)

    def spare(self, repo: str, now: datetime) -> bool:
        """Whether the installation has points for a read nothing asked for."""
        return self.admits(repo, now) and not self._low(repo, now)


class Refused(Exception):
    """GitHub does not show the repository; its argument is the read error (`graphql.repository_error`)."""

    claimed: bool = False
    """Whether the refused read had a claim (`Reader._read`): then `github_id` is the ID of the repository it asked."""
    github_id: int | None = None
    """GitHub's ID the repository's row kept when the refused read was claimed (`store.Claim.github_id`)."""


class Unread(Exception):
    """The read of one pull request failed, and the pull request is stored as not current."""


@dataclass
class Waiting:
    """A reconciliation whose pages were answered and that still lacks these pull requests."""

    started: datetime
    interval: int
    numbers: set[int]
    nodes: dict[int, Any] = field(default_factory=dict)
    """What GitHub's list answered of each of them, for one whose own read fails (`from_list`)."""
    mark: int | None = None
    """The turn drawn before the list was asked for (`store.turn`): a row a delivery wrote after it is newer than
    `nodes`, whenever its read is claimed (`store.write_unread`)."""
    again: bool = False
    """Whether a delivery was newer than this list (`store.Unread.OVERTAKEN`): the repository is then due at once when
    the reconciliation is complete, so a fresh list says what holds (`store.write_again`)."""
    github_id: int | None = None
    """GitHub's ID of the repository this list was of, as its answer named it. Where the row keeps another one at the
    start of a pass, another repository took the name since: the reconciliation is dropped with what it waits for
    (`Reader.run`), and it never completes the one that has the name now (`store.write_reconciled`)."""


def from_list(node: Any) -> Pull | None:
    """The pull request as GitHub's list names it, without its comments and checks; None when a field of it is none the
    hub keeps. The fields only a full read asks for are not stored for a covered repository (`store.write_unread`)."""
    unasked: dict[str, Any] = {
        "baseRefOid": node["headRefOid"],
        "changedFiles": 0,
        "mergedBy": None,
        "mergedAt": None,
        "closedAt": None,
    }
    try:
        return parse_pull({**node, **unasked}, comments=False, contexts=False)
    except AnswerInvalid:
        return None


def failure_of(error: Exception) -> str | None:
    """The code of a failed read (`agent_hub.pulls.store.FAILURES`); None for a hold of the budget (`held`), which
    leaves everything due as it was. An error nobody expected is kept as an invalid answer; the log names its type."""
    if isinstance(error, GitHubAppError):
        return None if held(error) else error.code
    return "invalid_answer"


def differs(stored: store.Open, listed: Listed) -> bool:
    """Whether the stored pull request is not what GitHub lists. A merge state GitHub is still working out says
    nothing."""
    merge = store.MERGE_STATES.get(listed.mergeable)
    return (
        not stored.read
        or stored.updated_at != listed.updated_at
        or stored.head_sha != listed.head_sha
        or stored.comments != listed.comments
        or stored.rollup != store.rollup_of(listed.rollup)
        or (merge is not None and (merge != stored.mergeable or not stored.mergeable_current))
    )


@dataclass
class Reader:
    """The reader of one hub process."""

    app: GitHubApp
    scope: github_access.Scope
    waiting: dict[UUID, Waiting] = field(default_factory=dict)
    monotonic: Any = time.monotonic
    held: frozenset[UUID] = frozenset()
    """The repositories the budget held in the pass before."""
    outside_due: bool = True
    """Whether a pass changed which repositories are outside the figures since that was stored (`_keep_outside`)."""
    invalid_asked: set[UUID] = field(default_factory=set)
    """The repositories whose pull requests with an `invalid` review this process asked for again (`_ask_invalid`)."""
    claims: dict[tuple[UUID, int], store.Claim] = field(default_factory=dict)
    """The claim of each full read that runs, by repository and number (`read_pull`): a read that fails compares what
    it stores with it (`_read`, `store.write_unread`). Gone with the read's end."""

    async def run(self, context: Any) -> int:
        """One pass (module docstring); how many requests of it GitHub answered in full."""
        ends = self.monotonic() + PASS_LIMIT_SECONDS
        self.scope.refresh_installed()  # GitHub's word on the installations, outside every transaction (ADR-1778)
        with transaction(context.pool) as connection:
            repos = store.readable(connection, self.scope.org_id)
            listed = [str(row[0]) for row in connection.execute(covered.LISTED, (self.scope.org_id,)).fetchall()]
        budget = Budget.of(self.app, listed)
        core = frozenset(listed)
        repos = [repo for repo in repos if repo.full_name not in core and self.scope.reaches(repo.full_name)]
        by_id = {repo.id: repo for repo in repos}
        listing = {repo.id for repo in repos if not repo.only_created}
        # a reconciliation of the repository that had the name before waits for nothing any more: the row is due
        # again by the writer of the new ID, and this pass compares the repository that has the name now
        self.waiting = {
            repo: found
            for repo, found in self.waiting.items()
            if repo in listing and store.same(by_id[repo].github_id, found.github_id)
        }
        done = 0

        def goes(repo: store.Repo) -> bool:
            return self.monotonic() < ends and budget.admits(repo.full_name, context.clock())

        now = context.clock()
        wanted = [repo for repo in repos if repo.id in self.waiting or (repo.due_at is not None and repo.due_at <= now)]
        held_back = {repo.id for repo in wanted if not budget.admits(repo.full_name, now)}
        with transaction(context.pool) as connection:
            store.write_paused(connection, self.scope.org_id, held_back)
        if held_back != self.held:
            self.held, self.outside_due = frozenset(held_back), True
        ready = [repo for repo in wanted if repo.id not in self.waiting and repo.id not in held_back]
        for repo in ready[:RECONCILE_MAX]:
            if goes(repo):
                if repo.only_created:
                    self.recheck(context, repo, budget)
                else:
                    done += await self._guarded(context, repo, self.reconcile(context, repo, budget))
        self._ask_invalid(context, by_id)
        done += await self._read_due(context, by_id, goes)
        done += await self._read_new(context, by_id, goes)
        if self.monotonic() < ends:
            done += await self._read_ended(context, core, budget)
        self._keep_outside(context)
        return done

    def _ask_invalid(self, context: Any, repos: Collection[UUID]) -> None:
        """Ask once per process again for the open pull requests whose stored review is `invalid`, of each repository
        with the first pass that reads it. Nothing of a quiet pull request changes on GitHub, so its row would keep what
        an earlier hub, or other switches, made of its comments for good. Once per process and not by a migration: the
        hub that runs until the new one takes over would use up that one mark and store `invalid` again. Every other
        pass runs no statement for it."""
        new = set(repos) - self.invalid_asked
        if not new:
            return
        with transaction(context.pool) as connection:
            store.mark_invalid(connection, new, context.clock())
        self.invalid_asked |= new

    def _keep_outside(self, context: Any) -> None:
        """Store which repositories are outside the figures (`shown.keep_outside`) when this pass changed that of one:
        it read one completely for the first time, GitHub refused one or a read failed, a list was answered again, or
        the budget holds other ones than before. The job `pulls.covered_repos` stores the same row only every 60 s, so
        without this an answer would name a repository pending that the same answer counts. The first pass of a process
        stores it in any case, and a pass that changed nothing runs no statement for it."""
        if not self.outside_due:
            return
        with transaction(context.pool) as connection:
            shown.keep_outside(connection, UUID(str(self.scope.org_id)))
        self.outside_due = False

    async def _read_ended(self, context: Any, core: Collection[str], budget: Budget) -> int:
        """Ask GitHub whether a pull request that was closed lately is open again (module docstring)."""
        now = context.clock()
        with transaction(context.pool) as connection:
            repos = {
                repo.id: repo
                for repo in created.quiet_repositories(connection, self.scope.org_id, now)
                if repo.full_name not in core
                and self.scope.reaches(repo.full_name)
                and budget.spare(repo.full_name, now)
            }
            asked = created.reopened(connection, self.scope.org_id, repos, now) if repos else []
        done = 0
        for ident, number in asked:
            repo = repos[ident]
            with transaction(context.pool) as connection:
                # the turn of the row as it is now: an answer a delivery overtakes meanwhile is not written (`Claim`)
                claim = store.claim_ended(connection, repo, number, now)
            if claim is None:
                continue  # open again since it was chosen: the read that is due for it brings it, untouched here
            try:
                pull = await self._pull(repo, number)
            except Exception as error:
                LOG.info("pulls.covered repo=%s closed pull=%d not read: %s", repo.id, number, type(error).__name__)
                continue
            done += 1
            if pull is None:
                continue
            with transaction(context.pool) as connection:
                at, classes = context.clock(), classes_on(context)
                if store.write_read(connection, repo, pull, asked=now, claim=claim, now=at, classes=classes):
                    created.revive(connection, repo, context.clock())
        return done

    async def _read_due(self, context: Any, repos: dict[UUID, store.Repo], goes: Any) -> int:
        allowed = [repo.id for repo in repos.values() if goes(repo)]
        with transaction(context.pool) as connection:
            due = store.due(connection, self.scope.org_id, allowed, context.clock(), DUE_MAX)
        return await self._read_all(context, [(repos[repo], number) for repo, number in due], goes)

    async def _read_new(self, context: Any, repos: dict[UUID, store.Repo], goes: Any) -> int:
        """Read the first `NEW_MAX` pull requests the reconciliations lack, of the repositories the budget admits now:
        what waits on a held installation takes no place of the batch, so it holds no other installation."""
        admitted = [(repos[repo], found) for repo, found in self.waiting.items() if goes(repos[repo])]
        new = [(repo, number) for repo, found in admitted for number in sorted(found.numbers)]
        return await self._read_all(context, new[:NEW_MAX], goes)

    async def _read_all(self, context: Any, pulls: Collection[tuple[store.Repo, int]], goes: Any) -> int:
        done = 0
        for repo, number in pulls:
            if goes(repo):
                done += await self._guarded(context, repo, self._read(context, repo, number))
        return done

    async def _guarded(self, context: Any, repo: store.Repo, work: Any) -> int:
        """Run one read; 1 when it ran to its end. A hold of the budget leaves everything due as it was; any other
        failure, also one nobody expected, is recorded on the repository, which then has no current count."""
        try:
            await work
            return 1
        except Unread:
            return 0
        except Refused as refusal:
            self.outside_due = True
            self.waiting.pop(repo.id, None)
            # the refusal is one of the repository GitHub was asked for: where the row keeps another ID by now,
            # another repository took the name while GitHub answered, and that one is not refused
            asked_id = refusal.github_id if refusal.claimed else repo.github_id
            with transaction(context.pool) as connection:
                store.write_refused(connection, repo, str(refusal), context.clock(), github_id=asked_id)
            created.wake()  # an end a device reported counts from now on
            return 0
        except Exception as error:
            code, kind = failure_of(error), type(error).__name__
        if code is None:
            return 0
        LOG.warning("pulls.covered repo=%s failed: %s (%s)", repo.id, code, kind)
        self.outside_due = True
        self.waiting.pop(repo.id, None)
        with transaction(context.pool) as connection:
            store.write_failed(connection, repo, code, context.clock())
        return 0

    async def _read(self, context: Any, repo: store.Repo, number: int) -> None:
        """`read_pull`, whose failure stays with the pull request (`Unread`; module docstring). It is one of the
        repository only when GitHub refuses the repository, or when the hub can store nothing of the pull request, so
        the count would lack it."""
        asked = context.clock()
        try:
            await self.read_pull(context, repo, number)
            return
        except Refused as refusal:
            # `read_pull` asks GitHub only after it kept its claim, so the read GitHub refused always has one
            refused = self.claims.pop((repo.id, number))
            refusal.claimed, refusal.github_id = True, refused.github_id
            raise
        except Exception as error:
            claim = self.claims.pop((repo.id, number), None)
            code, kind = failure_of(error), type(error).__name__
            if code is None:
                raise
            waiting = self.waiting.get(repo.id)
            if waiting is not None and claim is not None and not store.same(waiting.github_id, claim.github_id):
                # the list that named the pull request was of the repository that had the name before the claim: its
                # node and its mark say nothing of the one the read asked, so nothing of them is stored here; the
                # next pass drops that reconciliation and asks for the list of the repository that has the name
                LOG.warning("pulls.covered repo=%s pull=%d failed: %s (%s)", repo.id, number, code, kind)
                raise Unread from None
            node = None if waiting is None else waiting.nodes.get(number)
            listed = None if node is None else from_list(node)
            mark = None if waiting is None else waiting.mark
            with transaction(context.pool) as connection:
                at = context.clock()
                kept = store.write_unread(connection, repo, number, listed, asked=asked, now=at, claim=claim, mark=mark)
                if kept is store.Unread.ABSENT:
                    raise
                if waiting is not None and kept is store.Unread.OVERTAKEN:
                    waiting.again = True  # the list was the older word
                if kept is not store.Unread.OTHER:  # else the row is another repository's now: nothing is stored
                    self._written(connection, repo, number)
        LOG.warning("pulls.covered repo=%s pull=%d failed: %s (%s)", repo.id, number, code, kind)
        raise Unread

    def recheck(self, context: Any, repo: store.Repo, budget: Budget) -> None:
        """The turn of a repository without an owner webhook: nothing asks GitHub for its list, and the pull requests
        the platform created in it are due for a full read each (`_read_due`, within its bounds)."""
        started = context.clock()
        with transaction(context.pool) as connection:
            store.hold(connection, repo)  # the repository's row before those of its pull requests (`store`)
            newest = created.mark(connection, repo, started)
            fast = budget.fast(repo.full_name, started)
            interval = lane(newest, fast=fast, now=started) if repo.state == covered.COVERED else QUIET
            created.write_rechecked(connection, repo, started, interval)

    async def reconcile(self, context: Any, repo: store.Repo, budget: Budget) -> None:
        """Compare every open pull request GitHub lists with the stored ones (module docstring)."""
        started = context.clock()
        with transaction(context.pool) as connection:
            mark = store.turn(connection)  # before GitHub is asked: what a delivery writes from here on is above it
            stored = store.open_pulls(connection, repo)
        page, answered = await self._page(repo, None)
        facts, nodes = page, dict(answered)
        listed = {pull.number: pull for pull in page.pulls}
        while page.cursor is not None:
            page, answered = await self._page(repo, page.cursor)
            nodes |= answered
            listed |= {pull.number: pull for pull in page.pulls}
        new = {number for number in listed if number not in stored}
        changed = {number for number, pull in stored.items() if number not in listed or differs(pull, listed[number])}
        newest = max((pull.updated_at for pull in listed.values()), default=None)
        interval = lane(newest, fast=budget.fast(repo.full_name, started), now=started)
        with transaction(context.pool) as connection:
            other = store.write_listed(
                connection,
                repo,
                github_id=facts.github_id,
                private=facts.private,
                default_branch=facts.default_branch,
                now=context.clock(),
            )
            if other is None:
                return  # the row is another writer's now: nothing of this answer is stored, and it stays due
            if other or (facts.github_id is not None and repo.github_id not in (None, facts.github_id)):
                # another repository took the name, as this write or the job `pulls.covered_repos` found since the
                # pass read the row: what was stored was of the one before and is ended, so every listed pull request
                # is one the hub lacks, also one with the number of an open one of before
                new, changed = set(listed), set()
            store.mark(connection, repo, changed, started)
            if new:
                store.write_incomplete(connection, repo, started)
            else:
                store.write_reconciled(connection, repo, started, interval)
        self.outside_due = True  # the answered list ends a refusal or a failure, and may be the first complete one
        if new:
            listed_new = {number: nodes[number] for number in new}
            self.waiting[repo.id] = Waiting(started, interval, new, listed_new, mark, github_id=facts.github_id)

    async def _page(self, repo: store.Repo, cursor: str | None) -> tuple[Page, dict[int, Any]]:
        """One page of the repository's open pull requests, the first one with the facts of the repository, and what
        GitHub answered of each pull request by its number."""
        first = cursor is None
        answer = await self.app.graphql(
            reconcile_query(0),
            variables(*_named(repo), cursor=cursor, first=first, guard=False, guardPath=f"HEAD:{GUARD_FILE}"),
        )
        error = repository_error(answer)
        if error is not None:
            raise Refused(error)
        page = parse_page(answer, first=first, guard=False, branches=())
        return page, {node["number"]: node for node in answer.data["repository"]["pullRequests"]["nodes"]}

    async def read_pull(self, context: Any, repo: store.Repo, number: int) -> None:
        """Read one pull request in full and store it."""
        asked = context.clock()
        with transaction(context.pool) as connection:
            claim = store.claim(connection, repo, number, asked)
        self.claims[repo.id, number] = claim  # for a read that fails from here on (`_read`)
        pull = await self._pull(repo, number)
        with transaction(context.pool) as connection:
            if pull is None:
                own = store.write_gone(connection, repo, number, claim=claim, now=context.clock())
            else:
                at, classes = context.clock(), classes_on(context)
                own = store.write_read(connection, repo, pull, asked=asked, claim=claim, now=at, classes=classes)
            if own:  # else another repository took the name since the claim: the answer says nothing of this one
                if repo.only_created:
                    created.write_answered(connection, repo, context.clock())
                self._written(connection, repo, number)
        self.claims.pop((repo.id, number), None)

    def _written(self, connection: Any, repo: store.Repo, number: int) -> None:
        """A pull request a reconciliation lacked is stored; with the last one the reconciliation is complete, unless
        the row keeps another GitHub ID than its list was of (`Waiting.github_id`): the repository that has the name
        now is not read by a list of the one before. The caller's write holds the repository's row."""
        found = self.waiting.get(repo.id)
        if found is None:
            return
        found.numbers.discard(number)
        if not found.numbers:
            complete = store.write_reconciled(
                connection, repo, found.started, found.interval, github_id=found.github_id
            )
            if complete and found.again:
                store.write_again(connection, repo, found.started)
            self.outside_due = True
            del self.waiting[repo.id]

    async def _pull(self, repo: store.Repo, number: int) -> Pull | None:
        """The whole pull request over every page of its comments and checks; None for one GitHub does not have."""
        pull: Pull | None = None
        comments: list[Comment] = []
        checks: list[Check] = []
        cursors: dict[str, str | None] = {"comments": None, "contexts": None}
        wanted = {"comments": True, "contexts": True}
        while wanted["comments"] or wanted["contexts"]:
            answer = await self.app.graphql(
                PULL_QUERY,
                variables(
                    *_named(repo),
                    number=number,
                    comments=cursors["comments"],
                    contexts=cursors["contexts"],
                    withComments=wanted["comments"],
                    withContexts=wanted["contexts"],
                ),
            )
            error = repository_error(answer)
            if error is not None:
                raise Refused(error)
            node = pull_of(answer)
            if node is None:
                return None
            page = parse_pull(node, comments=wanted["comments"], contexts=wanted["contexts"])
            pull = pull or page
            comments.extend(page.comments)
            checks.extend(page.checks)
            cursors = {"comments": page.comments_cursor, "contexts": page.checks_cursor}
            wanted = {name: cursor is not None for name, cursor in cursors.items()}
        assert pull is not None
        return replace(pull, comments=tuple(comments), checks=tuple(checks), comments_cursor=None, checks_cursor=None)


def _named(repo: store.Repo) -> tuple[str, str]:
    owner, _, name = repo.full_name.partition("/")
    return owner, name


@dataclass
class _State:
    """The reader and the event loop of this hub process (the client's token and lock belong to one loop)."""

    reader: Reader | None = None
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)


STATE = _State()


def reader_of(context: Any) -> Reader | None:
    """The reader of this process, made with the first client there is: none without an installation, or while the one
    App's key has not arrived."""
    if STATE.reader is None:
        app, scope = github_access.covered_client_for(context.config), github_access.scope_of(context)
        if app is not None and scope is not None:
            STATE.reader = Reader(app, scope)
    return STATE.reader


def run_job(context: Any) -> int:
    """The job `pulls.covered_read`: one pass."""
    reader = reader_of(context)
    return 0 if reader is None else STATE.loop.run_until_complete(reader.run(context))

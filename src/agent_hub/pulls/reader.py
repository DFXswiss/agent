"""The hub's pull reader (ADR-1137 sections 2, 3 and 5): the job `pulls.read`.

The job runs one pass every second in a worker thread of the hub's job runner. The reader keeps its own event loop,
so every call of the one App client (`github_app.GitHubApp`, its token and its rate guard) runs on that loop, one
pass at a time. A pass:

1. writes the reader's state on every listed repository (`not_configured` without the App variables; `throttled`
   with `reader_reset_at` while the guard holds the reader or the repository's own installation (`GitHubApp.guard_on`,
   ADR-2842); `ok` with `reconcile_seconds`, 60 or 300), and builds the
   facts of auto-merge of the pull requests that changed since their build, at most `hubfacts.URGENT_PER_PASS`, a live
   merge request's and one that may be finished first (`hubfacts.build_due` with `urgent`; incident of 2026-12-22:
   behind the reconciliation and the queued reads of a pass, the builds came about twice a minute for 360 open pull
   requests; incident of 2026-12-24: the rebuilds of finished pull requests whose facts merely aged came before every
   other change);
2. while not throttled, reconciles every repository whose time has come: the repositories of a period are spread
   evenly over it (the first one at once), and after a throttled time every repository is due at once and read
   before any queued read (ADR-1137 section 3, "after the reset the reconciliation runs first"). A reconciliation
   reads every page of the repository's open pull requests and, on its first page, the repository's facts, its
   listed branches, the default branch's tip compared with the tip the hub kept and the heads the merge owner's proofs
   rest on (ADR-695, addendum of 2026-12-30: `heads.wanted` before it asks, `heads.answered` with the answer; what the
   page leaves unanswered, the kept tip first, GitHub's REST compare in the same read, at most `heads.REST_MAX`; every
   pass first sets the sign of `heads.expire` on a repository whose newest kept read is too old) and (every 10
   minutes) `.github/pr-guard.json` of its default branch, whose `one_review_authors` it writes to
   `hub.core_repo.one_review_authors` (an empty list for a missing file or key; kept as a fact of the repository, no
   derived field reads it, ADR-1153); it puts every pull request
   whose state fields differ from the stored ones (a stored row still waiting for the merge state counts as
   differing once GitHub lists an answer), whose stored `counted` the repository's counting base (its listed
   branches and the default branch just read) no longer gives, or whose stored class or `merge_ready` its stored
   facts no longer give (a row written under an older rule heals at the next reconciliation, whether the reads queued
   before were lost with a restart or failed), whose current head has a valid Review 2 row whose model was never read
   (`store.Stored.unmodelled`, once per pull request after migration `20261221172108_core_review_model`), whose runs
   were counted under another Review 2 model than the policy names for its base now (`store.Stored.review2_model`),
   whose red CI rests on runs superseded by one that GitHub's last answer did not list (`Reader._judged`),
   and every one the hub holds open that GitHub no longer lists, into the dirty queue (`queue.QUEUE`, reason
   `reconcile`);
3. reads the repositories again (a reconciliation may have written a default branch) and then what the dirty queue
   holds due: a pull request in full (all pages of its comments and checks), written by
   `store.write_pull`; a repository or a branch by a reconciliation of the repository. GitHub's merge state
   `UNKNOWN` is read again after 2, 4, 8, 16 and 30 seconds and then every 30 seconds (reason `mergeable`);
   After it the pass carries the reviews over to heads that only took the base branch in
   (`agent_hub.pulls.review_carry.judge_due`, ADR-2930), before the builds that read the reviews. Then the pass reads
   the lists of test runs and response times whose blob ID a reconciliation named as another one than the hub holds
   (`agent_hub.pulls.lists`, ADR-2784): one query per repository for all of them, at most every `LISTS_SECONDS`, also
   across a restart. A failure of that read is logged alone; the next reconciliation names the files again, and until
   they are read the stored rows stay and `hub.core_list` says that a newer file waits;
4. builds the facts of auto-merge of the due pull requests (`agent_hub.automerge.hubfacts.build_due`, ADR-1316 P5:
   after the reader wrote a pull request again, its head moved, or the build aged; up to `hubfacts.PER_PASS`, the
   changes first, `hubfacts.CONCURRENT` at once; the ones a merge waits for are built by the job `pulls.ready` beside
   the pass, at once by their event, `agent_hub.pulls.ready`), then the carry-over
   of reviews of the tasks in the working mode `coordinator` (`agent_hub.coordinator.carry.judge_due`, ADR-1468) and
   the scope of their later Review 1 (`agent_hub.coordinator.scope.judge_due`, ADR-1476), both only while the review
   comments decide;
5. sends the frame `pulls` (`{org_id}`, `frames.send`) to the readers of every organization whose stored answer
   changed.

The CI of a head and the class, `counted`, `merge_ready`, `release` and `on_head` come from `agent_hub.pulls.derive`,
shared with the webhook routing; the reader adds what only it reads: the workflow name of each check run (its check
suite's workflow run).

A reconciliation that completed is marked on the repository (`hub.core_repo.reconciled_at`, ADR-1490): its start time,
written once every page was answered and every pull request it queued was read and written (`Reconciling`); with
nothing queued at once, else after the last of those reads, also in a later pass. `read_at`, written with the facts
after the first page, is no such mark. A hold, a failed read of one of them, a repository error or a newer
reconciliation of the repository drops the waiting mark, so a pass ended by a hold or a failure never sets it.

A repository GitHub does not let the App read keeps its read error (`not_installed`, `forbidden`). A refusal of the
rate guard (`throttled`) or of GitHub (`rate_limited`) ends the pass and keeps what it was reading in the queue; any
other failure of a read is logged with its code only and left to the next reconciliation (within 60 seconds). Every
read GitHub refused or that did not reach it - `rate_limited` too, never the guard's own `throttled` - is recorded on
the repository with GitHub's code, status and message and the guard's budget (`store.set_read_failure`, ADR-1316 P5),
until a reconciliation of the repository succeeds; auto-merge names it as the reason it has no facts
(`agent_hub.automerge.reads`).

**The reconciliation in a job of its own** (ADR-4716): the running hub leaves step 2 to the job `pulls.reconcile`
(`agent_hub.pulls.reconciler`), which runs it in the mirror process or in a lane of the hub, so no build and no queued
read of this pass delays it (`set_apart`, `Reader.reconciles` false). The two readers then share the database and the
rate budget and nothing else, and no read of one is repeated by the other (`Reader.beside`, `Reader._answered`): a
queued pull request the other one read after the reason arose is done, and only the one that read it last asks again
for a merge state GitHub still computes. A page a repository's own event asked for (reason `issues`, `push`) stays here.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.features import FINDING_CLASSES, RECORDS_DECIDE
from agent_hub.pulls import core_repos, derive, etag_figures, frames, lists, metrics, rules, store, told
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, RateGuard, named
from agent_hub.pulls.graphql import (
    GUARD_FILE,
    PULL_QUERY,
    AnswerInvalid,
    Chain,
    Check,
    Comment,
    Listed,
    Page,
    Pull,
    compared_rest,
    lists_query,
    parse_chain,
    parse_lists,
    parse_page,
    parse_pull,
    pull_of,
    reconcile_query,
    repository_error,
    variables,
)
from agent_hub.pulls.queue import QUEUE, DirtyQueue, Item, Key
from agent_hub.records import contained

LOG = logging.getLogger("agent_hub.pulls")
PASS_SECONDS = 1.0
GUARD_SECONDS = 600.0
"""How often a reconciliation reads `.github/pr-guard.json` of the default branch (ADR-1137 section 5)."""
LISTS_SECONDS = 300
"""How often the content of a repository's lists is read at most (ADR-2784): 12 queries per hour and repository."""
MERGEABLE_DELAYS = (2.0, 4.0, 8.0, 16.0, 30.0)
"""The waits before the merge state is read again while GitHub answers UNKNOWN; then every 30 seconds."""
TAKE = 100
HOLDING = frozenset({"throttled", "rate_limited"})
ANSWERED = frozenset({"MERGEABLE", "CONFLICTING"})
TRIES = 3
"""The answers that may leave out a superseding run before no more are asked for it alone (`Reader._judged`)."""


class Held(Exception):
    """The guard or GitHub holds every query: the pass ends."""


@dataclass
class Reconciling:
    """A reconciliation whose pages were all answered and whose queued pull requests are not all written yet: its
    start time and the keys still to write (module docstring)."""

    started: datetime
    keys: set[Key]


@dataclass(frozen=True)
class Answer:
    """GitHub's last answer on a pull request that this reader wrote: the head, its checks and the CI its check runs
    give (none and None before the first one). `awaited` is the newest stored run a read was ordered for that no answer
    listed yet, `missed` the answers since then that settled nothing."""

    head: str
    checks: frozenset[derive.CheckState] = frozenset()
    ci: str | None = None
    awaited: derive.CheckRow | None = None
    missed: int = 0


def _state(check: Check | derive.CheckRow) -> derive.CheckState:
    return check.kind, check.github_id, check.conclusion


def _settles(check: Check, run: derive.CheckRow) -> bool:
    """Whether the listed `check` answers what the stored `run` is: it is that run, as stored or further on, or the
    newer one of its workflow and name, beside which GitHub's answer holds no older one."""
    if (check.kind, check.github_id) == (run.kind, run.github_id):
        return run.conclusion in (None, check.conclusion)
    return (check.kind, check.workflow, check.name) == run[:3] and check.github_id > run.github_id


@dataclass(frozen=True)
class Paged:
    """What one page of a reconciliation asked (`Reader._parsed`): whether it is the first, whether it read the guard
    file, the list files it read, the commits it compared with the default branch and the values of production beside
    the list files (`_production`)."""

    first: bool
    guard: bool
    files: int
    bases: tuple[str, ...]
    production: Mapping[int, str]


def classes_on(context: Any) -> bool:
    """The switch `finding_classes` of the hub configuration a job's `context` carries (ADR-2294); off for a context
    without one (a test's)."""
    features = getattr(getattr(context, "config", None), "features", None)
    return features is not None and bool(features.enabled(FINDING_CLASSES))


def _owner_name(repo: store.Repo) -> tuple[str, str]:
    owner, _, name = str(repo.full_name).partition("/")
    return owner, name


def _listed(repo: store.Repo, files: Any) -> dict[str, str]:
    """The variables of the listed branches and list files the first page reads (`reconcile_query`)."""
    branches = {f"branch{index}": f"refs/heads/{branch}" for index, branch in enumerate(repo.branches)}
    branches |= {f"list{index}": spec.expression for index, spec in enumerate(files)}
    branches |= {f"entries{index}": spec.entries for index, spec in enumerate(files)}
    branches |= {f"production{index}": beside for index, beside in _production(files).items()}
    return branches


def _production(files: Any) -> dict[int, str]:
    """The values of production beside the list files that can have them, by the place of the file."""
    return {index: spec.production for index, spec in enumerate(files) if spec.production is not None}


@dataclass
class Reader:
    """The reader of one hub process (module docstring)."""

    app: GitHubApp | None
    scope: github_access.Scope | None = None
    """The authorized scope of the organization whose installation `app` is (`agent_hub.github_access`, ADR-1778):
    each pass reads it again and reads only the listed repositories of that organization it covers; every other one
    says `not_configured`. `reader_of` always sets it with the client; None only for a reader a test builds."""
    queue: DirtyQueue = QUEUE
    entries: Mapping[str, core_repos.CoreRepo] = field(default_factory=dict)
    due: dict[UUID, float] = field(default_factory=dict)
    guard_read: dict[UUID, float] = field(default_factory=dict)
    retries: dict[Key, int] = field(default_factory=dict)
    reconciling: dict[UUID, Reconciling] = field(default_factory=dict)
    wanted_lists: dict[UUID, tuple[lists.Wanted, ...]] = field(default_factory=dict)
    """The lists of each repository its newest reconciliation found changed and no pass has asked for yet."""
    was_held: bool = False
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)
    outside: GitHubApp | None = None
    """The client of the read outside the core repositories (`_outside`), None until a pass needs it."""
    compare_rest: bool = False
    """Whether GitHub showed that it does not take a commit as `headRef` of `Ref.compare` (`_ancestry`): from then on,
    for the life of the process, the first page asks no comparison and the REST compare answers them alone."""
    reconciles: bool = True
    """Whether the pass reconciles the due repositories; false while the job `pulls.reconcile` does (`set_apart`)."""
    beside: bool = False
    """Whether another reader reads beside this one, whose reads count for both (`_answered`, module docstring)."""
    found_wait: float = 0.0
    """The seconds a pull request the reconciliation found waits before it is read: beside another reader the event of
    the same change is read there meanwhile, which answers this one (`_answered`)."""
    asked: dict[Key, datetime] = field(default_factory=dict)
    """When this reader last asked for each pull request whose merge state it asks again (`_retry_mergeable`)."""
    answers: dict[Key, Answer] = field(default_factory=dict)
    """GitHub's last answer on each open pull request (`_judged`, `_answer`)."""

    def run(self, context: Any) -> set[UUID]:
        """One pass (module docstring); the organizations it sent the frame to."""
        self.entries = {entry.key: entry for entry in core_repos.load()}
        changed = self.loop.run_until_complete(self._pass(context))
        frames.send(changed)
        return changed

    async def _pass(self, context: Any) -> set[UUID]:
        now = context.clock()
        if self.scope is not None:
            self.scope.refresh_installed()  # GitHub's word on the installation, outside the transaction (ADR-1778)
        from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area

        with transaction(context.pool) as connection:
            if self.scope is not None:
                self.scope.refresh(connection)
            # before any hold: reads that fail, confirm nothing or do not run hold the proofs after a bounded time
            heads.expire(connection, now)
            repos = store.listed(connection)
            changed = {repo.org_id for repo in repos if self._set_state(connection, repo, now)}
        from agent_hub.automerge import hubfacts  # noqa: PLC0415 - auto-merge imports the pulls area

        if self.app is None or self.app.guard.paused_until(now.timestamp()) is not None:
            self.was_held = self.app is not None
            if self.app is not None:
                # what waits for its facts while the guard holds the builds: the gauges stay current and a wait the
                # hold causes is logged as late too (`hubfacts.watch`, Review 2 of #2576)
                hubfacts.watch(context, [repo.id for repo in repos if self.permitted(repo)])
            return changed
        readable = [repo for repo in repos if self.permitted(repo)]

        try:
            # the facts of a pull request that may be finished first, before the reconciliation and the queued reads,
            # which take most of a pass while the pull requests change (incident of 2026-12-22, `hubfacts._RANK`)
            await hubfacts.build_due(context, self.app, {repo.id: repo.org_id for repo in readable}, urgent=True)
            if self.reconciles:
                await self._reconcile_due(context, readable, now.timestamp(), changed)
            # read the repositories again: a reconciliation of this pass may have written a repository's default
            # branch (its first read), and a pull request read below derives `counted` from it
            with transaction(context.pool) as connection:
                readable = [repo for repo in store.listed(connection) if self.permitted(repo)]
            await self._read_queue(context, {repo.id: repo for repo in readable}, changed)
            # the reviews of heads that only took the base branch in (ADR-2930), before the builds that read the reviews
            from agent_hub.pulls import review_carry  # noqa: PLC0415 - the records import the pulls area

            changed |= await review_carry.judge_due(context, self.app, [repo.id for repo in readable])
            await self._read_lists(context, readable, changed)
            # the facts of auto-merge after the reader's own reads, on its loop and budget (ADR-1316 P5)
            await hubfacts.build_due(context, self.app, {repo.id: repo.org_id for repo in readable})
            # the carry-over of reviews in the working mode coordinator, on the same loop and budget (ADR-1468)
            from agent_hub.coordinator import carry, scope  # noqa: PLC0415 - the coordinator imports the pulls area

            await carry.judge_due(context, self.app)
            # then the scope of a later Review 1 (ADR-1476), after the carry-over, which may spare the review
            await scope.judge_due(context, self.app)
            # last the pull requests outside the core repositories, while the hub acts for them (switch
            # `pull_records_outside_hub`, `agent_hub.records.outside_read`); off, it reads nothing
            from agent_hub.records import outside_merge, outside_read  # noqa: PLC0415 - they import auto-merge's rules

            # the reviews of their heads that only took the base branch in (ADR-2930), before what reads the reviews; no
            # condition of it is the switch of the hub's own Ready and merge there
            await review_carry.judge_outside(context, self._outside(context), self.scope)
            await outside_read.read_due(context, self._outside(context), self.scope)
            # and the facts of auto-merge of those ready for the hub's merge (`agent_hub.records.outside_merge`)
            await outside_merge.build_due(context, self._outside(context), self.scope)
        except Held:
            self.was_held = True
            self.reconciling.clear()  # a pass ended by a hold marks no reconciliation complete
        except GitHubAppError as error:  # a read the budget held (`build_due` and `judge_due` raise only those)
            if error.code not in HOLDING:
                raise
            self.was_held = True
            self.reconciling.clear()
        return changed

    def _outside(self, context: Any) -> GitHubApp | None:
        """The client of the read outside the core repositories (`github_access.client_for` with `outside`), made on
        the first pass that needs it while the hub acts for them or carries reviews over there
        (`review_carry.outside_on`); None without either or without a client. It shares
        the reader's rate guard (`GitHubApp.guard`): both read with the one installation and its one budget, so a hold
        of either holds both and the reader's state names it. The guard is tied on every pass, so a client made before
        the reader's own still takes its guard once that exists (a hint of Review 2 of #2549)."""
        from agent_hub.pulls import review_carry  # noqa: PLC0415 - the records import the pulls area
        from agent_hub.records import outside_read  # noqa: PLC0415 - it imports auto-merge's rules

        if self.outside is None and (outside_read.acting_in(context) or review_carry.outside_on(context)):
            self.outside = named(github_access.client_for(context.config, outside=True), etag_figures.OUTSIDE)
        if self.outside is not None and self.app is not None:
            self.outside.guard = self.app.guard
        return self.outside

    def permitted(self, repo: store.Repo) -> bool:
        """Whether the pass reads `repo`: it has a name and, with a scope, its organization's installation covers it
        (`scope`, ADR-1778)."""
        if repo.full_name is None:
            return False
        return self.scope is None or self.scope.permits(repo.org_id, repo.full_name)

    def _set_state(self, connection: Any, repo: store.Repo, now: datetime) -> bool:
        if self.app is None or (self.scope is not None and not self.scope.permits(repo.org_id, repo.full_name)):
            return store.set_reader(connection, repo, "not_configured", None, None)
        at = now.timestamp()
        # the reader's own guard ends every pass; the guard of the repository's installation (ADR-2842) holds its own
        # repositories alone, whose state names it
        guards = (self.app.guard, self._guard_on(repo))
        held = max((until for guard in guards if (until := guard.paused_until(at)) is not None), default=None)
        if held is not None:
            return store.set_reader(connection, repo, "throttled", None, datetime.fromtimestamp(held, UTC))
        return store.set_reader(connection, repo, "ok", self.app.guard.reconcile_seconds(at), None)

    def _guard_on(self, repo: store.Repo) -> RateGuard:
        """The rate guard of the installation that reads `repo` (`GitHubApp.guard_on`); the reader's own for a
        repository without a name."""
        assert self.app is not None
        return self.app.guard if repo.full_name is None else self.app.guard_on(repo.full_name)

    async def _reconcile_due(self, context: Any, repos: list[store.Repo], at: float, changed: set[UUID]) -> None:
        assert self.app is not None
        period = float(self.app.guard.reconcile_seconds(at) or 0)
        if self.was_held:
            # after a hold every repository is read at once, before any queued read (ADR-1137 section 3)
            self.due = {repo.id: at for repo in repos}
            self.was_held = False
        for index, repo in enumerate(repos):
            self.due.setdefault(repo.id, at + index * period / len(repos))
        for repo in repos:
            if self.due[repo.id] > at:
                continue
            self.due[repo.id] = max(self.due[repo.id] + period, at)
            await self._guarded(context, self.reconcile(context, repo), repo, changed)

    async def _guarded(self, context: Any, work: Any, repo: store.Repo, changed: set[UUID]) -> bool:
        """Run one read; a hold ends the pass, any other failure is logged with its code. A read GitHub refused or that
        did not reach it is recorded on the repository with GitHub's words and the budget then (`_failed`). True when
        the read ran to its end; a failed one also drops the repository's waiting mark of a reconciliation."""
        try:
            if await work:
                changed.add(repo.org_id)
            return True
        except GitHubAppError as error:
            self.reconciling.pop(repo.id, None)
            if error.code != "throttled":  # the guard refused it before any request: the reader's state names it
                self._failed(context, repo, error)
            if error.code in HOLDING:
                raise Held from None
            LOG.warning("pulls.read repo=%s failed: %s", repo.id, error.code)
        except AnswerInvalid:
            self.reconciling.pop(repo.id, None)
            self._failed(context, repo, GitHubAppError("invalid_answer"))
            LOG.warning("pulls.read repo=%s failed: invalid_answer", repo.id)
        return False

    def _written(self, context: Any, repo: store.Repo, key: Key) -> None:
        """A queued pull request was read and written: the reconciliation that queued it is marked complete once it
        waits for nothing more (module docstring)."""
        waiting = self.reconciling.get(repo.id)
        if waiting is None:
            return
        waiting.keys.discard(key)
        if not waiting.keys:
            self._complete(context, repo, waiting.started)

    def _complete(self, context: Any, repo: store.Repo, started: datetime) -> None:
        self.reconciling.pop(repo.id, None)
        with transaction(context.pool) as connection:
            store.write_reconciled(connection, repo, started)

    def _failed(self, context: Any, repo: store.Repo, error: GitHubAppError) -> None:
        """Record the failed read (`store.set_read_failure`, ADR-1316 P5): the code, status and message of GitHub's
        answer, and the remaining points and reset of the guard of the repository's installation (`_guard_on`), of the
        tightest live window of its two quotas (`RateGuard.tightest`) - the time a rate limit names, else the
        window's."""
        now = context.clock()
        reading = self._guard_on(repo).tightest(now.timestamp())
        reset = error.reset_at if error.reset_at is not None else reading.reset_at
        failure = store.Failure(
            code=error.code,
            status=error.status,
            message=error.message,
            remaining=reading.remaining,
            reset_at=None if reset is None else datetime.fromtimestamp(reset, UTC),
        )
        with transaction(context.pool) as connection:
            store.set_read_failure(connection, repo, failure, now)
        metrics.READ_FAILURES.count(error.code)  # after the record, which is the durable one

    def _stored(
        self, context: Any, repo: store.Repo, now: datetime, *, records: bool
    ) -> tuple[dict[int, store.Stored], Any]:
        """The stored rows of the repository's pull requests, and what the first page asks GitHub about the default
        branch: the kept tip and the heads the merge owner's proofs rest on whose time has come at `now`
        (`heads.wanted`, ADR-695 addendum of 2026-12-30), read before the reconciliation asks."""
        from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area

        with transaction(context.pool) as connection:
            return store.stored_pulls(connection, repo, records=records), heads.wanted(connection, repo.id, now=now)

    async def _page(
        self, repo: store.Repo, request: Any, *, first: bool, bases: tuple[str, ...]
    ) -> tuple[Any, tuple[str, ...]]:
        """GitHub's answer of one page of `request` (`first` with the comparisons of `bases`), and the commits it
        compared. The comparisons are not measured at GitHub: a first page that fails as a whole with them is asked
        once more without them; the REST compare then asks what it can of them in the same read (`_ancestry`, ADR-695
        addendum of 2026-12-30)."""
        try:
            return await request(first, bases), bases
        except GitHubAppError as failure:
            if not first or not bases or failure.code in HOLDING:
                raise
            LOG.warning(
                "pulls.read repo=%s first page failed with %d comparisons: %s", repo.id, len(bases), failure.code
            )
        return await request(first, ()), ()

    async def reconcile(self, context: Any, repo: store.Repo) -> bool:
        """Read every page of a repository's open pull requests (module docstring); True when an answer changed."""
        assert self.app is not None
        owner, name = _owner_name(repo)
        now = context.clock()
        guard = now.timestamp() - self.guard_read.get(repo.id, float("-inf")) >= GUARD_SECONDS
        # a newer reconciliation replaces the one still waiting for its reads (module docstring)
        self.reconciling.pop(repo.id, None)
        # the record decides (as `read_pull`'s `Context.records_decide`): the rows of comments neither count nor heal,
        # and review columns that rest on the source the switch does not count are read again (`Stored.stale_source`)
        records = self.entries.get(repo.key) is not None and context.config.features.enabled(RECORDS_DECIDE)
        stored, ask = self._stored(context, repo, now, records=records)  # `now` is before the first page asks
        bases = () if self.compare_rest else ask.asked
        files = lists.specs(repo.full_name, repo.branches)
        branches, production = _listed(repo, files), _production(files)
        seen: set[int] = set()
        queued: set[Key] = set()
        cursor: str | None = None
        counting_base: str | None = None
        changed = False
        outdated: frozenset[int] = frozenset()
        known: dict[str, str | None] = {}

        def models(base: str) -> str | None:
            """The policy's Review 2 model of a base, read once per base and reconciliation."""
            if base not in known:
                known[base] = store.review2_model(repo.full_name, base)
            return known[base]

        app = self.app

        async def ask_page(first: bool, compared: tuple[str, ...]) -> Any:
            return await app.graphql(
                reconcile_query(len(repo.branches), len(files), len(compared) if first else 0, production),
                variables(
                    owner,
                    name,
                    cursor=cursor,
                    first=first,
                    guard=guard and first,
                    guardPath=f"HEAD:{GUARD_FILE}",
                    **branches,
                    **({f"base{index}": base for index, base in enumerate(compared)} if first else {}),
                ),
            )

        while True:
            first = cursor is None
            answer, bases = await self._page(repo, ask_page, first=first, bases=bases)
            error = repository_error(answer)
            if error is not None:
                with transaction(context.pool) as connection:
                    return store.set_read_error(connection, repo, error, now)
            asked = Paged(first, guard, len(files), bases, production)
            page = self._parsed(context, repo, answer, now, ask=ask, page=asked)
            if first:
                answers = await self._answers(context, repo, page, now, ask=ask, compared=bool(bases))
                changed, outdated, default_branch = self._write_first(
                    context, repo, page, now, ask=ask, answers=answers
                )
                counting_base = derive.counting_base(repo.branches, default_branch)
            for listed in page.pulls:
                seen.add(listed.number)
                # `stored` was read before the first page moved a base (`outdated`), so it does not show that by itself
                row = self._judged(Key.pull(repo.id, listed.number), stored.get(listed.number))
                if listed.number in outdated or _differs(row, listed, counting_base, models, records=records):
                    self._order(Key.pull(repo.id, listed.number), queued)
            if page.cursor is None:
                break
            cursor = page.cursor
        for number, row in stored.items():
            if row.state == "open" and number not in seen:
                self._order(Key.pull(repo.id, number), queued)
        self.answers = {key: last for key, last in self.answers.items() if key.repo_id != repo.id or key.number in seen}
        # every page is answered: complete now, or once every pull request queued here is written (`_written`)
        if queued:
            self.reconciling[repo.id] = Reconciling(now, queued)
        else:
            self._complete(context, repo, now)
        return changed

    def _order(self, key: Key, queued: set[Key]) -> None:
        """Queue the read of a pull request the reconciliation found and note it in its `queued`."""
        queued.add(key)
        self.queue.enqueue(key, "reconcile", delay=self.found_wait)

    def _last(self, key: Key, head_sha: str) -> Answer:
        last = self.answers.get(key)
        return last if last is not None and last.head == head_sha else Answer(head_sha)

    def _judged(self, key: Key, stored: store.Stored | None) -> store.Stored | None:
        """The stored pull request as `_differs` judges it: `miscounted` says whether a red CI beside the status of a
        heavy check orders a read. It does for a superseding run (`Stored.superseded_by`) and where no row gives the CI
        (`Stored.miscounted`; two runs GitHub lists may share a row), unless GitHub's last answer gave this CI and
        listed that run, or every row, as stored. The awaited run orders reads also when its row is gone. For such a
        run alone at most `TRIES` answers are asked; unlisted rows of a `miscounted` CI have no such limit."""
        if stored is None or not stored.judged:
            return stored
        last = self._last(key, stored.head_sha)
        awaited = last.awaited
        newer = ("check_run", stored.superseded_by)
        run = frozenset(row for row in stored.judged if (row.kind, row.github_id) == newer)
        shown = run or (stored.judged if stored.miscounted else run)
        unlisted = [row for row in shown if _state(row) not in last.checks]
        runs = (row for row in unlisted if row.kind == "check_run")
        newest = max(runs, key=lambda row: row.github_id, default=None)
        if newest and newest != awaited and (awaited is None or newest.github_id >= awaited.github_id):
            last = self.answers[key] = replace(last, awaited=newest, missed=0)
        news = bool(shown) and (last.ci != stored.ci or bool(unlisted))
        tries = last.missed < TRIES
        return replace(stored, miscounted=(last.awaited is not None and tries) or (news and (tries or not run)))

    def _answer(self, key: Key, pull: Pull, ci: str | None) -> None:
        """Remember GitHub's answer `pull` once it is written with the stored CI `ci`; None: nothing was written."""
        if pull.state != "open":
            self.answers.pop(key, None)
        elif ci is not None:
            last = self._last(key, pull.head_sha)
            given, _ = derive.rollup(check.conclusion for check in pull.checks if check.kind == "check_run")
            awaited = last.awaited
            if awaited and any(_settles(check, awaited) for check in pull.checks):
                awaited = None
            missed = last.missed + (awaited is not None or given != ci)
            self.answers[key] = Answer(pull.head_sha, frozenset(map(_state, pull.checks)), given, awaited, missed)

    def _parsed(self, context: Any, repo: store.Repo, answer: Any, now: datetime, *, ask: Any, page: Paged) -> Page:
        """`parse_page` of one page of the reconciliation (`page`: what it asked); a first page that does not parse
        keeps what it proves against the chain of the default branch's ancestry before the failure is raised
        (`_partial`, follow-up of #4526, point S5)."""
        first, bases = page.first, page.bases
        try:
            return parse_page(
                answer,
                first=first,
                guard=page.guard and first,
                branches=repo.branches,
                lists=page.files,
                bases=bases,
                production=page.production,
            )
        except AnswerInvalid:
            if first:
                self._partial(context, repo, answer, now, ask=ask, bases=bases)
            raise

    async def _answers(
        self, context: Any, repo: store.Repo, page: Page, now: datetime, *, ask: Any, compared: bool
    ) -> dict[str, bool | None]:
        """GitHub's answers of the default branch's ancestry of the first page and its REST compares (`_ancestry`); a
        hold or another error of the REST compares keeps what the page proved first (`_chain`) and is raised then, so no
        successful read is recorded (follow-up of #4526, point R3)."""
        answers, failed = await self._ancestry(repo, ask, page, compared=compared)
        if failed is not None:
            self._chain(context, repo, now, ask=ask, page=page, answers=answers)
            raise failed
        return answers

    async def _ancestry(
        self, repo: store.Repo, ask: Any, page: Page, *, compared: bool
    ) -> tuple[dict[str, bool | None], Exception | None]:
        """GitHub's answers of the default branch's ancestry for `ask` (`heads.Ask`, ADR-695 addendum of 2026-12-30):
        the comparisons of the first page (`compared`: it asked them), and in the same read GitHub's REST compare
        `/repos/{repo}/compare/{tip}...{commit}` for what they left unanswered, the kept tip first when the tip moved,
        then the bases, at most `heads.REST_MAX` requests; a failed one leaves its commit unanswered and the next is
        asked all the same. A hold of GitHub or the guard, or any other error, ends the requests and comes back beside
        the answers so far: the caller keeps what the page proved (the kept tip outside, another GitHub ID or default
        branch) before it raises it. When the page shows that GitHub takes no commit as `headRef` (the kept tip's
        comparison is null while it is the tip, or while the REST compare answers it), the first page asks no comparison
        any more for the life of the process, logged once. The executor never asks."""
        from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area

        assert self.app is not None
        found: dict[str, bool | None] = dict(page.compared) if compared else {}
        tip = page.default_tip
        if tip is None:
            return found, None
        moved = ask.tip is not None and ask.tip != tip
        wanted = [ask.tip] if moved and found.get(ask.tip) is None else []
        wanted += [base for base in ask.bases if base != tip and found.get(base) is None]
        for commit in wanted[: heads.REST_MAX]:
            try:
                answer = await self.app.rest(
                    f"/repos/{repo.full_name}/compare/{tip}...{commit}", {"per_page": 1}, keep=False
                )
            except GitHubAppError as error:
                if error.code in HOLDING:
                    return found, error
                found[commit] = None  # no answer; it is asked again later (`heads.answered`), the others now
                continue
            except Exception as error:  # raised by the caller once the page is kept
                return found, error
            found[commit] = compared_rest(answer.data, tip, commit)
        unanswered = compared and ask.tip is not None and page.compared.get(ask.tip) is None
        if unanswered and not self.compare_rest and (not moved or found.get(ask.tip) is not None):
            self.compare_rest = True
            LOG.warning(
                "pulls.read repo=%s GitHub compared no commit as headRef: the ancestry is asked over REST from now on,"
                " at most %d requests a read",
                repo.id,
                heads.REST_MAX,
            )
        return found, None

    def _chain(
        self,
        context: Any,
        repo: store.Repo,
        now: datetime,
        *,
        ask: Any,
        page: Page | Chain,
        answers: Mapping[str, bool | None],
        decide: bool = True,
        confirm: bool = True,
        default: bool = True,
    ) -> bool:
        """Keep what the first page proved of the default branch's ancestry for `ask` (`heads.answered`), in a
        transaction of its own before anything that can fail after it: the kept tip, the GitHub ID and the branch stay
        whatever fails later, and a stale `github_id` beside a newer `ancestry_github_id` counts no answer
        (`hub.core_default_since`). `now` is the hub's time before the read asked GitHub. Without `confirm` only a
        break is kept (`_partial`); without `default` (GitHub failed on the default branch or its tip,
        `graphql.Chain.default_read`) only one of another GitHub ID or another branch name GitHub still gave. With
        `decide` auto-merge decides the repository again after the commit when the read
        confirmed the chain (`heads.decide_again`); whether it did is the answer."""
        from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area

        with transaction(context.pool) as connection:
            began = heads.answered(
                connection,
                repo.id,
                ask=ask,
                github_id=page.github_id,
                branch=page.default_branch,
                tip=page.default_tip,
                answers=answers,
                began=now,
                now=context.clock(),
                confirm=confirm,
                default=default and page.default_read,
            )
        if began and decide:
            heads.decide_again(repo.id)
        return began

    def _partial(
        self, context: Any, repo: store.Repo, answer: Any, now: datetime, *, ask: Any, bases: tuple[str, ...]
    ) -> None:
        """A first page GitHub answered in part, whose rest does not parse (a null pull request node beside an error):
        what it proves against the chain - another GitHub ID or default branch, none, or the kept tip outside the tip
        it names - is kept before the failure is raised, as for a hold of the REST compares (`_chain` without
        `confirm`; follow-up of #4526, point S5). Where GitHub names an error of the default branch, of a comparison or
        of no part, a comparison with an error is no answer, and so is every comparison where the error is of the
        default branch itself or of no part; another GitHub ID or branch name breaks the chain, and so does the asked
        tip that a comparison without an error answers as outside; where the default branch or its tip failed, only
        another GitHub ID or the other name GitHub still gave breaks it (`parse_chain`, follow-up of #4558 and #4589);
        nothing is kept where the ID itself failed or does not parse."""
        chain = parse_chain(answer, bases)
        if chain is not None:
            self._chain(
                context,
                repo,
                now,
                ask=ask,
                page=chain,
                answers=chain.compared,
                decide=False,
                confirm=False,
                default=chain.default_read,
            )

    def _write_first(
        self,
        context: Any,
        repo: store.Repo,
        page: Page,
        now: datetime,
        *,
        ask: Any,
        answers: Mapping[str, bool | None],
    ) -> tuple[bool, frozenset[int], str | None]:
        """Write the repository and its listed branches from the first page, and first GitHub's answers of the default
        branch's ancestry for `ask` (`heads.answered`); `now` is the hub's time before the read asked GitHub. Where
        GitHub failed on the default branch and gave no name (`Page.default_read` false; Review 2 of #4558, point 3;
        Review 1 of #4589) the row keeps the branch it has under its lock (`store.write_repo`): an error never writes
        NULL over the branch the hub knows, nor a branch this read saw before over one another reader stored since
        (follow-up of #4589). Whether an answer changed, the open pull requests into a branch found at another head
        (`store.write_branch`), which this reconciliation reads again, and the default branch the row has now, which
        the reconciliation counts with."""
        from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area

        if page.guard is not None:
            self.guard_read[repo.id] = now.timestamp()
        began = self._chain(context, repo, now, ask=ask, page=page, answers=answers, decide=False)
        with transaction(context.pool) as connection:
            store.lock_branches(connection, repo, page.branches)
            changed, default_branch = store.write_repo(
                connection,
                repo,
                github_id=page.github_id,
                private=page.private,
                default_branch=page.default_branch,
                open_issues=int(page.open_issues or 0),
                one_review_authors=page.guard,
                now=now,
                default_read=page.default_read,
            )
            outdated: frozenset[int] = frozenset()
            store.lock_pulls(connection, repo, page.branches)
            for branch in page.branches:
                wrote, moved = store.write_branch(connection, repo, branch, now, written=context.clock())
                changed, outdated = wrote or changed, outdated | moved
            files = lists.specs(repo.full_name, repo.branches)
            unnamed = _production(files).keys() - page.production.keys()  # GitHub failed on their values of production
            objects = {
                files[index]: (blob, page.entries[index], page.production.get(index))
                for index, blob in page.lists.items()
                if index in page.entries and index not in unnamed
            }
            named = {file: lists.identity(*found) for file, found in objects.items()}
            seen, wanted = lists.see(connection, repo, files, named, now)
            wanted = tuple(lists.Wanted(item.spec, item.sha, *objects[item.spec]) for item in wanted)
        if began:  # GitHub named heads contained in the default branch: proofs measured against them count
            heads.decide_again(repo.id)
        for file in files:
            if file not in named:
                LOG.warning("pulls.read lists repo=%s %s of %s: GitHub failed", repo.id, file.list, file.branch)
        self.wanted_lists[repo.id] = wanted
        return changed or seen, outdated, default_branch

    async def _read_lists(self, context: Any, repos: list[store.Repo], changed: set[UUID]) -> None:
        """Read the changed lists of each repository `lists.reserve` lets the hub ask for, at most every `LISTS_SECONDS`
        (module docstring, step 3). A hold ends the pass as for every read; any other failure touches neither the
        repository's read state nor the mark of its reconciliation, which do not rest on the lists."""
        for repo in repos:
            wanted = self.wanted_lists.get(repo.id)
            if not wanted:
                continue
            with transaction(context.pool) as connection:
                if not lists.reserve(connection, repo, context.clock(), timedelta(seconds=LISTS_SECONDS)):
                    if not self.reconciles:  # the next reconciliation names them again, there
                        del self.wanted_lists[repo.id]
                    continue
            del self.wanted_lists[repo.id]
            try:
                if await self.read_lists(context, repo, wanted):
                    changed.add(repo.org_id)
            except GitHubAppError as error:
                if error.code in HOLDING:
                    raise Held from None
                LOG.warning("pulls.read lists repo=%s failed: %s", repo.id, error.code)
            except AnswerInvalid:
                LOG.warning("pulls.read lists repo=%s failed: invalid_answer", repo.id)

    async def read_lists(self, context: Any, repo: store.Repo, wanted: tuple[lists.Wanted, ...]) -> bool:
        """Read the content of the files `wanted` with one query and write their rows; False when GitHub did not answer
        the repository (its next reconciliation keeps that read error)."""
        assert self.app is not None
        owner, name = _owner_name(repo)
        objects = {f"list{index}": item.blob or item.sha for index, item in enumerate(wanted)}
        folders = {index: item.tree for index, item in enumerate(wanted) if item.tree is not None}
        objects |= {f"entries{index}": tree for index, tree in folders.items()}
        # without entries the values of production say nothing of the list (`lists.identity`)
        production = {index: wanted[index].production for index in folders if wanted[index].production is not None}
        objects |= {f"production{index}": str(beside) for index, beside in production.items()}
        query = lists_query(len(wanted), folders, production)
        answer = await self.app.graphql(query, variables(owner, name, **objects))
        if repository_error(answer) is not None:
            return False
        for item, found in zip(wanted, parse_lists(answer, len(wanted), folders, production), strict=True):
            if found is None:
                LOG.warning("pulls.read lists repo=%s %s of %s: no blob", repo.id, item.spec.list, item.spec.branch)
                continue
            try:
                if found.text is None or found.cut:
                    raise lists.ListUnreadable("too_large" if found.cut else "unreadable")
                kind = item.spec.list
                rows = lists.parse(kind, lists.texts(kind, found.text, found.entries, found.production))
            except lists.ListUnreadable as error:
                LOG.warning("pulls.read lists repo=%s %s of %s: %s", repo.id, item.spec.list, item.spec.branch, error)
                with transaction(context.pool) as connection:
                    lists.refuse(connection, repo, item, error.code)
                continue
            with transaction(context.pool) as connection:
                lists.write(connection, repo, item, rows, context.clock())
        return True

    async def _read_queue(self, context: Any, repos: Mapping[UUID, store.Repo], changed: set[UUID]) -> None:
        """Read the due keys; a key not read because the pass ended (a hold, a failure) waits again with its
        reasons."""
        pending = self.queue.take(TAKE)
        try:
            while pending:
                item = pending[0]
                repo = repos.get(item.key.repo_id)
                if repo is not None:
                    read = self._answered(context, item)
                    if not read:
                        read = await self._guarded(context, self._read(context, repo, item), repo, changed)
                    if read and item.key.kind == "pull":
                        self._written(context, repo, item.key)
                self.queue.done(pending.pop(0).key)
        finally:
            for item in pending:
                self.queue.done(item.key)
                for reason in sorted(item.reasons):
                    self.queue.enqueue(item.key, reason)

    def _answered(self, context: Any, item: Item) -> bool:
        """Whether the reader beside this one (`beside`) already read the queued pull request for every reason of
        `item`: its read began after the newest of them arose (`DirtyQueue.age`), or, for the merge state alone, after
        this reader's own last read, so of two readers that found GitHub still computing only the later one asks
        again. The other one then holds its next try, so this one's ends."""
        if not self.beside or item.key.kind != "pull":
            return False
        with transaction(context.pool) as connection:
            read_at = store.read_at(connection, item.key.repo_id, item.key.number)
        if read_at is None:
            return False
        own = self.asked.get(item.key) if item.reasons == {"mergeable"} else None
        since = own if own is not None else context.clock() - timedelta(seconds=self.queue.age(item))
        if read_at <= since:
            return False
        self._retry_mergeable(item.key, False)
        return True

    async def _read(self, context: Any, repo: store.Repo, item: Item) -> bool:
        if item.key.kind != "pull":
            return await self.reconcile(context, repo)
        return await self.read_pull(context, repo, item.key.number, "reconcile" in item.reasons)

    async def read_pull(self, context: Any, repo: store.Repo, number: int, by_reconcile: bool) -> bool:
        """Read one pull request in full and write it; True when an answer changed. What the hub knew of the bases is
        read before GitHub is asked: a base that moves while the answers are under way leaves the merge state not
        current, and it is read again (`store.Seen`)."""
        assert self.app is not None
        owner, name = _owner_name(repo)
        now = context.clock()
        with transaction(context.pool) as connection:
            seen = store.seen(connection, repo, number)
        pull: Pull | None = None
        comments: list[Comment] = []
        checks: list[Check] = []
        cursors: dict[str, str | None] = {"comments": None, "contexts": None}
        wanted = {"comments": True, "contexts": True}
        while wanted["comments"] or wanted["contexts"]:
            answer = await self.app.graphql(
                PULL_QUERY,
                variables(
                    owner,
                    name,
                    number=number,
                    comments=cursors["comments"],
                    contexts=cursors["contexts"],
                    withComments=wanted["comments"],
                    withContexts=wanted["contexts"],
                ),
            )
            error = repository_error(answer)
            if error is not None:
                self.reconciling.pop(repo.id, None)  # nothing was written: no reconciliation completes with it
                with transaction(context.pool) as connection:
                    return store.set_read_error(connection, repo, error, now)
            node = pull_of(answer)
            if node is None:
                return False  # answered: GitHub has no such pull request, there is nothing to write
            # GitHub leaves out the list this query did not ask (its page ended before the other one's)
            page = parse_pull(node, comments=wanted["comments"], contexts=wanted["contexts"])
            pull = pull or page
            comments.extend(page.comments)
            checks.extend(page.checks)
            cursors = {"comments": page.comments_cursor, "contexts": page.checks_cursor}
            wanted = {"comments": page.comments_cursor is not None, "contexts": page.checks_cursor is not None}
        assert pull is not None
        whole = replace(pull, comments=tuple(comments), checks=tuple(checks), comments_cursor=None, checks_cursor=None)
        entry = self.entries.get(repo.key)
        context_of = store.Context(
            classes_on(context),
            # the record decides only in a coordinated repository (an entry of `core_repos.json`, `coordinated`): a
            # repository the hub reads only for the overview has no records and keeps its comments
            records_decide=entry is not None and context.config.features.enabled(RECORDS_DECIDE),
            # the count of open to-dos a release contains (switch `task_todos`, `agent_hub.records.contained`)
            count_contained=contained.on(context.config.features),
            seen=seen,
        )
        with transaction(context.pool) as connection:
            written = store.write_pull(
                connection, repo, whole, context_of, cause="reconcile" if by_reconcile else "read", now=now
            )
        self._retry_mergeable(Key.pull(repo.id, number), written.pending)
        self._answer(Key.pull(repo.id, number), whole, written.ci)
        if self.beside and written.pending:
            self.asked[Key.pull(repo.id, number)] = now
        if written.changed:  # what the read found and no delivery said, such as GitHub's late answer on a conflict
            told.announce([(repo.id, number)])
        return written.changed

    def _retry_mergeable(self, key: Key, pending: bool) -> None:
        if not pending:
            self.retries.pop(key, None)
            self.asked.pop(key, None)
            return
        tries = self.retries.get(key, 0)
        self.retries[key] = tries + 1
        self.queue.enqueue(key, "mergeable", delay=MERGEABLE_DELAYS[min(tries, len(MERGEABLE_DELAYS) - 1)])


def _review2_of_model(stored: store.Stored, records: bool) -> bool:
    """Whether the stored runs depend on the policy's Review 2 model. Off (`records` false): the pull request has a
    Review 2 comment (`Stored.review2_seen`), as before. With `records`: its current head has a Review 2 record, since
    only those count (`store.recorded_runs`) - the model a read writes is set exactly then (None without one), and a
    counted one names the head; `review2_seen` counts the records of every head, so after a push without a Review 2 it
    would stay true while a read writes no model, and order a read in every reconciliation."""
    if not records:
        return stored.review2_seen
    return stored.review2_model is not None or stored.review2_head_sha == stored.head_sha


def _differs(
    stored: store.Stored | None,
    listed: Listed,
    counting_base: str | None,
    model_of: Callable[[str], str | None],
    *,
    records: bool = False,
) -> bool:
    """Whether a listed pull request's state fields differ from the stored ones (ADR-1137 section 3), its stored
    `counted` from the one the repository's current counting base gives (a changed default branch or listing), or its
    stored class or `merge_ready` from the ones its stored facts give now (a row written under an older rule, such as
    the one-review waiver ADR-1153 took from `merge_ready`), its head has a Review 2 row whose model was never read
    (`Stored.unmodelled`), its runs were counted under another Review 2 model than the one the policy names for its
    base now (`model_of`, `Stored.review2_model`: a release changed the policy or accepted the preferred model's
    program), or its head has a valid Review 2 row with defects whose `blocks_merge` is not written yet
    (`store.Stored.unflagged`, read once).
    With `records` (the switch `records_decide` for a coordinated repository) `unmodelled` and `unflagged` order no
    read: only a row of a comment lacks them (a record's row has both), and such a row counts for nothing then, while
    a read writes neither for it (`store.write_pull`), so it would order a read in every reconciliation; and the model
    is compared only for a Review 2 record of the current head (`_review2_of_model`). In both states review columns
    that rest on the source the switch does not count (`Stored.stale_source`, `review_source.stale`) order a read.
    The hub's own statuses and those a heavy check left (`agent_hub.pulls.leftovers`) alone never do: GitHub's rollup
    counts them and the stored CI does not, so the stored one is compared together with them (`derive.with_own`); a CI
    that counts them, of an older hub or of before the facts named the heavy check, is read once
    (`Stored.miscounted`)."""
    # `unmodelled`: a Review 2 row of the head was written before its model was read, read it once; `unflagged`: a
    # valid Review 2 of the head with defects whose `blocks_merge` no reader wrote yet - read once more, which writes it
    # (`store.Stored.unflagged`); both also when GitHub reports the pull request unchanged
    healing = not records and (stored is not None and (stored.unmodelled or stored.unflagged))
    # `stale_source`: review columns of the source the switch does not count (the activation, the way back), read and
    # count again; `miscounted`: a CI that rests on entries the stored one leaves out, as an older hub wrote it or a
    # write before the facts named a heavy check
    if stored is None or stored.state != "open" or healing or stored.stale_source or stored.miscounted:
        return True
    # the runs rest on another model of the policy than the current one: count them again under it
    remodelled = _review2_of_model(stored, records) and stored.review2_model != model_of(stored.base)
    if remodelled or stored.counted != derive.counts(stored.base, stored.head, counting_base):
        return True
    derived = derive.derive(stored.facts(), counting_base)
    if (stored.pull_class, stored.merge_ready) != (derived.pull_class, derived.merge_ready):
        return True
    # GitHub's rollup counts the entries the stored CI leaves out (`Stored.own`, `derive.with_own`)
    ci = derive.with_own(stored.ci, stored.own)
    if (stored.updated_at, stored.head_sha, ci, stored.comments) != (
        listed.updated_at,
        listed.head_sha,
        rules.ci_of(listed.rollup),
        listed.comments,
    ):
        return True
    if listed.mergeable in ANSWERED:
        # a stored row still waiting for the merge state (its retry lost with the process that queued it) is read
        # once GitHub lists an answer, which ends its wait; while GitHub answers UNKNOWN it is not read here
        answer = "clean" if listed.mergeable == "MERGEABLE" else "conflict"
        return stored.mergeable != answer or not stored.mergeable_current or stored.pending
    return not stored.pending


_state: dict[str, Reader | None] = {"reader": None}
_APART = [False]
"""Whether the job `pulls.reconcile` runs beside the job `pulls.read` of this process, here or in the mirror process."""


def set_apart(apart: bool) -> None:
    """The hub's jobs start with `pulls.reconcile` among them (module docstring, "The reconciliation in a job of its
    own"), or stop: from the next pass on the reader reconciles no repository because its time has come. A process
    without that job (a test's, an operator's command) keeps the whole pass."""
    _APART[0] = apart
    found = _state["reader"]
    if found is not None:
        found.reconciles, found.beside = not apart, apart


def app_of(config: Any) -> GitHubApp | None:
    """The reader's client from the configuration: with the settings of the one App of DFX Agent
    (`AGENT_HUB_DFX_APP_*`) the provider's role `reader` (`agent_hub.dfx_app.reader_app`, ADR-1759 section 7) once the
    job `dfx_app.verify` received the key from the secrets socket - None (`not_configured`) until then, never a wait for
    the socket here -, else the reader App of ADR-1137 section 2 where its provisioning record admitted it, else None.
    The hub never starts with both (no parallel credentials). Either is bound to the scope of the installation it reads
    with (`agent_hub.github_access.client_for`, ADR-1778): a read outside it is refused `not_found` before a token."""
    return github_access.client_for(config)


def current() -> Reader | None:
    """The reader of this hub process once its first pass made it (`reader_of`); None before."""
    return _state["reader"]


def reader_of(context: Any) -> Reader:
    """The one reader of this hub process with its one event loop, made from the configuration (`app_of`) with the scope
    of the installation it reads with (`agent_hub.github_access`, ADR-1778) on the first pass; while the one App's key
    has not arrived it has no client (`not_configured`), and each pass asks again and sets the client on the same
    reader once there is one (no new reader and no new event loop per pass); without any installation it reads
    nothing."""
    found = _state["reader"]
    if found is None:
        found = Reader(
            named(app_of(context.config), etag_figures.READER),
            github_access.scope_of(context),
            reconciles=not _APART[0],
            beside=_APART[0],
        )
        _state["reader"] = found
    elif found.app is None and getattr(context.config, "dfx_app", None) is not None:
        found.app = named(app_of(context.config), etag_figures.READER)
    return found


def read_pulls(context: Any) -> set[UUID]:
    """One pass of the job `pulls.read` (module docstring)."""
    return reader_of(context).run(context)

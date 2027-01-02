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
   whose red or pending CI rests on runs that newer ones supersede, until one answer of GitHub lists all of these as
   stored, after three answers without that only once the last one is ten minutes old, and so a head with a green CI
   while a known failure is awaited, or with two results of a run whose ends have no order (`Reader._judged`),
   every one the hub holds open that GitHub no longer lists, and every ended one whose IDs a delivery took and no read
   brought back (`store.Stored.unidentified`), into the dirty queue (`queue.QUEUE`, reason `reconcile`), which is
   bounded and of which a pass reads at most `TAKE`;
3. reads the repositories again (a reconciliation may have written a default branch) and then what the dirty queue
   holds due: a pull request in full (all pages of its comments and checks), written by
   `store.write_pull`; a repository or a branch by a reconciliation of the repository. GitHub's merge state
   `UNKNOWN` is read again after 2, 4, 8, 16 and 30 seconds and then every 30 seconds (reason `mergeable`); an answer
   the base moved under is asked again at once, in the same read (`Reader.read_pull`).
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

A read is ordered by when it asked GitHub, not by when GitHub answered (follow-up of #4731 and #4777): a reconciliation
whose first page finds the repository's row held by a read that began later writes nothing more and is no
reconciliation (`store.superseded`), and a read of a pull request whose row a `pull_request` delivery wrote after
the read began writes nothing and is read again before its reconciliation counts it (`store.Written.refused`; a read
an event asked for is queued again as `pull_request`). The row's number of its newest such write says so, not a time
(`store.identity_of`; ADR-1153 lists the orders of a read and a delivery the code holds). A listed branch is compared by
the number of its newest move (`moves.newest` before the read asked), not by a time: when a push or another read moved
it since and the answer names another head or no branch (`store.BranchWritten.older`), the branch is queued again, the
blob IDs of its lists the same answer named are not kept, and the reconciliation is not marked. A check of the branch's
head is no such move, so continuous checks refuse no reconciliation, also after a push whose delivery is late or lost.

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
rate budget and nothing else, and no read of one is repeated by the other (`Reader.beside`): each owns the read of a
pull request at the database while it runs (`Reader._owned`), and with it in hand looks whether the other one has
answered it (`Reader._answered`). A queued pull request the other one read after the reason arose is done, so is one the
reconciliation found whose row has caught up meanwhile, and only the one that read it last asks again for a merge state
GitHub still computes. Each remembers the answers of its own reads alone. What the other one wrote it takes from the
stored runs when it begins a read (`store.head_runs`), so whichever of the two gets an outdated answer knows the result
that answer takes back; the hub's reader, which no reconciliation asks, then orders its next read itself (reason
`outdated`, `Reader._ask_again`). What is awaited stands in the database as well, written with the answer that took it
back (`agent_hub.pulls.awaiting`), so a reader that starts or takes the job over goes on waiting (`Reader._recall`).
A page a repository's own event asked for (reason `issues`, `push`) stays here. A reconciliation
a later one overtook is dropped, and repeated only when that one failed or was given up: each reader holds a lock of
every reconciliation it has under way (`agent_hub.pulls.underway`), named by the repository and its begin, so a slow one
is not taken for one that ended, and an older one not for the later one.

What the reconciliation then writes and no delivery had brought is a defect of the event path and logged as one
(`Reader._recovered`, `Reader._judge_moves`, `LOST_METRIC`). GitHub's IDs that a delivery took from a row are dated by
that delivery (`store.Written.unidentified`): they count as lost once the read queued with it had `QUEUED_SECONDS` to
bring them back. What a reconciliation found stays (`Found`) until a read wrote it or the row shows that nothing is
missing, also while a delivery makes the read begin again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

from agent_hub import github_access
from agent_hub.automerge import asked
from agent_hub.db import advisory
from agent_hub.db.pool import transaction
from agent_hub.features import FINDING_CLASSES, RECORDS_DECIDE
from agent_hub.pulls import (
    awaiting,
    core_repos,
    derive,
    etag_figures,
    frames,
    lists,
    metrics,
    moves,
    rules,
    store,
    told,
    underway,
)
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
from agent_hub.pulls.redbranch import told as red_told
from agent_hub.records import contained
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.pulls")
PASS_SECONDS = 1.0
GUARD_SECONDS = 600.0
"""How often a reconciliation reads `.github/pr-guard.json` of the default branch (ADR-1137 section 5)."""
LISTS_SECONDS = 300
"""How often the content of a repository's lists is read at most (ADR-2784): 12 queries per hour and repository."""
MERGEABLE_DELAYS = (2.0, 4.0, 8.0, 16.0, 30.0)
"""The waits before the merge state is read again while GitHub answers UNKNOWN; then every 30 seconds."""
OVERTAKEN_READS = 3
"""How often one read asks GitHub in all while the base moves under each answer (`Reader.read_pull`)."""
TAKE = 100
HOLDING = frozenset({"throttled", "rate_limited"})
ANSWERED = frozenset({"MERGEABLE", "CONFLICTING"})
TRIES = 3
"""The answers that may leave out a superseding run before each reconciliation stops asking for it alone; from then on
one is asked every `AGAIN_SECONDS` (`Reader._judged`)."""
AGAIN_SECONDS = 600.0
"""How old GitHub's last answer may grow while the stored CI rests on superseded runs alone, a known result is
awaited or two results of a run have no order (`Reader._judged`)."""
RETRY_SECONDS = 60.0
"""How long the hub's reader beside the timed reconciliation waits before it asks again for a result it awaits
(`Reader._ask_again`): as long as a reconciliation that runs in its own pass does."""
OWN = "SELECT pg_try_advisory_lock(hashtextextended('core_pull_read:' || %s::text, 0))"
DISOWN = "SELECT pg_advisory_unlock(hashtextextended('core_pull_read:' || %s::text, 0))"
"""The ownership of the read of one pull request beside another reader (`Reader._owned`): a session lock on a
connection of the pool, so it ends with the read, or with the process."""
OWNED_SECONDS = 60.0
"""How long a reader leaves a pull request to another one that owns its read, before it reads it all the same: a
process that stands still keeps its locks."""
LATE_SECONDS = 5.0
"""How old a change is at GitHub at least when the reconciliation reads it, to count as one the event path did not
bring (`Reader._recovered`): the delivery of a newer one may still be on its way. GitHub does not say when a branch
moved, so its delivery has as long after the reconciliation found it (`Reader._judge_moves`)."""
LOST_METRIC = "pulls_reconcile_lost"
QUEUED_SECONDS = 30.0
"""How long the read queued with a delivery may take to bring back the IDs the delivery took from the row, before they
count as lost by the event path (`Reader._recovered`): the pass under way, the queue's least interval between two reads
and the read itself. Half of the shorter period, so a reconciliation finds a lost one while it is that old."""
COVERED_SECONDS = 30.0
"""How long a dropped reconciliation waits for the later one to complete or fail, before its reader asks whether anybody
still works on that later one (`Reader._ended`): a process that ended, or a hold, leaves neither. It decides nothing by
itself. It gives a later one that could not take its lock, or that runs in a process of an older release, time to
complete. Half of the shorter period."""


class Held(Exception):
    """The guard or GitHub holds every query: the pass ends."""


@dataclass
class Reconciling:
    """A reconciliation whose pages were all answered and whose queued pull requests are not all written yet: its
    start time and the keys still to write (module docstring)."""

    started: datetime
    keys: set[Key]


Expected = tuple[str, int, str | None, datetime | None]
"""A run that is waited for: its kind and ID, its result and when it ended."""
Before = tuple[str | None, list[derive.CheckRow], awaiting.Awaited | None]
"""What the hub holds of a pull request before a read asks GitHub: its head, the head's runs and what is awaited."""


@dataclass(frozen=True)
class Answer:
    """GitHub's last answer on a pull request that this reader wrote: the head, its checks and the CI its check runs
    give (none and None before the first one). `awaited` are the stored runs a read was ordered for, until one answer
    settles all of them (`_awaiting`, `_left`), `missed` the answers since one came that was never awaited before that
    left one out or gave another CI than the stored one, and the times a stored row brought a settled one back, `at`
    when the read of the answer began, `ended` every check run of the head with its latest known result (`_known`),
    `unordered` whether a run of the head was seen with two results whose ends have no order (`_unordered`), `expected`
    all that was ever awaited on the head (`_expected`)."""

    head: str
    checks: frozenset[derive.CheckState] = frozenset()
    ci: str | None = None
    awaited: frozenset[derive.CheckRow] = frozenset()
    missed: int = 0
    at: datetime | None = None
    ended: frozenset[derive.CheckRow] = frozenset()
    unordered: bool = False
    expected: frozenset[Expected] = frozenset()
    tried: datetime | None = None
    """When the newest read that got no answer since this one ended (`Reader._ask_again`)."""
    apart: frozenset[int] = frozenset()
    """The runs of the head an answer listed without a workflow, by ID: they belong to none, as those of another App. A
    stored run without one may be of any, because a delivery does not name it."""


def _row(check: Check) -> derive.CheckRow:
    return derive.CheckRow(
        check.kind, check.workflow, check.name, check.github_id, check.conclusion, check.completed_at
    )


def _said(check: Check | derive.CheckRow) -> derive.CheckState:
    return check.kind, check.github_id, check.conclusion


def _settles(
    check: Check | derive.CheckRow,
    run: derive.CheckRow,
    checks: Collection[Check | derive.CheckRow],
    apart: frozenset[int],
) -> bool:
    """Whether the `check` an answer lists among its `checks` answers what the stored `run` is: it is that run, as
    stored or further on, or the newer one of its workflow and name, beside which GitHub's answer holds no older one. A
    run whose workflow nobody named is of the one the answer lists it under. Where the answer does not list it, it may
    be of any: a newer one of its name settles it unless the answer lists an older one beside that, which the run may
    have replaced, or an answer said that it belongs to none (`apart`, `Answer.apart`)."""
    if (check.kind, check.github_id) == (run.kind, run.github_id):
        return run.conclusion in (None, check.conclusion)
    if (check.kind, check.name) != (run.kind, run.name) or check.github_id < run.github_id:
        return False
    if run.workflow:
        return check.workflow == run.workflow
    beside = [one for one in checks if (one.kind, one.name) == (run.kind, run.name) and one.github_id <= run.github_id]
    itself = [one.workflow for one in beside if one.github_id == run.github_id]
    return check.workflow in (itself or [run.workflow]) or not (beside or run.github_id in apart)


def _ended_last(run: derive.CheckRow, known: derive.CheckRow) -> derive.CheckRow:
    """The `run` with the result of `known`, another row of it, unless its own is the one of a later end. A run has an
    earlier result or none again in an outdated row or answer, and none also once it was opened again: then the result
    of its next end counts. Of two results whose ends have no order, at the same time or without one, the known one
    stays: an answer that names the other one settles nothing, so the run is read until an answer confirms it."""
    ended, before = run.completed_at, known.completed_at
    later = run.conclusion is not None and ended is not None and before is not None and ended > before
    if known.conclusion is None or later or (run.conclusion == known.conclusion and before is None):
        return run
    return run._replace(conclusion=known.conclusion, completed_at=known.completed_at)


def _awaiting(
    awaited: frozenset[derive.CheckRow], news: Collection[derive.CheckRow], apart: frozenset[int] = frozenset()
) -> frozenset[derive.CheckRow]:
    """The runs to wait for once the stored runs `news` came beside the `awaited` ones: of each workflow and name the
    newest, because GitHub's answer holds no older one beside it, and a run of both as `news` stores it with the result
    of its last end (`_ended_last`). The same rows again change nothing. A run that belongs to no workflow (`apart`,
    `Answer.apart`) stays beside a newer one whose workflow nobody named."""
    before = {row.github_id: row for row in awaited}
    told = [_ended_last(row, before.get(row.github_id, row)) for row in news]
    stored = {row.github_id for row in news}
    newest: dict[tuple[Any, ...], derive.CheckRow] = {}
    for row in sorted([*(row for row in awaited if row.github_id not in stored), *told], key=lambda row: row.github_id):
        place = (*row[:3], row.github_id in apart)
        known = newest.get(place, row)
        newest[place] = _ended_last(row, known) if known.github_id == row.github_id else row
    return frozenset(newest.values())


def _named(run: derive.CheckRow, checks: Collection[Check], apart: frozenset[int]) -> derive.CheckRow:
    """The awaited `run` as an answer that lists `checks` names it: under its workflow there, so a later run of that
    workflow settles it, and with the result of its last end, the known one or the one listed there (`_ended_last`).
    Where the answer lists a newer run of its workflow and name instead, that one is awaited as listed."""
    for check in sorted(checks, key=lambda check: check.github_id):
        if (check.kind, check.github_id) == (run.kind, run.github_id):
            run = _ended_last(_row(check), run)
        elif _settles(check, run, checks, apart):
            run = _row(check)
    return run


def _known(before: Collection[derive.CheckRow], rows: Collection[derive.CheckRow]) -> frozenset[derive.CheckRow]:
    """The runs of `before` and `rows` that have a result, each with that of its latest end (`_ended_last`). A run keeps
    it while an answer names an earlier end with the same result, lists the run as unfinished or does not list it."""
    known = {run.github_id: run for run in before}
    for row in rows:
        known[row.github_id] = _ended_last(row, known.get(row.github_id, row))
    return frozenset(run for run in known.values() if run.conclusion is not None)


def _apart(before: frozenset[int], rows: Collection[derive.CheckRow]) -> frozenset[int]:
    """The IDs of the runs without a workflow (`Answer.apart`) after an answer with the check runs `rows`, `before` it
    those of the earlier ones: the newest answer that lists a run says it."""
    listed = {row.github_id for row in rows}
    return (before - listed) | {row.github_id for row in rows if not row.workflow}


def _taken_back(
    known: frozenset[derive.CheckRow], rows: Collection[derive.CheckRow], apart: frozenset[int] = frozenset()
) -> list[derive.CheckRow]:
    """The `known` results an answer with the check runs `rows` may be too old to name, which are to be awaited again,
    also where an answer had settled them: of a run it names with another result of no later end, or as unfinished
    (`_ended_last`), and of a run it leaves out that no newer one replaced: where it names an older one with another
    result in its place, or none and the run had failed, or no check run at all. The newer one is one of the answer that
    settles the run (`_settles`), or a known one of the same workflow and name; of two runs whose workflow nobody named
    the newer one counts, but never for a run that belongs to none (`apart`)."""
    listed = {row.github_id: row for row in rows}

    def replaced(run: derive.CheckRow) -> bool:
        place = (*run[:3], run.github_id in apart)
        return any(_settles(row, run, rows, apart) for row in rows) or any(
            other.github_id > run.github_id and (*other[:3], other.github_id in apart) == place for other in known
        )

    def back(run: derive.CheckRow) -> bool:
        row = listed.get(run.github_id)
        if row is not None:
            return row.conclusion != run.conclusion and _ended_last(row, run).conclusion == run.conclusion
        if replaced(run):
            return False
        older = [other for other in rows if derive.superseded_by(other, run)]
        if older:
            return any(other.conclusion != run.conclusion for other in older)
        return not rows or run.conclusion in derive.FAILURE

    return [run for run in known if back(run)]


def _unordered(known: Collection[derive.CheckRow], rows: Collection[derive.CheckRow]) -> bool:
    """Whether one of the check runs `rows` has another result than the same run in `known`, and their ends, at the same
    time or without one, do not say which is the later: either may be the outdated one, also once it is settled."""
    told = {row.github_id: row for row in rows}
    return any(
        (row := told.get(run.github_id)) is not None
        and None not in (row.conclusion, run.conclusion)
        and row.conclusion != run.conclusion
        and (None in (row.completed_at, run.completed_at) or row.completed_at == run.completed_at)
        for run in known
    )


def _expected(awaited: Collection[derive.CheckRow]) -> frozenset[Expected]:
    """What the `awaited` runs are waited for with. Once all of it was waited for on the head (`Answer.expected`), the
    answers without it no longer count from the start (`TRIES`): an answer may drop a run that the next one brings
    back, so what was awaited just before does not say it. A head has only so many runs and ends, so the count ends."""
    return frozenset((*_said(run), run.completed_at) for run in awaited)


def _settled(awaited: Collection[derive.CheckRow], checks: Collection[Check], apart: frozenset[int]) -> bool:
    return all(any(_settles(check, run, checks, apart) for check in checks) for run in awaited)


def _left(
    awaited: frozenset[derive.CheckRow], checks: Collection[Check], apart: frozenset[int] = frozenset()
) -> frozenset[derive.CheckRow]:
    """The `awaited` runs to wait for after an answer that lists `checks`: none once it settles all of them, else every
    one, also those it settles. Of two outdated answers each may list another run as unfinished, and the later one
    takes back what the earlier one settled. Each is awaited as the answer names it (`_named`)."""
    if _settled(awaited, checks, apart):
        return frozenset()
    return _awaiting(frozenset(), [_named(run, checks, apart) for run in awaited], apart)


def _owing(last: Answer, checks: Collection[Check]) -> tuple[frozenset[derive.CheckRow], frozenset[int]]:
    """The runs to wait for when an answer that lists `checks` comes after the `last` one, before it settles any
    (`_left`): the awaited ones and those it takes back (`_taken_back`); and the runs of no workflow (`_apart`)."""
    rows = [_row(check) for check in checks if check.kind == "check_run"]
    apart = _apart(last.apart, rows)
    return _awaiting(last.awaited, _taken_back(_known(last.ended, last.awaited), rows, apart), apart), apart


def _recalled(last: Answer, kept: awaiting.Awaited) -> Answer:
    """The memory `last` of a head with what the database says is still awaited on it (`agent_hub.pulls.awaiting`): of a
    process before this one, or of the reader beside it. Its time stands in for the one of an answer where this reader
    had none, so a result that stays away is asked for after `AGAIN_SECONDS` as well."""
    apart = last.apart | kept.apart
    awaited = _awaiting(last.awaited, kept.runs, apart)
    return replace(
        last,
        awaited=awaited,
        apart=apart,
        unordered=last.unordered or kept.unordered,
        expected=last.expected | _expected(awaited),
        at=last.at or kept.at,
    )


@dataclass(frozen=True)
class Found:
    """A pull request a reconciliation queued beside another reader (`Reader.found`)."""

    differs: Callable[[store.Stored | None], bool] | None
    """Whether a row still differs from what GitHub listed (`Reader._answered`); None where only a later read answers,
    since the reconciliation itself changed what the row rests on."""
    records: bool
    """The switch `records_decide` the row is read with (`store.stored_pulls`)."""
    unsaid: bool
    """Whether GitHub listed something a delivery says, which no delivery had brought (`_unsaid`)."""
    age: float | None = None
    """How many seconds GitHub had the change when a delivery made the read that was to write it begin again; None while
    none did. The next read judges by it, since the time until then says nothing of the event (`Reader._recovered`)."""


@dataclass(frozen=True)
class Moved:
    """A listed branch a reconciliation beside another reader found at another head (`Reader.moves`)."""

    pushed_sha: str | None
    """The head the last delivered push named then (`store.pushed_sha`)."""
    at: datetime


@dataclass(frozen=True)
class Dropped:
    """A reconciliation whose first page a later one had overtaken (`Reader.dropped`): when it began, and when it was
    dropped. Or one not begun for a read the last holder of the job left under way (`Reader._left_under_way`): when that
    read began, and None, since its lock was seen and can be asked for at once."""

    began: datetime
    at: datetime | None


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
    before: dict[UUID, float] = field(default_factory=dict)
    """When each repository was due before this process lost the job and took it back (`Reconciler.taken_back`)."""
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
    found: dict[Key, Found] = field(default_factory=dict)
    """What the reconciliation found of each pull request it queued beside another reader, until it is read."""
    refused: dict[Key, datetime] = field(default_factory=dict)
    """Since when another reader owns the read of a pull request this one wants to read (`_owned`)."""
    moves: dict[tuple[UUID, str], Moved] = field(default_factory=dict)
    """The branches found moved whose delivery may still come, by repository and name (`_judge_moves`)."""
    dropped: dict[UUID, Dropped] = field(default_factory=dict)
    """The dropped reconciliations whose later one has neither completed nor failed yet (`_judge_dropped`)."""
    repeated: set[UUID] = field(default_factory=set)
    """The repositories whose dropped reconciliation is repeated (`_judge_dropped`)."""
    under_way: underway.UnderWay = field(default_factory=underway.UnderWay)
    """The locks that say which reconciliations this reader has under way now (`_say_under_way`)."""
    asked: dict[Key, datetime] = field(default_factory=dict)
    """When this reader last asked for each pull request whose merge state it asks again (`_retry_mergeable`)."""
    overtaken: set[Key] = field(default_factory=set)
    """The pull requests whose last read wrote nothing because a delivery wrote the row after it began
    (`store.Written.refused`): queued again, and no reconciliation counts that read (`_read_owned`)."""
    answers: dict[Key, Answer] = field(default_factory=dict)
    """GitHub's last answer on each open pull request (`_judged`, `_answer`)."""
    released: datetime | None = None
    """When the first pass after the newest hold began: until then no queued read could run (`_recovered`)."""
    owed: dict[Key, datetime] = field(default_factory=dict)
    """From when on the hub's reader reads a pull request again for a result it awaits (`_ask_again`)."""
    recalled: set[UUID] = field(default_factory=set)
    """The repositories whose awaited results this reader took up from the database (`_recall`)."""

    def run(self, context: Any) -> set[UUID]:
        """One pass (module docstring); the organizations it sent the frame to."""
        self.entries = {entry.key: entry for entry in core_repos.load()}
        changed = self.turn(context)
        frames.send(changed)
        return changed

    def turn(self, context: Any) -> set[UUID]:
        """One pass on the reader's loop. However it ends, the locks are then those of the reconciliations still under
        way (`_say_under_way`): a hold, a failure and every other end of one need no unlock of their own."""
        if self.was_held:
            self.released = context.clock()
        try:
            return self.loop.run_until_complete(self._pass(context))
        finally:
            self._say_under_way(context)

    def _say_under_way(self, context: Any, *begins: underway.Read) -> None:
        """Hold the lock of every reconciliation this reader has under way now, and of no other one
        (`underway.UnderWay`): the one that `begins`, and those whose queued pull requests are all still to be read
        here, each named by its repository and its begin. One whose pull request a full queue refused, or whose
        repository is listed no more, is never completed by this reader, so it is not under way. Alone, no reader drops
        another one's page, and nothing is held (as in `_owned`)."""
        wanted = {(repo_id, one.started) for repo_id, one in self.reconciling.items() if self.queue.holds(one.keys)}
        wanted.update(begins)
        self.under_way.keep(context.pool, wanted if self.beside else set())

    async def _pass(self, context: Any) -> set[UUID]:
        now = context.clock()
        if self.scope is not None:
            self.scope.refresh_installed()  # GitHub's word on the installation, outside the transaction (ADR-1778)
        from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area

        with transaction(context.pool) as connection:
            if self.scope is not None:
                self.scope.refresh(connection)
            # before any hold: reads that fail, confirm nothing or do not run hold the proofs after a bounded time
            expired = heads.expire(connection, now)
        # a transaction of its own: each of the two takes the rows of several repositories in the order of their IDs,
        # one after the other they would not (`agent_hub.pulls.locks`, point 2)
        with transaction(context.pool) as connection:
            repos = store.listed(connection)
            ordered = sorted(repos, key=lambda repo: repo.id)
            changed = {repo.org_id for repo in ordered if self._set_state(connection, repo, now)}
        asked.repos(expired)  # after the commit: what the pages show of them is stored anew
        if changed:  # a throttled reader makes the kept facts of its repositories undecidable
            told.outdated()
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
            # each read also says of a finished head without any check why the hub does not merge it
            await outside_read.read_due(context, self._outside(context), self.scope, after=outside_merge.unchecked)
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
        self._judge_moves(context)
        if self.was_held:
            # after a hold every repository is read at once, before any queued read (ADR-1137 section 3)
            self.due = {repo.id: at for repo in repos}
            self.was_held = False
        self._first_due(context, repos, at, period)
        self._judge_dropped(context, at)
        for repo in repos:
            if self.due[repo.id] > at:
                continue
            self.due[repo.id] = max(self.due[repo.id] + period, at)
            self.dropped.pop(repo.id, None)  # this one reads what the dropped one would have
            await self._guarded(context, partial(self.reconcile, context, repo), repo, changed)

    def _first_due(self, context: Any, repos: list[store.Repo], at: float, period: float) -> None:
        """When each repository this reader does not know yet is due: one period after its last complete reconciliation,
        whichever process made it (`hub.core_repo.reconciled_at`, ADR-4716 section 3), so a takeover lets none grow
        older than a period; those never reconciled are spread over the first period. None is due sooner than it was
        before this process lost the job (`before`). One that is due at once, while a read of it that the last holder
        left is still under way (`_left_under_way`), counts from that read instead: it is remembered like the one a
        dropped reconciliation waits for (`_judge_dropped`), so it is repeated at once when that read is given up, and
        read a period after that read began at the latest. The marks are read after the locks were asked for: a read
        that completed meanwhile has given its lock back, and its mark then says when the repository is due."""
        new = [repo.id for repo in repos if repo.id not in self.due]
        if not new:
            return
        with transaction(context.pool) as connection:
            left = self._left_under_way(connection, new)
            last = store.last_reconciled(connection, new)
        for index, repo in enumerate(repos):
            if repo.id in self.due:
                continue
            due = self.before.pop(repo.id, None)
            if repo.id in last:
                due = max(min(last[repo.id].timestamp(), at) + period, at if due is None else due)
            elif due is None:
                due = at + index * period / len(repos)
            if due <= at and repo.id in left:
                self.dropped[repo.id] = Dropped(left[repo.id], None)
                due = min(left[repo.id].timestamp(), at) + period
            # overdue: now and not earlier, or the pass after it would read the repository a second time
            self.due[repo.id] = max(due, at)

    def _left_under_way(self, connection: Any, repos: list[UUID]) -> dict[UUID, datetime]:
        """The reads of these repositories another reader still has under way, by their begin: the row holds the first
        page and says no end (`store.unfinished`), and the lock of the read is held (`underway.abandoned`). A row whose
        read gave its lock back is looked at again: a still later read may have written its first page between the look
        and the question, and is then asked for (as in `_ended`)."""
        left: dict[UUID, datetime] = {}
        found = store.unfinished(connection, repos)
        while found:
            free = [repo_id for repo_id, began in found.items() if underway.abandoned(connection, repo_id, began)]
            left.update((repo_id, began) for repo_id, began in found.items() if repo_id not in free)
            again = store.unfinished(connection, free) if free else {}
            found = {repo_id: began for repo_id, began in again.items() if began != found[repo_id]}
        return left

    async def _guarded(
        self, context: Any, work: Callable[[datetime], Awaitable[bool]], repo: store.Repo, changed: set[UUID]
    ) -> bool:
        """Run one read; a hold ends the pass, any other failure is logged with its code. A read GitHub refused or that
        did not reach it is recorded on the repository with GitHub's words and the budget then (`_failed`). True when
        the read ran to its end; a failed one also drops the repository's waiting mark of a reconciliation. `work` takes
        the time the read begins, which stands in the rows it writes: its own first page never outdates its failure."""
        began = context.clock()
        try:
            if await work(began):
                changed.add(repo.org_id)
                told.outdated()  # also a read error, which no pull request's own announcement names
            return True
        except GitHubAppError as error:
            self.reconciling.pop(repo.id, None)
            if error.code != "throttled":  # the guard refused it before any request: the reader's state names it
                self._failed(context, repo, error, began)
            if error.code in HOLDING:
                raise Held from None
            LOG.warning("pulls.read repo=%s failed: %s", repo.id, error.code)
        except AnswerInvalid:
            self.reconciling.pop(repo.id, None)
            self._failed(context, repo, GitHubAppError("invalid_answer"), began)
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

    def _failed(self, context: Any, repo: store.Repo, error: GitHubAppError, began: datetime | None = None) -> None:
        """Record the failed read, which began at `began` (`store.set_read_failure`, ADR-1316 P5): the code, status and
        message of GitHub's answer, and the remaining points and reset of the guard of the repository's installation
        (`_guard_on`), of the tightest live window of its two quotas (`RateGuard.tightest`) - the time a rate limit
        names, else the window's."""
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
            store.set_read_failure(connection, repo, failure, now, began=began)
        told.outdated()
        metrics.READ_FAILURES.count(error.code)  # after the record, which is the durable one

    def _stored(
        self, context: Any, repo: store.Repo, now: datetime, *, records: bool
    ) -> tuple[dict[int, store.Stored], Any, int]:
        """The stored rows of the repository's pull requests, what the first page asks GitHub about the default branch
        - the kept tip and the heads the merge owner's proofs rest on whose time has come at `now` (`heads.wanted`,
        ADR-695 addendum of 2026-12-30) -, and the number of the newest move of a branch (`moves.newest`), all read
        before the reconciliation asks."""
        from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area

        with transaction(context.pool) as connection:
            if self.reconciles:  # an event's page at the hub's reader beside the job judges only what that one knows
                self._recall(connection, repo)
            mark = moves.newest(connection, repo.id)
            stored = store.stored_pulls(connection, repo, records=records)
            return stored, heads.wanted(connection, repo.id, now=now), mark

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

    async def reconcile(self, context: Any, repo: store.Repo, began: datetime | None = None) -> bool:
        """Read every page of a repository's open pull requests (module docstring); True when an answer changed.
        `began` is when the read began (default now). Its lock is held before GitHub is asked, so before its first page
        makes another reader drop an earlier one, and until nothing of it is left to read (`_say_under_way`). The lock
        is named by the time that page writes as `read_at`."""
        now = began or context.clock()
        # a newer reconciliation replaces the one still waiting for its reads (module docstring)
        self.reconciling.pop(repo.id, None)
        self._say_under_way(context, (repo.id, now))
        try:
            return await self._reconcile(context, repo, now)
        finally:
            self._say_under_way(context)

    async def _reconcile(self, context: Any, repo: store.Repo, now: datetime) -> bool:
        """The reads of `reconcile`, begun at `now`."""
        assert self.app is not None
        owner, name = _owner_name(repo)
        guard = now.timestamp() - self.guard_read.get(repo.id, float("-inf")) >= GUARD_SECONDS
        # the record decides (as `read_pull`'s `Context.records_decide`): the rows of comments neither count nor heal,
        # and review columns that rest on the source the switch does not count are read again (`Stored.stale_source`)
        records = self.entries.get(repo.key) is not None and context.config.features.enabled(RECORDS_DECIDE)
        stored, ask, mark = self._stored(context, repo, now, records=records)  # `now` is before the first page asks
        bases = () if self.compare_rest else ask.asked
        files = lists.specs(repo.full_name, repo.branches)
        branches, production = _listed(repo, files), _production(files)
        seen: set[int] = set()
        queued: set[Key] = set()
        cursor: str | None = None
        counting_base: str | None = None
        changed = refused = False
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
                written = self._write_first(context, repo, page, now, ask=ask, answers=answers, mark=mark)
                if written is None:
                    return False  # a reconciliation that began later has read all of this, and more recently
                changed, outdated, default_branch, refused = written
                counting_base = derive.counting_base(repo.branches, default_branch)
            for listed in page.pulls:
                seen.add(listed.number)
                # `stored` was read before the first page moved a base (`outdated`), so it does not show that by itself
                row, moved = stored.get(listed.number), listed.number in outdated
                differs = partial(
                    self._differs,
                    Key.pull(repo.id, listed.number),
                    now=now,
                    listed=listed,
                    counting_base=counting_base,
                    model_of=models,
                    records=records,
                )
                if moved or differs(row):
                    # without any stored row the hub reads the repository for the first time: no event is missing
                    found = Found(None if moved else differs, records, unsaid=bool(stored) and _unsaid(row, listed))
                    queued.add(self._find(repo, listed.number, found, row))
            if page.cursor is None:
                break
            cursor = page.cursor
        queued.update(
            self._find(repo, number, Found(_open, records, unsaid=not _taken(row)), row)
            for number, row in stored.items()
            if row.state == "open" and number not in seen
        )
        # GitHub's list names no ended one: whether the read that brings its IDs was lost, the row alone says
        queued.update(
            self._find(repo, number, Found(_unidentified, records, unsaid=False), row)
            for number, row in stored.items()
            if row.state != "open" and row.unidentified and number not in seen
        )
        # a branch that moved while GitHub was asked was queued again, and its read completes the reconciliation
        if not refused:
            self._listed_all(context, repo, now, queued, seen)
        return changed

    def _listed_all(self, context: Any, repo: store.Repo, started: datetime, queued: set[Key], seen: set[int]) -> None:
        """Every page of the reconciliation is answered: it is complete now, or once every pull request it `queued` is
        written (`_written`). The answers on pull requests GitHub no longer lists (`seen`) are forgotten, and so is
        what an earlier one found of a pull request this one did not: nothing of it is missing any more."""
        self.found = {key: one for key, one in self.found.items() if key.repo_id != repo.id or key in queued}
        self.answers = {key: last for key, last in self.answers.items() if key.repo_id != repo.id or key.number in seen}
        if queued:
            self.reconciling[repo.id] = Reconciling(started, queued)
        else:
            self._complete(context, repo, started)

    def _differs(
        self,
        key: Key,
        stored: store.Stored | None,
        *,
        now: datetime,
        listed: Listed,
        counting_base: str | None,
        model_of: Callable[[str], str | None],
        records: bool,
    ) -> bool:
        """`_differs` of the stored row as this reader judges it (`_judged`) in the reconciliation begun at `now`, also
        when it looks again whether another reader's read has answered what it found (`_answered`): a CI that still
        waits for a superseding run differs."""
        return _differs(self._judged(key, stored, now), listed, counting_base, model_of, records=records)

    def _last(self, key: Key, head_sha: str) -> Answer:
        last = self.answers.get(key)
        return last if last is not None and last.head == head_sha else Answer(head_sha)

    def _judged(self, key: Key, stored: store.Stored | None, now: datetime) -> store.Stored | None:
        """The stored pull request as `_differs` judges it at `now`: `miscounted` says whether a red CI beside the
        status of a heavy check orders a read. Where no row gives the CI (`Stored.miscounted`) it always does: an answer
        may have named a failed run beside the one that replaced it, and the next one names the newer one alone. For
        the superseding runs (`Stored.superseded_by`) it does until an answer gave this CI and one answer listed all of
        them as stored; an awaited run orders reads also when its row is gone. After `TRIES` answers without one, and
        after the one that settled the last, a read is ordered once the newest answer is `AGAIN_SECONDS` old, so no
        answer keeps a wrong CI for good. So it is for the rest of a head on which a run had two results without an
        order (`_unordered`), whichever of them is settled. A green CI is judged only then and while a failed run is
        awaited, and one of none, because the answer listed no check, while any is: an outdated answer took it back
        (`_taken_back`), and GitHub's rollup, red by the heavy check, does not show it. A read of the hub's reader that
        got no answer counts as one of the tries, and its time as that of an answer (`Answer.tried`)."""
        if stored is None:
            return stored
        last = self._last(key, stored.head_sha)
        failed = any(run.conclusion in derive.FAILURE for run in last.awaited)
        hidden = (stored.ci == "success" and failed) or (stored.ci == "none" and bool(last.awaited))
        if not stored.judged and not hidden and not last.unordered:
            return stored
        rows = [row for row in stored.judged if row.kind == "check_run"]
        if not last.unordered and _unordered(last.awaited | last.ended, rows):
            last = self.answers[key] = replace(last, unordered=True)
        runs = [row for row in rows if row.github_id in stored.superseded_by]
        shown = runs or (rows if stored.miscounted else [])
        awaited = _awaiting(last.awaited, [row for row in shown if _said(row) not in last.checks], last.apart)
        if awaited != last.awaited:
            expected = last.expected | _expected(awaited)
            # a run an answer had settled and a row brings back is a try: else two answers in turn end no count. Before
            # the first answer there is no try, and no answer whose age would order the next read
            again = last.at is not None and bool(_expected(awaited) - _expected(last.awaited))
            missed = 0 if expected != last.expected else last.missed + again
            last = self.answers[key] = replace(last, awaited=awaited, missed=missed, expected=expected)
        open_run = bool(awaited) or (bool(runs) and last.ci != stored.ci)
        newest = last.tried or last.at
        old = newest is not None and now - newest >= timedelta(seconds=AGAIN_SECONDS)
        ordered = (open_run and last.missed < TRIES) or (old and (open_run or bool(runs) or last.unordered))
        return replace(stored, miscounted=stored.miscounted or ordered)

    @staticmethod
    def _before(context: Any, repo: store.Repo, number: int) -> tuple[int, int, Before]:
        """What a read of the pull request takes from the database before it asks GitHub: the number of the newest move
        of a base (`agent_hub.pulls.moves`), the one of the row's newest write of its IDs (`store.identity_of`), and the
        stored head with its runs (`store.head_runs`) and what a reader still waits for (`awaiting.of_pull`)."""
        with transaction(context.pool) as connection:
            seen, identity = moves.newest(connection, repo.id), store.identity_of(connection, repo.id, number)
            runs = store.head_runs(connection, repo, number)
            return seen, identity, (*runs, awaiting.of_pull(connection, repo.id, number))

    def _learn(
        self,
        key: Key,
        pull: Pull,
        held: str | None,
        before: Collection[derive.CheckRow],
        *kept: awaiting.Awaited | None,
    ) -> None:
        """Remember the runs `before` the hub `held` of the head when a read of it began, once the answer `pull` on the
        same head is written over them: what a delivery or the other reader's answer wrote is known here as well, and
        what the other one, or a process that ended, still waits for (`kept`: when the read began, and now). An awaited
        run whose workflow was not known takes the one these rows name (`store.head_runs`)."""
        last = self._last(key, pull.head_sha)
        for one in kept:
            if one is not None and one.head_sha == pull.head_sha:
                last = self.answers[key] = _recalled(last, one)
        if held == pull.head_sha:
            unordered = last.unordered or _unordered(last.awaited | last.ended, before)
            ended = _known(last.ended, before)
            names = {run.github_id: run.workflow for run in ended}
            told = [run._replace(workflow=run.workflow or names.get(run.github_id, "")) for run in last.awaited]
            awaited = _awaiting(frozenset(), told, last.apart)
            self.answers[key] = replace(last, awaited=awaited, ended=ended, unordered=unordered)

    def _recall(self, connection: Any, repo: store.Repo) -> list[Key]:
        """Take up once, at the first pass of this process or of its duty, what the readers of the repository waited for
        when they wrote it (`awaiting.of_repo`), where this one has no later answer of its own. The pull requests."""
        if repo.id in self.recalled:
            return []
        found = []
        for number, kept in awaiting.of_repo(connection, repo.id).items():
            last = self._last(key := Key.pull(repo.id, number), kept.head_sha)
            if last.at is None or last.at < kept.at:
                self.answers[key] = _recalled(last, kept)
                found.append(key)
        self.recalled.add(repo.id)
        return found

    def _write(
        self,
        context: Any,
        repo: store.Repo,
        pull: Pull,
        context_of: store.Context,
        *,
        held: Before,
        cause: str,
        now: datetime,
    ) -> store.Written:
        """Write the answer `pull` of the read that began at `now` and what this reader then still waits for in one
        transaction: a process that ends right after it leaves no result nobody waits for (ADR-4716 section 3). When the
        write fails, the memory stays as it was."""
        key, effects = Key.pull(repo.id, pull.number), Effects()
        remembered = self.answers.get(key)
        try:
            with transaction(context.pool) as connection:
                written = store.write_pull(connection, repo, pull, context_of, cause=cause, now=now, effects=effects)
                if not written.refused:
                    # as it stands under the lock of the pull request: another read may have written it since `held`
                    kept = awaiting.of_pull(connection, repo.id, pull.number)
                    # also for an answer asked again at once: it took these rows' place
                    self._learn(key, pull, *held, kept)
                    self._take(key, pull, written, now)
                    if written.ci is not None:
                        awaiting.keep(connection, repo, pull.number, kept, self._awaited(key, pull, now))
        except BaseException:
            if remembered is None:
                self.answers.pop(key, None)
            else:
                self.answers[key] = remembered
            raise
        effects.flush()
        return written

    def _take(self, key: Key, pull: Pull, written: store.Written, now: datetime) -> None:
        """Remember the answer `pull` (`_answer`). One the base moved under is asked again at once and none of the
        `TRIES`, which its repeats within moments would use up, but what it takes back is awaited already."""
        if not written.overtaken:
            self._answer(key, pull, written.ci, now)
            return
        last = self._last(key, pull.head_sha)
        awaited, apart = _owing(last, pull.checks)
        self.answers[key] = replace(last, awaited=awaited, apart=apart)

    def _awaited(self, key: Key, pull: Pull, now: datetime) -> awaiting.Awaited:
        last = self._last(key, pull.head_sha) if pull.state == "open" else Answer(pull.head_sha)
        return awaiting.Awaited(pull.head_sha, last.awaited, last.apart, last.unordered, now)

    def _answer(self, key: Key, pull: Pull, ci: str | None, began: datetime) -> None:
        """Remember GitHub's answer `pull`, whose read began at `began`, once it is written with the stored CI `ci`;
        None: nothing was written."""
        if pull.state != "open":
            self.answers.pop(key, None)
        elif ci is not None:
            last = self._last(key, pull.head_sha)
            given, _ = derive.rollup(check.conclusion for check in pull.checks if check.kind == "check_run")
            rows = [_row(check) for check in pull.checks if check.kind == "check_run"]
            known = _known(last.ended, last.awaited)
            owing, apart = _owing(last, pull.checks)
            awaited = _left(owing, pull.checks, apart)
            expected = last.expected | _expected(awaited)
            news = expected != last.expected
            # an answer that first names the result now awaited did not leave it out
            left_out = bool(awaited) and not (news and _settled(awaited, pull.checks, apart))
            missed = (0 if news else last.missed) + (left_out or given != ci)
            checks = frozenset(map(_said, pull.checks))
            ended = _known(known, rows)
            unordered = last.unordered or _unordered(last.awaited | last.ended, rows)
            self.answers[key] = Answer(
                pull.head_sha, checks, given, awaited, missed, began, ended, unordered, expected, apart=apart
            )

    def _ask_again(self, context: Any, repo: store.Repo, number: int, asked: datetime | None) -> None:
        """Note when to read a pull request next on which this reader still waits for a known result, or knows two
        without an order (`owed`). The timed reconciliation orders it from the memory of its own reader (`_judged`), so
        only the hub's reader beside that one does it here, by the same rule and as often: a minute after a read, and
        from the last of the tries on `AGAIN_SECONDS` after it. `asked` is when the read just ended began, None where
        there was none, and then the time noted before stays: without an answer since then, whatever the reason, it is a
        try as well, so a read that fails every time is not repeated every minute."""
        last = self.answers.get(key := Key.pull(repo.id, number))
        waits = self.beside and not self.reconciles and last is not None and bool(last.awaited or last.unordered)
        if waits and asked is None and key in self.owed:
            return
        self.owed.pop(key, None)
        if last is None or not waits:
            return
        if asked is not None and (last.at is None or last.at < asked):
            self.answers[key] = replace(last, missed=last.missed + 1, tried=context.clock())
        with transaction(context.pool) as connection:
            row = store.stored_pulls(connection, repo, number=number).get(number)
        if row is None:
            return
        row = replace(row, miscounted=False)  # what a row alone says the reconciliation reads for
        for delay in (RETRY_SECONDS, AGAIN_SECONDS):
            due = context.clock() + timedelta(seconds=delay)
            judged = self._judged(key, row, due)
            if judged is not None and judged.miscounted:
                self.owed[key] = due
                return

    def _find(self, repo: store.Repo, number: int, found: Found, row: store.Stored | None) -> Key:
        """Queue a pull request the reconciliation found, due at once: the pass that found it reads it. What an earlier
        one found and a delivery kept from being written (`Found.age`) goes on while no read wrote the `row` since."""
        key = Key.pull(repo.id, number)
        before = self.found.get(key)
        if before is not None and before.unsaid and before.age is not None and row is not None and row.unread:
            found = replace(found, unsaid=True, age=before.age)
        if self.queue.enqueue(key, "reconcile") and self.beside:  # a full queue refused it: nothing to remember
            self.found[key] = found
        return key

    def _forget(self, key: Key) -> None:
        """The key waits for no read of this reader any more: read, answered, or refused by a full queue."""
        self.found.pop(key, None)
        self.refused.pop(key, None)

    def _ended_read(self, key: Key) -> None:
        """A read of the key ended. What the reconciliation found stays where a delivery kept it from being written
        (`Found.age`): for the read queued again, and where that one fails for the next reconciliation (`_find`)."""
        found = self.found.get(key)
        if found is None or found.age is None:
            self._forget(key)
        self.refused.pop(key, None)

    def _drop(self, context: Any, repo: store.Repo, began: datetime) -> None:
        """Remember a dropped reconciliation of the repository (`store.superseded`), which marks nothing, until it shows
        how the later one that covers it ended (`_judge_dropped`). A repeat that is dropped as well waits its period, so
        two readers never drive each other. A page an event asked the hub's reader for is not remembered; the later one
        was the reconciliation's own."""
        if not self.reconciles:
            return
        if repo.id in self.repeated:
            self.repeated.discard(repo.id)
            return
        self.dropped[repo.id] = Dropped(began, context.clock())

    def _judge_dropped(self, context: Any, at: float) -> None:
        """Repeat a dropped reconciliation only where the later one did not do its work (`store.covered`): its
        repository is due at once, not after its period, when the later one failed, or when nobody works on the later
        one any more and nothing says that it was read (`_ended`). One that completed has read all of it, so
        GitHub is not asked again; one that is still under way is waited for, however long it takes."""
        now = context.clock()
        for repo_id, one in list(self.dropped.items()):
            with transaction(context.pool) as connection:
                ended, covered = self._ended(connection, repo_id, one, now)
            if not ended:
                continue
            del self.dropped[repo_id]
            if not covered:
                self.repeated.add(repo_id)
                self.due[repo_id] = at

    def _ended(self, connection: Any, repo_id: UUID, one: Dropped, now: datetime) -> tuple[bool, bool]:
        """Whether the reconciliation that overtook `one` has ended, and whether it read the repository whole. Where the
        row says neither, its lock does from `COVERED_SECONDS` on (`underway.abandoned`): the lock of exactly the read
        whose first page the row holds (`store.covering`), since a lock of an older read says nothing of it. Where a
        still later one wrote the row meanwhile, that one covers `one` as well and is asked for: also one that wrote its
        first page between the look at the row and the question for the lock, so the row is looked at again after every
        free lock until it still names the read that was asked for. The row is then read again, since the later one may
        have marked it and given its lock back between the two looks. The lock of this reader is on another session, so
        the question sees it as well; of a dropped reconciliation it holds none (`_say_under_way`)."""
        covered = store.covered(connection, repo_id, one.began)
        if covered is None:
            if one.at is not None and now - one.at < timedelta(seconds=COVERED_SECONDS):
                return False, False
            later = store.covering(connection, repo_id, one.began)
            while later is not None:
                if not underway.abandoned(connection, repo_id, later):
                    return False, False
                asked, later = later, store.covering(connection, repo_id, one.began)
                if later == asked:
                    break
            covered = store.covered(connection, repo_id, one.began)
        return True, bool(covered)

    def _judge_moves(self, context: Any) -> None:
        """Log the branches a reconciliation found moved (`Moved`) as lost by the event path once the delivery had
        `LATE_SECONDS` to come and no push was delivered since."""
        now = context.clock()
        due = [key for key, found in self.moves.items() if now - found.at >= timedelta(seconds=LATE_SECONDS)]
        if not due:
            return
        with transaction(context.pool) as connection:
            for repo_id, branch in due:
                found = self.moves.pop((repo_id, branch))
                if store.pushed_sha(connection, repo_id, branch) != found.pushed_sha:
                    continue
                LOG.warning(
                    "metric %s repo=%s branch=%s: the reconciliation found it moved, the event path lost it",
                    LOST_METRIC,
                    repo_id,
                    branch,
                )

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
        asked.repos([repo.id])  # a confirmed chain gives proofs, a broken one takes them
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
        mark: int,
    ) -> tuple[bool, frozenset[int], str | None, bool] | None:
        """Write the repository and its listed branches from the first page, and first GitHub's answers of the default
        branch's ancestry for `ask` (`heads.answered`, which orders its reads itself); `now` is the hub's time before
        the read asked GitHub. None, and nothing of the page written, when a reconciliation that began later wrote the
        repository meanwhile (`store.superseded`). Where GitHub failed on the default branch and gave no name
        (`Page.default_read` false; Review 2 of #4558, point 3; Review 1 of #4589) the row keeps the branch it has
        under its lock (`store.write_repo`): an error never writes NULL over the branch the hub knows, nor a branch this
        read saw before over one another reader stored since (follow-up of #4589). Else whether an answer changed,
        the open pull requests into a branch found at another head (`store.write_branch`), which this reconciliation
        reads again, and the default branch the row has now, which the reconciliation counts with. Last, whether a
        listed branch moved after `mark`, the newest move before the read asked GitHub (`moves.newest`), and this answer
        names another head than the row or none (`store.BranchWritten.older`): writing that one would take the move
        back, so the branch is queued again, the blob IDs of its lists this answer named are not kept, and this
        reconciliation is not marked (ADR-3826, fourth amendment). Rows of the measuring runs that wait for the lists
        are stored anew in the same transaction (`agent_hub.measuring.renewal.seen`)."""
        from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area
        from agent_hub.measuring import renewal  # noqa: PLC0415 - the measuring runs import the pulls area

        effects = Effects()
        began = self._chain(context, repo, now, ask=ask, page=page, answers=answers, decide=False)
        with transaction(context.pool) as connection:
            store.lock_branches(connection, repo, page.branches)  # before the repository's row, as a delivery does
            if store.superseded(connection, repo, now):
                LOG.info("pulls.read repo=%s a later reconciliation has written: this page is dropped", repo.id)
                self._drop(context, repo, now)
                if began:  # what the chain kept in its own transaction stands (`_chain`)
                    heads.decide_again(repo.id)
                return None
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
            refused: set[str] = set()
            relisted = False
            store.lock_pulls(connection, repo, page.branches)
            late = moves.since(connection, repo.id, [branch.name for branch in page.branches], mark)
            for branch in page.branches:
                wrote, moved, older, listed, waits = store.write_branch(
                    connection, repo, branch, now, written=context.clock(), late=branch.name in late
                )
                changed, outdated, relisted = wrote or changed, outdated | moved, relisted or listed
                refused.update([branch.name] if older else [])
                # it moved while GitHub was asked, or a run that began since then waits for its place
                # (`sync.end_apart`): read the branch again (`store.BranchWritten`)
                if older or waits:
                    self.queue.enqueue(Key.branch_of(repo.id, branch.name), "push")
                if moved and self.beside and self.reconciles:  # the hub's reader comes here by an event alone
                    pushed = store.pushed_sha(connection, repo.id, branch.name)
                    if pushed != branch.head_sha:  # else its delivery came and did not start at the stored head
                        self.moves[repo.id, branch.name] = Moved(pushed, context.clock())
            every = lists.specs(repo.full_name, repo.branches)
            unnamed = _production(every).keys() - page.production.keys()  # GitHub failed on their values of production
            # the blob IDs GitHub named with a refused branch's older head stay unwritten, so `lists_sha` and the lists
            # stay of the same answer: the branch's next read keeps them (`store.write_branch`)
            files = tuple(file for file in every if file.branch not in refused)
            objects = {
                every[index]: (blob, page.entries[index], page.production.get(index))
                for index, blob in page.lists.items()
                if index in page.entries and index not in unnamed and every[index].branch not in refused
            }
            named = {file: lists.identity(*found) for file, found in objects.items()}
            seen, wanted = lists.see(connection, repo, files, named, now)
            wanted = tuple(lists.Wanted(item.spec, item.sha, *objects[item.spec]) for item in wanted)
            if page.branches:  # last: it holds the row of the setting
                renewal.seen(connection, repo.org_id, context.clock(), changed=seen, effects=effects)
        _views_outdated(changed or bool(outdated))
        effects.flush()
        self.repeated.discard(repo.id)
        if page.guard is not None:
            self.guard_read[repo.id] = now.timestamp()
        if began:  # GitHub named heads contained in the default branch: proofs measured against them count
            heads.decide_again(repo.id)
        if changed:  # GitHub's ID of the repository or its default branch, which a proof and the author rest on
            asked.repos([repo.id])
        for file in (each for each in files if each not in named):
            LOG.warning("pulls.read lists repo=%s %s of %s: GitHub failed", repo.id, file.list, file.branch)
        self.wanted_lists[repo.id] = wanted
        if changed or seen or relisted:  # also where a pushed head has the lists of the one before
            red_told.announce([repo.id])
        return changed or seen, outdated, default_branch, bool(refused)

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
        the repository (its next reconciliation keeps that read error). A new or refused list of develop stores the rows
        that need a person anew in the same transaction (`agent_hub.measuring.renewal.keep`)."""
        from agent_hub.dfx_app.results import BASE  # noqa: PLC0415 - the measuring runs import the pulls area
        from agent_hub.measuring import renewal  # noqa: PLC0415 - the same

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
        effects = Effects()
        for item, found in zip(wanted, parse_lists(answer, len(wanted), folders, production), strict=True):
            if found is None:
                LOG.warning("pulls.read lists repo=%s %s of %s: no blob", repo.id, item.spec.list, item.spec.branch)
                continue
            try:
                rows = lists.read(item.spec.list, found.text, found.entries, found.production, cut=found.cut)
            except lists.ListUnreadable as error:
                LOG.warning("pulls.read lists repo=%s %s of %s: %s", repo.id, item.spec.list, item.spec.branch, error)
                with transaction(context.pool) as connection:
                    lists.refuse(connection, repo, item, error.code)
                    if item.spec.branch == BASE:
                        renewal.keep(connection, repo.org_id, context.clock(), effects=effects)
                effects.flush()
                continue
            with transaction(context.pool) as connection:
                now = context.clock()
                lists.write(connection, repo, item, rows, now)
                if item.spec.branch == BASE:  # last: it holds the row of the setting
                    renewal.keep(connection, repo.org_id, now, effects=effects)
            effects.flush()
            red_told.announce([repo.id], lists=item.spec.branch == BASE)
        return True

    async def _read_queue(self, context: Any, repos: Mapping[UUID, store.Repo], changed: set[UUID]) -> None:
        """Read the due keys; a key not read because the pass ended (a hold, a failure) waits again with its
        reasons, and one another reader reads now comes with the next pass. What this reader owes itself (`owed`) is
        ordered in every pass from its time on until it was read, so neither a full queue nor a hold loses it. In its
        first pass it owes itself a read of what a process before it still waited for (`_recall`)."""
        now = context.clock()
        if self.beside and not self.reconciles:  # else the next reconciliation takes it up
            new = [repo for repo_id, repo in repos.items() if repo_id not in self.recalled]
            if new:
                with transaction(context.pool) as connection:
                    self.owed.update((key, now) for repo in new for key in self._recall(connection, repo))
        for key in [key for key, due in self.owed.items() if due <= now and key.repo_id in repos]:
            self.queue.enqueue(key, "outdated")
        pending = self.queue.take(TAKE)
        try:
            while pending:
                item = pending[0]
                repo = repos.get(item.key.repo_id)
                ended = repo is None or await self._read_owned(context, repo, item, changed)
                pending.pop(0)
                if ended:
                    self._ended_read(item.key)
                    self.queue.done(item.key)
                elif not self.queue.defer(item):
                    self._forget(item.key)
        finally:
            for item in pending:
                self.queue.done(item.key)
                if not all(self.queue.enqueue(item.key, reason) for reason in sorted(item.reasons)):
                    self._forget(item.key)

    async def _read_owned(self, context: Any, repo: store.Repo, item: Item, changed: set[UUID]) -> bool:
        """Read one due key, or find it answered, while no other reader reads it; False when one does (`_owned`)."""
        with self._owned(context, item.key) as mine:
            if mine:
                asked = None
                read = self._answered(context, repo, item)
                if not read:
                    asked = context.clock()
                    read = await self._guarded(context, partial(self._read, context, repo, item), repo, changed)
                overtaken = item.key in self.overtaken
                self.overtaken.discard(item.key)
                if read and not overtaken and item.key.kind == "pull":
                    self._written(context, repo, item.key)
                if item.key.kind == "pull":
                    # an answer a delivery overtook is asked again at once: no try
                    self._ask_again(context, repo, item.key.number, None if overtaken else asked)
        return mine

    @contextmanager
    def _owned(self, context: Any, key: Key) -> Iterator[bool]:
        """Own the read of a pull request at the database while the body runs, so of two readers that want it one asks
        GitHub and the other one then finds the answer (`_answered`). False when another reader owns it: nothing waits
        here, the key comes back. After `OWNED_SECONDS` of that it is read all the same (`store.write_pull` keeps the
        later answer). Alone, and for a repository or a branch, nothing is owned."""
        if not self.beside or key.kind != "pull":
            yield True
            return
        name = f"{key.repo_id}:{key.number}"
        with context.pool.connection() as held:
            taken = bool(held.execute(OWN, (name,)).fetchone()[0])
            held.commit()
            if not taken:
                now = context.clock()
                yield now - self.refused.setdefault(key, now) >= timedelta(seconds=OWNED_SECONDS)
                return
            try:
                yield True
            finally:
                advisory.unlock(held, DISOWN, (name,), key=name, owner="pulls.read")

    def _answered(self, context: Any, repo: store.Repo, item: Item) -> bool:
        """Whether the reader beside this one (`beside`) already read the queued pull request for every reason of
        `item`: its read began when the newest of them arose or later (`DirtyQueue.age`), or, for the merge state
        alone, after this reader's own last read, so of two readers that found GitHub still computing only the later
        one asks again. The other one then holds its next try, so this one's ends. What the reconciliation alone found
        is answered as well once the row no longer differs from what GitHub listed (`Found.differs`): the read of its
        event, under way at that time, has written it. A result this reader waits for (`_ask_again`) no read of the
        other one settles: each remembers the answers of its own."""
        if not self.beside or item.key.kind != "pull" or "outdated" in item.reasons:
            return False
        number = item.key.number
        found = self.found.get(item.key) if item.reasons == {"reconcile"} else None
        written = False
        with transaction(context.pool) as connection:
            read_at = store.read_at(connection, repo.id, number)
            if found is not None and found.differs is not None:
                row = store.stored_pulls(connection, repo, records=found.records, number=number).get(number)
                written = not found.differs(row)
        own = self.asked.get(item.key) if item.reasons == {"mergeable"} else None
        since = context.clock() - timedelta(seconds=self.queue.age(item))
        later = read_at is not None and (read_at >= since if own is None else read_at > own)
        if not later and not written:
            return False
        self.found.pop(item.key, None)  # also what a delivery kept from being written: nothing of it is missing
        self._retry_mergeable(item.key, False)
        return True

    async def _read(self, context: Any, repo: store.Repo, item: Item, began: datetime) -> bool:
        if item.key.kind != "pull":
            return await self.reconcile(context, repo, began)
        unasked = item.reasons <= {"reconcile", "mergeable", "outdated"}
        if not unasked:
            self.found.pop(item.key, None)  # an event asked for this read as well: none is missing
        by_reconcile = "reconcile" in item.reasons
        return await self.read_pull(context, repo, item.key.number, by_reconcile, began, unasked=unasked)

    async def read_pull(
        self,
        context: Any,
        repo: store.Repo,
        number: int,
        by_reconcile: bool,
        began: datetime | None = None,
        *,
        unasked: bool | None = None,
    ) -> bool:
        """Read one pull request in full and write it; True when an answer changed. `began` is when the read began
        (default now), `unasked` whether no event asked for it (default: a reconciliation's did not). An answer the base
        moved under is written without its merge state and asked again at once (`Written.overtaken`), each time as a
        read that begins then: nothing is to be waited for, since GitHub has the new tip already. After
        `OVERTAKEN_READS` answers in a row the pull request goes back into the queue without a delay (reason
        `base_moved`), so a base that never rests keeps no other read waiting."""
        changed, now = False, began or context.clock()
        alone = by_reconcile if unasked is None else unasked
        try:
            for _ in range(OVERTAKEN_READS):
                wrote, overtaken = await self._read_once(context, repo, number, by_reconcile, now, unasked=alone)
                changed, now = changed or wrote, context.clock()
                if not overtaken:
                    return changed
        except Exception:
            if changed:  # an answer before this one was written: the readers hear of it although the read failed
                frames.send({repo.org_id})
            raise
        self.queue.enqueue(Key.pull(repo.id, number), "base_moved")
        return changed

    async def _read_once(
        self, context: Any, repo: store.Repo, number: int, by_reconcile: bool, now: datetime, *, unasked: bool
    ) -> tuple[bool, bool]:
        """Ask GitHub once for the pull request in full, from `now` on, and write the answer: whether an answer changed,
        and whether the base moved after GitHub was asked (`store.Written.overtaken`), by the number of the newest move
        noted before (`agent_hub.pulls.moves`). So is the number of the row's newest write of its IDs
        (`store.identity_of`), which says whether the answer may be written at all."""
        assert self.app is not None
        owner, name = _owner_name(repo)
        seen, identity, held = self._before(context, repo, number)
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
                    return store.set_read_error(connection, repo, error, now), False
            node = pull_of(answer)
            if node is None:
                return False, False  # answered: GitHub has no such pull request, there is nothing to write
            # GitHub leaves out the list this query did not ask (its page ended before the other one's)
            page = parse_pull(node, comments=wanted["comments"], contexts=wanted["contexts"])
            pull = pull or page
            comments.extend(page.comments)
            checks.extend(page.checks)
            cursors = {"comments": page.comments_cursor, "contexts": page.checks_cursor}
            wanted = {"comments": page.comments_cursor is not None, "contexts": page.checks_cursor is not None}
        assert pull is not None
        whole = replace(pull, comments=tuple(comments), checks=tuple(checks), comments_cursor=None, checks_cursor=None)
        key, entry = Key.pull(repo.id, number), self.entries.get(repo.key)
        context_of = store.Context(
            classes_on(context),
            # the record decides only in a coordinated repository (an entry of `core_repos.json`, `coordinated`): a
            # repository the hub reads only for the overview has no records and keeps its comments
            records_decide=entry is not None and context.config.features.enabled(RECORDS_DECIDE),
            # the count of open to-dos a release contains (switch `task_todos`, `agent_hub.records.contained`)
            count_contained=contained.on(context.config.features),
            seen=seen,
            identity=identity,
        )
        cause = "reconcile" if by_reconcile else "read"
        written = self._write(context, repo, whole, context_of, held=held, cause=cause, now=now)
        found = self.found.get(key)
        if written.refused:
            self._begin_again(key, whole, now, unasked=unasked)
            return False, False
        if written.changed:  # what the read found and no delivery said, such as GitHub's late answer on a conflict
            told.announce([(repo.id, number)])
            asked.pulls([(repo.id, number)])
            if unasked:
                self._recovered(repo, whole, now, found, written.unidentified)
        if found is not None:  # told once, also when GitHub is asked again
            self.found[key] = replace(found, unsaid=found.unsaid and not written.changed, age=None)
        if written.moved:
            self._moved()
        if written.overtaken:
            # asked again at once: no later try is needed, whatever GitHub said of the merge state
            return written.changed, True
        self._read_again(key, written)
        if self.beside and written.pending:
            self.asked[key] = now
        return written.changed, False

    def _begin_again(self, key: Key, pull: Pull, began: datetime, *, unasked: bool) -> None:
        """A delivery wrote the row after the read begun at `began` with the answer `pull`: it is read again, one no
        event asked for as `reconcile`, any other as `pull_request`. What the reconciliation found keeps the age it had
        at the first such read (`Found.age`)."""
        self.overtaken.add(key)
        self.queue.enqueue(key, "reconcile" if unasked else "pull_request")
        found = self.found.get(key)
        if found is not None and found.age is None:
            self.found[key] = replace(found, age=_age(pull, began))

    @staticmethod
    def _moved() -> None:
        """A read wrote an opening, an end or a task's title no delivery said: after the commit its links' states follow
        at once, and so do the holds outside the core repositories, since a title may tie a link set `off` to its pull
        request, and it holds no other one any more."""
        from agent_hub.contexts import linkstates  # noqa: PLC0415 - the contexts area imports the pulls area
        from agent_hub.records import outside_hold  # noqa: PLC0415 - the records area imports the pulls area

        linkstates.wake_moved()
        outside_hold.wake()

    def _recovered(
        self, repo: store.Repo, pull: Pull, began: datetime, found: Found | None, unidentified: float | None
    ) -> None:
        """A read no event asked for wrote a change: where no delivery had brought it, or the read queued with a
        delivery did not, a defect of the event path, logged as one (CONTRIBUTING.md, the hard rule on events, point 6),
        once for each such read. The IDs the row had not for `unidentified` seconds are dated by the delivery that took
        them, whatever GitHub's times say: younger than `QUEUED_SECONDS`, or so soon after a hold (`released`), their
        queued read is still to come and nothing is lost. What else the reconciliation `found` is dated by GitHub: a
        change younger than `LATE_SECONDS` is only noted, since its delivery may still be on its way."""
        rested = self.released is None or began - self.released >= timedelta(seconds=QUEUED_SECONDS)
        if unidentified is not None and unidentified >= QUEUED_SECONDS and rested:
            LOG.warning(
                "metric %s repo=%s pull=%d: the reconciliation read the IDs a delivery took %d s before, the event path"
                " lost the read queued with it",
                LOST_METRIC,
                repo.id,
                pull.number,
                unidentified,
            )
            return
        if found is None or not found.unsaid:
            return
        age = _age(pull, began) if found.age is None else found.age
        if age < LATE_SECONDS:
            LOG.info("pulls.reconcile repo=%s pull=%d read a change before its event came", repo.id, pull.number)
            return
        LOG.warning(
            "metric %s repo=%s pull=%d: the reconciliation read a change GitHub had for %d s, the event path lost it",
            LOST_METRIC,
            repo.id,
            pull.number,
            age,
        )

    def _read_again(self, key: Key, written: store.Written) -> None:
        """Order the next read of a pull request whose answer left something open: the merge state, which GitHub still
        computes, or a run that began since GitHub was asked and waits for its place (`sync.end_apart`)."""
        self._retry_mergeable(key, written.pending)
        if written.waits:
            self.queue.enqueue(key, "check")

    def _retry_mergeable(self, key: Key, pending: bool) -> None:
        if not pending:
            self.retries.pop(key, None)
            self.asked.pop(key, None)
            return
        tries = self.retries.get(key, 0)
        self.retries[key] = tries + 1
        self.queue.enqueue(key, "mergeable", delay=MERGEABLE_DELAYS[min(tries, len(MERGEABLE_DELAYS) - 1)])


def _age(pull: Pull, began: datetime) -> float:
    """How many seconds GitHub had the newest change of its answer `pull` when the read of it began."""
    ended = (check.completed_at or check.started_at for check in pull.checks)
    newest = max([pull.updated_at, *(at for at in ended if at is not None)])
    return (began - newest).total_seconds()


def _review2_of_model(stored: store.Stored, records: bool) -> bool:
    """Whether the stored runs depend on the policy's Review 2 model. Off (`records` false): the pull request has a
    Review 2 comment (`Stored.review2_seen`), as before. With `records`: its current head has a Review 2 record, since
    only those count (`store.recorded_runs`) - the model a read writes is set exactly then (None without one), and a
    counted one names the head; `review2_seen` counts the records of every head, so after a push without a Review 2 it
    would stay true while a read writes no model, and order a read in every reconciliation."""
    if not records:
        return stored.review2_seen
    return stored.review2_model is not None or stored.review2_head_sha == stored.head_sha


def _open(stored: store.Stored | None) -> bool:
    """Whether the hub still holds a pull request open that GitHub no longer lists."""
    return stored is not None and stored.state == "open"


def _unidentified(stored: store.Stored | None) -> bool:
    """Whether a delivery took the node ID of the pull request and no read brought one since."""
    return stored is not None and stored.unidentified


def _taken(stored: store.Stored) -> bool:
    """Whether the newest write of the row is a delivery and the row has no node ID: the read queued with that delivery
    brings what the payload lacks, and whether it was lost the time of the delivery says (`Reader._recovered`)."""
    return stored.unidentified and stored.unread


def _unsaid(stored: store.Stored | None, listed: Listed) -> bool:
    """Whether GitHub lists a pull request the hub does not hold open, or one with another time, head, CI or number of
    comments: what a delivery says too, unlike a merge state GitHub computed or a rule of the hub that changed. GitHub's
    rollup counts the entries the stored CI leaves out (`Stored.own`, `derive.with_own`). Of a row a delivery left
    without its node ID, open or ended, nothing says it here (`_taken`)."""
    if stored is not None and _taken(stored):
        return False
    if stored is None or stored.state != "open":
        return True
    return (stored.updated_at, stored.head_sha, derive.with_own(stored.ci, stored.own), stored.comments) != (
        listed.updated_at,
        listed.head_sha,
        rules.ci_of(listed.rollup),
        listed.comments,
    )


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
    (`Stored.miscounted`). So is one whose node ID a delivery took and no read brought back (`Stored.unidentified`)."""
    # `unmodelled`: a Review 2 row of the head was written before its model was read, read it once; `unflagged`: a
    # valid Review 2 of the head with defects whose `blocks_merge` no reader wrote yet - read once more, which writes it
    # (`store.Stored.unflagged`); both also when GitHub reports the pull request unchanged
    healing = not records and (stored is not None and (stored.unmodelled or stored.unflagged))
    healing = healing or (stored is not None and stored.unidentified)  # with either source of the reviews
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
    if _unsaid(stored, listed):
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
        found.recalled.clear()  # what the other reader waited for until now
        if not apart:
            found.under_way.release()  # alone it holds none, and a stopped hub runs no further pass


def _views_outdated(changed: bool) -> None:
    """Right after the commit of the first page of a reconciliation that `changed` something: a cleared read failure or
    a moved base decides which stored views are current, so their pages follow this commit, whatever the other pages
    take and whether they fail (KONZEPT E-105)."""
    if changed:
        told.outdated()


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

"""The hub's own start of the light checks of a pull request outside the core repositories
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories"; migration
`20261224111500_pull_record_pull_light`), behind the switch `pull_records_outside_hub` (`outside_read.acting`).

Inside the core repositories the Review 1 record starts the light checks through the planner and `prflow.dispatch`.
Outside them the hub keeps no row of `hub.core_pull`, so the record marks its row of `hub.pull_record_pull` instead:

1. `mark`: a Review 1 record without a merge blocker at the row's head marks the row (`MARK`, by its primary key) in the
   transaction of the record (`agent_hub.operations.review_records.record`), once per head; a later head marks again.
2. The job `records.outside_light` reads every `INTERVAL_SECONDS` the marked rows without an outcome, the oldest first,
   in pages of `LIMIT` (`PENDING`, partial index `pull_record_pull_light_due`; `outside_write.in_pages`: rows that go on
   waiting hold back none behind them). Each row is held by its primary key without
   waiting (`HELD`, `SKIP LOCKED`) and decided from its row and the hub's own read (`outside_read`): `expired` after
   `store.LIVE_WINDOW`, `stale` when the repository is listed since, the pull request is no longer open or the row
   names another head, `no_change_yet` when the head changes no file against its base, `no_branch` when the head branch
   is not one of the repository (a fork) or does not read,
   `no_light_workflows` when the trusted `.github/pr-guard.json` names none (`lifecycle.light_workflows`) and
   `platform_ci` for a repository whose light checks the platform runs itself (`light.PLATFORM`). It waits, with no
   outcome, while the hub has not read the row yet or its read of that head is older than `outside_ready.FRESH`, while
   the provider cannot write for the row's organization, and while GitHub has not named the repositories of the
   installation of the row's account (`github_access.Scope.decides`). Otherwise the outcome `claimed` is committed
   before the call, so a start is sent at most once; a claim a stopped hub left behind is `unsettled` after
   `outside_write.STUCK` (`SETTLE`).
3. Outside every transaction, the light workflows are dispatched on the head branch with the inputs `head` and `pr`
   (`live.GitHubWriter`, kind `ci_dispatch`) through the provider's role `coordinator` and its existing operation
   `actions.dispatch` (`dfx_app.json`: `actions` write, `metadata` and `contents` read), only in a repository the
   installation reaches (`github_access.Scope.reaches`); the outcome is `done`, `refused:<code>`, which is audited once
   and shown on the pull request's page (`outside_write.settle`), or `failed`. When
   GitHub's answer stopped deciding on the repository after the claim, nothing is sent and the row waits again without
   an outcome (`live.SCOPE_UNKNOWN`, ADR-2842).

No device and no request reads or writes GitHub for it (KONZEPT E-88, E-93). Statements: `MARK` in the record's
transaction; `SETTLE`, `PENDING`, `HELD`, `outside.LISTED`, `outside_write.OWNERS`, `OUTCOME`, for a refusal those of
`outside_write.settle`, and `outside_hold.MOVED` in the job, none while GitHub is called.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from functools import partial
from typing import Any, LiteralString
from uuid import UUID

from agent_hub import github_access
from agent_hub.coordinator import light
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.jobs import Job
from agent_hub.prflow import dispatch, live, store
from agent_hub.pulls.unchanged import NO_CHANGE_YET
from agent_hub.records import outside, outside_hold, outside_read, outside_ready, outside_write
from agent_hub.records import store as records

LOG = logging.getLogger("agent_hub.records")
INTERVAL_SECONDS = 10.0
LIMIT = 20
"""The marked rows of one page (`PENDING`) and the most one pass gives an outcome (`outside_write.in_pages`)."""
CLAIMED, STALE, EXPIRED, WAIT = "claimed", "stale", "expired", "wait"
NO_BRANCH, NO_LIGHT = "no_branch", dispatch.NO_LIGHT
MARK: LiteralString = (
    "UPDATE hub.pull_record_pull SET light_head = %(head)s, light_at = %(now)s, light_outcome = NULL,"
    " updated_at = %(now)s WHERE id = %(id)s AND head_sha = %(head)s AND light_head IS DISTINCT FROM %(head)s"
)
"""The start of the light checks a clean Review 1 record of the row's head asks for, by the row's primary key, once per
head."""
PENDING: LiteralString = (
    "SELECT id, light_at FROM hub.pull_record_pull"
    " WHERE light_head IS NOT NULL AND light_outcome IS NULL AND (light_at, id) > (%s, %s)"
    " ORDER BY light_at, id LIMIT %s"
)
"""The next page of the marked rows without an outcome after a position, the oldest first (one range of
`pull_record_pull_light_due`)."""
HELD: LiteralString = (
    "SELECT id, org_id, repo, number, head_sha, state, facts, read_at, light_head, light_at, light_outcome"
    " FROM hub.pull_record_pull WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED"
)
"""One marked row by its primary key, held to the end of the claim; none while another process holds it."""
OUTCOME: LiteralString = (
    "UPDATE hub.pull_record_pull p SET light_outcome = o.name, updated_at = o.at,"
    " light_at = CASE WHEN o.name = 'done' THEN GREATEST(o.at, p.read_at) ELSE p.light_at END"
    " FROM (SELECT %s::text AS name, %s::timestamptz AS at) o WHERE p.id = %s AND p.light_head = %s"
)
"""The outcome of exactly the start the pass read, on the row by its primary key. `light_at` of a start that was sent is
the time of that or, when later, of the read the row keeps by then, also of one that began after it was sent: no read up
to then tells the checks it brings (`outside_merge._STARTED`; `outside_read.WRITE` moves it on for a read that began
before it). Every other one keeps the time it was asked for."""
UNSETTLED = "unsettled"
"""The outcome of a start a stopped hub left `claimed` (`SETTLE`): it may have been sent, so it is never sent again."""
SETTLE: LiteralString = (
    "UPDATE hub.pull_record_pull SET light_outcome = 'unsettled', updated_at = %(now)s WHERE id IN (SELECT id"
    " FROM hub.pull_record_pull WHERE light_outcome = 'claimed' AND updated_at < %(before)s ORDER BY updated_at, id"
    " LIMIT %(limit)s FOR NO KEY UPDATE SKIP LOCKED) RETURNING id"
)
"""At most `LIMIT` starts left `claimed` for longer than `outside_write.STUCK` after the row's last change (one range of
`pull_record_pull_light_claimed`): a stopped hub never recorded their outcome, so they are `UNSETTLED` and the row is no
longer busy for the reader (Review 2 of #2549)."""
_BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,255}")
"""The form of a head branch the hub dispatches on."""


def mark(connection: Any, record: Any, *, switches: Any, now: datetime) -> bool:
    """Step 1 of the module docstring for a stored review record outside the core repositories (`store.Record` with
    `outside`): whether it marked the row now. Nothing while the hub does not act there, for Review 2 or for a record
    with a merge blocker."""
    if not outside_read.acting(switches) or record.run != 1:
        return False
    if (record.counts or {}).get("merge_blocker", 0) > 0:
        return False
    params = {"id": record.repo, "head": record.head, "now": now}
    return bool(connection.execute(MARK, params).rowcount)


class Dispatches:
    """The job's writer: the light workflows of one row through the provider's role `coordinator` and its operation
    `actions.dispatch`, for the provider's own organization and a repository the installation reaches. `scope` answers
    the installation's scope and `source` the process's provider."""

    def __init__(
        self,
        scope: Callable[[], github_access.Scope | None],
        source: Callable[[], Any] | None = None,
    ) -> None:
        self._scope = scope
        self._source = shared.current if source is None else source

    def available(self, org: UUID, repo: str) -> bool:
        """The provider is ready and acts for `org`, and GitHub has named the repositories of the installation of
        `repo`'s account (`github_access.Scope.decides`), from memory only: right after a start of the hub nothing is
        refused on an empty or incomplete scope (as `outside_write._ours`)."""
        found = self._scope()
        if found is None or not found.decides(repo):
            return False
        provider = self._source()
        return provider is not None and provider.ready() and str(provider.tenant).lower() == str(org).lower()

    def write(self, write: live.Write, names: tuple[str, ...]) -> None:
        """Dispatch `names` for `write` (step 3); `live.WriteRefused` with a code when it cannot."""
        scope = self._scope()
        found = None if scope is None else scope.seen()  # both questions of one answer of GitHub
        if found is not None and not found.decides(write.repo):
            raise live.WriteRefused(live.SCOPE_UNKNOWN, unsent=True)
        if found is None or not found.reaches(write.repo):
            raise live.WriteRefused(github_access.NOT_FOUND)
        provider = self._source()
        if provider is None:
            raise live.WriteRefused(dispatch._code(shared.refusal()))
        try:
            client = provider.role(dispatch.ROLE).client(dispatch.OPERATION, write.repo, tenant=str(write.org).lower())
        except DfxAppError as error:
            raise live.WriteRefused(dispatch._code(error.code)) from None
        live.GitHubWriter(dispatch.Dispatcher._call(client), {write.repo.lower(): names}).write(write)


def _gone(connection: Any, row: Any, now: datetime) -> str | None:
    """`EXPIRED` or `STALE` for a held row whose start no longer applies (step 2), None while it does. A row the hub
    has not read yet (no state) is not stale: it waits for its first read (Review 2 of #2549)."""
    if row[9] is None or row[9] <= now - store.LIVE_WINDOW:
        return EXPIRED
    listed = outside.listed(connection, UUID(str(row[1])), str(row[2])) is not None
    closed = row[5] is not None and row[5] != "open"
    return STALE if listed or closed or row[4] != row[8] else None


def _unstartable(repo: str, facts: Mapping[str, Any]) -> str | None:
    """Why the hub starts nothing for the read `facts` of `repo` (step 2), None when it can start."""
    if facts.get(NO_CHANGE_YET) is True:
        return NO_CHANGE_YET
    branch = facts.get("head_ref")
    if not isinstance(branch, str) or _BRANCH.fullmatch(branch) is None:
        return NO_BRANCH
    if light.platform_runs(repo):
        return dispatch.PLATFORM
    return None if dispatch.names_of(facts.get("light_workflows")) else NO_LIGHT


def _decided(connection: Any, row: Any, now: datetime, writer: Dispatches) -> str:
    """Step 2 of the module docstring for a held row: an outcome, `WAIT` or `CLAIMED`."""
    gone = _gone(connection, row, now)
    if gone is not None:
        return gone
    facts = row[6] if isinstance(row[6], Mapping) else None
    if facts is None or row[7] is None or row[7] <= now - outside_ready.FRESH or facts.get("head_sha") != row[8]:
        return WAIT
    org, repo = UUID(str(row[1])), str(row[2])
    return _unstartable(repo, facts) or (CLAIMED if writer.available(org, repo) else WAIT)


def _claim(connection: Any, pending: Any, now: datetime, writer: Dispatches) -> tuple[str | None, Any]:
    """Step 2 of the module docstring: the outcome recorded or `WAIT`, with the held row of a claimed one; (None, None)
    when another process holds the row or it has an outcome since the pass read it."""
    row = connection.execute(HELD, (pending[0],)).fetchone()
    if row is None or row[10] is not None or row[8] is None:
        return None, None
    outcome = _decided(connection, row, now, writer)
    if outcome == WAIT:
        return WAIT, None
    connection.execute(OUTCOME, (outcome, now, row[0], row[8]))
    return outcome, row if outcome == CLAIMED else None


def _carried_out(row: Any, writer: Dispatches) -> str:
    """Step 3 of the module docstring, outside every transaction: the outcome of the dispatches; `WAIT` when GitHub's
    answer on the installation no longer decides on the repository, so nothing was sent and the row waits again."""
    facts = row[6]
    names = dispatch.names_of(facts.get("light_workflows"))
    write = live.Write(str(row[2]), int(row[3]), str(facts["head_ref"]), str(row[8]), "ci_dispatch", {}, org=row[1])
    try:
        writer.write(write, names)
    except live.WriteRefused as refused:
        return WAIT if refused.code == live.SCOPE_UNKNOWN else f"refused:{refused.code}"[:64]
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("records.outside_light repo=%s number=%d failed", write.repo, write.number)
        return "failed"
    return "done"


def _one(pool: Any, pending: Any, clock: Callable[[], datetime], writer: Dispatches) -> str:
    """Steps 2 and 3 of the module docstring for one marked row; the name it is counted by. Each commit that changes
    what is known of the start wakes the holds at once (`outside_hold.wake`), since it changes what a head lacks: a slow
    call of this row or of a later one keeps no page waiting (KONZEPT E-105). The outcome has the time after the call,
    not the one the pass began at."""
    try:
        with outside_hold.announced(pool) as connection:
            outcome, row = _claim(connection, pending, clock(), writer)
            owner = () if row is None else outside_write.owner_of(connection, row[0])
        if outcome not in (None, WAIT):
            outside_hold.wake()
            outside.wake_read()
        if row is not None:
            outcome = _carried_out(row, writer)
            key, now = (row[0], row[8]), clock()
            with outside_hold.announced(pool) as connection:  # `WAIT` has no outcome: a later pass takes the row again
                kept = None if outcome == WAIT else outcome
                outside_write.settle(connection, OUTCOME, key, kept, records.LIGHT_REFUSED, now=now, owner=owner)
            outside_hold.wake()
            outside.wake_read()
    except Exception:  # one start's failure is logged and never stops the others; a claim is never run again
        LOG.exception("records.outside_light row=%s failed", pending[0])
        outcome = "error"
    return "locked" if outcome is None else outcome


def run_pass(pool: Any, clock: Callable[[], datetime], writer: Dispatches) -> dict[str, int]:
    """One pass (module docstring): the stuck claims (`SETTLE`), then the waiting starts; the count of each outcome."""
    now = clock()
    with transaction(pool) as connection:
        settled = connection.execute(SETTLE, {"now": now, "before": now - outside_write.STUCK, "limit": LIMIT})
        unsettled = len(settled.fetchall())
    if unsettled:
        outside_hold.wake()
        outside.wake_read()
    counted: dict[str, int] = {UNSETTLED: unsettled} if unsettled else {}
    waits = (WAIT, "locked")
    carry = partial(_one, pool, clock=clock, writer=writer)
    outside_write.in_pages(pool, PENDING, LIMIT, carry, waits=waits, counted=counted)
    if counted:
        LOG.info("records.outside_light %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass while the hub acts outside the core repositories (module docstring); off, nothing."""
    if not outside_read.acting_in(context):
        return {}
    config = context.config
    return run_pass(context.pool, context.clock, Dispatches(lambda: github_access.scope_for(config)))


JOBS = (Job("records.outside_light", INTERVAL_SECONDS, sweep, initial_delay_seconds=INTERVAL_SECONDS),)

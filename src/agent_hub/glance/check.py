"""The job `glance.stages`: the stages of the merged core pull requests, checked at GitHub in the background.

Every `PASS_SECONDS`, while the feature `task_glance` is on, one hub process (an advisory lock) does one pass:

1. **Reverts** (no call to GitHub): a merged pull request whose title is GitHub's revert title of another merged pull
   request of the same repository and base (`Revert "<title>"`) that was merged before it is written to
   `hub.core_pull_revert` (append-only). A title the hub stores cut at 300 characters matches nothing: the hub claims
   no revert it cannot read.
2. **Stages**, only with the hub's GitHub App (ADR-1137 section 2) and only while its rate guard is `ok` (at least
   1,000 remaining points; below that, in `slow` and `throttled`, the job yields the budget to the pull reader and
   asks again before every pull request; budget at `TAKE`): the
   `TAKE` due pull requests of a listed repository without a read error that need it most - merged, into a branch of
   its flow that has a later branch, merged within `HORIZON`, and linked to a task (a `hub.core_pull_task` row or a
   title with a task prefix). A pull request is due while it has no stage row; while a stage is not reached and
   something it was decided on changed since its check: its branch's head moved (`hub.core_branch.head_sha` differs
   from `branch_sha`, the head the check saw; a row without one, after a check GitHub answered no head for, never
   counts as moved), or the hub stored the merge of a release pull request into its branch, merged after the pull
   request, at or after the check (a `merged` row of `hub.core_pull_change`: the check may have seen the branch head
   of a squash- or rebase-merged release before the hub stored that release as merged, so the release was not among
   the candidates of `stages.decide`; `STORE_SLACK` before the check still counts, since a change row carries the time
   its hand-off started, not the time it was committed). These are the only ways an `outstanding` stage can change,
   and each happens once per release, so they cost no more than the releases. A stage is also due while it is
   `unknown` and was checked `RECHECK` ago (an `outstanding` one only when the hub knows no head of its branch or its
   check saw none).
   The order is the need, so no pull request starves behind newer ones: never checked first (the newest merge first),
   then a moved branch head or a newly stored release, then the oldest check of a stage not reached.
   Its merge commit is asked once and kept in its rows; `agent_hub.glance.stages.decide` decides every later branch,
   and the rows of `hub.core_pull_stage` are written (a re-check that changes only its time and the head it saw
   keeps no version: bump columns of `hub.keep_row()`).
   A refusal of the rate guard or a rate limit ends the pass; any other failure of GitHub keeps what the rows of a
   pull request say (`touch`: their check time moves and their seen head becomes none, so a failed check of a moved
   branch is asked again only after `RECHECK`, never in every pass) and writes `unknown` without a seen head with the
   reason (`not_installed`, `forbidden`, `compare_failed`) for one that has none.
3. **Frames**: every task linked to a pull request whose stages or revert changed gets its `task` frame (the task row)
   after the commit, so an open task page reads its glance again.

The App: the job reads with the pull reader's client (`agent_hub.pulls.reader.app_of`): the one App's role `reader`
with `AGENT_HUB_DFX_APP_*` once its key arrived (ADR-1759 section 7), else the reader App of ADR-1137
(`HubConfig.github_app`); without a client the job checks no stage and every unchecked stage reads
`reader_not_configured` (`agent_hub.glance.read`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

import psycopg

from agent_hub import github_access, repo_names
from agent_hub.crypto.ids import uuid7
from agent_hub.db import advisory
from agent_hub.db.pool import transaction
from agent_hub.features import TASK_GLANCE
from agent_hub.glance import stages
from agent_hub.glance.github import AppSource, GraphQL
from agent_hub.pulls import core_repos, etag_figures
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, named
from agent_hub.pulls.reader import app_of as reader_app_of
from agent_hub.records import contained
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.glance")
Connection = psycopg.Connection[Any]
PASS_SECONDS = 150.0
TAKE = 5
"""Pull requests checked per pass. A pull request costs at most 5 GraphQL queries of about 1 point each (its merge
commit once, then per later branch one comparison and one for a carrying release's commit), so a pass costs at most
about 25 points and the job at most 24 * 25 = 600 points an hour: with the pull reader's 4,320 points at 120 pushes an
hour (ADR-1137 section 3) 4,920 of the 5,000, and nothing at all while the guard is not `ok` (`run_pass`)."""
RECHECK = timedelta(minutes=30)
STORE_SLACK = timedelta(minutes=1)
"""How long before a stage's check a stored release merge still makes it due (module docstring, point 2): the `at` of a
change row is the hand-off's time, taken when its transaction starts, so a merge committed after the check read the
releases can carry a time a little before the check's. One minute covers that transaction and costs at most one more
check of the stage per release, since the passes are `PASS_SECONDS` apart."""
HORIZON = timedelta(days=90)
LOCK_KEY = 1175_0001
HOLDING = frozenset({"throttled", "rate_limited"})
REASONS = {"not_found": "not_installed", "forbidden": "forbidden"}
"""The stage reason of a failure of GitHub on the repository; every other failure is `compare_failed`."""
MATERIAL = ("state", "via", "reached_at", "reason", "release_number", "merge_sha", "carrier_sha")
"""The columns whose change is a change of the stage (the others are its check time and the head it saw)."""


class Guard(Protocol):
    """The App's rate guard (`agent_hub.pulls.github_app.RateGuard`): its state now (`ok`, `slow` below 1,000
    remaining points, `throttled`)."""

    def state(self, now: float) -> str: ...


class App(GraphQL, Protocol):
    """What the job needs of the App client (`agent_hub.pulls.github_app.GitHubApp`)."""

    @property
    def guard(self) -> Guard: ...


@dataclass(frozen=True)
class Due:
    """A merged pull request to check, with its repository and the flow of its branches."""

    org_id: UUID
    repo_id: UUID
    full_name: str
    number: int
    base: str
    merged_at: datetime
    flow: tuple[str, ...]


@dataclass
class _State:
    """The App client and the event loop of this hub process (the client's token and lock belong to one loop)."""

    app: GitHubApp | None = None
    scope: github_access.Scope | None = None
    """The authorized scope of the organization whose installation `app` is (ADR-1778): a pass checks only the due
    pull requests of that organization's repositories it covers; `app_of` always sets it with the client."""
    made: bool = False
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)


STATE = _State()


def app_of(context: Any) -> GitHubApp | None:
    """The App client of this process, made once from the configuration as the pull reader makes its own
    (`agent_hub.pulls.reader.app_of`: the one App's role `reader` with `AGENT_HUB_DFX_APP_*`, else the reader App of
    ADR-1137), with the scope of the installation it reads with (`agent_hub.github_access`, ADR-1778; module
    docstring); while the one App's key has not arrived from the secrets socket there is none yet, and the next pass
    asks again (ADR-1759 section 7)."""
    if not STATE.made or (STATE.app is None and getattr(context.config, "dfx_app", None) is not None):
        STATE.app = named(reader_app_of(context.config), etag_figures.STAGES)
        STATE.scope = github_access.scope_of(context)
        STATE.made = True
    return STATE.app


def flows() -> dict[str, tuple[str, ...]]:
    """The flow of every entry of `core_repos.json` by its key (`owner/name` in lower case, or `alias:<alias>`)."""
    return {entry.key: entry.branches for entry in core_repos.load()}


def _flow(found: Mapping[str, tuple[str, ...]], full_name: str, alias: str | None) -> tuple[str, ...]:
    return repo_names.entry(found, f"alias:{alias}" if alias is not None else full_name) or ()


_REPOS = (
    "SELECT id, org_id, full_name, alias FROM hub.core_repo"
    " WHERE unlisted_at IS NULL AND full_name IS NOT NULL AND read_error IS NULL AND coordinated"
)
"""The repositories whose stages are checked: the listed core repositories (a repository the hub reads only for the
overview of ADR-1516 has no flow and is left out)."""
_DUE = (
    "SELECT p.repo_id, p.number, p.base, p.merged_at FROM hub.core_pull p"
    " CROSS JOIN LATERAL (SELECT count(s.id) AS checked,"
    # a stage not reached whose branch head moved since the head its check saw (a release may have carried the
    # change); a row without a seen head (a failed check) never counts as moved
    " COALESCE(bool_or(s.state <> 'reached' AND ((s.branch_sha IS NOT NULL AND b.head_sha IS NOT NULL"
    " AND b.head_sha <> s.branch_sha)"
    # or one whose check may not have known a release into its branch: the hub stored the release's merge at or
    # after the check (index `core_pull_change_merged`)
    " OR EXISTS (SELECT 1 FROM hub.core_pull r JOIN hub.core_pull_change c ON c.repo_id = r.repo_id"
    " AND c.number = r.number AND c.kind = 'merged' AND c.at + %(slack)s >= s.checked_at"
    " WHERE r.repo_id = s.repo_id AND r.state = 'merged' AND r.release AND r.base = s.branch"
    " AND r.merged_at >= p.merged_at))), false) AS moved,"
    # an unknown stage, or an outstanding one whose head the hub or its last check does not know, checked `RECHECK` ago
    " COALESCE(bool_or(s.checked_at <= %(due)s AND (s.state = 'unknown'"
    " OR (s.state = 'outstanding' AND (b.head_sha IS NULL OR s.branch_sha IS NULL)))), false) AS stale,"
    " min(s.checked_at) FILTER (WHERE s.state <> 'reached') AS oldest"
    " FROM hub.core_pull_stage s LEFT JOIN hub.core_branch b ON b.repo_id = s.repo_id"
    " AND b.name = s.branch AND b.unlisted_at IS NULL"
    " WHERE s.repo_id = p.repo_id AND s.number = p.number) n"
    " WHERE p.state = 'merged' AND p.merged_at >= %(horizon)s"
    " AND (p.repo_id::text || ':' || p.base) = ANY(%(keys)s)"
    " AND (p.title ~ '^[0-9a-f]{8} - '"
    " OR EXISTS (SELECT 1 FROM hub.core_pull_task x WHERE x.repo_id = p.repo_id AND x.number = p.number))"
    " AND (n.checked = 0 OR n.moved OR n.stale)"
    " ORDER BY n.checked = 0 DESC, n.moved DESC, n.oldest ASC NULLS FIRST, p.merged_at DESC, p.number DESC"
    " LIMIT %(take)s"
)


def due(
    connection: Connection,
    now: datetime,
    found: Mapping[str, tuple[str, ...]],
    take: int = TAKE,
    permits: Callable[[Any, str], bool] | None = None,
) -> list[Due]:
    """The pull requests to check now (module docstring, point 2), in the order of their need: never checked (the
    newest merge first), then those whose branch head moved or whose branch got a newly stored release since the
    check, then the oldest check first. `permits` (the installation's `Scope.permits`, ADR-1778) leaves out every
    repository outside the organization's scope before the statement, so `take` counts only pull requests the pass
    may check and none outside it holds the top of the order."""
    repos: dict[UUID, tuple[UUID, str, tuple[str, ...]]] = {}
    keys: list[str] = []
    for repo_id, org_id, full_name, alias in connection.execute(_REPOS).fetchall():
        if permits is not None and not permits(org_id, str(full_name)):
            continue
        flow = _flow(found, str(full_name), alias)
        repos[repo_id] = (org_id, str(full_name), flow)
        keys += [f"{repo_id}:{branch}" for branch in flow[:-1]]
    if not keys:
        return []
    params = {"horizon": now - HORIZON, "keys": keys, "due": now - RECHECK, "take": take, "slack": STORE_SLACK}
    return [
        Due(repos[repo_id][0], repo_id, repos[repo_id][1], int(number), str(base), merged_at, repos[repo_id][2])
        for repo_id, number, base, merged_at in connection.execute(_DUE, params).fetchall()
    ]


def releases(connection: Connection, repo_id: UUID) -> list[stages.Release]:
    """The merged release pull requests of the repository."""
    found = connection.execute(
        "SELECT number, base, head, head_sha, merged_at FROM hub.core_pull"
        " WHERE repo_id = %s AND state = 'merged' AND release AND merged_at IS NOT NULL ORDER BY merged_at, number",
        (repo_id,),
    ).fetchall()
    return [stages.Release(int(n), str(b), str(h), str(sha), at) for n, b, h, sha, at in found]


def stored(connection: Connection, repo_id: UUID, number: int) -> dict[str, dict[str, Any]]:
    """The stage rows of a pull request by branch."""
    names = ("id", *MATERIAL, "branch_sha", "checked_at")
    found = connection.execute(
        f"SELECT branch, {', '.join(names)} FROM hub.core_pull_stage WHERE repo_id = %s AND number = %s",
        (repo_id, number),
    ).fetchall()
    return {str(row[0]): dict(zip(names, row[1:], strict=True)) for row in found}


def write(
    connection: Connection,
    pull: Due,
    merge_sha: str | None,
    outcomes: Iterable[stages.Outcome],
    now: datetime,
    *,
    count_contained: bool = False,
) -> bool:
    """Write the outcomes as the stage rows of the pull request; True when a stage changed (module docstring). With
    `count_contained` (switch `task_todos` on), a stage row that is new or whose state changed queues the count of the
    repository's release pull requests as the last statement (`agent_hub.records.contained.queue_repo`)."""
    before = stored(connection, pull.repo_id, pull.number)
    changed = staged = False
    for outcome in outcomes:
        values = {
            "state": outcome.state,
            "via": outcome.via,
            "reached_at": outcome.reached_at,
            "reason": outcome.reason,
            "release_number": outcome.release_number,
            "merge_sha": merge_sha,
            "carrier_sha": outcome.carrier_sha,
        }
        old = before.get(outcome.branch)
        if old is None:
            connection.execute(
                "INSERT INTO hub.core_pull_stage (id, org_id, repo_id, number, branch, state, via, reached_at, reason,"
                " release_number, merge_sha, carrier_sha, branch_sha, checked_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    uuid7(int(now.timestamp() * 1000)),
                    pull.org_id,
                    pull.repo_id,
                    pull.number,
                    outcome.branch,
                    *values.values(),
                    outcome.branch_sha,
                    now,
                ),
            )
            changed = staged = True
            continue
        moved = any(old[name] != value for name, value in values.items())
        changed = changed or moved
        staged = staged or old["state"] != outcome.state
        names = [*(MATERIAL if moved else ()), "branch_sha", "checked_at"]
        params = [*(values.values() if moved else ()), outcome.branch_sha, now, old["id"]]
        connection.execute(
            f"UPDATE hub.core_pull_stage SET {', '.join(f'{name} = %s' for name in names)} WHERE id = %s", params
        )
    if count_contained and staged:
        contained.queue_repo(connection, pull.repo_id, now)
    return changed


def touch(connection: Connection, pull: Due, now: datetime) -> None:
    """A failed check (module docstring, point 2): the rows keep what they say, their check time moves and the head
    their check saw is none (`branch_sha` NULL: GitHub answered no head), so the pull request is not due as moved and
    comes back after `RECHECK`."""
    connection.execute(
        "UPDATE hub.core_pull_stage SET checked_at = %s, branch_sha = NULL WHERE repo_id = %s AND number = %s",
        (now, pull.repo_id, pull.number),
    )


_REVERTS = (
    "SELECT r.org_id, r.repo_id, o.number, r.number FROM hub.core_pull r"
    " JOIN LATERAL (SELECT o.number FROM hub.core_pull o WHERE o.repo_id = r.repo_id AND o.state = 'merged'"
    " AND o.base = r.base AND o.merged_at < r.merged_at AND 'Revert \"' || o.title || '\"' = r.title"
    " ORDER BY o.merged_at DESC, o.number DESC LIMIT 1) o ON true"
    " WHERE r.state = 'merged' AND r.title LIKE 'Revert \"%\"'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_revert v WHERE v.repo_id = r.repo_id AND v.by_number = r.number)"
    " ORDER BY r.merged_at, r.number LIMIT 100"
)


def reverts(connection: Connection, now: datetime) -> list[tuple[UUID, int]]:
    """Write the reverts found (module docstring, point 1); the pull requests that were reverted."""
    found: list[tuple[UUID, int]] = []
    for org_id, repo_id, number, by_number in connection.execute(_REVERTS).fetchall():
        connection.execute(
            "INSERT INTO hub.core_pull_revert (id, org_id, repo_id, number, by_number, found_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (uuid7(int(now.timestamp() * 1000)), org_id, repo_id, number, by_number, now),
        )
        found.append((repo_id, int(number)))
    return found


def linked_tasks(connection: Connection, pulls: Iterable[tuple[UUID, int]]) -> list[tuple[UUID, UUID]]:
    """(org, task) of every task linked to one of the pull requests: by a `hub.core_pull_task` row, or by the title's
    task prefix when exactly one task of the organization has it (ADR-1137 section 6)."""
    wanted = sorted(set(pulls))
    if not wanted:
        return []
    params = {"repos": [repo for repo, _ in wanted], "numbers": [number for _, number in wanted]}
    found = connection.execute(
        "WITH w(repo_id, number) AS (SELECT * FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]))"
        " SELECT DISTINCT t.org_id, t.id FROM w JOIN hub.core_pull_task x ON x.repo_id = w.repo_id"
        " AND x.number = w.number JOIN hub.task t ON t.id = x.task_id"
        " UNION SELECT m.org_id, m.id FROM w JOIN hub.core_pull p ON p.repo_id = w.repo_id AND p.number = w.number"
        " JOIN LATERAL (SELECT mt.org_id, mt.id, count(*) OVER () AS n FROM hub.task mt"
        " WHERE p.title ~ '^[0-9a-f]{8} - '"
        " AND mt.id BETWEEN (substr(p.title, 1, 8) || '-0000-0000-0000-000000000000')::uuid"
        " AND (substr(p.title, 1, 8) || '-ffff-ffff-ffff-ffffffffffff')::uuid AND mt.org_id = p.org_id LIMIT 2) m"
        " ON m.n = 1",
        params,
    ).fetchall()
    return sorted({(org, task) for org, task in found}, key=str)


def announce(connection: Connection, effects: Effects, pulls: Iterable[tuple[UUID, int]]) -> list[UUID]:
    """Record the `task` frame of every task linked to the pull requests (module docstring, point 3)."""
    tasks: list[UUID] = []
    for org_id, task_id in linked_tasks(connection, pulls):
        row = rows.task_json(connection, task_id)
        if row is not None:
            effects.org_frame(org_id, "task", row)
            tasks.append(task_id)
    return tasks


async def _check(app: App, context: Any, pull: Due, now: datetime) -> bool:
    """Check one pull request (module docstring, point 2); True when a stage changed. Raises `GitHubAppError` with
    a holding code (the pass ends)."""
    counted = contained.on(context.config.features)
    with transaction(context.pool) as connection:
        before = stored(connection, pull.repo_id, pull.number)
        found = releases(connection, pull.repo_id)
    source = AppSource(app, pull.full_name)
    known = next((row["merge_sha"] for row in before.values() if row["merge_sha"] is not None), None)
    try:
        merge_sha = known or (await source.ask([], [pull.number])).merges.get(pull.number)
        previous = {branch: row["reached_at"] for branch, row in before.items() if row["reached_at"] is not None}
        outcomes = await stages.decide(
            source,
            flow=pull.flow,
            base=pull.base,
            merge_sha=merge_sha,
            merged_at=pull.merged_at,
            releases=found,
            previous=previous,
            now=now,
        )
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        with transaction(context.pool) as connection:
            if before:
                touch(connection, pull, now)
                return False
            reason = REASONS.get(error.code, "compare_failed")
            failed = [stages.Outcome(b, "unknown", reason=reason) for b in stages.later_branches(pull.flow, pull.base)]
            return write(connection, pull, None, failed, now, count_contained=counted)
    with transaction(context.pool) as connection:
        return write(connection, pull, merge_sha, outcomes, now, count_contained=counted)


def _spare(app: App, now: datetime) -> bool:
    """Whether the App's budget has room for the job: only while the guard is `ok`. Below 1,000 remaining points
    (`slow`, where the pull reader stretches its reconciliation) and while `throttled` the job sends nothing and leaves
    the rest to the reader (ADR-1137 section 3); the guard's state is read again before every pull request."""
    return app.guard.state(now.timestamp()) == "ok"


def run_pass(context: Any, app: App | None) -> list[UUID]:
    """One pass (module docstring); the tasks that got their frame."""
    now = context.clock()
    effects = Effects()
    changed: list[tuple[UUID, int]] = []
    with transaction(context.pool) as connection:
        changed += reverts(connection, now)
    if app is not None and _spare(app, now):
        if STATE.scope is not None:
            STATE.scope.refresh_installed()  # GitHub's word on the installation, outside the transaction (ADR-1778)
        with transaction(context.pool) as connection:
            if STATE.scope is not None:
                STATE.scope.refresh(connection)  # one keyed statement per pass (ADR-1778)
            # the scope before the statement's limit, never after it (ADR-1778)
            pulls = due(connection, now, flows(), permits=None if STATE.scope is None else STATE.scope.permits)
        for pull in pulls:
            if not _spare(app, context.clock()):
                LOG.info("glance.stages yields: the GitHub App's budget is below its slow mark")
                break
            try:
                if STATE.loop.run_until_complete(_check(app, context, pull, now)):
                    changed.append((pull.repo_id, pull.number))
            except GitHubAppError:
                LOG.info("glance.stages held by the rate guard of the GitHub App")
                break
    with transaction(context.pool) as connection:
        tasks = announce(connection, effects, changed)
    effects.flush()
    return tasks


def check_stages(context: Any) -> list[UUID]:
    """The job `glance.stages`: one pass while the feature is on, in one hub process at a time."""
    if not context.config.features.enabled(TASK_GLANCE):
        return []
    with context.pool.connection() as connection:
        locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
        if locked is None or not locked[0]:
            return []
        try:
            return run_pass(context, app_of(context))
        finally:  # a failed unlock closes the connection, so the lock never stays on a pooled one
            advisory.unlock(
                connection, "SELECT pg_advisory_unlock(%s)", (LOCK_KEY,), key=LOCK_KEY, owner="glance.stages"
            )

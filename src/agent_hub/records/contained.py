"""The count of open to-dos of the tasks a release pull request contains (docs/platform/pull-request-records.md,
"Releases"; migrations `20261224090000_release_todos_due` and `20261224090001_release_todos_due_requests`), behind the
switch `task_todos`.

The count is information only: open to-dos never hold a release, and nothing reads `hub.core_pull.contained_open_todos`
for a merge or a release (the merge assessment and the stored decision name neither the column nor this module). The
page of a release pull request reads the kept column (`agent_hub.records.store.PULL_OF`); no request counts.

**What a release contains.** An open release pull request R (`release`, `state` `open`) of a repository contains the
merged pull requests P of that repository whose stage row for R's base (`hub.core_pull_stage`, kept by the job
`glance.stages`) is `outstanding` and that are on R's head: P was merged into R's head (`P.base = R.head`), or P's stage
row for R's head is `reached` (a change merged into `develop` that a release reached `staging` with is on `staging`, so
the release from `staging` into `main` contains it). The tasks it contains are the tasks linked to those P
(`hub.core_pull_task`, each once), and its count is the sum of their kept `hub.task.open_todos`, 0 without one.

**The queue** (`hub.release_todos_due`, one row per repository): while the switch is on, the transaction that changes
what a count depends on queues its repository after its last write of a task, a pull request or a link - the lock
order of every writer, the task's row, then the pull request's row, then the queue's row - in one statement each
(`ON CONFLICT` on the key: a new request time, the counter of requests `requests` one higher, open again; a new row
starts at 0):

- `TASK`: a change of a task's count of open to-dos (`agent_hub.records.store`): every repository the task has a link
  in (`core_pull_task_task`);
- `REPO`: a stage row that is new or whose state changed (`agent_hub.glance.check.write`); a release pull request
  that is new or whose state, base or head changed (`release_moved`), and a new title link of a merged pull request
  (`agent_hub.pulls.tasks.link_title`), both at the end of the writer of the pull request (the reader's
  `agent_hub.pulls.store.write_pull`, the hand-off's `agent_hub.pulls.handoff.write_pull`);
- `LINKED`: a new task link of a merged pull request a device named (`agent_hub.pulls.tasks.link_operation`), at the
  end of the involvement row's transaction (`agent_hub.contexts.involvement.register`), after its audit row and link.

Off, none of them runs: the callers pass `on(switches)` as a flag and run not one statement more.

**The job** `records.contained` (`count`, every `PASS_SECONDS`, only while the switch is on) reads at most `TAKE` open
rows with their counter, the oldest request first (`DUE`, index `release_todos_due_open`), and counts each repository in
a short transaction of its own: a try lock of the repository (`CLAIM`, a transaction-level advisory lock that no writer
takes, so two hub processes never count one repository at once and no writer waits for it), the count of every open
release pull request of the repository in one statement that writes only a changed count (`COUNT`: the open release
pull requests by `core_pull_open_release`, the outstanding stages of their base by `core_pull_stage_outstanding`, each
pull request and its links by their keys, the tasks by their primary key), and the mark (`DONE`): counted only when the
row's counter is still the one it read, so a request that came during the count stays open and is counted by the next
pass - also one with the same request time as the one read (two writers on one clock, a coarse clock), which a
comparison of request times would take for the request already counted. `requested_at` only orders the open rows. The
queue's row is written after the pull request's rows, as by every writer, so no cycle of locks forms; a lock on the
queue's row before the count (`FOR UPDATE SKIP LOCKED`) would be taken before the pull request's rows, against that
order. A release pull request that is no longer open keeps its last count: nothing resets it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import TASK_TODOS
from agent_hub.pulls.derive import RELEASE_HEADS

PASS_SECONDS = 10.0
TAKE = 50
"""Repositories counted per pass at most: three statements each, every one within the bound."""

_UPSERT: LiteralString = (
    " ON CONFLICT (repo_id) DO UPDATE SET requested_at = EXCLUDED.requested_at, requests = q.requests + 1,"
    " counted_at = NULL"
)
"""A request of a queued repository: the newest request time, the counter one higher, open again (`DONE`)."""
TASK: LiteralString = (
    "INSERT INTO hub.release_todos_due AS q (repo_id, org_id, requested_at) SELECT r.id, r.org_id, %(now)s"
    " FROM hub.core_repo r WHERE r.id IN (SELECT x.repo_id FROM hub.core_pull_task x WHERE x.task_id = %(task)s)"
    " ORDER BY r.id" + _UPSERT
)
"""Every repository the task has a link in, each once (the links by `core_pull_task_task`, the repositories by their
primary key), in the order of their keys, so two writers that queue several repositories lock their rows in one order:
a change of the task's count of open to-dos."""
REPO: LiteralString = (
    "INSERT INTO hub.release_todos_due AS q (repo_id, org_id, requested_at) SELECT r.id, r.org_id, %(now)s"
    " FROM hub.core_repo r WHERE r.id = %(repo)s" + _UPSERT
)
"""The repository (primary key): a stage row or a release pull request of it changed."""
LINKED: LiteralString = (
    "INSERT INTO hub.release_todos_due AS q (repo_id, org_id, requested_at) SELECT p.repo_id, p.org_id, %(now)s"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s AND p.state = 'merged'"
    " WHERE r.org_id = %(org)s AND r.full_name = %(name)s AND r.unlisted_at IS NULL AND r.coordinated" + _UPSERT
)
"""The repository of a merged pull request a device named by `owner/name` (`core_repo_listed_name`, then
`core_pull_repo_id_number_key`): a new task link of it; nothing for a pull request that is not merged, that the hub
has not read yet, or of a repository the hub does not coordinate (the records' scope, a listed coordinated one)."""
DUE: LiteralString = (
    "SELECT repo_id, requests FROM hub.release_todos_due WHERE counted_at IS NULL ORDER BY requested_at LIMIT %s"
)
"""The open rows with their counter of requests, the oldest request first (`release_todos_due_open`)."""
CLAIM: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('release_todos_due:' || %s::text, 0))"
)
"""The repository's count in one hub process at a time (module docstring)."""
CONTAINED: LiteralString = (
    "SELECT COALESCE(sum(t.open_todos), 0) FROM hub.task t WHERE t.id IN (SELECT x.task_id"
    " FROM hub.core_pull_stage s JOIN hub.core_pull p ON p.repo_id = s.repo_id AND p.number = s.number"
    " JOIN hub.core_pull_task x ON x.repo_id = s.repo_id AND x.number = s.number"
    " WHERE s.repo_id = o.repo_id AND s.branch = o.base AND s.state = 'outstanding' AND p.state = 'merged'"
    " AND (p.base = o.head OR EXISTS (SELECT 1 FROM hub.core_pull_stage h WHERE h.repo_id = s.repo_id"
    " AND h.number = s.number AND h.branch = o.head AND h.state = 'reached')))"
)
"""The count of the release pull request `o` (module docstring, "What a release contains")."""
COUNT: LiteralString = (
    "UPDATE hub.core_pull r SET contained_open_todos = c.n FROM (SELECT o.id, v.n"
    " FROM hub.core_pull o CROSS JOIN LATERAL (" + CONTAINED + ") v (n)"
    " WHERE o.repo_id = %(repo)s AND o.release AND o.state = 'open' AND o.contained_open_todos IS DISTINCT FROM v.n"
    " ORDER BY o.number FOR NO KEY UPDATE OF o) c WHERE r.id = c.id"
)
"""The count of every open release pull request of the repository, written only where it changed; the rows are locked in
the order of their numbers before the first is written (`agent_hub.pulls.locks`, point 5)."""
DONE: LiteralString = (
    "UPDATE hub.release_todos_due SET counted_at = %(now)s"
    " WHERE repo_id = %(repo)s AND requests = %(requests)s AND counted_at IS NULL"
)
"""The row counted, only while its counter of requests is the one the count read (primary key): a request during the
count, also one with the same time, raised it and keeps the row open."""
RELEASE_FIELDS = ("state", "base", "head")
"""The columns of a release pull request whose change changes what it contains or whether it is counted."""


def on(switches: Any) -> bool:
    """Whether the counts are kept: the switch `task_todos` of the hub's features (a missing set of switches is off)."""
    return switches is not None and bool(switches.enabled(TASK_TODOS))


def release_moved(before: Mapping[str, Any] | None, after: Mapping[str, Any]) -> bool:
    """Whether a write of a pull request (`before` None: a new one) makes a release pull request new or changes its
    state, base or head, a release before or after (`derive.RELEASE_HEADS`, the rule of `core_pull.release`)."""
    if after["head"] not in RELEASE_HEADS and (before is None or before["head"] not in RELEASE_HEADS):
        return False
    return before is None or any(before[name] != after[name] for name in RELEASE_FIELDS)


def moves_count(before: Mapping[str, Any] | None, after: Mapping[str, Any], *, linked: bool = False) -> bool:
    """Whether a write of a pull request changes what a count depends on: `release_moved`, or `linked` (the write
    added a task link of the pull request) while the pull request is merged."""
    return release_moved(before, after) or (linked and after["state"] == "merged")


def queue_task(connection: Any, task: UUID, now: Any) -> None:
    """Queue every repository the task has a link in (`TASK`)."""
    connection.execute(TASK, {"task": task, "now": now})


def queue_repo(connection: Any, repo: UUID, now: Any) -> None:
    """Queue the repository (`REPO`)."""
    connection.execute(REPO, {"repo": repo, "now": now})


def queue_linked(connection: Any, org: UUID, pull: tuple[str, int], now: Any) -> None:
    """Queue the repository of the pull request `(owner/name, number)` of the organization when it is merged
    (`LINKED`)."""
    connection.execute(LINKED, {"org": org, "name": pull[0].lower(), "number": pull[1], "now": now})


def count_one(connection: Any, repo: UUID, requests: int, now: Any) -> bool | None:
    """Count the repository's open release pull requests and mark its row counted, in the caller's transaction (module
    docstring, "The job"): `requests` the row's counter as `DUE` read it; None when another hub process counts it, else
    whether the row was marked (False: a newer request came, the row stays open)."""
    claimed = connection.execute(CLAIM, (repo,)).fetchone()
    if claimed is None or not claimed[0]:
        return None
    connection.execute(COUNT, {"repo": repo})
    return bool(connection.execute(DONE, {"repo": repo, "requests": requests, "now": now}).rowcount)


def run_pass(context: Any, take: int = TAKE) -> int:
    """One pass of the job: the repositories it counted."""
    with transaction(context.pool) as connection:
        due = connection.execute(DUE, (take,)).fetchall()
    counted = 0
    for repo, requests in due:
        with transaction(context.pool) as connection:
            if count_one(connection, repo, requests, context.clock()) is not None:
                counted += 1
    return counted


def count(context: Any) -> int:
    """The job `records.contained`: one pass while the switch `task_todos` is on; off, it reads and writes nothing."""
    if not on(context.config.features):
        return 0
    return run_pass(context)

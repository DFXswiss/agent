"""The merge base of a head whose light checks the hub runs (ADR-1316 P11b, spec 16 section 18.1c), read by the central
synchronizer and kept on the head (`hub.ci_head.base_sha`).

`agent_hub.cicontrol` runs such a check beside the merge base of its head and asks GitHub for none itself (KONZEPT
E-93): it takes the commit from the row and waits while there is none.

- **Due** (`due`): the open heads of the readable repositories without a merge base that have a check in the queue which
  waits for no review. That holds for a release as for any other pull request.
- **Begun by the event**: `cicontrol.plan` wakes the job `pulls.ready` when it queues checks, and that job reads here
  before its builds, on the reader's budget. A kept merge base wakes `cicontrol.links`. The interval of `pulls.ready` is
  the net for a lost wake.
- **Read** (`read`): one comparison of the base branch with the head, `PER_PASS` heads at a time. Only the commit of the
  merge base is taken from the answer; the patches in it never stay (`GitHubApp.rest` with `keep` false, E-67).
- **Kept** (`keep`) until the head's checks are started again: the head is a fixed commit, but its base branch may take
  in commits the head holds, and the merge base is then a later one (`cicontrol.store.take`). Another base branch makes
  a new row of the head without a merge base (`cicontrol.jobs.Pass`).
- **Failed reads**: one the budget holds ends the pass (raised); any other one is logged with its code and tried again
  after `RETRY_SECONDS`. Meanwhile the check waits as it does for a download link, and leaves its device after the same
  time (`cicontrol.store.give_up_link`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote
from uuid import UUID

import psycopg

from agent_hub.cicontrol import LINKS_JOB
from agent_hub.db.pool import transaction
from agent_hub.jobs import wake
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError

LOG = logging.getLogger("agent_hub.pulls")
Connection = psycopg.Connection[Any]
PER_PASS = 5
RETRY_SECONDS = 30.0
HOLDING = frozenset({"throttled", "rate_limited"})
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
ONE_COMMIT = {"per_page": 1}
"""The first page of the comparison with one commit: GitHub's documentation promises the merge base on no later page."""
DUE = (
    "SELECT h.id, r.full_name, h.base, h.head_sha FROM hub.ci_head h JOIN hub.core_repo r ON r.id = h.repo_id"
    " WHERE h.state = 'open' AND h.base_sha IS NULL AND h.repo_id = ANY(%s) AND r.full_name IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM hub.ci_check c WHERE c.head_id = h.id AND c.state = 'queued' AND NOT c.held)"
    " ORDER BY h.priority, h.created_at, h.id"
)


@dataclass(frozen=True)
class Due:
    """An open head without its merge base."""

    id: UUID
    repo: str
    base: str
    head: str


@dataclass
class Pace:
    """When this process tries a head again whose read failed."""

    failed: dict[UUID, float] = field(default_factory=dict)


PACE = Pace()


def due(connection: Connection, repos: Collection[UUID]) -> list[Due]:
    """The heads to read (module docstring, "Due"), a release first."""
    return [Due(*row) for row in connection.execute(DUE, (list(repos),)).fetchall()]


async def read(app: GitHubApp, item: Due) -> str:
    """The merge base of the head with its base branch; `GitHubAppError` when GitHub names none."""
    path = f"/repos/{item.repo}/compare/{quote(item.base, safe='')}...{item.head}"
    data = (await app.rest(path, ONE_COMMIT, keep=False)).data
    commit = data.get("merge_base_commit") if isinstance(data, dict) else None
    sha = commit.get("sha") if isinstance(commit, dict) else None
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        raise GitHubAppError("invalid_answer")
    return sha


def keep(connection: Connection, head: UUID, sha: str) -> bool:
    """Keep the merge base on the head; whether it had none."""
    done = connection.execute("UPDATE hub.ci_head SET base_sha = %s WHERE id = %s AND base_sha IS NULL", (sha, head))
    return done.rowcount > 0


async def read_due(context: Any, app: GitHubApp, repos: Collection[UUID], pace: Pace = PACE) -> int:
    """One pass over the heads of `repos` (module docstring); how many got their merge base."""
    at = context.clock().timestamp()
    with transaction(context.pool) as connection:
        found = due(connection, repos)
    standing = {item.id for item in found}
    pace.failed = {head: until for head, until in pace.failed.items() if head in standing}
    count = 0
    for item in [item for item in found if at >= pace.failed.get(item.id, at)][:PER_PASS]:
        try:
            sha = await read(app, item)
        except GitHubAppError as error:
            if error.code in HOLDING:
                raise
            pace.failed[item.id] = at + RETRY_SECONDS
            LOG.warning("pulls.read repo=%s head=%s merge_base=%s", item.repo, item.head, error.code)
            continue
        with transaction(context.pool) as connection:
            kept = keep(connection, item.id, sha)
        if kept:
            count += 1
            wake(LINKS_JOB)
    return count

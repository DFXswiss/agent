"""The pull requests outside the core repositories (docs/platform/pull-request-records.md, "Order of the work", last
step; migration `20261223213000_pull_record_pull`), behind the switch `pull_records_all_repositories`, which acts only
while `pull_records` is on too (`on`).

A pull request a task creates, pushes to or rebases through the platform in a repository the hub does not list for the
task's organization keeps one row of `hub.pull_record_pull`: repository as `owner/name` in lower case, number, head
and the task as the device names them. Only the registrations of `github.create_pull_request` (roles `created`,
`adopted`), `github.push` (role `pushed`) and `github.rebase` (role `rebased`, its new head) write it (`NOTED`,
`note`, called by `agent_hub.contexts.involvement.register` for a new involvement row that names
`pull {repo, number, head_sha}`); a review never does. A push or rebase of a branch without an open pull request
names none, so it writes no row. The device names the head only while the hub publishes the switch
(`all_repositories` of `GET /v1/device/core-repos`), so an older device names none and an older hub never asks.

A repository the hub lists for the organization is never outside: a listed coordinated one keeps its rows in
`hub.core_pull`; one the hub reads only for the overview (`coordinated` false, ADR-1516) is a repository whose own
workflows still read review comments, so its reviews stay comments and its pull requests get no row (`listed`).

Every statement is one row by key: `LISTED` by `core_repo_listed_name`, `NOTE` and `HELD` by `pull_record_pull_key`.
`note` runs under the global audit lock its caller takes, so its lock order is the registration's: the audit lock, the
task, the row of this table (`agent_hub.operations.review_records` holds the row the same way after the task's row).

The device's read of the review facts of a head (`agent_hub.pulls.device_reviews`, while `records_decide` is on as
well) reads the rows of the organizations of the device: `LISTED_IN` (one probe of `core_repo_listed_name` per
organization), `BY_NUMBER` (one probe of `pull_record_pull_key` per organization) or `BY_HEAD` (one range of
`pull_record_pull_head` per organization) and, when no row has the head, `KEPT` (the first row of a range of
`pull_record_pull_key`), then `REVIEWS` (at most two rows of `pull_record_outside_review`). Nothing is written.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.features import PULL_RECORDS, PULL_RECORDS_ALL_REPOSITORIES

NOTED = frozenset({"created", "adopted", "pushed", "rebased"})
"""The involvement roles whose new row names the head of a pull request outside the core repositories (module
docstring); any other role naming one is refused (`request_invalid` at `/pull/head_sha`), and while the switch is off
the route drops such a `pull` (a device that read the switch before it went off), so the row stays opaque."""

LISTED: LiteralString = (
    "SELECT coordinated FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"
)
"""Whether the organization lists the repository and coordinates it (`core_repo_listed_name`, one row by key)."""
NOTE: LiteralString = (
    "INSERT INTO hub.pull_record_pull AS p (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
    " updated_at) VALUES (%(id)s, %(org)s, %(wg)s, %(repo)s, %(number)s, %(head)s, %(task)s, %(at)s, %(now)s, %(now)s)"
    " ON CONFLICT (org_id, repo, number) DO UPDATE SET wg_id = EXCLUDED.wg_id, head_sha = EXCLUDED.head_sha,"
    " task_id = EXCLUDED.task_id, head_at = EXCLUDED.head_at, updated_at = EXCLUDED.updated_at,"
    " open_blockers = CASE WHEN p.head_sha = EXCLUDED.head_sha THEN p.open_blockers ELSE"
    " COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = EXCLUDED.head_sha"
    " AND r.kind = 'review' AND r.run = 1), 0)"
    " + COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = EXCLUDED.head_sha"
    " AND r.kind = 'review' AND r.run = 2), 0) END"
    " WHERE p.head_at < EXCLUDED.head_at RETURNING id"
)
"""The row of the pull request (key `pull_record_pull_key`): new, or moved to the newer registration's head, task and
workgroup; a registration of an operation that ended before the one the row keeps changes nothing (`head_at`). At a
new head the merge blockers are those of the review records of that head (each run one probe of
`pull_record_outside_review`; none unless the head returns to an earlier one)."""
HELD: LiteralString = (
    "SELECT id, head_sha, task_id FROM hub.pull_record_pull WHERE org_id = %s AND repo = %s AND number = %s"
    " FOR NO KEY UPDATE"
)
"""The row of the pull request, held to the end of the registration of a review record (key `pull_record_pull_key`)."""
LISTED_IN: LiteralString = (
    "SELECT org_id FROM hub.core_repo WHERE org_id = ANY(%s::uuid[]) AND full_name = %s AND unlisted_at IS NULL"
)
"""The organizations among the named ones that list the repository, also for the overview only (`core_repo_listed_name`,
at most one row per organization): their rows of this table are never read."""
BY_NUMBER: LiteralString = (
    "SELECT id, number, head_sha FROM hub.pull_record_pull WHERE org_id = ANY(%s::uuid[]) AND repo = %s"
    " AND number = %s LIMIT %s"
)
"""The rows of the pull request of the named organizations (key `pull_record_pull_key`, at most one per organization),
cut at the given number of rows."""
BY_HEAD: LiteralString = (
    "SELECT id, number, head_sha FROM hub.pull_record_pull WHERE org_id = ANY(%s::uuid[]) AND repo = %s"
    " AND head_sha = %s LIMIT %s"
)
"""The rows of the repository of the named organizations whose head is the given one (one range of
`pull_record_pull_head` per organization, migration `20261224090002_pull_record_pull_head`), cut at the given number
of rows."""
KEPT: LiteralString = "SELECT 1 FROM hub.pull_record_pull WHERE org_id = ANY(%s::uuid[]) AND repo = %s LIMIT 1"
"""Whether one of the named organizations keeps a row of the repository (the first row of a range of
`pull_record_pull_key`)."""
REVIEWS: LiteralString = (
    "SELECT run, blockers, models, at FROM hub.pull_record WHERE pull_id = %s AND head_sha = %s AND run IN (1, 2)"
    " AND kind = 'review'"
)
"""The review records of the row at a head: at most one per run (unique index `pull_record_outside_review`), so at most
two rows."""


def on(switches: Any) -> bool:
    """The hub keeps pull requests outside the core repositories (`pull_records` and `pull_records_all_repositories`
    on)."""
    return bool(switches.enabled(PULL_RECORDS) and switches.enabled(PULL_RECORDS_ALL_REPOSITORIES))


def listed(connection: Any, org: UUID, full_name: str) -> bool | None:
    """Whether the organization coordinates the repository `full_name` (`owner/name`, any case); None when it does not
    list it, so its pull requests are outside the core repositories."""
    row = connection.execute(LISTED, (org, full_name.lower())).fetchone()
    return None if row is None else bool(row[0])


def note(
    connection: Any,
    *,
    org: UUID,
    wg: UUID,
    task: UUID,
    pull: tuple[str, int],
    head: str,
    at: datetime,
    now: datetime,
) -> bool:
    """Write the row of the pull request `pull` (`owner/name`, number) at `head` for `task` (`NOTE`); `at` is the hub's
    time of the operation's end. True when the row is new or moved, False when a newer registration holds it."""
    params = {
        "id": uuid7(int(now.timestamp() * 1000)),
        "org": org,
        "wg": wg,
        "repo": pull[0].lower(),
        "number": pull[1],
        "head": head,
        "task": task,
        "at": at,
        "now": now,
    }
    return connection.execute(NOTE, params).fetchone() is not None


def held(connection: Any, org: UUID, full_name: str, number: int) -> tuple[UUID, str, UUID] | None:
    """The row of the pull request held to the end of the transaction (`HELD`): its ID, head and task; None without."""
    row = connection.execute(HELD, (org, full_name.lower(), number)).fetchone()
    return None if row is None else (row[0], row[1], row[2])

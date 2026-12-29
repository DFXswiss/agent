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

A head also moves without such a registration: another account pushes, GitHub updates the branch, or a merge of the base
is published another way. So the row takes the head a read of GitHub names (ADR-4405, migration
`20261229150000_pull_record_pull_head_read`): the hub's own read (`agent_hub.records.outside_read.WRITE`), and for a
repository the hub's App may not read the `github.get_pull_request` of a session, which the registration of its review
record names (`agent_hub.operations.review_records`, `SEEN`). A read never writes a row, a task or a workgroup, and
never moves the head back (`MOVED`).

Every statement is one row by key: `LISTED` by `core_repo_listed_name`, `NOTE`, `SEEN` and `HELD` by
`pull_record_pull_key`.
`note` runs under the global audit lock its caller takes, so its lock order is the registration's: the audit lock, the
task, the row of this table (`agent_hub.operations.review_records` holds the row the same way after the task's row).

The device's read of the review facts of a head (`agent_hub.pulls.device_reviews`, while `records_decide` is on as
well) reads for a device of exactly one organization, the one its asking task works in: `LISTED` (one probe of
`core_repo_listed_name`), `BY_NUMBER` (one probe of `pull_record_pull_key`) or `BY_HEAD` (one range of
`pull_record_pull_head`), then `REVIEWS` (at most two rows by the head's records). A device of several
organizations - a pool device, whose CI controller asks for the pull request, not for a task - reads in one statement
the rows of all of them (`SEVERAL_BY_NUMBER`, `SEVERAL_BY_HEAD`, `kept_by_one`): they decide only while they all belong
to one organization and none of the device's organizations lists the repository; else the comments decide, as before.
Nothing is written.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.features import PULL_RECORDS, PULL_RECORDS_ALL_REPOSITORIES
from agent_hub.records import lists

NOTED = frozenset({"created", "adopted", "pushed", "rebased"})
"""The involvement roles whose new row names the head of a pull request outside the core repositories (module
docstring); any other role naming one is refused (`request_invalid` at `/pull/head_sha`), and while the switch is off
the route drops such a `pull` (a device that read the switch before it went off), so the row stays opaque."""

LISTED: LiteralString = (
    "SELECT coordinated FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"
)
"""Whether the organization lists the repository and coordinates it (`core_repo_listed_name`, one row by key)."""
GRACE = timedelta(minutes=5)
"""How long after a push GitHub may still show a read the old head (`agent_hub.workflowruns.target.GRACE`): only a read
that began this long after the row's newest registration outweighs the head that registration named."""
_GRACE: LiteralString = "interval '5 minutes'"
"""`GRACE` in the statements below."""
_COUNTED: LiteralString = (
    "COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = {head}"
    " AND r.kind = 'review' AND r.run = 1), 0)"
    " + COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = {head}"
    " AND r.kind = 'review' AND r.run = 2), 0)"
)
"""The merge blockers of the review records of a head of the row `p`: each run one probe of
`pull_record_outside_review`."""
_READ_LATER: LiteralString = (
    f"(GREATEST(p.head_at, COALESCE(p.head_read_at, p.head_at)) >= EXCLUDED.head_at + {_GRACE})"
)
"""A read of GitHub that began `GRACE` after the registration's operation ended named the row's head already."""
NOTE: LiteralString = (
    "INSERT INTO hub.pull_record_pull AS p (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, noted_at,"
    " created_at, updated_at) VALUES (%(id)s, %(org)s, %(wg)s, %(repo)s, %(number)s, %(head)s, %(task)s, %(at)s,"
    " %(at)s, %(now)s, %(now)s)"
    " ON CONFLICT (org_id, repo, number) DO UPDATE SET wg_id = EXCLUDED.wg_id, task_id = EXCLUDED.task_id,"
    " noted_at = EXCLUDED.noted_at, updated_at = EXCLUDED.updated_at,"
    f" head_sha = CASE WHEN {_READ_LATER} THEN p.head_sha ELSE EXCLUDED.head_sha END,"
    f" head_at = CASE WHEN {_READ_LATER} THEN p.head_at ELSE EXCLUDED.head_at END,"
    f" open_blockers = CASE WHEN {_READ_LATER} OR p.head_sha = EXCLUDED.head_sha THEN p.open_blockers ELSE "
    + _COUNTED.replace("{head}", "EXCLUDED.head_sha")
    + " END WHERE COALESCE(p.noted_at, p.head_at) < EXCLUDED.noted_at RETURNING id"
)
"""The row of the pull request (key `pull_record_pull_key`): new, or moved to the newer registration's head, task and
workgroup; a registration of an operation that ended before the one the row keeps changes nothing (`noted_at`). The
head of a registration that arrives after a later read of GitHub (`_READ_LATER`) stays the read's; the task and the
workgroup move all the same. At a new head the merge blockers are those of the review records of that head (`_COUNTED`;
none unless the head returns to an earlier one)."""
MOVED: LiteralString = (
    "(p.head_sha IS DISTINCT FROM %(seen)s::text AND %(seen)s::text IS NOT NULL"
    f" AND COALESCE(p.noted_at, p.head_at) + {_GRACE} <= %(began)s::timestamptz"
    " AND GREATEST(p.head_at, COALESCE(p.head_read_at, p.head_at)) < %(began)s::timestamptz)"
)
"""A read of GitHub that began at `began` and named the head `seen` moves the row `p` to it: only a read newer than
every read and registration the row keeps, and `GRACE` after its newest registration, so no read moves the row back to
an older head."""
SEEN_SET: LiteralString = (
    f"head_sha = CASE WHEN {MOVED} THEN %(seen)s::text ELSE p.head_sha END,"
    f" head_at = CASE WHEN {MOVED} THEN %(began)s::timestamptz ELSE p.head_at END,"
    f" head_read_at = CASE WHEN {MOVED} OR p.head_sha = %(seen)s::text"
    " THEN GREATEST(p.head_read_at, %(began)s::timestamptz) ELSE p.head_read_at END,"
    f" open_blockers = CASE WHEN {MOVED} THEN "
    + _COUNTED.replace("{head}", "%(seen)s::text")
    + " ELSE p.open_blockers END"
)
"""What a read of GitHub writes of the head of the row `p`, the hub's own (`outside_read.WRITE`) and a session's
(`SEEN`): the head it moves (`MOVED`) with the time the read began and the merge blockers of the records of that head,
and the start of the newest read that named the row's head (`head_read_at`)."""
SEEN: LiteralString = (
    f"UPDATE hub.pull_record_pull p SET {SEEN_SET}, updated_at = CASE WHEN {MOVED} THEN %(now)s ELSE p.updated_at END"
    " WHERE p.org_id = %(org)s AND p.repo = %(repo)s AND p.number = %(number)s RETURNING p.head_sha = %(seen)s::text"
)
"""The head a session's read of the pull request named, for its row (key `pull_record_pull_key`): it writes no row,
task or workgroup."""
HELD: LiteralString = (
    "SELECT id, head_sha, task_id, coalesce(facts ->> 'no_change_yet' = 'true' AND facts ->> 'head_sha' = head_sha,"
    " false), head_read_at, facts ->> 'head_sha', state, read_at, created_at"
    " FROM hub.pull_record_pull WHERE org_id = %s AND repo = %s AND number = %s FOR NO KEY UPDATE"
)
"""The row of the pull request, held to the end of the registration of a review record (key `pull_record_pull_key`, as
`Held`)."""
BY_NUMBER: LiteralString = (
    "SELECT id, number, head_sha FROM hub.pull_record_pull WHERE org_id = %s AND repo = %s AND number = %s"
)
"""The row of the pull request of the organization (one row by the key `pull_record_pull_key`)."""
BY_HEAD: LiteralString = (
    "SELECT id, number, head_sha FROM hub.pull_record_pull WHERE org_id = %s AND repo = %s AND head_sha = %s LIMIT %s"
)
"""The rows of the repository of the organization whose head is the given one (one range of `pull_record_pull_head`,
migration `20261224090004_pull_record_pull_head`), cut at the given number of rows."""
REVIEWS: LiteralString = (
    "SELECT x.run, x.blockers, x.models, x.at FROM hub.pull_record x WHERE x.pull_id = %s AND x.head_sha = %s"
    " AND x.run IN (1, 2) AND " + lists.DECIDING_OUTSIDE
)
"""The review records that decide for the row at a head (`lists.DECIDING_OUTSIDE`): at most one per run, that of the
head itself or the one carried over to it (ADR-2930), so at most two rows."""
_BLOCKERS: LiteralString = (
    "COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = p.head_sha"
    " AND r.kind = 'review' AND r.run = {run}), (SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id"
    " AND r.head_sha = p.head_sha AND r.kind = 'carried_review' AND r.run = {run}))"
)
BLOCKERS_1: LiteralString = _BLOCKERS.replace("{run}", "1")
BLOCKERS_2: LiteralString = _BLOCKERS.replace("{run}", "2")
"""The merge blockers of the Review 1 and Review 2 that decide for a row `p` of `hub.pull_record_pull` at its head: the
review of the head itself, else the one carried over to it (ADR-2930); null without either. Each is one probe of
`pull_record_outside_review` and at most one of `pull_record_outside_carried`. Ready (`outside_ready`) and the merge
(`outside_merge`) read both here."""
_UNLISTED: LiteralString = (
    " AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = ANY(%(orgs)s) AND r.full_name = %(name)s"
    " AND r.unlisted_at IS NULL) LIMIT %(same)s"
)
SEVERAL_BY_NUMBER: LiteralString = (
    "SELECT p.id, p.number, p.head_sha, p.org_id FROM hub.pull_record_pull p WHERE p.org_id = ANY(%(orgs)s)"
    " AND p.repo = %(name)s AND p.number = %(number)s" + _UNLISTED
)
"""`BY_NUMBER` for a device of several organizations, in one statement: the rows of the pull request of those
organizations (probes of the key `pull_record_pull_key`, one per organization), none while one of them lists the
repository (probes of `core_repo_listed_name`), cut at the given number of rows."""
SEVERAL_BY_HEAD: LiteralString = (
    "SELECT p.id, p.number, p.head_sha, p.org_id FROM hub.pull_record_pull p WHERE p.org_id = ANY(%(orgs)s)"
    " AND p.repo = %(name)s AND p.head_sha = %(head)s" + _UNLISTED
)
"""`BY_HEAD` for a device of several organizations, as `SEVERAL_BY_NUMBER` (one range of `pull_record_pull_head` per
organization)."""


_BOUND = [False]
"""Whether this process keeps pull requests outside the core repositories (`bind`)."""


def on(switches: Any) -> bool:
    """The hub keeps pull requests outside the core repositories (`pull_records` and `pull_records_all_repositories`
    on)."""
    return bool(switches.enabled(PULL_RECORDS) and switches.enabled(PULL_RECORDS_ALL_REPOSITORIES))


def bind(switches: Any) -> None:
    """Keep `on` for the parts that have no switches of their own at hand (`agent_hub.attention.pulls`), set at the
    hub's start (`agent_hub.app`)."""
    _BOUND[0] = on(switches)


def kept() -> bool:
    """Whether the hub keeps pull requests outside the core repositories (`bind`); no statement."""
    return _BOUND[0]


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


def kept_by_one(
    connection: Any, orgs: Sequence[UUID], full_name: str, asked: tuple[str, int | None], same: int
) -> list[tuple[Any, Any, Any]] | None:
    """`(id, number, head)` of the rows of the pull request `asked` (`head`, number or None) of the repository
    `full_name` for a device of the organizations `orgs` (`SEVERAL_BY_NUMBER`, `SEVERAL_BY_HEAD`, at most `same`):
    only when they all belong to one of them and none of them lists the repository, else None - the comments decide."""
    head, number = asked
    values = {"orgs": list(orgs), "name": full_name.lower(), "head": head, "number": number, "same": same}
    rows = connection.execute(SEVERAL_BY_HEAD if number is None else SEVERAL_BY_NUMBER, values).fetchall()
    if not rows or len({row[3] for row in rows}) != 1:
        return None
    return [(row[0], row[1], row[2]) for row in rows]


def seen(connection: Any, *, org: UUID, pull: tuple[str, int], head: str, began: datetime, now: datetime) -> bool:
    """Take the head a session's read of `pull` named into its row (`SEEN`); `began` is the hub's time from before the
    read. True when the row keeps that head now, False without a row or when it keeps another one (`MOVED`)."""
    params = {"org": org, "repo": pull[0].lower(), "number": pull[1], "seen": head, "began": began, "now": now}
    row = connection.execute(SEEN, params).fetchone()
    return row is not None and row[0] is True


class Held(NamedTuple):
    """The row of a pull request outside the core repositories as `HELD` reads it."""

    id: UUID
    head: str
    task: UUID
    unchanged: bool
    """Whether the hub's read of exactly its head found no changed file (`agent_hub.records.outside_read`)."""
    head_read_at: datetime | None = None
    """When the newest read of GitHub that named the head began, the hub's own or a session's."""
    named: str | None = None
    """The head the hub's own newest read named; another one than `head` while that read may not move the row yet."""
    state: str | None = None
    read_at: datetime | None = None
    created_at: datetime | None = None


def held(connection: Any, org: UUID, full_name: str, number: int) -> Held | None:
    """The row of the pull request held to the end of the transaction (`HELD`); None without."""
    row = connection.execute(HELD, (org, full_name.lower(), number)).fetchone()
    return None if row is None else Held(*row)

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
`20261229161742_pull_record_pull_head_read`): the hub's own read (`agent_hub.records.outside_read.WRITE`), and for a
repository the hub's App may not read the `github.get_pull_request` of a session, which the registration of its review
record names (`agent_hub.operations.review_records`, `READ`, `SEEN`). A read never writes a row, a task or a workgroup,
never moves the head back (`MOVED`), and never names the time of the newest registration (`_REGISTERED`), so a
registration that arrives late is compared with registrations and no read makes it lose (`NOTE`). The head of a
session's read is the word of its device, as the head of a registered push is; it never counts as the hub's own
observation (`head_read_at`), and the hub's next read corrects it. A session's read that named the head the row keeps
already moves nothing, but its time is kept with the accepted verdict (`CONFIRM`, `head_confirmed_at`): a read older
than it, whoever made it, never moves the row to another head.

GitHub also names the head without any read for the record: a webhook delivery or the reader of the covered repositories
keeps it in `hub.covered_pull` (ADR-4518). An accepted verdict at exactly that head takes it into the row (`TOLD_AT`,
`TOLD`), and a registration of an older push that arrives after it leaves the head (`_TOLD_LATER`). The row then stands
as after a session's read: what this text and the statements say of a head "a session's read alone names" holds for it.

What a read said of one head never speaks for another. `head_read_at`, `head_seen_at`, `head_confirmed_at` and
`head_moved_at` name no head of their own, so the trigger `pull_record_pull_left` empties each of them in the very write
that changes `head_sha`, whichever version of the hub writes, and keeps the newest one as `left_read_at`, which orders
the reads and keeps no head. The hub's newest read names its head beside its time (`facts` with `read_at`,
`head_observed` with `head_observed_at`) and counts for the kept head only where the two are the same (`_READ_LATER`).
No statement here empties one of the four itself.

While a session's read alone names the head, the time of the newest registration stands in `registered_at`, and
`head_at` is `ASIDE` (`SEEN`). The comparison of the hub before ADR-4405, beside this one or after a rollback, takes
every row whose `head_at` lies within a day and knows nothing of `head_seen_at`, so it would read GitHub because of a
verdict (KONZEPT E-93); this way its own condition leaves the row out. The hub's own read of the head or a registration
that names it puts the time back, however late that one arrives (`_STAYS_ASIDE`). A registration of that hub is still
compared with the true time: the trigger `pull_record_pull_registered` passes over one that ended no later, as its own
condition would.

Every statement is one row by key: `LISTED` by `core_repo_listed_name`, `NOTE` and `HELD` by `pull_record_pull_key`,
`SEEN`, `TOLD`, `CONFIRM`, `READ` and `CONFIRMING` by primary keys, `TOLD_AT` by the row's primary key,
`covered_repo_name` and `covered_pull_number`.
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
from agent_hub.jobs import wake as wake_job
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
_REGISTERED: LiteralString = "COALESCE(p.registered_at, p.head_at)"
"""When the newest registration of the row ended: `head_at`, or `registered_at` while a session's read alone names the
head (module docstring)."""
ASIDE: LiteralString = "'epoch'::timestamptz"
"""`head_at` of such a row: older than any window of the hub before ADR-4405 (`review_carry.OUTSIDE_WINDOW`)."""
_KEPT_READS: LiteralString = "p.head_read_at, p.head_seen_at, p.head_confirmed_at"
"""The newest reads that named the head the row keeps: the hub's own, the session's that moved the row there and the
newest one that confirmed it. All three are null again at another head (trigger `pull_record_pull_left`)."""
_OBSERVED: LiteralString = (
    "GREATEST(p.head_observed_at, CASE WHEN p.facts ->> 'head_sha' IS NOT NULL THEN p.read_at END)"
)
"""When the hub's newest read that GitHub answered with a head was written, whichever head it named and whichever
version of the hub made it: the hub before ADR-4405 writes `facts` and `read_at` alone. A read that failed or showed no
head is none; it empties `facts`, and the trigger `pull_record_pull_observed` then keeps the head and the time of the
read before it (`head_observed`, `head_observed_at`), also for a write of the previous hub. It only orders the reads:
when that read began is not known, so it answers no `stale_head` (`head_read_at` does)."""
_NEWEST: LiteralString = f"GREATEST({_REGISTERED}, {_KEPT_READS}, p.left_read_at, {_OBSERVED})"
"""The newest registration or read the row knows, whichever head it named (`GREATEST` passes over a null;
`Held.newest`). It orders the reads and keeps no head against a registration."""
_READ_LATER: LiteralString = (
    f"COALESCE(GREATEST({_KEPT_READS}, CASE WHEN p.head_observed = p.head_sha THEN p.head_observed_at END,"
    " CASE WHEN p.facts ->> 'head_sha' = p.head_sha THEN p.read_at END)"
    f" >= EXCLUDED.head_at + {_GRACE}, false)"
)
"""A read of GitHub `GRACE` after the registration's operation ended named the very head the row keeps. One that named
another head, also one the row has left (`left_read_at`, `_OBSERVED`), keeps no head against a registration."""
HEAD_NAMED: LiteralString = "GREATEST(p.head_at, p.head_moved_at)"
"""When a registration or the hub's own read named the row's head (index `pull_record_pull_head_named`); 1970 while a
session's read alone names it (`ALONE`)."""
ALONE: LiteralString = "p.registered_at IS NOT NULL"
"""A session's read alone names the row's head: neither a registration nor the hub's own read named it since."""
COVERED_STATES: LiteralString = "c.state IN ('covered', 'forbidden')"
NAME_SINCE: LiteralString = "coalesce(c.name_taken_at, '-infinity')"
"""The covered repositories `c` whose pull requests the hub keeps, and since when the name is theirs: the same words as
`agent_hub.pulls.covered.store.READ_STATES` and `SINCE`, which import this area."""
_NAMED_BY_GITHUB: LiteralString = (
    f" JOIN hub.covered_repo c ON c.org_id = p.org_id AND c.full_name = p.repo AND {COVERED_STATES}"
    " JOIN hub.covered_pull v ON v.repo_id = c.id AND v.number = p.number AND v.state = 'open'"
    f" AND v.updated_at >= {NAME_SINCE}"
)
"""The open pull request of the row `p` as GitHub's own words name it in `hub.covered_pull`, by two keys: a webhook
delivery or a read of the covered repositories wrote `head_sha`, which was GitHub's head at GitHub's `updated_at`. What
was said of the repository that had the name before does not count."""
TOLD_AT: LiteralString = (
    f"SELECT v.updated_at FROM hub.pull_record_pull p{_NAMED_BY_GITHUB}"
    f" WHERE p.id = %(pull)s AND v.head_sha = %(seen)s::text AND {_REGISTERED} >= {NAME_SINCE}"
)
"""When GitHub named the head `seen` for the pull request of the row (one statement, three keys), as the hub holds it
already; no row where it names another head or an ended pull request, or the row is of the repository that had the name
before."""
_TOLD_LATER: LiteralString = (
    "(p.head_sha <> EXCLUDED.head_sha AND GREATEST(p.head_seen_at, p.head_moved_at) IS NOT NULL"
    f" AND EXISTS (SELECT 1 FROM hub.operation o{_NAMED_BY_GITHUB} WHERE o.id = EXCLUDED.noted_by"
    " AND v.head_sha = p.head_sha AND v.updated_at >= o.decided_at"
    " AND GREATEST(p.head_seen_at, p.head_moved_at) >= o.decided_at))"
)
"""GitHub still names the kept head, and the row moved to it after the hub accepted the operation this registration
ends: the registration is of an older push whose end reached the hub late. `head_at` is the time that end reached the
hub, which says nothing of when GitHub took the push, so `_READ_LATER` alone would give the head back to it."""
_KEEPS: LiteralString = f"({_READ_LATER} OR {_TOLD_LATER})"
"""The kept head stays against a registration."""
_STAYS_ASIDE: LiteralString = f"{_KEEPS} AND {ALONE} AND p.head_sha <> EXCLUDED.head_sha"
"""A registration of another head that leaves the head to the session's read that alone names it. One that names the
kept head, however late it arrives, is the platform's own word for it: the session's read is no longer alone."""
NOTE: LiteralString = (
    "INSERT INTO hub.pull_record_pull AS p (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, noted_by,"
    " created_at, updated_at) VALUES (%(id)s, %(org)s, %(wg)s, %(repo)s, %(number)s, %(head)s, %(task)s,"
    " %(at)s, %(by)s, %(now)s, %(now)s)"
    " ON CONFLICT (org_id, repo, number) DO UPDATE SET wg_id = EXCLUDED.wg_id, task_id = EXCLUDED.task_id,"
    f" head_at = CASE WHEN {_STAYS_ASIDE} THEN p.head_at ELSE EXCLUDED.head_at END,"
    f" registered_at = CASE WHEN {_STAYS_ASIDE} THEN EXCLUDED.head_at END,"
    " noted_by = EXCLUDED.noted_by, updated_at = EXCLUDED.updated_at,"
    f" head_sha = CASE WHEN {_KEEPS} THEN p.head_sha ELSE EXCLUDED.head_sha END,"
    f" open_blockers = CASE WHEN {_KEEPS} OR p.head_sha = EXCLUDED.head_sha THEN p.open_blockers ELSE "
    + _COUNTED.replace("{head}", "EXCLUDED.head_sha")
    + f" END WHERE {_REGISTERED} < EXCLUDED.head_at RETURNING id"
)
"""The row of the pull request (key `pull_record_pull_key`): new, or moved to the newer registration's head, task and
workgroup; a registration of an operation that ended before the one the row keeps changes nothing (`_REGISTERED`, which
no read changes), and `noted_by` names the operation, whose involvement row carries the opaque tag of the pull request
(`READ`). The head of a registration that arrives after a later read of GitHub (`_READ_LATER`), or after GitHub named
the kept head later than that operation began (`_TOLD_LATER`), stays the kept one; the task and the workgroup move all
the same. Another head it does take is the registration's, so no read names it yet (the
trigger `pull_record_pull_left`). At a new head the merge blockers are those of the review records
of that head (`_COUNTED`; none unless the head returns to an earlier one)."""
MOVED: LiteralString = (
    "(p.head_sha IS DISTINCT FROM %(seen)s::text AND %(seen)s::text IS NOT NULL"
    f" AND {_REGISTERED} + {_GRACE} <= %(began)s::timestamptz"
    f" AND {_NEWEST} < %(began)s::timestamptz)"
)
"""A read of GitHub that began at `began` and named the head `seen` moves the row `p` to it: only a read newer than
every read and registration the row keeps, and `GRACE` after its newest registration, so no read moves the row back to
an older head."""
SEEN_SET: LiteralString = (
    f"head_sha = CASE WHEN {MOVED} THEN %(seen)s::text ELSE p.head_sha END,"
    f" head_moved_at = CASE WHEN {MOVED} OR (p.head_sha = %(seen)s::text AND {ALONE})"
    " THEN %(began)s::timestamptz ELSE p.head_moved_at END,"
    f" head_read_at = CASE WHEN {MOVED} OR p.head_sha = %(seen)s::text"
    " THEN GREATEST(p.head_read_at, %(began)s::timestamptz) ELSE p.head_read_at END,"
    f" head_at = CASE WHEN {MOVED} OR p.head_sha = %(seen)s::text THEN {_REGISTERED} ELSE p.head_at END,"
    f" registered_at = CASE WHEN {MOVED} OR p.head_sha = %(seen)s::text THEN NULL ELSE p.registered_at END,"
    f" open_blockers = CASE WHEN {MOVED} THEN "
    + _COUNTED.replace("{head}", "%(seen)s::text")
    + " ELSE p.open_blockers END"
)
"""What the hub's own read of GitHub writes of the head of the row `p` (`outside_read.WRITE`): the head it moves
(`MOVED`) with the time the read began (`head_moved_at`) and the merge blockers of the records of that head, and the
start of the newest read of the hub that named the row's head (`head_read_at`). A head a session's read named (`SEEN`)
gets `head_moved_at` with the first read of the hub that confirms it, so whatever follows from a new head follows from
the hub's own read. `head_at` is the time of the newest registration again (`_REGISTERED`)."""
_TAKE: LiteralString = (
    "UPDATE hub.pull_record_pull p SET head_sha = %(seen)s::text, head_seen_at = %(began)s::timestamptz,"
    f" registered_at = {_REGISTERED}, head_at = {ASIDE},"
    " open_blockers = " + _COUNTED.replace("{head}", "%(seen)s::text") + " WHERE p.id = %(pull)s AND "
)
SEEN: LiteralString = _TAKE + MOVED
"""The head a session's read of the pull request named, for its row (primary key), by the same rule (`MOVED`): it
writes no row, task or workgroup, and no `head_read_at`, which the hub's own reads alone set. Neither does it make the
row due for the hub's next read (`outside_read.DUE`): it leaves `updated_at`, and puts `head_at` aside (`ASIDE`) for the
comparison of the hub before ADR-4405, since no verdict makes anybody read GitHub (KONZEPT E-93). Until the hub's own
read or a registration names the head (`ALONE`) the comparison of its reviews waits
(`agent_hub.pulls.review_carry.DUE_OUTSIDE`)."""
TOLD: LiteralString = _TAKE + f"p.head_sha IS DISTINCT FROM %(seen)s::text AND {_NEWEST} < %(began)s::timestamptz"
"""The head GitHub named at `began`, its own `updated_at` (`TOLD_AT`), for its row (primary key). It writes what `SEEN`
writes, so the same follows from it: nothing is due for a read because of a verdict, and the hub's next read confirms or
corrects the head. `GRACE` has no place here: it is for a read, which GitHub may still answer with the head from before
a push, while this head is the one GitHub had at that time. It is newer than every registration and read the row
knows."""
CONFIRM: LiteralString = (
    "UPDATE hub.pull_record_pull p SET head_confirmed_at = GREATEST(p.head_confirmed_at, %(began)s::timestamptz)"
    f" WHERE p.id = %(pull)s AND p.head_sha = %(seen)s::text AND {_NEWEST} < %(began)s::timestamptz"
)
"""A session's read named the head its row keeps already (primary key): only the time of the newest such read, which
never goes back while the row keeps that head, and only of one newer than every read and registration the row knows. It
is apart from
`head_seen_at`, which says that a session's read alone moved the row, from `head_read_at`, the hub's own observation,
and from every column that makes a row due for a read of GitHub or for the comparison of its reviews
(`outside_read.DUE`, `review_carry.DUE_OUTSIDE`), so a confirmation alone changes neither (KONZEPT E-93)."""
_READ_JOINS: LiteralString = (
    " JOIN hub.pull_record_pull p ON p.id = %(pull)s LEFT JOIN hub.pr_involvement n ON n.id = p.noted_by"
    " AND n.wg_id = i.wg_id AND n.epoch = i.epoch"
    " WHERE o.id = %(operation)s AND o.org_id = %(org)s AND o.task_id = %(task)s"
    " AND o.type = 'github.get_pull_request'"
)
READ: LiteralString = (
    "SELECT o.decided_at FROM hub.operation o JOIN hub.pr_involvement i ON i.id = o.id"
    + _READ_JOINS
    + " AND o.state = 'succeeded' AND i.role = 'read' AND (n.id IS NULL OR n.tag = i.tag)"
)
"""When the hub accepted a session's finished read of the pull request of the row, by four primary keys: a succeeded
`github.get_pull_request` of the task in the organization. `decided_at` is the hub's own time, and the runner asks
GitHub only after it; no time a device names (`created_at`) counts. The hub knows neither the repository in clear nor
the answer of GitHub, only the opaque tag of the pull request (ADR-650), which a workgroup's key of one epoch makes. A
read of the workgroup and epoch of the row's newest registration (`noted_by`) must carry its tag. Tags of two
workgroups or epochs never compare, and a row older than `noted_by` has none: such a read - of an administrator's task
in another workgroup, or after a change of the key - counts on the word of the device, as the head of a registered push
does, and only for a task that may give the record (`agent_hub.operations.review_records._decide_outside`)."""
CONFIRMING: LiteralString = (
    "SELECT o.decided_at FROM hub.operation o LEFT JOIN hub.pr_involvement i ON i.id = o.id"
    + _READ_JOINS
    + " AND o.state IN ('accepted', 'executing', 'succeeded')"
    " AND (i.id IS NULL OR (i.role = 'read' AND (n.id IS NULL OR n.tag = i.tag)))"
)
"""`READ` for a read that named the head the row keeps already. The device sends the end and the pull request of a read
after it (`agent_runner.contexts.involvement`), so a verdict can come before them; it is stored all the same, and the
read then counts on the word of the device until its registration names another pull request. It moves nothing: it only
keeps reads older than itself from moving the row."""
HELD: LiteralString = (
    "SELECT id, head_sha, task_id, coalesce(facts ->> 'no_change_yet' = 'true', false), head_read_at,"
    f" facts ->> 'head_sha', state, read_at, created_at, {_REGISTERED}, head_seen_at, head_confirmed_at,"
    f" {_OBSERVED}, left_read_at FROM hub.pull_record_pull p WHERE org_id = %s AND repo = %s AND number = %s"
    " FOR NO KEY UPDATE"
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
UNLISTED: LiteralString = (
    "NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = q.org_id AND r.full_name = q.repo"
    " AND r.unlisted_at IS NULL)"
)
"""That the organization of a row `q` of `hub.pull_record_pull` does not list its repository at all, not even for the
overview (one probe of `core_repo_listed_name`); the start of the platform's checks reads it (`agent_hub.cistart.store`,
ADR-4463)."""
UNLISTED_PULL: LiteralString = UNLISTED.replace("q.", "p.")
"""`UNLISTED` of a row `p`; the `off` of a link without a name reads it (`agent_hub.merging.requests.OUTSIDE_OFF`)."""
RECORDED_BY: LiteralString = "SELECT x.task_id FROM hub.pull_record x WHERE x.pull_id = p.id"
"""The tasks that gave a record of the row `p` (one range of `pull_record_outside_by_pull`), for `OUTSIDE_OFF` too."""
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


READ_JOB = "records.outside_read"
"""The job that reads the rows on GitHub (`agent_hub.records.outside_reading`)."""
DUE_SIGNAL = "records.outside_due"
"""The signal of a transaction that made a row due for that job, which wakes it after the commit (`records.signals`)."""


def wake_read() -> None:
    """Let the job read what is due now (KONZEPT E-105), after the commit of a write that makes a row due
    (`outside_read.DUE`): a new head, a review record, a Ready or a start of the light checks marked on it, an outcome
    of the hub's writers or a check GitHub named. A row that is due only later ends the job's wait at that time
    (`outside_read.NEXT`)."""
    wake_job(READ_JOB)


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
    by: UUID | None = None,
) -> bool:
    """Write the row of the pull request `pull` (`owner/name`, number) at `head` for `task` (`NOTE`); `at` is the hub's
    time of the end of the operation `by`. True when the row is new or moved, False when a newer registration holds
    it."""
    params = {
        "id": uuid7(int(now.timestamp() * 1000)),
        "org": org,
        "wg": wg,
        "repo": pull[0].lower(),
        "number": pull[1],
        "head": head,
        "task": task,
        "at": at,
        "by": by,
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


def read_of(connection: Any, pull: UUID, operation: UUID | str, *, org: UUID, task: UUID) -> datetime | None:
    """When the hub accepted the finished read `operation` of the pull request of the row `pull` by the task (`READ`);
    None when it is none, has not ended or is not registered as such yet."""
    row = connection.execute(READ, {"pull": pull, "operation": operation, "org": org, "task": task}).fetchone()
    return None if row is None else row[0]


def confirming(connection: Any, pull: UUID, operation: UUID | str, *, org: UUID, task: UUID) -> datetime | None:
    """When the hub accepted the task's read `operation` that named the head the row `pull` keeps (`CONFIRMING`); None
    when it is no read of that pull request."""
    row = connection.execute(CONFIRMING, {"pull": pull, "operation": operation, "org": org, "task": task}).fetchone()
    return None if row is None else row[0]


def confirm(connection: Any, pull: UUID, head: str, *, began: datetime) -> None:
    """Keep that a session's read which began at `began` named the head the row `pull` keeps (`CONFIRM`)."""
    connection.execute(CONFIRM, {"pull": pull, "seen": head, "began": began})


def seen(connection: Any, pull: UUID, head: str, *, began: datetime) -> bool:
    """Take the head a session's read named into the row `pull` (`SEEN`); `began` is the hub's time from before the
    read (`read_of`). Whether the row moved: not where `MOVED` does not hold."""
    return bool(connection.execute(SEEN, {"pull": pull, "seen": head, "began": began}).rowcount)


def told_at(connection: Any, pull: UUID, head: str) -> datetime | None:
    """When GitHub named `head` for the open pull request of the row `pull`, from what the hub holds of it already
    (`TOLD_AT`); None when it named none or another one."""
    row = connection.execute(TOLD_AT, {"pull": pull, "seen": head}).fetchone()
    return None if row is None else row[0]


def told(connection: Any, pull: UUID, head: str, *, began: datetime) -> bool:
    """Take the head GitHub named at `began` (`told_at`) into the row `pull` (`TOLD`); whether the row moved."""
    return bool(connection.execute(TOLD, {"pull": pull, "seen": head, "began": began}).rowcount)


class Held(NamedTuple):
    """The row of a pull request outside the core repositories as `HELD` reads it."""

    id: UUID
    head: str
    task: UUID
    unchanged: bool
    """Whether the hub's newest read found no changed file at the head it named (`named`, `no_change`)."""
    head_read_at: datetime | None
    """When the hub's newest read of GitHub that named the head began; None at a head no read of the hub named."""
    named: str | None
    """The head the hub's own newest read named; another one than `head` while that read may not move the row yet."""
    state: str | None
    read_at: datetime | None
    created_at: datetime
    head_at: datetime
    """When the newest registration of the row ended (`_REGISTERED`); no read changes it."""
    head_seen_at: datetime | None = None
    """When the hub accepted the session's read that moved the row to its head (`SEEN`), or when GitHub named the head
    the row took from its webhook (`TOLD`)."""
    head_confirmed_at: datetime | None = None
    """When the hub accepted the newest session's read that named the head the row kept already (`CONFIRM`)."""
    observed_at: datetime | None = None
    """When the newest read of the hub, of any version, that showed a head was written (`_OBSERVED`)."""
    left_read_at: datetime | None = None
    """The newest read that named a head the row has left; it only orders the reads."""

    @property
    def newest(self) -> datetime:
        """The newest registration or read the row knows, whichever head it named (`_NEWEST`)."""
        kept = (self.head_read_at, self.head_seen_at, self.head_confirmed_at)
        return max(at for at in (self.head_at, *kept, self.left_read_at, self.observed_at) if at is not None)

    def no_change(self, head: str) -> bool:
        """Whether the hub's newest read named `head` and found no changed file there, also while the row keeps another
        head."""
        return self.unchanged and self.named == head

    def moves(self, began: datetime) -> bool:
        """Whether a read that began at `began` and named another head moves the row (the rule of `MOVED`)."""
        return self.head_at + GRACE <= began and self.newest < began


def held(connection: Any, org: UUID, full_name: str, number: int) -> Held | None:
    """The row of the pull request held to the end of the transaction (`HELD`); None without."""
    row = connection.execute(HELD, (org, full_name.lower(), number)).fetchone()
    return None if row is None else Held(*row)

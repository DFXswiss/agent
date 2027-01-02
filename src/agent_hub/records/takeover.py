"""The take-over of an open pull request by the coordination of its repository (ADR-5847,
docs/platform/pull-request-records.md, "A repository that becomes coordinated").

Until the organization lists a repository, the hub keeps its pull requests outside the core repositories: the row of
`hub.pull_record_pull`, the review records that name this row, the tasks through the names of their links
(`hub.pr_link_pull`, `hub.pr_involvement`) and a person's wait under the row's ID. Once the repository is a listed
coordinated core repository the hub decides by the rows of the core: `hub.core_pull_task`, the records that name the
repository with their rows of `hub.core_review`, and the wait under the ID of `hub.core_pull`. Nothing else carries the
first over to the second, so an open pull request would lose its clean reviews and its task, and stay a draft until
somebody reviewed it again; a person's wait would be lost too, and with it a hold.

The job `records.takeover` closes that gap. It compares what is kept, not when the repository was listed (one the
organization listed for the overview before keeps its old `listed_at`), so it heals itself after a stop of the hub and
does nothing twice (`FIND`). An event begins it (KONZEPT E-105): the commit that wrote a pull request for the first
time, by the reader or a delivery, and the one that changed the list (`outside_hold.wake_takeover`). Its timed pass is
only the safety net, and what that pass alone finds is logged as a defect of the event path (`LOST`), except in the
first pass of a process, which takes over what changed while the hub was stopped. Per pull request, in two
transactions:

1. `_ties`: the involvement rows of the links a device named, as `agent_hub.pulls.tasks.link_operation` would have
   written them, and a person's open wait. A name a member gave a link by hand never proves who created a pull request
   (`agent_hub.automerge.admins`), but it can speak against it, so the creations of such links are written as well where
   a device's name proves one. Without the ID of the pull request (`pull_id` stays null) a creation counts only by its
   time (`admins.creation_counts`). The audit lock comes first, the lock order of migration
   `20261214231556_core_pull_claimed`. An ended wait is not opened again.
2. `_reviews`: the review records of every head, oldest first, as copies that name the repository, each with its
   findings; then each decides as a new one does (`store.decide_review`). `hub.pull_record` is append-only, so the old
   ones stay. Giver, task, time, run, models, counts and class are kept: a merge blocker holds as before, and a record
   of an older head decides nothing at the present one. The to-dos stay on their task and name the old row; none is
   opened a second time, and `todos_left` does not grow. A carried review is not copied: `agent_hub.pulls.review_carry`
   compares the head again and carries the copied review over.

The ties and the wait come first, so no clean review ever stands without the hold beside it. After the commit the
reader reads the pull request again and the stored decision follows (`agent_hub.pulls.signals`). The job reads nothing
from GitHub and writes nothing there. It runs only while the hub keeps records outside the core repositories and the
records decide; else it reads and writes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.features import RECORDS_DECIDE
from agent_hub.jobs import Job, wake, wakes
from agent_hub.records import outside, store
from agent_hub.records.outside_hold import TAKEOVER_JOB

LOG = logging.getLogger("agent_hub.records")
INTERVAL_SECONDS = 60
SPACING_SECONDS = 0.5
"""The least time between two passes, so the first read of a repository with many pull requests is few passes."""
PER_PASS = 20
"""At most this many pull requests in one pass; the next pass follows at once and takes the rest."""
RETRY_AFTER = timedelta(minutes=5)
"""A pull request whose take-over failed is tried again after this time, so a lasting failure does not fill the log."""
LOST = "records.takeover repo=%s number=%d found by the timed pass without a wake so far (a defect of the event path)"
"""The log line of a pull request no event announced (CONTRIBUTING.md, the hard rule on events, point 6)."""

_OPEN: LiteralString = (
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
    " LEFT JOIN hub.pull_record_pull o ON o.org_id = p.org_id AND o.repo = r.full_name AND o.number = p.number"
    " WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
)
"""The open pull requests of the organization's listed coordinated repositories (`core_pull_open_number`), each with
its row from before (`pull_record_pull_key`)."""
_MISSING: LiteralString = (
    "NOT EXISTS (SELECT 1 FROM hub.pull_record k WHERE k.repo_id = %s AND k.number = x.number"
    " AND k.head_sha = x.head_sha AND k.run = x.run AND k.kind = 'review')"
)
FIND: LiteralString = (
    "SELECT d.* FROM (SELECT p.id, p.repo_id, p.number, r.full_name, o.id AS before,"
    # no subquery is an EXISTS: the planner may hash one in a select list, which reads the whole table
    " (SELECT true FROM hub.core_pull_task t WHERE t.repo_id = p.repo_id AND t.number = p.number"
    " AND t.role = 'created' LIMIT 1) IS NULL"
    " AND (SELECT true FROM hub.pr_link_pull n JOIN hub.pr_involvement i"
    " ON i.wg_id = n.wg_id AND i.epoch = n.epoch AND i.tag = n.tag WHERE n.repo = r.full_name AND n.number = p.number"
    " AND n.org_id = p.org_id AND n.source = 'device' AND i.role = 'created' AND i.session_id IS NOT NULL"
    " LIMIT 1) IS NOT NULL AS ties,"
    " (SELECT true FROM hub.pull_person_wait w WHERE w.pull_id = o.id AND w.ended_at IS NULL) IS NOT NULL"
    " AND (SELECT true FROM hub.pull_person_wait w WHERE w.pull_id = p.id) IS NULL AS waits,"
    " (SELECT true FROM hub.pull_record x WHERE x.pull_id = o.id AND x.kind = 'review' AND "
    + _MISSING.replace("%s", "p.repo_id")
    + " LIMIT 1) IS NOT NULL AS reviews"
    + _OPEN
    + ") d WHERE d.ties OR d.waits OR d.reviews ORDER BY d.id"
)
"""The pull requests with something to take over: no created task link while a device's link names a creation, a
person's open wait without one at the new ID, or a review record without its copy. Each part is one probe or one short
range of an index per open pull request (`core_pull_task_created`, `pr_link_pull_number`, `pr_involvement_pull`,
`pull_person_wait_pkey`, `pull_record_outside_head`, `pull_record_review`)."""
TIES: LiteralString = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)"
    " SELECT i.id, n.org_id, %(repo)s, n.number, i.task_id, i.session_id, i.id, i.role, 'operation', i.at"
    " FROM hub.pr_link_pull n JOIN hub.pr_involvement i ON i.wg_id = n.wg_id AND i.epoch = n.epoch AND i.tag = n.tag"
    " WHERE n.repo = %(name)s AND n.number = %(number)s AND n.org_id = %(org)s AND i.session_id IS NOT NULL"
    " AND (n.source = 'device' OR i.role = 'created') ORDER BY i.task_id, i.id ON CONFLICT (id) DO NOTHING"
)
"""The task links of the pull request, each under the ID of its involvement row, which is its operation's."""
WAITS: LiteralString = (
    "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at)"
    " SELECT %(pull)s, w.org_id, w.login, w.set_at FROM hub.pull_person_wait w"
    " WHERE w.pull_id = %(before)s AND w.ended_at IS NULL ON CONFLICT (pull_id) DO NOTHING"
)
REVIEWS: LiteralString = (
    "SELECT x.id, x.head_sha FROM hub.pull_record x WHERE x.pull_id = %s AND x.kind = 'review' AND "
    + _MISSING
    + " ORDER BY x.at, x.id"
)
COPY: LiteralString = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    " passes, models, blockers, todos, hints, automerge_class) SELECT %(id)s, x.org_id, x.wg_id, %(repo)s, x.number,"
    " x.kind, x.head_sha, x.session_id, x.task_id, x.at, x.run, x.passes, x.models, x.blockers, x.todos, x.hints,"
    " x.automerge_class FROM hub.pull_record x WHERE x.id = %(record)s"
    " ON CONFLICT (repo_id, number, head_sha, run) WHERE kind = 'review' DO NOTHING RETURNING " + store.READ_COLUMNS
)
COPY_FINDINGS: LiteralString = (
    "INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm, todo_id)"
    " SELECT %(id)s, f.position, f.org_id, f.class, f.harm, f.todo_id FROM hub.pull_finding f"
    " WHERE f.record_id = %(record)s"
)


@dataclass(frozen=True)
class Due:
    """A row of `FIND`: the pull request of the core with its repository, its row from before and what is missing."""

    pull: UUID
    repo: UUID
    number: int
    name: str
    before: UUID | None
    ties: bool
    waits: bool
    reviews: bool


@dataclass
class Kept:
    """What a process keeps between two passes: the pull requests whose take-over failed, each with the time of its next
    try, and how many wakes the last pass had seen (`jobs.wakes`), None before the first one."""

    failed: dict[UUID, datetime] = field(default_factory=dict)
    wakes: int | None = None


KEPT = Kept()


def on(switches: Any) -> bool:
    """Whether the hub keeps records outside the core repositories and the records decide."""
    return switches is not None and outside.on(switches) and bool(switches.enabled(RECORDS_DECIDE))


def find(connection: Any, org: UUID) -> list[Due]:
    return [Due(*row) for row in connection.execute(FIND, {"org": org}).fetchall()]


def _ties(connection: Any, org: UUID, item: Due) -> None:
    """Write the task links and the person's wait (module docstring, 1)."""
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    if item.ties:
        connection.execute(TIES, {"repo": item.repo, "name": item.name, "number": item.number, "org": org})
    if item.waits:
        connection.execute(WAITS, {"pull": item.pull, "before": item.before})


def _reviews(connection: Any, org: UUID, item: Due, *, switches: Any, now: datetime) -> int:
    """Copy the review records and let each decide (module docstring, 2); how many were copied. The pull request's row
    is held first, as by every writer of a record."""
    if connection.execute(store.LOCK_PULL, (item.repo, item.number)).fetchone() != (org,):
        return 0
    copied = 0
    rows: Sequence[Any] = connection.execute(REVIEWS, (item.before, item.repo)).fetchall()
    for record, head in rows:
        values = {"id": UUID(uuid7(int(now.timestamp() * 1000))), "repo": item.repo, "record": record}
        row = connection.execute(COPY, values).fetchone()
        if row is None:
            continue
        connection.execute(COPY_FINDINGS, values)
        connection.execute(store.PULL_COUNTS, {"head": head, "opened": 0, "repo": item.repo, "number": item.number})
        store.decide_review(connection, store.Stored(store._record(row), []), switches=switches, now=now)
        copied += 1
    return copied


def _take(context: Any, org: UUID, item: Due) -> int:
    now = context.clock()
    if item.ties or item.waits:
        with transaction(context.pool) as connection:
            _ties(connection, org, item)
    if not item.reviews:
        return 0
    with transaction(context.pool) as connection:
        return _reviews(connection, org, item, switches=context.config.features, now=now)


def run_pass(context: Any, org: UUID, kept: Kept) -> int:
    """One pass of the job: how many pull requests it took over. A failure of one is logged and holds no other up."""
    from agent_hub.pulls import frames, signals  # noqa: PLC0415 - the hand-off imports the records

    now = context.clock()
    heard = wakes(TAKEOVER_JOB)
    unheard, kept.wakes = heard == kept.wakes, heard
    with transaction(context.pool) as connection:
        found = find(connection, org)
    # one tried before is no news: it failed then, and its time has come
    again = set(kept.failed)
    kept.failed = {pull: at for pull, at in kept.failed.items() if at > now}
    due = [item for item in found if item.pull not in kept.failed]
    taken = 0
    for item in due[:PER_PASS]:
        if unheard and item.pull not in again:
            LOG.warning(LOST, item.name, item.number)
        try:
            copied = _take(context, org, item)
        except Exception:
            LOG.exception("records.takeover repo=%s number=%d failed", item.name, item.number)
            kept.failed[item.pull] = now + RETRY_AFTER
            continue
        taken += 1
        LOG.info(
            "records.takeover repo=%s number=%d ties=%s wait=%s reviews=%d",
            item.name, item.number, item.ties, item.waits, copied,
        )  # fmt: skip
        signals.on_recorded(signals.RECORDED, {"repo_id": item.repo, "number": item.number})
    if taken:
        frames.send([org])
    if len(due) > PER_PASS:
        wake(TAKEOVER_JOB)
    return taken


def sweep(context: Any) -> int:
    """The job `records.takeover`: one pass for the organization of the core repositories while `on`."""
    org = context.config.core_repos_org
    if org is None or not on(context.config.features):
        return 0
    return run_pass(context, UUID(str(org)), KEPT)


JOBS = (Job(TAKEOVER_JOB, INTERVAL_SECONDS, sweep, wakeable=True, spacing_seconds=SPACING_SECONDS),)

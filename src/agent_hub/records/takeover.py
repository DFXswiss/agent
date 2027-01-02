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
time, by the reader or a delivery, one that changed a link, its setting or its task (`outside_hold.wake`), and one that
changed the list or GitHub's ID of a repository (`outside_hold.wake_takeover`): of the core repository, which its first
read writes and a delivery can come before, or of the covered one. Its timed pass is only the safety net, and what that
pass alone takes over is logged as a defect of the event path (`LOST`), except in the first pass of a process, which
takes over what changed while the hub was stopped. Per pull request, in two transactions:

1. `_ties`: the involvement rows of the links a device named, in every role, as `agent_hub.pulls.tasks.link_operation`
   would have written them, and a person's open wait. Only the role `created` can prove whose pull request it is. A name
   a member gave a link by hand never proves it (`agent_hub.automerge.admins`), but it can speak against it, so the
   creations of such links are written as well where a device's name proves one. Without the ID of the pull request
   (`pull_id` stays null) a creation counts only by its time (`admins.creation_counts`). The audit lock comes first, the
   lock order of migration `20261214231556_core_pull_claimed`. An ended wait is not opened again.
2. `_reviews`: the review records that can still decide, as copies that name the repository, each with its findings;
   then each decides as a new one does (`store.decide_review`). These are the records of the present head and the newest
   one of each run, from which `agent_hub.pulls.review_carry` compares a later head: at most four, so the pull
   request's row is held shortly. `hub.pull_record` is append-only, so the old ones stay. Giver, task, time, run,
   models, counts and class are kept: a merge blocker holds as before, and a record of an older head decides nothing at
   the present one. The to-dos stay on their task and name the old row; none is opened a second time, and `todos_left`
   does not grow. A carried review is not copied: the head is compared again and the copied review carried over.

The ties and the wait come first, so no clean review ever stands without the hold beside it. What is left aside (`Kept`)
is logged once and looked at again in every pass; the event that ends the reason wakes the job as well:

- `identity`: **a name is not the repository** (`agent_hub.pulls.covered.store`). Everything above names a pull request
  by the repository's name and its number, and GitHub gives the name of a renamed or deleted repository to another one.
  So nothing is taken over before GitHub's ID of the covered repository (`hub.covered_repo`) is known and is that of the
  core repository, and never what was said before the repository took the name (`name_taken_at`) or before GitHub
  created the present pull request (`_SINCE`).
- `off`: a link without a name that may be the pull request is set `off` (`merging.requests.UNNAMED_OFF`). Such an `off`
  holds no pull request of a core repository, so only the wait is taken over: without its task the hub neither marks the
  pull request ready nor merges it by itself. A name of the link or another setting ends that.
- `review2`: a clean Review 2 that the approval policy does not count, because it names another model
  (`pulls.store.counted_review`). A copy would count for nothing and take the one place a run has at a head, so the
  Review 2 the policy asks for would be refused (`review_recorded`). One with a merge blocker is copied whatever model
  it names: it holds, and its repair is a new head.

After the commit the reader reads the pull request again and the stored decision follows (`agent_hub.pulls.signals`).
The job reads nothing from GitHub and writes nothing there. It runs only while the hub keeps records outside the core
repositories and the records decide; else it reads and writes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.automerge.admins import CREATION_SKEW
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.features import RECORDS_DECIDE
from agent_hub.jobs import Job, wake, wakes
from agent_hub.merging.requests import UNNAMED_OFF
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
ASIDE = "records.takeover repo=%s number=%d waits reason=%s"
"""The log line of a pull request something keeps from being taken over, once per reason (module docstring)."""
IDENTITY, OFF, REVIEW2 = "identity", "off", "review2"

_SINCE: LiteralString = "GREATEST(p.created_at - " + CREATION_SKEW + ", c.name_taken_at)"
"""From when on a word kept by the repository's name and the number is one of the present pull request `p`: since GitHub
created it, and since the covered repository `c` has its name."""
_COVERED: LiteralString = " hub.covered_repo c ON c.org_id = r.org_id AND c.full_name = r.full_name"
# every sub-select below is a scalar one, no EXISTS: the planner may hash an EXISTS, which reads the whole table
_TIED: LiteralString = (
    " FROM hub.pr_link_pull n JOIN hub.pr_involvement i ON i.wg_id = n.wg_id AND i.epoch = n.epoch AND i.tag = n.tag"
    " WHERE n.repo = {name} AND n.number = {number} AND n.org_id = {org} AND i.session_id IS NOT NULL"
    " AND i.at >= {since} AND (n.source = 'device' OR (i.role = 'created' AND (SELECT true FROM hub.pr_link_pull m"
    " JOIN hub.pr_involvement j ON j.wg_id = m.wg_id AND j.epoch = m.epoch AND j.tag = m.tag WHERE m.repo = n.repo"
    " AND m.number = n.number AND m.org_id = n.org_id AND m.source = 'device' AND j.role = 'created'"
    " AND j.session_id IS NOT NULL AND j.at >= {since} LIMIT 1) IS NOT NULL))"
    " AND (SELECT true FROM hub.core_pull_task t WHERE t.id = i.id) IS NULL"
)
"""The involvement rows `i` to write as task links: every one of a link a device named, and a creation of a link a
member named beside one a device named; without those that have their task link.

Two kinds stay out, also where a creation a member named would speak against an admin's pull request:

- A row older than the pull request or the repository's name (`_SINCE`). No operation creates a pull request that does
  not exist yet, so its creation is that of an earlier pull request of this name and number. It says nothing of the
  present one, neither for it nor against it.
- A row without a session. That is a person's request that the task works on the pull request (role `asked`, constraint
  `pr_involvement_asked`), never a creation: a creation always has the session of its operation. The core keeps task
  links of operations and titles alone, so it has no row for such a request."""
_DECIDING: LiteralString = (
    "x.pull_id = {before} AND x.kind = 'review' AND x.at >= {since}"
    " AND (SELECT true FROM hub.pull_record k WHERE k.repo_id = p.repo_id AND k.number = p.number"
    " AND k.head_sha = x.head_sha AND k.run = x.run AND k.kind = 'review') IS NULL"
    " AND (x.head_sha = p.head_sha OR ((SELECT true FROM hub.pull_record y WHERE y.pull_id = x.pull_id"
    " AND y.kind = 'review' AND y.run = x.run AND (y.at, y.id) > (x.at, x.id) LIMIT 1) IS NULL"
    " AND (SELECT true FROM hub.pull_record k WHERE k.repo_id = p.repo_id AND k.number = p.number"
    " AND k.kind = 'review' AND k.run = x.run AND k.at > x.at LIMIT 1) IS NULL))"
)
"""The review records `x` without a copy that can still decide for the pull request `p`: those of its present head, and
the newest one of each run unless the core has a newer one."""
FIND: LiteralString = (
    "SELECT d.* FROM (SELECT p.id, p.repo_id, p.number, r.full_name, p.base, o.id AS before,"
    " coalesce(c.github_id = r.github_id, false) AS same, s.since,"
    " (SELECT true"
    + _TIED.format(name="r.full_name", number="p.number", org="p.org_id", since="s.since")
    + " LIMIT 1) IS NOT NULL AS ties,"
    " (SELECT true FROM hub.pull_person_wait w WHERE w.pull_id = o.id AND w.ended_at IS NULL AND w.set_at >= s.since)"
    " IS NOT NULL AND (SELECT true FROM hub.pull_person_wait w WHERE w.pull_id = p.id) IS NULL AS waits,"
    " (SELECT true FROM hub.pull_record x WHERE "
    + _DECIDING.format(before="o.id", since="s.since")
    + " LIMIT 1) IS NOT NULL AS reviews"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
    " LEFT JOIN hub.pull_record_pull o ON o.org_id = p.org_id AND o.repo = r.full_name AND o.number = p.number"
    " LEFT JOIN" + _COVERED + " CROSS JOIN LATERAL (SELECT " + _SINCE + ") s(since)"
    " WHERE r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    ") d WHERE d.ties OR d.waits OR d.reviews ORDER BY d.id"
)
"""The open pull requests of the organization's listed coordinated repositories (`core_pull_open_number`) with something
to take over, each with its row from before (`pull_record_pull_key`): an involvement row without its task link, a
person's open wait without one at the new ID, or a review record that can still decide without its copy. Each part is
one probe or one short range of an index per open pull request (`pr_link_pull_number`, `pr_involvement_pull`,
`core_pull_task_pkey`, `pull_person_wait_pkey`, `pull_record_outside_by_pull`, `pull_record_review`,
`pull_record_by_pull`, `covered_repo_name`)."""
SAME: LiteralString = (
    "SELECT c.github_id = r.github_id AND " + _SINCE + " = %(since)s FROM hub.core_pull p JOIN hub.core_repo r"
    " ON r.id = p.repo_id JOIN" + _COVERED + " WHERE p.id = %(pull)s AND p.state = 'open' AND r.unlisted_at IS NULL"
    " AND r.coordinated"
)
"""Whether the pull request is still the one `FIND` read, asked again in each writing transaction (unique keys)."""
HELD: LiteralString = (
    "SELECT " + UNNAMED_OFF + " FROM (SELECT %(before)s::uuid AS id, %(org)s::uuid AS org_id, %(name)s::text AS repo,"
    " %(number)s::integer AS number, (SELECT q.task_id FROM hub.pull_record_pull q WHERE q.id = %(before)s::uuid)"
    " AS task_id) p"
)
"""Whether an `off` of a link without a name may be this pull request's (module docstring, `off`)."""
TIES: LiteralString = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)"
    " SELECT i.id, n.org_id, %(repo)s, n.number, i.task_id, i.session_id, i.id, i.role, 'operation', i.at"
    + _TIED.format(name="%(name)s", number="%(number)s", org="%(org)s", since="%(since)s")
    + " ORDER BY i.task_id, i.id ON CONFLICT (id) DO NOTHING"
)
"""The task links of the pull request, each under the ID of its involvement row, which is its operation's."""
WAITS: LiteralString = (
    "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at)"
    " SELECT %(pull)s, w.org_id, w.login, w.set_at FROM hub.pull_person_wait w WHERE w.pull_id = %(before)s"
    " AND w.ended_at IS NULL AND w.set_at >= %(since)s ON CONFLICT (pull_id) DO NOTHING"
)
REVIEWS: LiteralString = (
    "SELECT x.id, x.head_sha, x.run, x.blockers, x.models FROM hub.core_pull p JOIN hub.pull_record x"
    " ON x.pull_id = %(before)s WHERE p.id = %(pull)s AND "
    + _DECIDING.format(before="%(before)s", since="%(since)s")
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
    """A row of `FIND`: the pull request of the core with its repository, its row from before, whether the repository is
    the one the earlier rows name, from when on they count, and what is missing."""

    pull: UUID
    repo: UUID
    number: int
    name: str
    base: str
    before: UUID | None
    same: bool
    since: datetime
    ties: bool
    waits: bool
    reviews: bool


@dataclass(frozen=True)
class Taken:
    """What the take-over of one pull request did: whether it wrote anything, how many reviews it copied, and why
    something is left aside (module docstring), None when nothing is."""

    wrote: bool = False
    copied: int = 0
    aside: str | None = None


@dataclass
class Kept:
    """What a process keeps between two passes: the pull requests whose take-over failed, each with the time of its next
    try, those left aside with the reason, and how many wakes the last pass had seen (`jobs.wakes`), None before the
    first one."""

    failed: dict[UUID, datetime] = field(default_factory=dict)
    aside: dict[UUID, str] = field(default_factory=dict)
    wakes: int | None = None


KEPT = Kept()


def on(switches: Any) -> bool:
    """Whether the hub keeps records outside the core repositories and the records decide."""
    return switches is not None and outside.on(switches) and bool(switches.enabled(RECORDS_DECIDE))


def find(connection: Any, org: UUID) -> list[Due]:
    return [Due(*row) for row in connection.execute(FIND, {"org": org}).fetchall()]


def _same(connection: Any, item: Due) -> bool:
    row = connection.execute(SAME, {"pull": item.pull, "since": item.since}).fetchone()
    return row is not None and bool(row[0])


def _ties(connection: Any, org: UUID, item: Due, *, held: bool) -> bool:
    """Write the task links, unless an `off` holds them back, and the person's wait (module docstring, 1); whether the
    pull request is still the one `FIND` read."""
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    if not _same(connection, item):
        return False
    if item.ties and not held:
        values = {"repo": item.repo, "name": item.name, "number": item.number, "org": org, "since": item.since}
        connection.execute(TIES, values)
    if item.waits:
        connection.execute(WAITS, {"pull": item.pull, "before": item.before, "since": item.since})
    return True


def _counts(connection: Any, item: Due, run: int, blockers: int, models: Sequence[str] | None) -> bool:
    """Whether a copy of the record would count or hold (module docstring, `review2`). The tasks of the pull request
    decide whether its policy's fallback model counts, so their links are written before."""
    from agent_hub.pulls import a38_reviews  # noqa: PLC0415 - the pulls area imports the records
    from agent_hub.pulls import store as pulls  # noqa: PLC0415

    if run != 2 or blockers:
        return True
    named = set(models or ())
    review = a38_reviews.Review(run, "", "no_defect", 0, next(iter(named)) if len(named) == 1 else None)
    model = pulls.review2_model(item.name, item.base)
    return pulls.counted_review(review, model) or pulls.counted_review(
        review, model, pulls.fallback_of(connection, item.repo, item.name, item.base, item.number)
    )


def _reviews(connection: Any, org: UUID, item: Due, *, switches: Any, now: datetime) -> Taken:
    """Copy the review records and let each decide (module docstring, 2). The pull request's row is held as by every
    writer of a record, and only once there is one to copy."""
    values = {"before": item.before, "pull": item.pull, "since": item.since}
    rows: Sequence[Any] = connection.execute(REVIEWS, values).fetchall()
    counting = [row for row in rows if _counts(connection, item, int(row[2]), int(row[3]), row[4])]
    aside = None if len(counting) == len(rows) else REVIEW2
    if not counting:
        return Taken(aside=aside)
    if connection.execute(store.LOCK_PULL, (item.repo, item.number)).fetchone() != (org,):
        return Taken()
    if not _same(connection, item):
        return Taken(aside=IDENTITY)
    copied = 0
    for record, head, *_facts in counting:
        ids = {"id": UUID(uuid7(int(now.timestamp() * 1000))), "repo": item.repo, "record": record}
        row = connection.execute(COPY, ids).fetchone()
        if row is None:
            continue
        connection.execute(COPY_FINDINGS, ids)
        connection.execute(store.PULL_COUNTS, {"head": head, "opened": 0, "repo": item.repo, "number": item.number})
        store.decide_review(connection, store.Stored(store._record(row), []), switches=switches, now=now)
        copied += 1
    return Taken(copied > 0, copied, aside)


def _take(context: Any, org: UUID, item: Due) -> Taken:
    if not item.same:
        return Taken(aside=IDENTITY)
    with transaction(context.pool) as connection:
        asked = {"before": item.before, "org": org, "name": item.name, "number": item.number}
        row = connection.execute(HELD, asked).fetchone()
    held = row is None or bool(row[0])  # in doubt the `off` holds
    wrote = item.waits or (item.ties and not held)
    if wrote:
        with transaction(context.pool) as connection:
            if not _ties(connection, org, item, held=held):
                return Taken(aside=IDENTITY)
    if held:
        return Taken(wrote, aside=OFF)
    if not item.reviews:
        return Taken(wrote)
    with transaction(context.pool) as connection:
        found = _reviews(connection, org, item, switches=context.config.features, now=context.clock())
    return Taken(wrote or found.wrote, found.copied, found.aside)


def run_pass(context: Any, org: UUID, kept: Kept) -> int:
    """One pass of the job: how many pull requests it took something over of. A failure of one is logged and holds no
    other up, and neither does one left aside."""
    from agent_hub.pulls import frames, signals  # noqa: PLC0415 - the hand-off imports the records

    now = context.clock()
    heard = wakes(TAKEOVER_JOB)
    unheard, kept.wakes = heard == kept.wakes, heard
    with transaction(context.pool) as connection:
        found = find(connection, org)
    # one that failed before is no news; for one left aside an event ends the reason, so it is one without a wake
    again = set(kept.failed)
    kept.failed = {pull: at for pull, at in kept.failed.items() if at > now}
    before, kept.aside = kept.aside, {item.pull: kept.aside[item.pull] for item in found if item.pull in kept.aside}
    due = sorted((item for item in found if item.pull not in kept.failed), key=lambda item: item.pull in before)
    taken = tried = 0
    for item in due:
        if tried >= PER_PASS:
            wake(TAKEOVER_JOB)  # also for those left aside before: what ended the reason may be true of all of them
            break
        kept.aside.pop(item.pull, None)
        try:
            done = _take(context, org, item)
        except Exception:
            LOG.exception("records.takeover repo=%s number=%d failed", item.name, item.number)
            kept.failed[item.pull] = now + RETRY_AFTER
            tried += 1
            continue
        if done.aside is not None:
            kept.aside[item.pull] = done.aside
            if before.get(item.pull) != done.aside:
                LOG.info(ASIDE, item.name, item.number, done.aside)
        if not done.wrote:
            continue
        tried += 1
        taken += 1
        if unheard and item.pull not in again:
            LOG.warning(LOST, item.name, item.number)
        LOG.info(
            "records.takeover repo=%s number=%d ties=%s wait=%s reviews=%d",
            item.name, item.number, item.ties and done.aside != OFF, item.waits, done.copied,
        )  # fmt: skip
        signals.on_recorded(signals.RECORDED, {"repo_id": item.repo, "number": item.number})
    if taken:
        frames.send([org])
    return taken


def sweep(context: Any) -> int:
    """The job `records.takeover`: one pass for the organization of the core repositories while `on`."""
    org = context.config.core_repos_org
    if org is None or not on(context.config.features):
        return 0
    return run_pass(context, UUID(str(org)), KEPT)


JOBS = (Job(TAKEOVER_JOB, INTERVAL_SECONDS, sweep, wakeable=True, spacing_seconds=SPACING_SECONDS),)

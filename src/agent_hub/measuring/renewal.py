"""The renewal of the rows of develop that are about to be too old (ADR-2852, "The renewal between the nights"): the job
`measuring.renew` starts a measuring run of these rows alone, so that none turns develop red only because time passed.

- A row is too old at `owner.MAX_AGE` after its run, an ignored one only once its ignore ends as well (`_ENDS`). A run
  starts when a row that is in order is that far within the lead time of the organization (`Setting.renew_hours`), also
  when the hub was down and the row is too old already. It takes along what follows within `TOGETHER`, so that rows of
  the same night give one run. A red row, one nobody measured and one the hub cannot read are not renewed here: they are
  not red for their age, and the night measures them.
- The run is one like that of the night: the same start, plan, placement, bounds and pull request, only with fewer rows.
  It has neither a night nor a person, which is how the hub knows it (`measuring_run_cause`).
- Nothing starts for a row that is renewed already: while a run of the repository is under way, while the night's run is
  still to start within its window, for a row the coming night renews with the lead time left (`_left_to_night`), for
  one whose fresh result stands in an open pull request of a measuring run or in one merged a moment ago
  (`publish.carried`), and for one that names an open pull request as its repair (`hub.entry_repair`).
- A row gets `TRIES` runs per expiry at most, `RETRY` apart. The hub counts them from the runs it keeps: those of this
  job that measured the row and began after the result the list still has. So a new result begins a new count, and no
  counter can be lost or drift. After the last one, or when a person stopped one, the hub starts no further run for that
  row, and `given_up` names it with the reason of the last run. Each pass stores these rows as the page shows them
  (`hub.measuring_setting.given_up`), so that a request only reads them (E-101).
- One pass looks at a repository in one transaction, which holds the lock of its starts (`store.lock`) before it reads
  anything. So two hubs at the same time start one run, and one that ends in between leaves either a planned run with
  its audit row or nothing.
- Only the hub of `night.ENVIRONMENT` renews, as only it has a night. The job needs a clock, because no event says that
  time passed (E-105).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.measuring import night, plan, publish, rules, settings, store
from agent_hub.pulls import owner

LOG = logging.getLogger("agent_hub.measuring")
TRIES = 3
"""The most runs that renew a row before the hub gives it up."""
RETRY = timedelta(hours=1)
"""The time between the end of a run that did not renew a row and the next one: what failed may be over by then."""
TOGETHER = timedelta(hours=6)
"""How much later than the lead time a row may be too old and still join the run of an earlier one."""
NEAR = timedelta(hours=2)
"""How much of the lead time a row may lack at the start of the night and still be left to it: a run that started just
before would hold the night back."""
TAKEN_OVER = timedelta(hours=1)
"""How long a merged pull request counts as the renewal of its rows, and one the hub did not read yet as open: by then
the central synchronizer has read the new lists and the pull request."""
SHOWN = 10
"""The rows given up on one page, the first that is too old first."""
NOT_FINISHED, NOT_ENTERED = "not_finished", "not_entered"
"""The reasons of a row its run gave no result, or whose result it could not enter, when no VM names another one."""
NOT_MERGED, PULL_CLOSED, NOT_TAKEN = "not_merged", "pull_closed", "not_taken"
"""The reasons of a row whose result no list has: nobody merged the pull request before the result was too old as well,
somebody closed it, or the list did not take the line."""

_ENDS = (
    "greatest(l.at + %(age)s, CASE WHEN NOT l.ignored_unreadable AND l.ignored_until <= %(now)s + %(ahead)s"
    " THEN l.ignored_until END)"
)
"""When a row turns the branch red by its age (`owner.JUDGED`): an ignore that is valid keeps it until it ends."""
_SOUND = (
    "l.branch = 'develop' AND l.gone_at IS NULL AND l.state = 'run' AND l.at <= %(now)s"
    " AND l.result IS DISTINCT FROM 'fail'"
)
"""A row that is in order but for its age."""
_DUE = (
    f"SELECT l.list, l.entry, {_ENDS} AS due_at FROM hub.core_list_row l WHERE l.repo_id = %(repo)s AND {_SOUND}"
    f" AND {_ENDS} <= %(until)s AND NOT EXISTS (SELECT FROM hub.entry_repair q JOIN hub.core_pull p"
    " ON p.repo_id = q.repo_id AND p.number = q.number AND p.state = 'open'"
    " WHERE q.repo_id = l.repo_id AND q.list = l.list AND q.entry = l.entry) ORDER BY due_at, l.list, l.entry"
)
_TRIED = (
    f"WITH tried AS (SELECT m.repo_id, r.list, r.entry, {_ENDS} AS due_at, count(*) AS tries,"
    " (array_agg(m.id ORDER BY m.created_at DESC, m.id DESC))[1] AS last"
    " FROM hub.measuring_run m JOIN hub.measuring_row r ON r.run_id = m.id"
    " JOIN hub.core_list_row l ON l.repo_id = m.repo_id AND l.list = r.list AND l.entry = r.entry"
    f" AND {_SOUND} AND l.at < m.created_at"
    " WHERE m.org_id = %(org)s AND (%(repo)s::uuid IS NULL OR m.repo_id = %(repo)s)"
    " AND m.night IS NULL AND m.started_by IS NULL GROUP BY m.repo_id, r.list, r.entry, due_at)"
    " SELECT c.full_name, c.alias, t.list, t.entry, t.due_at, t.tries, m.state, m.reason, m.ended_at, r.at,"
    " r.was IS NOT NULL, j.reason, e.reason, p.state, p.merged_at"
    " FROM tried t JOIN hub.core_repo c ON c.id = t.repo_id AND c.unlisted_at IS NULL"
    " JOIN hub.measuring_run m ON m.id = t.last"
    " JOIN hub.measuring_row r ON r.run_id = m.id AND r.list = t.list AND r.entry = t.entry"
    " JOIN hub.measuring_job j ON j.id = r.job_id LEFT JOIN hub.measuring_job e ON e.id = r.enter_job_id"
    " LEFT JOIN hub.core_pull p ON p.repo_id = m.repo_id AND p.number = m.number"
    " ORDER BY t.due_at, c.full_name, c.alias, t.list, t.entry"
)
"""The rows this job had runs for since the result the list still has, with how many and what became of the last one."""
_SHOWN = (
    "SELECT (given_up->>'total')::int, jsonb_path_query_array(given_up, '$.rows[$begin to $end]',"
    " jsonb_build_object('begin', %(begin)s::int, 'end', %(end)s::int))"
    " FROM hub.measuring_setting WHERE org_id = %(org)s"
)
"""One page of the stored rows given up; a place after the last one gives no row."""


@dataclass(frozen=True)
class Tried:
    """A row with the runs that were to renew it (`_TRIED`): `state` to `ended_at` are those of the last one, `at` and
    `entered` what it did for the row, `job` and `enter` why its VMs ended, `pull` what became of its pull request."""

    repo: str | None
    alias: str | None
    list: str
    entry: str
    due_at: datetime
    tries: int
    state: str
    why: str | None
    ended_at: datetime | None
    at: datetime | None
    entered: bool
    job: str | None
    enter: str | None
    pull: str | None
    merged_at: datetime | None

    @property
    def spent(self) -> bool:
        """Whether no further run starts for the row; a run a person stopped does not start again, as at night."""
        return self.tries >= TRIES or self.state == rules.STOPPED

    def open(self, now: datetime) -> bool:
        """Whether the last run may still renew the row: it goes on, or its result waits for the merge or was merged a
        moment ago."""
        if self.ended_at is None:
            return True
        if self.state != rules.DONE or self.at is None or not self.entered:
            return False
        if self.pull == "open":
            return self.at + owner.MAX_AGE > now
        since = self.ended_at if self.pull is None else self.merged_at
        return since is not None and since > now - TAKEN_OVER

    @property
    def reason(self) -> str:
        """Why the last run did not renew the row."""
        if self.state == rules.STOPPED:
            return self.state
        if self.at is None:
            return self.job or self.why or NOT_FINISHED
        if self.state != rules.DONE:
            return self.why or self.state
        if not self.entered:
            return self.enter or NOT_ENTERED
        return {"open": NOT_MERGED, "closed": PULL_CLOSED}.get(self.pull or "", NOT_TAKEN)

    @property
    def described(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "alias": self.alias,
            "list": self.list,
            "entry": self.entry,
            "due_at": format_time(self.due_at),
            "tries": self.tries,
            "reason": self.reason,
        }


class NotPlanned(Exception):
    """The run could not be planned in the transaction of its start, which is taken back."""


def _asked(now: datetime) -> dict[str, Any]:
    return {"now": now, "age": owner.MAX_AGE, "ahead": owner.IGNORE_AHEAD}


def tried(connection: store.Connection, org_id: UUID, now: datetime, repo_id: UUID | None = None) -> list[Tried]:
    """The rows of the organization, or of one repository, that had runs of this job and still have their old result."""
    rows = connection.execute(_TRIED, {**_asked(now), "org": org_id, "repo": repo_id}).fetchall()
    return [Tried(*row) for row in rows]


def given_up(connection: store.Connection, org_id: UUID, lead: timedelta, now: datetime) -> list[Tried]:
    """The rows within the lead time the hub starts no further run for, the first that is too old first."""
    found = tried(connection, org_id, now)
    return [row for row in found if row.spent and not row.open(now) and row.due_at <= now + lead]


def _keep(connection: store.Connection, org_id: UUID, now: datetime) -> None:
    """Store the rows given up as the page shows them; an unchanged answer writes nothing."""
    setting = settings.read(connection, org_id)
    if setting is None:
        return
    lost = given_up(connection, org_id, setting.lead, now)
    answer = Jsonb({"total": len(lost), "rows": [row.described for row in lost]})
    connection.execute(
        "UPDATE hub.measuring_setting SET given_up = %(answer)s"
        " WHERE org_id = %(org)s AND given_up IS DISTINCT FROM %(answer)s",
        {"org": org_id, "answer": answer},
    )


def shown(connection: store.Connection, org_id: UUID, begin: int = 0) -> tuple[dict[str, Any], int | None]:
    """One page of the rows given up as the last pass stored them, from the place `begin`, and the place of the next
    page, None on the last one; none before the first pass and without a setting."""
    row = connection.execute(_SHOWN, {"org": org_id, "begin": begin, "end": begin + SHOWN - 1}).fetchone()
    if row is None or row[0] is None:
        return {"total": 0, "rows": []}, None
    following = begin + SHOWN
    return {"total": row[0], "rows": row[1]}, following if following < row[0] else None


def _next_night(now: datetime) -> datetime:
    """When the window of the next night begins."""
    local = now.astimezone(night.ZONE)
    day = local.date() if local.hour < night.FROM else local.date() + timedelta(days=1)
    return datetime.combine(day, time(night.FROM), night.ZONE).astimezone(UTC)


def _left_to_night(due_at: datetime, lead: timedelta, now: datetime) -> bool:
    """Whether the coming night renews the row in time: it still has the lead time when the night begins, but for
    `NEAR`."""
    return due_at >= _next_night(now) + lead - NEAR


def _night_to_start(connection: store.Connection, repo_id: UUID, now: datetime) -> bool:
    """Whether the window of a night is open and the repository has not had its run: that one renews every row."""
    day = night.night(now)
    if day is None:
        return False
    had = connection.execute("SELECT 1 FROM hub.measuring_run WHERE repo_id = %s AND night = %s", (repo_id, day))
    return had.fetchone() is None


def _rows(
    connection: store.Connection, org_id: UUID, repo_id: UUID, lead: timedelta, now: datetime
) -> set[publish.Entry]:
    """The rows a run is to renew now, none while no row is within the lead time (module docstring)."""
    asked = {**_asked(now), "repo": repo_id, "until": now + lead + TOGETHER}
    due = {
        (name, entry): due_at
        for name, entry, due_at in connection.execute(_DUE, asked).fetchall()
        if not _left_to_night(due_at, lead, now)
    }
    if all(due_at > now + lead for due_at in due.values()):
        return set()
    renewed = publish.carried(
        connection, org_id, repo_id, due, since=now + lead - owner.MAX_AGE, merged=now - TAKEN_OVER
    )
    for row in tried(connection, org_id, now, repo_id):
        if row.spent or row.ended_at is None or row.ended_at > now - RETRY:
            renewed.add((row.list, row.entry))
    rows = due.keys() - renewed
    return rows if any(due[row] <= now + lead for row in rows) else set()


def _renew(connection: store.Connection, org_id: UUID, repo_id: UUID, now: datetime) -> bool:
    """Start and plan a run of the rows of one repository that are about to be too old; False when none is to start."""
    store.lock(connection, repo_id)
    repo = next((repo for repo in plan.repositories(connection, org_id) if repo.id == repo_id), None)
    setting = settings.read(connection, org_id)
    if repo is None or repo.running is not None or setting is None or _night_to_start(connection, repo_id, now):
        return False
    rows = _rows(connection, org_id, repo_id, setting.lead, now)
    if not rows:
        return False
    reason, run = plan.held(connection, repo_id, repo.lists), None
    if reason is None:
        outcome = plan.start(connection, org_id, repo, now)
        reason, run = outcome.reason, outcome.started
    if run is None or run.joined:  # the next pass looks again; nothing was tried
        LOG.warning("measuring.renew repository=%s rows=%d waits=%s", repo_id, len(rows), reason)
        return False
    run_id = run.run_id
    if not plan.plan_run(connection, run_id, now, rows):
        raise NotPlanned
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action="measuring_run.start",
            result="ok",
            org_id=org_id,
            target_kind="measuring_run",
            target_id=str(run_id),
            detail={"reason": "renewal", "rows": len(rows)},
        ),
    )
    LOG.info("measuring.renew repository=%s run=%s rows=%d", repo_id, run_id, len(rows))
    return True


def renew_waiting(context: Any) -> int:
    """The job `measuring.renew`: the number of runs it started, each repository in a transaction of its own; then it
    stores the rows given up of every organization with a setting."""
    if context.config.features.environment != night.ENVIRONMENT:
        return 0
    now = context.clock()
    with transaction(context.pool) as connection:
        measured = plan.measured(connection)
        orgs = connection.execute("SELECT org_id FROM hub.measuring_setting ORDER BY org_id").fetchall()
    count = 0
    for org_id, repo_id in measured:
        try:
            with transaction(context.pool) as connection:
                count += _renew(connection, org_id, repo_id, now)
        except Exception:  # the other repositories renew their rows all the same
            LOG.exception("measuring.renew repository=%s: no run started", repo_id)
    for (org_id,) in orgs:
        try:
            with transaction(context.pool) as connection:
                _keep(connection, org_id, now)
        except Exception:  # the page keeps the rows of the pass before, and the next pass stores them again
            LOG.exception("measuring.renew organization=%s: the rows given up are not stored", org_id)
    return count

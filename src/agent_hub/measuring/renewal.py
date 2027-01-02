"""The renewal of the rows of develop that are about to be too old (ADR-2852, "The renewal between the nights"): the job
`measuring.renew` starts a measuring run of these rows alone, so that none turns develop red only because time passed.

- A row is too old at `owner.MAX_AGE` after its run, an ignored one only once its ignore ends as well (`_ENDS`). A run
  starts when a row that is in order is that far within the lead time of the organization (`Setting.renew_hours`), also
  when the hub was down and the row is too old already. It takes along what follows within `TOGETHER`, so that rows of
  the same night give one run. A red row, also a response time over its maximum, one nobody measured and one the hub
  cannot read are not renewed here: they are not red for their age, and the night measures them.
- The run is one like that of the night: the same start, plan, placement, bounds and pull request, only with fewer rows.
  It has neither a night nor a person, which is how the hub knows it (`measuring_run_cause`).
- Nothing starts for a row that is renewed already: while a run of the repository is under way, while the night's run is
  still to start within its window, for a row the coming night renews in time (`_left_to_night`), for one whose fresh
  result stands in an open pull request of a measuring run or in one merged a moment ago (`publish.carried`), and for
  one that names an open pull request as its repair (`hub.entry_repair`).
- A row gets `TRIES` runs per expiry at most, `RETRY` apart. The hub counts them from the runs it keeps: those of this
  job that measured the row and began within the lead time of its present expiry, but for one the night took over
  (`rules.NIGHT_BEGAN`). So a new result begins a new count, and no counter can be lost or drift. After the last one, or
  when a person stopped one, the hub starts no further run for that row.
- A VM of such a run is urgent while it renews a row within the lead time (`urgent`): the hub places it before every
  other measuring VM, the one whose row is too old first before the others, and on one device per repository before the
  test runs that wait (`agent_hub.measuring.place`). The night has none.
- Four kinds of rows need a person (`waiting`): those given up, with the reason of the last run; those whose new result
  waits in an open pull request for its merge, whichever run measured them, as the hub merges none (point 16); those
  that are due while the hub does not hold the lists of develop, because it refused one or could not read them; and
  those whose renewal is under way while its VM is not there for `PATIENT`.
- The job `measuring.waits` (`agent_hub.measuring.waits`) stores these rows as the page shows them, right after an event
  that may change them and for what the passing of time changes, so that a request only reads them (E-101).
- A start sends the browsers of the organization one content-free frame after its commit, by which the open pages show
  the run (`told.run`).
- One pass looks at a repository in one transaction, which holds the lock of its starts (`store.lock`) before it reads
  anything. So two hubs at the same time start one run, and one that ends in between leaves either a planned run with
  its audit row or nothing.
- Only the hub of `night.ENVIRONMENT` renews, as only it has a night. The job needs a clock, because no event says that
  time passed (E-105).
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from agent_hub.measuring import night, plan, publish, rules, settings, store, told
from agent_hub.pulls import lists, owner
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.measuring")
TRIES = 3
"""The most runs that renew a row before the hub gives it up."""
RETRY = timedelta(hours=1)
"""The time between the end of a run that did not renew a row and the next one: what failed may be over by then."""
TOGETHER = timedelta(hours=6)
"""How much later than the lead time a row may be too old and still join the run of an earlier one."""
TO_MERGE = timedelta(hours=12)
"""How long a person may take to merge the pull request of a night: over the night after a day."""
NIGHT_NEEDS = rules.ENTERED_WITHIN + TO_MERGE
"""How long after the begin of a night its results may take to be on develop: the last limit of a run, which holds
however slow the devices are, and then the merge."""
TAKEN_OVER = timedelta(hours=1)
"""How long a merged pull request counts as the renewal of its rows, and one the hub did not read yet as open: by then
the central synchronizer has read the new lists and the pull request."""
PATIENT = timedelta(hours=1)
"""How long the VM of a renewal may not be there before its rows are named: a wait for the VMs before it is normal."""
SHOWN = 10
"""The rows on one page, the first that is too old first. Every one is stored: each is a row of a list of develop, of
which the hub takes `lists.MAX_ROWS` at most."""
NOT_FINISHED, NOT_ENTERED = "not_finished", "not_entered"
"""The reasons of a row its run gave no result, or whose result it could not enter, when no VM names another one."""
NOT_MERGED, PULL_CLOSED, NOT_TAKEN = "not_merged", "pull_closed", "not_taken"
"""The reasons of a row whose result no list has: nobody merged the pull request before the result was too old as well,
somebody closed it, or the list did not take the line."""
MERGE = "to_merge"
"""The reason of a row whose new result waits in an open pull request."""

_ENDS = (
    "greatest(l.at + %(age)s, CASE WHEN NOT l.ignored_unreadable AND l.ignored_until <= %(now)s + %(ahead)s"
    " THEN l.ignored_until END)"
)
"""When a row turns the branch red by its age (`owner.JUDGED`): an ignore that is valid keeps it until it ends."""
_SOUND = (
    "l.branch = 'develop' AND l.gone_at IS NULL AND l.state = 'run' AND l.at <= %(now)s"
    f" AND l.result IS DISTINCT FROM 'fail' AND NOT (l.list = '{lists.TIMES}'"
    " AND coalesce(l.duration > coalesce(l.maximum, %(maximum)s), false))"
)
"""A row that is in order but for its age: a red run and a response time over its maximum are red for their result."""
_DUE = (
    f"SELECT l.list, l.entry, {_ENDS} AS due_at FROM hub.core_list_row l WHERE l.repo_id = %(repo)s AND {_SOUND}"
    f" AND {_ENDS} <= %(until)s AND (%(repaired)s::boolean OR NOT EXISTS (SELECT FROM hub.entry_repair q"
    " JOIN hub.core_pull p ON p.repo_id = q.repo_id AND p.number = q.number AND p.state = 'open'"
    " WHERE q.repo_id = l.repo_id AND q.list = l.list AND q.entry = l.entry)) ORDER BY due_at, l.list, l.entry"
)
_TRIED = (
    f"WITH tried AS (SELECT r.list, r.entry, {_ENDS} AS due_at, count(*) AS tries,"
    " (array_agg(m.id ORDER BY m.created_at DESC, m.id DESC))[1] AS last"
    " FROM hub.measuring_run m JOIN hub.measuring_row r ON r.run_id = m.id"
    " JOIN hub.core_list_row l ON l.repo_id = m.repo_id AND l.list = r.list AND l.entry = r.entry"
    f" AND {_SOUND} AND m.created_at >= {_ENDS} - %(lead)s"
    " WHERE m.org_id = %(org)s AND m.repo_id = %(repo)s AND m.night IS NULL AND m.started_by IS NULL"
    " AND m.created_at >= %(since)s"
    " AND m.reason IS DISTINCT FROM %(taken)s GROUP BY r.list, r.entry, due_at)"
    " SELECT t.list, t.entry, t.due_at, t.tries, m.state, m.reason, m.ended_at, r.at IS NOT NULL, r.was IS NOT NULL,"
    " j.reason, e.reason, p.state, m.number FROM tried t JOIN hub.measuring_run m ON m.id = t.last"
    " JOIN hub.measuring_row r ON r.run_id = m.id AND r.list = t.list AND r.entry = t.entry"
    " JOIN hub.measuring_job j ON j.id = r.job_id LEFT JOIN hub.measuring_job e ON e.id = r.enter_job_id"
    " LEFT JOIN hub.core_pull p ON p.repo_id = m.repo_id AND p.number = m.number"
)
"""The rows this job had runs for within the lead time of their present expiry, with how many and what became of the
last one. A run that took a row along before (`TOGETHER`) is none of them, nor one from before a newer result. No older
run than `since` is looked at, so the question does not grow with the runs the hub keeps."""
_URGENT = (
    f"SELECT coalesce(r.enter_job_id, r.job_id) AS job_id, min({_ENDS}) AS due_at FROM hub.measuring_run m"
    " JOIN hub.measuring_setting s ON s.org_id = m.org_id JOIN hub.measuring_row r ON r.run_id = m.id"
    " JOIN hub.core_list_row l ON l.repo_id = m.repo_id AND l.list = r.list AND l.entry = r.entry"
    f" AND {_SOUND} AND {_ENDS} <= %(now)s + make_interval(hours => s.renew_hours)"
    " WHERE m.ended_at IS NULL AND m.night IS NULL AND m.started_by IS NULL"
    " AND (r.enter_job_id IS NOT NULL OR r.report IS NULL) GROUP BY 1"
)
"""The VMs of the renewals under way that have a row within the lead time still to measure or to enter, and when the
first of these is too old. A row that only came along (`TOGETHER`) makes none urgent, nor does one somebody renewed
meanwhile, nor, when a VM is repeated after a loss, one that has its result already."""
_UNPLACED = (
    "SELECT r.list, r.entry, CASE WHEN j.ended_at IS NULL THEN %(unplaced)s::text ELSE j.reason END"
    " FROM hub.measuring_run m JOIN hub.measuring_row r ON r.run_id = m.id"
    " JOIN hub.measuring_job j ON j.id = coalesce(r.enter_job_id, r.job_id)"
    " WHERE m.id = %(run)s AND m.night IS NULL AND m.started_by IS NULL"
    " AND (r.enter_job_id IS NOT NULL OR r.report IS NULL) AND (j.reason = ANY(%(ended)s)"
    " OR (j.waits_since <= %(since)s AND (j.state = 'waiting' OR (j.state = 'placed' AND NOT EXISTS"
    " (SELECT FROM hub.measuring_source v WHERE v.job_id = j.id AND v.placement = j.attempts)))))"
)
"""The rows a renewal under way has still to measure or to enter whose VM is not there although it waited since then,
and why. A placement alone is no VM: until the device asks for its source (`sources.ask`), it may still give the VM
back, as often as it is placed. A VM the hub ended for lack of a device is not tried again, so its rows have the reason
of that end at once, however short it waited after a loss."""
_SHOWN = (
    "SELECT (given_up->>'total')::int, jsonb_path_query_array(given_up, '$.rows[$begin to $end]',"
    " jsonb_build_object('begin', %(begin)s::int, 'end', %(end)s::int))"
    " FROM hub.measuring_setting WHERE org_id = %(org)s"
)
"""One page of the stored rows; a place after the last one gives no row."""
_MEASURED = "SELECT list, entry FROM hub.measuring_row WHERE run_id = %s"
"""The rows a run measures, none before its plan."""


@dataclass(frozen=True)
class Tried:
    """A row with the runs that were to renew it (`_TRIED`): `state` to `ended_at` are those of the last one, `measured`
    and `entered` what it did for the row, `job` and `enter` why its VMs ended, `pull` what became of its pull request
    `number`."""

    list: str
    entry: str
    due_at: datetime
    tries: int
    state: str
    why: str | None
    ended_at: datetime | None
    measured: bool
    entered: bool
    job: str | None
    enter: str | None
    pull: str | None
    number: int | None

    @property
    def row(self) -> publish.Entry:
        return self.list, self.entry

    @property
    def spent(self) -> bool:
        """Whether no further run starts for the row; a run a person stopped does not start again, as at night."""
        return self.tries >= TRIES or self.state == rules.STOPPED

    @property
    def reason(self) -> str:
        """Why the last run did not renew the row."""
        if self.state == rules.STOPPED:
            return self.state
        if not self.measured:
            return self.job or self.why or NOT_FINISHED
        if self.state != rules.DONE:
            return self.why or self.state
        if not self.entered:
            return self.enter or NOT_ENTERED
        return {"open": NOT_MERGED, "closed": PULL_CLOSED}.get(self.pull or "", NOT_TAKEN)


class NotPlanned(Exception):
    """The run could not be planned in the transaction of its start, which is taken back."""


def _asked(now: datetime) -> dict[str, Any]:
    return {"now": now, "age": owner.MAX_AGE, "ahead": owner.IGNORE_AHEAD, "maximum": maximum.DEFAULT_MS}


def urgent(now: datetime) -> tuple[str, dict[str, Any]]:
    """The statement that names the urgent VMs (`_URGENT`), with its values, as `store.waiting` takes it."""
    return _URGENT, _asked(now)


def still_urgent(connection: store.Connection, job_id: UUID, now: datetime) -> bool:
    """Whether the VM is an urgent one (`_URGENT`) in this transaction."""
    asked = {**_asked(now), "job": job_id}
    return connection.execute(f"SELECT 1 FROM ({_URGENT}) u WHERE u.job_id = %(job)s", asked).fetchone() is not None


def _due(
    connection: store.Connection, repo_id: UUID, until: datetime, now: datetime, *, repaired: bool
) -> dict[publish.Entry, datetime]:
    """The rows in order that are too old by `until`, and when; with `repaired` also those an open pull request is named
    to repair."""
    asked = {**_asked(now), "repo": repo_id, "until": until, "repaired": repaired}
    return {(name, entry): due_at for name, entry, due_at in connection.execute(_DUE, asked).fetchall()}


def tried(
    connection: store.Connection,
    org_id: UUID,
    repo_id: UUID,
    due: Collection[datetime],
    lead: timedelta,
    *,
    now: datetime,
) -> dict[publish.Entry, Tried]:
    """The rows of a repository that had runs of this job for their present expiry, of those that are too old at the
    times `due` (`_due`): no run for one of them began before the lead time of the first."""
    if not due:
        return {}
    asked = {**_asked(now), "org": org_id, "repo": repo_id, "lead": lead, "taken": rules.NIGHT_BEGAN}
    asked["since"] = min(due) - lead
    found = [Tried(*row) for row in connection.execute(_TRIED, asked).fetchall()]
    return {one.row: one for one in found}


def _unplaced(connection: store.Connection, run_id: UUID | None, now: datetime) -> dict[publish.Entry, str]:
    """The rows the renewal under way `run_id` cannot measure or enter, because the VM is not there for `PATIENT`, and
    why (`_UNPLACED`); none without a run and of any other one."""
    if run_id is None:
        return {}
    asked = {"run": run_id, "since": now - PATIENT, "unplaced": rules.NOT_PLACED}
    asked["ended"] = [rules.NO_DEVICE, rules.TOO_LATE]
    return {(name, entry): why for name, entry, why in connection.execute(_UNPLACED, asked).fetchall()}


def waiting(
    connection: store.Connection,
    org_id: UUID,
    lead: timedelta,
    now: datetime,
    *,
    unheld: dict[UUID, tuple[str | None, str | None]] | None = None,
) -> list[dict[str, Any]]:
    """The rows within the lead time that need a person, as the page shows them, the first that is too old first: those
    whose new result waits for its merge, with the pull request, those the hub starts no further run for, those it
    cannot start one for, because it does not hold the lists of develop (`_unread`), and those whose run waits for a
    device (`_unplaced`). `unheld` takes the repositories with due rows whose lists it does not hold, each with its name
    and its alias."""
    found: list[dict[str, Any]] = []
    fresh = now - owner.MAX_AGE
    for repo in plan.repositories(connection, org_id):
        due = _due(connection, repo.id, now + lead, now, repaired=True)
        if not due:
            continue
        held = publish.carried(connection, org_id, repo.id, due, since=fresh, merged=now - TAKEN_OVER)
        rows: dict[publish.Entry, tuple[datetime, int, str, int | None]] = {
            row: (due[row], 0, MERGE, number) for row, number in held.items() if number is not None
        }
        counted = tried(connection, org_id, repo.id, due.values(), lead, now=now)
        for row, one in counted.items():
            if one.spent and one.ended_at is not None and row not in held:
                rows[row] = (one.due_at, one.tries, one.reason, one.number if one.pull == "open" else None)
        reason, unread = _unread(connection, org_id, repo, lead, now)
        if reason and unheld is not None:
            unheld[repo.id] = repo.full_name, repo.alias
        for row in (unread & due.keys()) - held.keys() - rows.keys():
            rows[row] = (due[row], counted[row].tries if row in counted else 0, reason, None)
        unplaced = _unplaced(connection, repo.running, now)
        waits = unplaced.keys() & due.keys()
        # the wait says more than an open result that is too old soon as well, for which the run began, but not than one
        # new enough to renew the row, as of a pull request opened again since then
        if carries := waits & held.keys():
            enough = now + lead - owner.MAX_AGE
            waits -= publish.carried(connection, org_id, repo.id, carries, since=enough, merged=now - TAKEN_OVER).keys()
        # the run is a try, also of a row that was not within the lead time yet when it began
        for row in waits:
            rows[row] = (due[row], counted[row].tries if row in counted else 1, unplaced[row], None)
        for (name, entry), (due_at, tries, why, number) in rows.items():
            said = {"list": name, "entry": entry, "due_at": format_time(due_at), "tries": tries, "reason": why}
            found.append({**repo.named, **said, "number": number})
    return sorted(found, key=lambda row: (row["due_at"], row["repo"] or row["alias"], row["list"], row["entry"]))


def shown(connection: store.Connection, org_id: UUID, begin: int = 0) -> tuple[dict[str, Any], int | None]:
    """One page of the rows that need a person as they are stored, from the place `begin`, and the place of the next
    page, None on the last one; none before they were stored first and without a setting."""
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


def _left_to_night(due_at: datetime, now: datetime) -> bool:
    """Whether the coming night renews the row in time, however long its run takes (`NIGHT_NEEDS`)."""
    return due_at >= _next_night(now) + NIGHT_NEEDS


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
    found = _due(connection, repo_id, now + lead + TOGETHER, now, repaired=False)
    due = {row: due_at for row, due_at in found.items() if not _left_to_night(due_at, now)}
    if all(due_at > now + lead for due_at in due.values()):
        return set()
    renewed = set(
        publish.carried(connection, org_id, repo_id, due, since=now + lead - owner.MAX_AGE, merged=now - TAKEN_OVER)
    )
    for row, one in tried(connection, org_id, repo_id, due.values(), lead, now=now).items():
        if one.spent or one.ended_at is None or one.ended_at > now - RETRY:
            renewed.add(row)
    rows = due.keys() - renewed
    return rows if any(due[row] <= now + lead for row in rows) else set()


def _unread(
    connection: store.Connection, org_id: UUID, repo: plan.Listed, lead: timedelta, now: datetime
) -> tuple[str, set[publish.Entry]]:
    """Why the hub cannot begin a run of the repository although rows of it are due (`plan.unheld`), and these rows but
    for those the run under way measures. A list it refused holds them back at once. Lists it has not read yet do so
    once a row has been due for `plan.LISTS_WITHIN`: after every push it reads them again, and that takes no person."""
    reason = plan.unheld(connection, org_id, repo)
    if reason is None:
        return "", set()
    at = now if reason == plan.LISTS_REFUSED else now - plan.LISTS_WITHIN
    rows = _rows(connection, org_id, repo.id, lead, at)
    if rows and repo.running is not None:
        rows -= set(connection.execute(_MEASURED, (repo.running,)).fetchall())
    return reason, rows & _due(connection, repo.id, at + lead, at, repaired=False).keys() if rows else rows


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


def _start_due(context: Any, now: datetime) -> int:
    """Start the runs that are due, each repository in a transaction of its own; their number."""
    with transaction(context.pool) as connection:
        measured = plan.measured(connection)
    count = 0
    for org_id, repo_id in measured:
        try:
            with transaction(context.pool) as connection:
                begun = _renew(connection, org_id, repo_id, now)
        except Exception:  # the other repositories renew their rows all the same
            LOG.exception("measuring.renew repository=%s: no run started", repo_id)
            continue
        if begun:
            count += 1
            effects = Effects()
            told.run(effects, org_id)
            effects.flush()
    return count


def renew_waiting(context: Any) -> int:
    """The job `measuring.renew`: the number of runs it started."""
    if context.config.features.environment != night.ENVIRONMENT:
        return 0
    return _start_due(context, context.clock())

"""The warning before a row of develop is too old and nobody renews it (ADR-2852, "The warning before a row is too
old"): the job `measuring.renew` tells the admins of the organization once it has started what it could
(`agent_hub.measuring.renewal`), so that develop never turns red by time alone without a word before.

- **Where**: every repository whose lists of develop the hub reads (`_READ`, `agent_hub.pulls.lists.specs`), also one
  the hub does not measure (`measuring/repositories.json`): nothing renews its rows there (`NOT_MEASURED`).
- **When**: a row that is in order (`renewal.due_rows`) is too old within the warning time and nothing holds the warning
  back. The warning time is `owner.SOON`, by when the tries of a renewal that began at the default lead time are over
  and the pages call the row soon too old; with a shorter lead time it is half of that, so that a renewal, which begins
  no earlier, has the other half.
- **For whom**: every active admin of the organization who did not switch the preference `branches` off. An organization
  without a setting renews nothing and has no row that says so, so it is told here first of all (`NO_TASK`).
- **What holds it back** is only a VM that measures or enters the row now and has ended before the row is too old,
  however long it takes (`rules.SILENT`), or a result whose pull request was merged a moment ago. A run that is planned,
  waits for a device or ended without a result renews nothing (`NO_RESULT`), nor does a next try or a night to come. An
  open pull request that renews the row, or that is named to repair it (`hub.entry_repair`), is a reason as well: it
  has had its time until then, and the hub merges none (`TO_MERGE`).
- **An ignored row** that is red for another reason than its age - a failed run, a time over its maximum, one nobody
  measured or the hub cannot read - turns develop red once its ignore ends, and no renewal is for it
  (`renewal.unignored_rows`). It counts like the others, by the end of its ignore, with the reason `IGNORE_ENDS`.
- **Once**: a notice counts all such rows that are due within `renewal.TOGETHER` after the warning time, and its `ref`
  keeps that moment (`agent_hub.pulls.notification_kinds`). While one of the rows up to it is neither renewed nor too
  old, the same episode goes on and none of them is told again; a row due after that moment is told when its own warning
  time begins, in a notice that counts only such rows. The rows of a notice follow from the lists, so an episode ends
  by itself and needs no column. Once a row is too old the branch is red, which `branch.red` tells.
- **At once** (KONZEPT E-105): what begins with an event - a VM that ended, was lost or was refused, a run that
  ended, a list of develop read or refused, a pull request of a run that moved, another lead time, a new admin, a
  preference switched on while nobody was told - is told right after its commit, on the notification worker
  (`agent_hub.measuring.signals`).
  Only what the time alone begins waits for the job. The job tells the two apart by judging what it knows now at the
  time of the last look (`_missed`): a warning that had begun by then is one an event brought. It leaves that one to the
  event path for `SETTLES`, then tells it and logs it as a defect of that path (`MISSED_METRIC`). A process that has not
  looked yet takes the time of the pass before, so it also logs what began while no hub ran.
- **By one hub at a time**: each repository has a transaction of its own under the lock of its starts (`store.lock`),
  which writes the rows and sends the frames with its commit (`rules.tell_rows`). So no second hub and no restart tells
  an episode twice. It waits for a lock for `HOLDING_MS` at most. The look after an event ends with the first one that
  is held longer, so that it holds up no other notification however many are held, and comes again behind the work that
  waits, with that repository last (`_BEHIND`). The job goes on to the others. An error holds up its own repository
  alone.
- Only the hub of `night.ENVIRONMENT` warns, as only it renews.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs.turns import HOLDING_MS, REFUSED, bound
from agent_hub.measuring import night, plan, publish, renewal, rules, settings, store
from agent_hub.notifications import preferences
from agent_hub.notifications import rules as notifications
from agent_hub.pulls import notification_kinds as kinds
from agent_hub.pulls import owner

LOG = logging.getLogger("agent_hub.measuring")
_READ = (
    "SELECT r.org_id, r.id, coalesce(r.full_name, r.alias), array_agg(l.list) FROM hub.core_repo r"
    " JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = 'develop' AND b.unlisted_at IS NULL"
    " JOIN hub.core_list l ON l.repo_id = r.id AND l.branch = b.name"
    " AND (l.seen_sha IS NOT NULL OR l.failed_at IS NOT NULL)"
    " WHERE r.unlisted_at IS NULL AND r.coordinated GROUP BY r.id ORDER BY r.org_id, r.listed_at, r.id"
)
"""The coordinated repositories (ADR-1516 section 2) that have a list on develop, and which ones: the rows of a
file the branch does not have any more stay in the table and turn nothing red."""
_RUN = "SELECT state = %s, stands_since IS NOT NULL FROM hub.measuring_run WHERE id = %s"
_ENDS = (
    "SELECT r.list, r.entry, CASE WHEN j.state = 'placed' AND j.ended_at IS NULL THEN j.started_at + %s END"
    " FROM hub.measuring_row r JOIN hub.measuring_job j ON j.id = coalesce(r.enter_job_id, r.job_id)"
    " WHERE r.run_id = %s"
)
"""The rows of a run and by when the VM that measures or enters each has ended, None while none does."""
_ADMINS = (
    "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'"
    " AND removed_seq IS NULL ORDER BY principal_id"
)
_NEWEST = (
    "SELECT ref FROM hub.notification WHERE kind = %s AND starts_with(ref, %s)"
    " ORDER BY created_at DESC, id DESC LIMIT 1"
)
"""The newest notice of a repository, whose ID begins the reference; by the index of the kinds."""
EVERY = timedelta(minutes=5)
"""The time between two passes of the job."""
SETTLES = timedelta(seconds=15)
"""How long the job leaves a warning that an event began to the event path, as `standstill.SETTLES`."""
MISSED_METRIC = "agent_measuring_expiry_missed_total"
"""One per warning the job told instead of the event path."""
_LOOKED: dict[UUID, datetime] = {}
"""When this process last looked at each repository, whatever it found."""
_LEFT: dict[UUID, datetime] = {}
"""Since when the job leaves the warning of a repository to the event path."""
_BEHIND: dict[UUID, None] = {}
"""The repositories whose lock was held too long, the one refused last at the end: a look takes them after the others,
so none that is held again and again keeps another one from its turn. It decides the order alone."""


class Settling(Exception):
    """The look after the event that began the warning may still be on its way (`SETTLES`)."""


@dataclass(frozen=True)
class Open:
    """What a notice says: up to when its rows end, how many they are, when the first one ends, and why."""

    until: datetime
    rows: int
    first: datetime
    reasons: set[str]


@dataclass(frozen=True)
class Read:
    """A repository whose `lists` of develop the hub reads, with its name or else its alias."""

    org_id: UUID
    id: UUID
    name: str
    lists: list[str]


@dataclass(frozen=True)
class Under:
    """The run under way: whether it still waits for its plan, and then is for every row, whether it stands still, by
    when a VM has ended for each of its rows, and the rows whose VM is not there (`renewal.unplaced_rows`)."""

    listing: bool
    stands: bool
    ends: dict[publish.Entry, datetime | None]
    unplaced: dict[publish.Entry, str]

    def has(self, row: publish.Entry) -> bool:
        return self.listing or row in self.ends

    def why(self, row: publish.Entry, due_at: datetime) -> str | None:
        """Why it does not renew one of its rows in time, None when it does."""
        ends = self.ends.get(row)
        if ends is not None and ends <= due_at:
            return None
        return kinds.STANDS_STILL if self.stands else kinds.NO_RESULT


def _under(connection: store.Connection, run_id: UUID | None, now: datetime) -> Under:
    if run_id is None:
        return Under(False, False, {}, {})
    found = connection.execute(_RUN, (rules.LISTING, run_id)).fetchone()
    listing, stands = (False, False) if found is None else found
    rows = connection.execute(_ENDS, (rules.SILENT, run_id)).fetchall()
    ends = {(name, entry): at for name, entry, at in rows}
    return Under(listing, stands, ends, renewal.unplaced_rows(connection, run_id, now))


def _unable(
    connection: store.Connection, org_id: UUID, repo: plan.Listed | None, setting: settings.Setting | None
) -> str:
    """Why the hub starts no run of the repository now. Asked once per pass, however many rows are due."""
    if repo is None:
        return kinds.NOT_MEASURED
    if setting is None:
        return kinds.NO_TASK
    if repo.running is not None:
        return kinds.RUN_UNDER_WAY
    unheld = plan.unheld(connection, org_id, repo)
    if unheld is None:
        return kinds.NOT_STARTED
    return kinds.LISTS_REFUSED if unheld == plan.LISTS_REFUSED else kinds.LISTS_NOT_READ


def _untried(tried: renewal.Tried | None, unable: str) -> str:
    """Why no run renews a row that none under way measures: what became of its tries, else `unable`."""
    if tried is None or unable in (kinds.NOT_MEASURED, kinds.NO_TASK):
        return unable
    if tried.spent:
        return kinds.STOPPED if tried.state == rules.STOPPED else kinds.TRIES_SPENT
    return kinds.NO_RESULT if unable == kinds.NOT_STARTED else unable


def _reasons(
    connection: store.Connection,
    read: Read,
    due: dict[publish.Entry, datetime],
    *,
    repo: plan.Listed | None,
    setting: settings.Setting | None,
    now: datetime,
) -> dict[publish.Entry, str | None]:
    """Why each of these rows is not renewed in time; None for one whose renewal holds the warning back, and no entry
    for one that is on develop already (module docstring). `repo` is None for a repository the hub does not measure."""
    lead = timedelta(hours=settings.RENEW_HOURS) if setting is None else setting.lead
    under = _under(connection, None if repo is None else repo.running, now)
    since, merged = now - owner.MAX_AGE, now - renewal.TAKEN_OVER
    held = publish.carried(connection, read.org_id, read.id, due, since=since, merged=merged)
    unrepaired = renewal.due_rows(connection, read.id, max(due.values()), now, repaired=False).keys()
    counted = renewal.tried(connection, read.org_id, read.id, lead, now)
    unable = _unable(connection, read.org_id, repo, setting)
    found: dict[publish.Entry, str | None] = {}
    for row, due_at in due.items():
        if row in held and held[row] is None:
            continue
        if row in under.unplaced:
            found[row] = kinds.NO_DEVICE
        elif row in held or row not in unrepaired:
            found[row] = kinds.TO_MERGE
        elif under.has(row):
            found[row] = under.why(row, due_at)
        else:
            found[row] = _untried(counted.get(row), unable)
    return found


def _unignored(
    connection: store.Connection, read: Read, ending: dict[publish.Entry, tuple[datetime, bool]], now: datetime
) -> dict[publish.Entry, str | None]:
    """The reason of each row that is red once its ignore ends (`renewal.unignored_rows`), none for one whose new good
    result was merged a moment ago: one that failed again keeps the ignore and its end. A run brings such a row no
    certain end, so none holds the warning back."""
    if not ending:
        return {}
    since, merged = now - owner.MAX_AGE, now - renewal.TAKEN_OVER
    held = publish.carried(connection, read.org_id, read.id, ending, since=since, merged=merged, good=True)
    return {
        row: kinds.TO_MERGE if repaired or row in held else kinds.IGNORE_ENDS
        for row, (_ends, repaired) in ending.items()
        if row not in held or held[row] is not None
    }


def _told_until(connection: store.Connection, repo_id: UUID) -> datetime | None:
    """Up to when the rows of the newest notice of the repository are too old, None without one."""
    found = connection.execute(_NEWEST, (kinds.BRANCH_EXPIRING, f"{repo_id}:")).fetchone()
    return None if found is None else kinds.expiring_until(found[0])


def _open(connection: store.Connection, read: Read, now: datetime) -> Open | None:
    """What a notice of the repository would say at `now`, None when there is nothing to tell."""
    repo = next((repo for repo in plan.repositories(connection, read.org_id) if repo.id == read.id), None)
    setting = settings.read(connection, read.org_id)
    warning = owner.SOON if repo is None or setting is None else min(owner.SOON, setting.lead / 2)
    soon = now + warning
    until = (soon + min(renewal.TOGETHER, warning)).replace(microsecond=0)
    due = {
        row: due_at
        for row, due_at in renewal.due_rows(connection, read.id, until, now, repaired=True).items()
        if due_at > now and row[0] in read.lists
    }
    ending = {
        row: found
        for row, found in renewal.unignored_rows(connection, read.id, until, now).items()
        if row[0] in read.lists
    }
    ends = {**due, **{row: ends_at for row, (ends_at, _repaired) in ending.items()}}
    if all(ends_at > soon for ends_at in ends.values()):
        return None
    waiting = _reasons(connection, read, due, repo=repo, setting=setting, now=now) if due else {}
    waiting |= _unignored(connection, read, ending, now)
    told = _told_until(connection, read.id)
    if told is not None and any(ends[row] <= told for row in waiting):
        # the episode goes on: what its notice named is told, what comes after that moment is not
        waiting = {row: why for row, why in waiting.items() if ends[row] > told}
    reasons = {row: why for row, why in waiting.items() if why is not None}
    if all(ends[row] > soon for row in reasons):
        return None
    return Open(until, len(reasons), min(ends[row] for row in reasons), set(reasons.values()))


def _missed(connection: store.Connection, read: Read, now: datetime) -> bool:
    """Whether the warning the job found began with an event and not with the time: what is known now gave it already
    when the hub last looked at the repository, or, before this process looked, at the time of the pass before."""
    return _open(connection, read, min(now, _LOOKED.get(read.id, now - EVERY))) is not None


def _warn(connection: store.Connection, read: Read, now: datetime, *, passing: bool) -> bool:
    """Tell the admins of the rows of one repository that nobody renews in time; False when there is nothing to tell.
    `Settling` when the job (`passing`) found what an event began a moment ago and its look has still to tell."""
    bound(connection, HOLDING_MS)
    store.lock(connection, read.id)
    found = _open(connection, read, now)
    admins = [] if found is None else [row[0] for row in connection.execute(_ADMINS, (read.org_id,)).fetchall()]
    people = sorted(set(admins) - preferences.switched_off(connection, admins, kinds.PREFERENCE)) if admins else []
    if found is None or not people:
        _LEFT.pop(read.id, None)
        return False
    missed = passing and _missed(connection, read, now)
    if missed and now - _LEFT.setdefault(read.id, now) < SETTLES:
        raise Settling
    ref = kinds.expiring_ref(
        read.id, found.until, rows=found.rows, first=found.first, reasons=found.reasons, name=read.name
    )
    notifications.branch_rule(connection, kinds.BRANCH_EXPIRING, people, now, org_id=read.org_id, ref=ref)
    notifications.tell_rows(connection, notifications.branch_rows(connection, kinds.BRANCH_EXPIRING, ref))
    causes = ",".join(sorted(found.reasons))
    LOG.warning("measuring.renew repository=%s rows=%d not renewed in time: %s", read.id, found.rows, causes)
    if missed:
        LOG.warning("metric %s repository=%s: the event path did not tell the warning", MISSED_METRIC, read.id)
    _LEFT.pop(read.id, None)
    return True


def warn_waiting(context: Any, *, passing: bool = False) -> tuple[int, bool]:
    """The last step of the job `measuring.renew` (`passing`), and the look after an event
    (`agent_hub.measuring.signals`): the number of repositories whose admins it told, and whether one is left to a look
    soon, because another transaction holds its starts or the job leaves it to the event path for `SETTLES`."""
    if context.config.features.environment != night.ENVIRONMENT:
        return 0, False
    now = context.clock()
    try:
        with transaction(context.pool) as connection:
            bound(connection, HOLDING_MS)
            found = [Read(*row) for row in connection.execute(_READ).fetchall()]
    except REFUSED:
        return 0, True
    behind = {repo: place for place, repo in enumerate(list(_BEHIND))}
    count, left = 0, False
    for read in sorted(found, key=lambda read: behind.get(read.id, -1)):  # stable: the others keep their order
        try:
            with transaction(context.pool) as connection:
                count += _warn(connection, read, now, passing=passing)
            _LOOKED[read.id] = now
            _BEHIND.pop(read.id, None)
        except Settling:
            left = True
        except REFUSED:
            left = True
            _BEHIND.pop(read.id, None)
            _BEHIND[read.id] = None
            if not passing:
                break  # the notification worker waits for one lock per look, however many are held
        except Exception:  # the other repositories are told all the same, and the next pass looks again
            LOG.exception("measuring.renew repository=%s: no warning written", read.id)
    return count, left

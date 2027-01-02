"""The warning before a row of develop is too old and nobody renews it (ADR-2852, "The warning before a row is too
old"): the job `measuring.renew` tells the admins of the organization once it has started what it could
(`agent_hub.measuring.renewal`), so that develop never turns red by time alone without a word before.

- **When**: a row that is in order (`renewal.due_rows`) is too old within the warning time and no renewal is under way
  for it. The warning time is `owner.SOON`, by when the tries of a renewal that began at the default lead time are over
  and the pages call the row soon too old; with a shorter lead time it is that one, because no renewal begins earlier.
- **For whom**: every active admin of the organization who did not switch the preference `branches` off. An organization
  without a setting renews nothing and has no row that says so, so it is told here first of all (`NO_TASK`).
- **No reason** is a row that a run under way still measures or enters, that gets its next try within the hour
  (`renewal.RETRY`), that the night renews, whose pull request was merged a moment ago, or that an open pull request is
  named to repair (`hub.entry_repair`). A row whose result only waits for its merge is one: the hub merges none.
- **Once**: a notice counts all such rows that are too old within `renewal.TOGETHER` after the warning time, and its
  `ref` keeps that moment (`agent_hub.pulls.notification_kinds`). While one of the rows up to it is neither renewed nor
  too old, the same episode goes on and nothing is told again. The rows of a notice follow from the lists, so an
  episode ends by itself and needs no column. Once a row is too old the branch is red, which `branch.red` tells.
- **By one hub at a time**: each repository has a transaction of its own under the lock of its starts (`store.lock`),
  which writes the rows and sends the frames with its commit (`rules.tell_rows`). So no second hub and no restart tells
  an episode twice. An error holds up its own repository alone.
- Only the hub of `night.ENVIRONMENT` warns, as only it renews.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.measuring import night, plan, publish, renewal, rules, settings, store
from agent_hub.notifications import preferences
from agent_hub.notifications import rules as notifications
from agent_hub.pulls import notification_kinds as kinds
from agent_hub.pulls import owner

LOG = logging.getLogger("agent_hub.measuring")
_RUN = "SELECT state = %(listing)s, stands_since IS NOT NULL FROM hub.measuring_run WHERE id = %(run)s"
_MOVING = (
    "SELECT r.list, r.entry FROM hub.measuring_row r"
    " JOIN hub.measuring_job j ON j.id = coalesce(r.enter_job_id, r.job_id) WHERE r.run_id = %s"
    " AND (j.ended_at IS NULL OR (r.enter_job_id IS NULL AND r.report IS NOT NULL) OR r.was IS NOT NULL)"
)
"""The rows a run still renews: to be measured or entered, measured and waiting for the VM that enters them, or entered
and waiting for the pull request. A row whose VM ended without a result is none."""
_ADMINS = (
    "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'"
    " AND removed_seq IS NULL ORDER BY principal_id"
)
_NEWEST = (
    "SELECT ref FROM hub.notification WHERE kind = %s AND starts_with(ref, %s)"
    " ORDER BY created_at DESC, id DESC LIMIT 1"
)
"""The newest notice of a repository, whose ID begins the reference; by the index of the kinds."""


def _run(connection: store.Connection, run_id: UUID | None) -> tuple[bool, bool, set[publish.Entry]]:
    """Of the run under way: whether it still waits for its plan, whether it stands still, and the rows it renews."""
    if run_id is None:
        return False, False, set()
    found = connection.execute(_RUN, {"run": run_id, "listing": rules.LISTING}).fetchone()
    listing, stands = (False, False) if found is None else found
    return listing, stands, set(connection.execute(_MOVING, (run_id,)).fetchall())


def _unable(
    connection: store.Connection, org_id: UUID, repo: plan.Listed, *, soon: datetime, now: datetime
) -> tuple[str, datetime]:
    """Why the hub starts no run of the repository now, and up to when a row has to be too old for that to count: none
    while the night is about to renew every row, and for lists the hub has not read `plan.LISTS_WITHIN` less than
    `soon`, as it reads them again after every push. Asked once per pass, however many rows are due."""
    if renewal.night_to_start(connection, repo.id, now):
        return kinds.NOT_STARTED, now
    if repo.running is not None:
        return kinds.RUN_UNDER_WAY, soon
    unheld = plan.unheld(connection, org_id, repo)
    if unheld is None:
        return kinds.NOT_STARTED, soon
    if unheld == plan.LISTS_REFUSED:
        return kinds.LISTS_REFUSED, soon
    return kinds.LISTS_NOT_READ, soon - plan.LISTS_WITHIN


def _between(tried: renewal.Tried | None, now: datetime) -> bool:
    """Whether the row waits for its next try, which begins within the hour."""
    return tried is not None and tried.ended_at is not None and tried.ended_at > now - renewal.RETRY


def _reasons(
    connection: store.Connection,
    org_id: UUID,
    repo: plan.Listed,
    due: dict[publish.Entry, datetime],
    held: dict[publish.Entry, int | None],
    *,
    setting: settings.Setting | None,
    soon: datetime,
    now: datetime,
) -> dict[publish.Entry, str]:
    """Why none of these rows is renewed, without those whose renewal is under way (module docstring). What holds only
    for the moment, such as another run, counts for the rows up to `soon` alone."""
    listing, stands, moving = _run(connection, repo.running)
    unplaced = renewal.unplaced_rows(connection, repo.running, now)
    lead = timedelta(hours=settings.RENEW_HOURS) if setting is None else setting.lead
    counted = renewal.tried(connection, org_id, repo.id, lead, now)
    # without a setting nothing starts at all, so nothing else has to be asked
    unable, until = (
        (kinds.NO_TASK, max(due.values(), default=now))
        if setting is None
        else _unable(connection, org_id, repo, soon=soon, now=now)
    )
    found: dict[publish.Entry, str] = {}
    for row, due_at in due.items():
        tried = counted.get(row)
        why: str | None = None
        if row in unplaced:
            why = kinds.NO_DEVICE
        elif row in held:
            why = None if held[row] is None else kinds.TO_MERGE
        elif listing or row in moving:
            why = kinds.STANDS_STILL if stands else None
        elif setting is not None and tried is not None and tried.spent:
            why = kinds.STOPPED if tried.state == rules.STOPPED else kinds.TRIES_SPENT
        elif due_at <= until and (setting is None or not _between(tried, now)):
            why = unable
        if why is not None:
            found[row] = why
    return found


def _told_until(connection: store.Connection, repo_id: UUID) -> datetime | None:
    """Up to when the rows of the newest notice of the repository are too old, None without one."""
    found = connection.execute(_NEWEST, (kinds.BRANCH_EXPIRING, f"{repo_id}:")).fetchone()
    return None if found is None else kinds.expiring_until(found[0])


def _warn(connection: store.Connection, org_id: UUID, repo_id: UUID, now: datetime) -> bool:
    """Tell the admins of the rows of one repository that nobody renews in time; False when there is nothing to tell."""
    store.lock(connection, repo_id)
    repo = next((repo for repo in plan.repositories(connection, org_id) if repo.id == repo_id), None)
    if repo is None:
        return False
    setting = settings.read(connection, org_id)
    soon = now + (owner.SOON if setting is None else min(owner.SOON, setting.lead))
    until = (soon + renewal.TOGETHER).replace(microsecond=0)
    ahead = {
        row: due_at
        for row, due_at in renewal.due_rows(connection, repo_id, until, now, repaired=True).items()
        if due_at > now
    }
    if all(due_at > soon for due_at in ahead.values()):
        return False
    held = publish.carried(
        connection, org_id, repo_id, ahead, since=now - owner.MAX_AGE, merged=now - renewal.TAKEN_OVER
    )
    named = renewal.due_rows(connection, repo_id, until, now, repaired=False).keys()
    due = {row: due_at for row, due_at in ahead.items() if row in named}
    reasons = _reasons(connection, org_id, repo, due, held, setting=setting, soon=soon, now=now)
    if all(due[row] > soon for row in reasons):
        return False
    told = _told_until(connection, repo_id)
    if told is not None and any(
        due_at <= told for row, due_at in ahead.items() if row not in held or held[row] is not None
    ):
        return False
    admins = [row[0] for row in connection.execute(_ADMINS, (org_id,)).fetchall()]
    people = sorted(set(admins) - preferences.switched_off(connection, admins, kinds.PREFERENCE))
    if not people:
        return False
    ref = kinds.expiring_ref(
        repo_id,
        until,
        rows=len(reasons),
        first=min(due[row] for row in reasons),
        reasons=set(reasons.values()),
        name=repo.full_name or repo.alias or "",
    )
    notifications.branch_rule(connection, kinds.BRANCH_EXPIRING, people, now, org_id=org_id, ref=ref)
    notifications.tell_rows(connection, notifications.branch_rows(connection, kinds.BRANCH_EXPIRING, ref))
    causes = ",".join(sorted(set(reasons.values())))
    LOG.warning("measuring.renew repository=%s rows=%d not renewed in time: %s", repo_id, len(reasons), causes)
    return True


def warn_waiting(context: Any) -> int:
    """The last step of the job `measuring.renew`: the number of repositories whose admins it told."""
    if context.config.features.environment != night.ENVIRONMENT:
        return 0
    now = context.clock()
    with transaction(context.pool) as connection:
        measured = plan.measured(connection)
    count = 0
    for org_id, repo_id in measured:
        try:
            with transaction(context.pool) as connection:
                count += _warn(connection, org_id, repo_id, now)
        except Exception:  # the other repositories are told all the same, and the next pass looks again
            LOG.exception("measuring.renew repository=%s: no warning written", repo_id)
    return count

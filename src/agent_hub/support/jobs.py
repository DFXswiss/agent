"""The jobs of the support area (ADR-027 section 4; ADR-096 section 5), each every `INTERVAL_SECONDS`:

- `support.tell_access` writes the notifications `support.access` of the first accesses the requests recorded
  (`agent_hub.support.store.note_access`, table `support_access_due`), the oldest first. Each step is a transaction of
  its own that tells of at most `notify.STEP_WORKGROUPS` workgroups and takes them off their row (`notify.tell_due`), so
  every statement stays short however many releases one request opened (ADR-1191), and an access is told once, also when
  the process ends in the middle;
- `support.tell_people` tells the organizations with an active release that a person joined or left support
  (`agent_hub.support.people`, table `support_people_due`), one organization per transaction, and publishes its
  notifications after each commit. The append that changed the roster wakes it after its commit (`agent_hub.jobs.wake`),
  so its interval is only the safety net: what a pass finds without a wake, also the first one of a process, is logged
  as a defect of the event path (`LOST`).

What fails is logged and left for the next pass; the others are told all the same. A pass of `support.tell_people` reads
every waiting row, so rows that keep failing hold up no later one."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wakes
from agent_hub.notifications.rules import publish_rows
from agent_hub.support import notify, people

LOG = logging.getLogger("agent_hub.support")
INTERVAL_SECONDS = 5.0


def _tell(context: Any, due: UUID) -> int:
    """Tell of one row to its end; the number of notifications."""
    written = 0
    while True:
        with transaction(context.pool) as connection:
            step = notify.tell_due(connection, due)
        if step is None:
            return written
        written += step


def tell_access(context: Any) -> int:
    """One pass; the number of notifications written (logged when there were some)."""
    with transaction(context.pool) as connection:
        waiting = notify.access_due(connection)
    written = 0
    for due in waiting:
        try:
            written += _tell(context, due)
        except Exception:
            LOG.exception("support.tell_access row %s failed", due)
    if written:
        LOG.info("support.tell_access written=%d", written)
    return written


LOST = (
    "support.tell_people: the timed pass found row %s with %d organization(s) to tell, no event woke the job"
    " (a defect of the event path)"
)
Waiting = tuple[UUID, UUID]
"""A row of `support_people_due` and an organization it names."""


@dataclass
class Passes:
    """What the passes of `support.tell_people` in this process know of its wakes, to tell a lost event."""

    wakes: int = 0
    """The wakes of the job before its newest pass began, 0 before the first: while the number stays, no event brought
    what a pass finds, also in the first pass of a process, whose predecessor may have ended before its wake."""
    left: frozenset[Waiting] = frozenset()
    """What that pass could not tell. It is found already, so the next pass reports no lost event for it."""


PASSES = Passes()


def _tell_orgs(context: Any, due: UUID, orgs: list[UUID]) -> dict[Waiting, bool | None]:
    """Tell the organizations of one row: True for each one told, False for one that failed and stays on the row for
    the next pass, None for one another process told or holds."""
    root = context.config.platform_root_key
    found: dict[Waiting, bool | None] = {}
    for org in orgs:
        try:
            with transaction(context.pool) as connection:
                notices = people.tell(connection, root, due, org)
        except Exception:
            LOG.exception("support.tell_people row %s organization %s failed", due, org)
            found[due, org] = False
            continue
        found[due, org] = None if notices is None else True
        if notices is not None:
            publish_rows(notices, context.pool)
    return found


def _report_lost(found: dict[Waiting, bool | None], before: int) -> None:
    """Log what a pass `found` without a wake as a defect of the event path, each row with the number of its
    organizations (CONTRIBUTING.md, hard rule, point 6). `before`: the wakes before the pass began. They are compared at
    its end, since a wake follows the commit the pass may have read."""
    if wakes(people.JOB) == PASSES.wakes:
        lost = Counter(key[0] for key, told in found.items() if told is not None and key not in PASSES.left)
        for due, count in lost.items():
            LOG.warning(LOST, due, count)
    PASSES.wakes = before  # a wake that came while the pass ran counts for the next one too
    PASSES.left = frozenset(key for key, told in found.items() if not told)


def tell_people(context: Any) -> int:
    """One pass over every waiting row, so one that fails again holds up no later one; the number of organizations told
    (logged when there were some)."""
    before = wakes(people.JOB)
    found: dict[Waiting, bool | None] = {}
    after: tuple[datetime, UUID] | None = None
    while True:
        with transaction(context.pool) as connection:
            page = people.waiting(connection, after)
        if not page:
            break
        for _at, due, orgs in page:
            found |= _tell_orgs(context, due, orgs)
        after = page[-1][:2]
    _report_lost(found, before)
    told = sum(done is True for done in found.values())
    if told:
        LOG.info("support.tell_people organizations=%d", told)
    return told


JOBS = (
    Job("support.tell_access", INTERVAL_SECONDS, tell_access),
    Job(people.JOB, INTERVAL_SECONDS, tell_people, wakeable=True),
)

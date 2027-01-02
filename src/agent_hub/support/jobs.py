"""The jobs of the support area (ADR-027 section 4; ADR-096 section 5), each every `INTERVAL_SECONDS`:

- `support.tell_access` writes the notifications `support.access` of the first accesses the requests recorded
  (`agent_hub.support.store.note_access`, table `support_access_due`), the oldest first. Each step is a transaction of
  its own that tells of at most `notify.STEP_WORKGROUPS` workgroups and takes them off their row (`notify.tell_due`), so
  every statement stays short however many releases one request opened (ADR-1191), and an access is told once, also when
  the process ends in the middle;
- `support.tell_people` tells the organizations with an active release that a person joined or left support
  (`agent_hub.support.people`, table `support_people_due`), up to `people.STEP_ORGS` organizations per transaction, and
  publishes their notifications after each commit. The append that changed the roster wakes it for its row after its
  commit (`people.wake_for`), so its interval is only the safety net: a row without a wake of its own is logged as a
  defect of the event path (`LOST`), also in the first pass of a process.

What fails is logged and left for the next pass; the others are told all the same. A pass of `support.tell_people` reads
every waiting row, so rows that keep failing hold up no later one."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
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
    "support.tell_people: a pass found row %s with %d organization(s) to tell, no event woke the job for it"
    " (a defect of the event path)"
)
REPORTED: set[UUID] = set()
"""The waiting rows this process logged as `LOST`, so one that keeps failing is logged once."""


def _report_lost(due: UUID, orgs: int) -> None:
    """Log the row as a defect of the event path when no event woke the job for it (CONTRIBUTING.md, hard rule, point
    6). Each row is judged by its own wake (`people.WOKEN`), since one for another row says nothing about it."""
    if due not in people.WOKEN and due not in REPORTED:
        LOG.warning(LOST, due, orgs)
        REPORTED.add(due)


def _tell_step(context: Any, due: UUID, step: list[UUID], orgs: int) -> int:
    """Tell some of the `orgs` organizations of one row in one transaction; the number told. When it fails, each half is
    told by itself, down to the single organization that fails, which stays on the row for the next pass. Those of
    several whose row was held are told one by one. A lost event is logged before the commit that takes an organization
    off the row, so no end of the process loses the line. What another process told or holds is left to that one."""
    try:
        with transaction(context.pool) as connection:
            told = people.tell(connection, context.config.platform_root_key, due, step)
            if told is not None:
                _report_lost(due, orgs)
    except Exception:
        if len(step) > 1:
            half = len(step) // 2
            text = "support.tell_people row %s: a step of %d organizations failed, each half is told by itself"
            LOG.warning(text, due, len(step), exc_info=True)
            return _tell_step(context, due, step[:half], orgs) + _tell_step(context, due, step[half:], orgs)
        LOG.exception("support.tell_people row %s organization %s failed", due, step[0])
        _report_lost(due, orgs)
        return 0
    if told is None:
        return 0
    publish_rows(told.notices, context.pool)
    left = [org for org in step if org not in told.orgs]
    return len(told.orgs) + sum(_tell_step(context, due, [org], orgs) for org in left)


def tell_people(context: Any) -> int:
    """One pass over every waiting row, so one that fails again holds up no later one; the number of organizations told
    (logged when there were some)."""
    told = 0
    woken = set(people.WOKEN)
    waiting: set[UUID] = set()
    after: tuple[datetime, UUID] | None = None
    while True:
        with transaction(context.pool) as connection:
            page = people.waiting(connection, after)
        if not page:
            break
        for row in page:
            waiting.add(row.due)
            told += sum(_tell_step(context, row.due, step, len(row.orgs)) for step in people.steps(row))
        after = page[-1].at, page[-1].due
    # the rows an earlier pass brought to their end; one woken while this pass ran stays
    people.WOKEN.difference_update(woken - waiting)
    REPORTED.intersection_update(waiting)
    if told:
        LOG.info("support.tell_people organizations=%d", told)
    return told


JOBS = (
    Job("support.tell_access", INTERVAL_SECONDS, tell_access),
    Job(people.JOB, INTERVAL_SECONDS, tell_people, wakeable=True),
)

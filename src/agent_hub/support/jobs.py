"""The jobs of the support area (ADR-027 section 4; ADR-096 section 5), each every `INTERVAL_SECONDS`:

- `support.tell_access` writes the notifications `support.access` of the first accesses the requests recorded
  (`agent_hub.support.store.note_access`, table `support_access_due`), the oldest first. Each step is a transaction of
  its own that tells of at most `notify.STEP_WORKGROUPS` workgroups and takes them off their row (`notify.tell_due`), so
  every statement stays short however many releases one request opened (ADR-1191), and an access is told once, also when
  the process ends in the middle;
- `support.tell_people` tells the organizations with an active release that a person joined or left support
  (`agent_hub.support.people`, table `support_people_due`), one organization per transaction, and publishes its
  notifications after each commit. The append that changed the roster wakes it after its commit (`agent_hub.jobs.wake`),
  so its interval is only the safety net.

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


def _tell_orgs(context: Any, due: UUID, orgs: list[UUID]) -> int:
    """Tell the organizations of one row; the number told. One that fails stays on the row for the next pass."""
    root, told = context.config.platform_root_key, 0
    for org in orgs:
        try:
            with transaction(context.pool) as connection:
                notices = people.tell(connection, root, due, org)
        except Exception:
            LOG.exception("support.tell_people row %s organization %s failed", due, org)
            continue
        if notices is not None:
            publish_rows(notices, context.pool)
            told += 1
    return told


def tell_people(context: Any) -> int:
    """One pass over every waiting row, so one that fails again holds up no later one; the number of organizations told
    (logged when there were some)."""
    told = 0
    after: tuple[datetime, UUID] | None = None
    while True:
        with transaction(context.pool) as connection:
            page = people.waiting(connection, after)
        if not page:
            break
        told += sum(_tell_orgs(context, due, orgs) for _at, due, orgs in page)
        after = page[-1][:2]
    if told:
        LOG.info("support.tell_people organizations=%d", told)
    return told


JOBS = (
    Job("support.tell_access", INTERVAL_SECONDS, tell_access),
    Job(people.JOB, INTERVAL_SECONDS, tell_people, wakeable=True),
)

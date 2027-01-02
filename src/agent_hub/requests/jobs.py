"""Jobs of the requests area (ADR-027 section 4): `requests.expire` closes the device requests that are past their
expiry of 15 minutes (03-api.md sections 4.10 and 12; roots with their follow-ups) and fails the active requests whose
device is no longer eligible for their user (`device_not_assigned`). Both are audited with the hub as actor. The same
pass removes every relayed picture of a check for humans whose request is no longer active
(`agent_hub.requests.store.drop_ended_pictures`, ADR-100 amendment of 2026-12-12) and the sign-ins a device that is gone
still held or waited for (`agent_hub.requests.places.drop_unseen`).

Each step runs in a short transaction of its own, so the job never holds a lock while it waits for another one (Review
2 of #2401, Review 1 of #2419): the eligibility of each active request is decided in a transaction that only reads -
`serves` may read an organization's row `FOR SHARE` (`agent_hub.wraps.rules._Logs.of`), which a credential write of
the organization holds `FOR NO KEY UPDATE` and an append of the platform log (`agent_hub.platform.log.append`) `FOR
UPDATE`, each before its audit row -; each due chain is then closed in its own transaction (its rows, then
the audit lock), and each decided request is failed in its own (`fail_request`: a root with its active follow-ups at
once, a follow-up alone; every row locked, root first, before the audit lock). The decisions are read before the expiry
and the failures written after it, so a request that expires in this pass stays `expired`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.requests.places import drop_unseen
from agent_hub.requests.store import active_requests, drop_ended_pictures, expire_next, fail_request, serves

EXPIRE_INTERVAL_SECONDS = 10.0


def expire(context: Any) -> int:
    """One pass; the number of requests closed."""
    now = context.clock()
    decided = _ineligible(context)
    closed = _expire_chains(context, now)
    for request_id in decided:
        with transaction(context.pool) as connection:
            closed += fail_request(connection, request_id, now)
    with transaction(context.pool) as connection:
        drop_ended_pictures(connection, now)
    with transaction(context.pool) as connection:
        drop_unseen(connection, now)
    return closed


def _ineligible(context: Any) -> list[UUID]:
    """The active requests whose device no longer serves them, each decided in a transaction of its own."""
    root_key = context.config.platform_root_key
    with transaction(context.pool) as connection:
        rows = active_requests(connection)
    found: list[UUID] = []
    for row in rows:
        with transaction(context.pool) as connection:
            if not serves(connection, row.device_id, row, root_key):
                found.append(row.id)
    return found


def _expire_chains(context: Any, now: datetime) -> int:
    """Close every due chain, each in a transaction of its own; the number of requests closed."""
    closed = 0
    while True:
        with transaction(context.pool) as connection:
            count = expire_next(connection, now)
        if count is None:
            return closed
        closed += count


JOBS = (Job("requests.expire", EXPIRE_INTERVAL_SECONDS, expire),)

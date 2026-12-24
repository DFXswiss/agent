"""Jobs of the requests area (ADR-027 section 4): `requests.expire` closes the device requests that are past their
expiry of 15 minutes (03-api.md sections 4.10 and 12; roots with their follow-ups) and fails the active requests whose
device is no longer eligible for their user (`device_not_assigned`). Both are audited with the hub as actor. The same
pass removes every relayed picture of a check for humans whose request is no longer active
(`agent_hub.requests.store.drop_ended_pictures`, ADR-100 amendment of 2026-12-12).

The expiry and the failing run in transactions of their own: each locks its request rows before its first audit row
(the lock order of `agent_hub.requests.store._lock_chains`), and in one transaction the failing would lock every active
request after the expiry's audit rows, waiting for a request row while it holds the audit lock."""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.requests.store import drop_ended_pictures, expire_due, fail_ineligible

EXPIRE_INTERVAL_SECONDS = 10.0


def expire(context: Any) -> int:
    """One pass; the number of requests closed."""
    now = context.clock()
    with transaction(context.pool) as connection:
        closed = expire_due(connection, now)
    with transaction(context.pool) as connection:
        closed += fail_ineligible(connection, now, context.config.platform_root_key)
        drop_ended_pictures(connection, now)
    return closed


JOBS = (Job("requests.expire", EXPIRE_INTERVAL_SECONDS, expire),)

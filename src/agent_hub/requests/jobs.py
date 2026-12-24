"""Jobs of the requests area (ADR-027 section 4): `requests.expire` closes the device requests that are past their
expiry of 15 minutes (03-api.md sections 4.10 and 12; roots with their follow-ups) and fails the active requests whose
device is no longer eligible for their user (`device_not_assigned`). Both are audited with the hub as actor. The same
pass removes every relayed picture of a check for humans whose request is no longer active
(`agent_hub.requests.store.drop_ended_pictures`, ADR-100 amendment of 2026-12-12).

The pass reads every eligibility decision (`ineligible`) before its first audit row and its first request lock: an
eligibility decision may read an organization's row `FOR SHARE`, which a credential write of the organization holds
`FOR UPDATE` before its own audit row, so a decision after the audit lock could deadlock with it (Review 2 of #2401).
The failures are written after the expiry, so a request that expires in this pass stays `expired` as before."""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.requests.store import drop_ended_pictures, expire_due, fail_requests, ineligible

EXPIRE_INTERVAL_SECONDS = 10.0


def expire(context: Any) -> int:
    """One pass; the number of requests closed."""
    now = context.clock()
    with transaction(context.pool) as connection:
        decided = ineligible(connection, context.config.platform_root_key)
        closed = expire_due(connection, now) + fail_requests(connection, decided, now)
        drop_ended_pictures(connection, now)
        return closed


JOBS = (Job("requests.expire", EXPIRE_INTERVAL_SECONDS, expire),)

"""The job of a CI check placed on any device with room (ML-20, `agent_hub.ciplace.store`; ADR-027 section 4
`<area>/jobs.py:JOBS`): `ciplace.place`, every `INTERVAL_SECONDS` in every hub process, while the switch
`ci_check_anywhere` is on.

The routes only store a request and read or write their own row (`store.place`, `poll`, `cancel`, `report`); every
decision is this job's, outside the request path (ADR-1191, the owner's rule that every request answers within 100 ms):
a round reads the due rows (`store.due`, at most `store.DUE_MAX`: the requests, then the placements whose target has
been offline past their bound) and decides each in a transaction of its own (`store.decide`). A step locks its row
without waiting (`FOR UPDATE SKIP LOCKED`: a row another hub process or a request holds is left to the next round) and
takes the
placement lock - the global audit lock - only with a try (`audit.chain.try_audit_lock`), so no statement of the job
waits for another transaction. While another transaction holds the lock the step is rolled back (`AuditHeld`) and tried
again after `RETRY_PAUSE_SECONDS`, for at most `STEP_RETRY_SECONDS` per step and `ROUND_RETRY_SECONDS` for the round;
a step that still finds it held is skipped - counted (`SKIPPED`, the log line `metric agent_ciplace_skipped_total`) -
and the next round, `INTERVAL_SECONDS` later, takes it again. The pause is no statement and holds no lock or
connection. After each commit the devices whose orders changed are told to read their desired state (`reconcile`);
the source reads the new state with its next poll.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditHeld
from agent_hub.ciplace import store
from agent_hub.db.pool import transaction
from agent_hub.features import CI_CHECK_ANYWHERE
from agent_hub.jobs import Job
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.ciplace")
METRIC = "agent_ciplace_skipped_total"
INTERVAL_SECONDS = 2.0
"""How often a round runs: a request waits for its placement about this long (the source polls every few seconds)."""
RETRY_PAUSE_SECONDS = 0.010
STEP_RETRY_SECONDS = 0.5
"""How long one step is tried again at most while the audit lock is held."""
ROUND_RETRY_SECONDS = 1.0
"""How long all steps of one round are tried again together at most: half the job's interval."""
SKIPPED = 0
"""The steps skipped in this process since its start (module docstring)."""
_lock = threading.Lock()


def _skip() -> None:
    global SKIPPED  # noqa: PLW0603 - the process's counter of the log metric
    with _lock:
        SKIPPED += 1
    LOG.info("metric %s", METRIC)


def step(pool: Any, ident: str, clock: Any, online_seconds: int, until: float) -> list[str] | None:
    """`store.decide` of one row in a transaction of its own, again while the audit lock is held until `until`
    (`time.monotonic`); the devices to tell, or None for a step skipped."""
    while True:
        try:
            with transaction(pool) as connection:
                return store.decide(connection, ident, clock(), online_seconds)
        except AuditHeld:
            if time.monotonic() + RETRY_PAUSE_SECONDS > until:
                _skip()
                return None
            time.sleep(RETRY_PAUSE_SECONDS)


def run(context: Any) -> int:
    """One round (module docstring); the number of rows it decided."""
    switches = context.config.features
    if switches is None or not switches.enabled(CI_CHECK_ANYWHERE):
        return 0
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        found = store.due(connection, context.clock(), online)
    deadline = time.monotonic() + ROUND_RETRY_SECONDS
    decided = 0
    for item in found:
        told = step(context.pool, item.id, context.clock, online, min(time.monotonic() + STEP_RETRY_SECONDS, deadline))
        if told is None:
            continue
        decided += 1
        for device in dict.fromkeys(told):
            hint(UUID(device), "reconcile")
    return decided


JOBS = (Job("ciplace.place", INTERVAL_SECONDS, run),)

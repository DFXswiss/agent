"""The job of a CI check placed on any device with room (ML-20, `agent_hub.ciplace.store`; ADR-027 section 4
`<area>/jobs.py:JOBS`): `ciplace.place`, every `INTERVAL_SECONDS` in every hub process. It places only while the switch
`ci_check_anywhere` is on; while it is off it still ends the open rows (`store` "The switch": every `requested` row
`gone` `unplaced` at once, a lost target's rows as before), so no placement is stranded. The checks of the hub's own
queue are placed whatever the switch says (`store`, "The hub's own checks").

The routes only store a request and read or write their own row (`store.place`, `poll`, `cancel`, `report`); every
decision is this job's, outside the request path (ADR-1191, the owner's rule that every request answers within its
maximum): a round reads the due rows (`store.due`, at most `store.DUE_MAX`: the requests, then the placements whose
target has been offline past their bound) and decides each in a transaction of its own (`store.decide`). A step locks
its row without waiting (`FOR UPDATE SKIP LOCKED`: a row another hub process or a request holds is left to the next
round) and takes the placement lock - after the global audit lock - only with a try (`occupancy.tried`), so no statement
of the job waits for another transaction. While another transaction holds the lock the step is rolled back (`AuditHeld`)
and tried again after `RETRY_PAUSE_SECONDS`, for at most `STEP_RETRY_SECONDS` per step and `ROUND_RETRY_SECONDS` for the
round; a step that still finds it held is skipped - counted (`SKIPPED`, the log line `metric
agent_ciplace_skipped_total`) - and the next round, `INTERVAL_SECONDS` later, takes it again. A skipped request is then
stepped once more without placing (`store.decide` with `place` false, no placement lock): once it waited
`store.UNPLACED_AFTER` it ends `gone` `unplaced` and its source runs it (E-76: the hub's bound, not the device's). The
pause is no statement and holds no lock or connection. After each commit the devices whose orders changed are told to
read their desired state (`reconcile`); the source reads the new state with its next poll.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta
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


def step(
    pool: Any,
    ident: str,
    clock: Any,
    online_seconds: int,
    until: float,
    *,
    place: bool = True,
    unplaced_after: timedelta = timedelta(0),
) -> list[str] | None:
    """`store.decide` of one row in a transaction of its own, again while the audit lock is held until `until`
    (`time.monotonic`); the devices to tell, or None for a step skipped or a check of the hub's own queue that found no
    room. A step that places nothing (`place` false)
    takes no placement lock and is never skipped."""
    while True:
        try:
            with transaction(pool) as connection:
                return store.decide(
                    connection, ident, clock(), online_seconds, place=place, unplaced_after=unplaced_after
                )
        except AuditHeld:
            if time.monotonic() + RETRY_PAUSE_SECONDS > until:
                _skip()
                return None
            time.sleep(RETRY_PAUSE_SECONDS)


def run(context: Any) -> int:
    """One round (module docstring); the number of rows it decided."""
    switches = context.config.features
    anywhere = switches is not None and switches.enabled(CI_CHECK_ANYWHERE)
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        found = store.due(connection, context.clock(), online)
    deadline = time.monotonic() + ROUND_RETRY_SECONDS
    decided, held = 0, False
    for item in found:
        if held and item.hub and item.state == store.REQUESTED:
            continue  # an earlier check of the hub's queue waits for room (`store`, "The hub's own checks")
        until = min(time.monotonic() + STEP_RETRY_SECONDS, deadline)
        told = step(context.pool, item.id, context.clock, online, until, place=anywhere or item.hub)
        if told is None and item.hub:
            held = held or item.holds
            continue
        if told is None and item.state == store.REQUESTED:
            # the lock stayed held: the hub's own bound ends a request it cannot place (`store.UNPLACED_AFTER`); a
            # request within the bound stays as it is and counts as not decided
            told = (
                step(
                    context.pool,
                    item.id,
                    context.clock,
                    online,
                    until,
                    place=False,
                    unplaced_after=store.UNPLACED_AFTER,
                )
                or None
            )
        if told is None:
            continue
        decided += 1
        for device in dict.fromkeys(told):
            hint(UUID(device), "reconcile")
    return decided


JOBS = (Job("ciplace.place", INTERVAL_SECONDS, run),)

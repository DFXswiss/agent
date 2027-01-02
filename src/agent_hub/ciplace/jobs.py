"""The job of a CI check placed on any device with room (ML-20, `agent_hub.ciplace.store`; ADR-027 section 4
`<area>/jobs.py:JOBS`): `ciplace.place`, every `INTERVAL_SECONDS` in every hub process. It places only while the switch
`ci_check_anywhere` is on; while it is off it still ends the open rows (`store` "The switch": every `requested` row
`gone` `unplaced` at once, a lost target's rows as before), so no placement is stranded. The checks of the hub's own
queue are placed whatever the switch says (`store`, "The hub's own checks").

The routes only store a request and read or write their own row (`store.place`, `poll`, `cancel`, `report`); every
decision is this job's, outside the request path (ADR-1191, the owner's rule that every request answers within its
maximum): a round reads the due rows (`store.due`, at most `store.DUE_MAX`: the requests, then the placements whose
target has been offline past their bound) and decides each in a transaction of its own (`store.decide`).

**The lock of a step** (ADR-2964, `agent_hub.scheduler.occupancy`, "Lock order"): a step takes the placement lock alone,
while it holds nothing, and waits in its queue for at most `occupancy.TRY_WAIT_MS`; then it locks its row without
waiting (`FOR UPDATE SKIP LOCKED`: a row another hub process or a request holds is left to the next round). It takes the
global audit lock nowhere: it appends no audit row, and a try of that lock fails as long as any writer waits for it, so
under load no check would ever be placed. While another placement holds the lock longer, a row the step refers to stays
locked, or the chosen device was retired meanwhile (`occupancy.hold_device`), the step is rolled back and tried again
after `RETRY_PAUSE_SECONDS`, for at most `STEP_RETRY_SECONDS` per step and `ROUND_RETRY_SECONDS` for the round; one that still gets no lock is skipped (`Skipped`) - counted (`SKIPPED`,
the log line `metric agent_ciplace_skipped_total`) - and the next round, `INTERVAL_SECONDS` later, takes it again. A
skipped request is then stepped once more without placing (`store.decide` with `place` false, no placement lock): once
it waited `store.UNPLACED_AFTER` it ends `gone` `unplaced` and its source runs it (E-76: the hub's bound, not the
device's). The pause is no statement and holds no lock or connection.

**A check of the hub's own queue that is not placed** stays `requested` and keeps why (`store`, "Why one of them
waits"). A skipped step is no judgement and never counts as one without room. A step that changed why one waits, placed
one, took one back into the queue or ended one of a lost device wakes the job that writes the check runs and tells the
open pages of its task (`agent_hub.cicontrol.waits.tell`) right after its commit (`_changed`), before the next step: a
later step may wait for its lock or fail.

After each commit the devices whose orders changed are told to read their desired state (`reconcile`); the source reads
the new state with its next poll.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import nullcontext
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import without_audit_lock
from agent_hub.cicontrol import STATUSES_JOB, waits
from agent_hub.ciplace import store
from agent_hub.db.pool import transaction
from agent_hub.features import CI_CHECK_ANYWHERE
from agent_hub.jobs import Job, wake
from agent_hub.scheduler import occupancy
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.ciplace")
METRIC = "agent_ciplace_skipped_total"
INTERVAL_SECONDS = 2.0
"""How often a round runs: a request waits for its placement about this long (the source polls every few seconds)."""
RETRY_PAUSE_SECONDS = 0.010
STEP_RETRY_SECONDS = 0.5
"""How long one step is tried again at most while it gets no lock."""
ROUND_RETRY_SECONDS = 1.0
"""How long all steps of one round are tried again together at most: half the job's interval."""
LEAVE = timedelta.max
"""The bound of a step that ends no `requested` row, however long it waited (`store.decide`, `unplaced_after`)."""
SKIPPED = 0
"""The steps skipped in this process since its start (module docstring)."""
_lock = threading.Lock()


class Skipped(Exception):
    """A step got no lock within its bound: nothing was judged and nothing changed."""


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
) -> list[str] | store.NoRoom:
    """`store.decide` of one row in a transaction of its own, again while it gets no lock until `until`
    (`time.monotonic`), then `Skipped`; the devices to tell, or `NoRoom`. A step that places nothing (`place` false)
    takes no placement lock."""
    while True:
        try:
            with transaction(pool) as connection, without_audit_lock(connection) if place else nullcontext():
                if place:
                    occupancy.lock_alone(connection)
                return store.decide(
                    connection, ident, clock(), online_seconds, place=place, unplaced_after=unplaced_after
                )
        except (occupancy.PlacementHeld, occupancy.DeviceGone, psycopg.errors.LockNotAvailable):
            if time.monotonic() + RETRY_PAUSE_SECONDS > until:
                _skip()
                raise Skipped from None
            time.sleep(RETRY_PAUSE_SECONDS)


def _unplaced(context: Any, item: store.Due, until: float) -> list[str] | None:
    """The end of a request whose step got no lock, once it waited `store.UNPLACED_AFTER` (E-76: the hub's own bound);
    None within the bound: it stays as it is and counts as not decided."""
    online = context.config.device_online_seconds
    told = step(context.pool, item.id, context.clock, online, until, place=False, unplaced_after=store.UNPLACED_AFTER)
    return told if isinstance(told, list) and told else None


def _keep_unjudged(context: Any, found: dict[str, list[str]]) -> list[str]:
    """Keep why the checks of the hub's queue this round did not judge wait (`store.unjudged`); those that changed."""
    if not any(found.values()):
        return []
    with transaction(context.pool) as connection:
        return [ident for why, ids in found.items() for ident in store.unjudged(connection, ids, why, context.clock())]


def _changed(context: Any, *idents: str) -> None:
    """The check runs or the pages of these checks of the hub's queue have something new to say, and it is committed."""
    wake(STATUSES_JOB)
    waits.tell(context.pool, placements=idents)


def run(context: Any) -> int:
    """One round (module docstring); the number of rows it decided."""
    switches = context.config.features
    anywhere = switches is not None and switches.enabled(CI_CHECK_ANYWHERE)
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        found = store.due(connection, context.clock(), online)
    deadline = time.monotonic() + ROUND_RETRY_SECONDS
    decided, held = 0, False
    unjudged: dict[str, list[str]] = {store.QUEUE: [], store.BUSY: []}
    for item in found:
        if held and item.hub and item.state == store.REQUESTED:
            unjudged[store.QUEUE].append(item.id)
            continue  # an earlier check of the hub's queue waits (`store`, "The hub's own checks")
        until = min(time.monotonic() + STEP_RETRY_SECONDS, deadline)
        # a running check is only ever ended, never placed (`store._lost`), so its step needs no placement lock; one its
        # device gave back since this round read it is `requested` again and left to the next round (`LEAVE`)
        runs = item.state == "running"
        places = (anywhere or item.hub) and not runs
        bound = LEAVE if runs else timedelta(0)
        told: list[str] | store.NoRoom | None
        try:
            told = step(context.pool, item.id, context.clock, online, until, place=places, unplaced_after=bound)
        except Skipped:
            if item.hub:
                held = held or item.holds
                if item.state == store.REQUESTED:
                    unjudged[store.BUSY].append(item.id)
                continue
            told = _unplaced(context, item, until) if item.state == store.REQUESTED else None
        if isinstance(told, store.NoRoom):
            held = held or item.holds
            if told.told or item.state != store.REQUESTED:  # another reason, or it is back in the queue
                _changed(context, item.id)
            continue
        if told is None:
            continue
        decided += 1
        if item.hub and (told or runs):  # it has a device now and waits no longer, or its device is lost for good
            _changed(context, item.id)
        for device in dict.fromkeys(told):
            hint(UUID(device), "reconcile")
    if kept := _keep_unjudged(context, unjudged):
        _changed(context, *kept)
    return decided


JOBS = (Job("ciplace.place", INTERVAL_SECONDS, run),)

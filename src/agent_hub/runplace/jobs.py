"""The job of placed runs (rule E-92, ADR-1776; ADR-027 section 4 `<area>/jobs.py:JOBS`): `runplace.switched_off`.

While the switch `placed_test_runs` is off (`agent_hub.features.PLACED_TEST_RUNS`) no device can carry a placed run any
further: the routes `run-placements/report` and `run-placements/cancel` are no routes (`404`), the device state names no
`run_placements`, and a poll of a work start of kind `run` is `request_invalid` (`agent_hub.capacity.starts.dispatch`).
Only the source's `close` still ends its ticket. A run that lived when the switch went off, and whose source never
closes its ticket, would keep its attempt live in `hub.run_placement` and its ticket open in `hub.work_start` for good:
the attempt books its disk on its target (`agent_hub.capacity.diskroom`) and, while its lease lives, its place in the
occupancy, and the open ticket counts among the device's waiting starts (`agent_hub.capacity.starts.waiting`).

The job ends them, every `INTERVAL_SECONDS` in every hub process, and does nothing while the switch is on (no
statement):

- every live attempt (`placed`, `accepted`, `running`) ends `cancelled` with the reason `switched_off`, and its ticket
  closes, as the source's `close` would close it;
- every open ticket of kind `run` without a live attempt closes as well, for the same reason: no poll of it can be
  judged while the switch is off.

The hub, not a device, ends them (rule E-76). A test VM that already runs on its target does not go on: the target's
next report gets the `404`, which it reads as `gone`, so it cancels the job, deletes the VM and drops the result
(`agent_runner.runplace.target`). A source that still asks is refused and closes its ticket, which ends the attempt as
well (`operation_ended`), mostly before this job. A command that started, or may have, is never started again: its run
ends `vm_lost`, and only a run whose command cannot have started is tried again, on the session's own device
(`agent_runner.runplace.source`).

Each pass works in steps of at most `STEP` tickets, each step one transaction (`step`): it takes the tickets' rows
first and skips one another transaction holds (`FOR UPDATE SKIP LOCKED`), in the lock order of the source's poll and of
the routes (`agent_hub.runplace.store._locked`: the ticket, then its attempt), so it never waits for a request and never
deadlocks with one; a skipped ticket is ended by a later step or pass. At most `PASS_STEPS` steps per pass. Every
statement reads the partial indexes of the live attempts (`run_placement_live`) and of the open tickets
(`work_start_waiting`, `work_start_granted`), never the history of either table (ADR-1191 section 3: a job holds no row
a call needs longer than its short step).

After the commit of each step the signal `run.placement` names every task whose attempt it ended, as the routes do for
an attempt a device ended, so the state of the task follows at once (`agent_hub.sessions.signals`, ADR-4759 section 6).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.features import PLACED_TEST_RUNS
from agent_hub.jobs import Job
from agent_hub.runplace import store

LOG = logging.getLogger("agent_hub.runplace")
INTERVAL_SECONDS = 60.0
STEP = 100
"""The tickets of one step (one transaction)."""
PASS_STEPS = 20
"""The steps of one pass at most: 2,000 tickets a minute, far more than the hub ever placed at once."""
REASON = "switched_off"

TICKETS = (
    "SELECT w.seq FROM hub.work_start w WHERE w.seq IN ("
    " (SELECT p.work_start FROM hub.run_placement p WHERE p.state IN ('placed','accepted','running')"
    "  ORDER BY p.work_start LIMIT %(step)s)"
    " UNION ALL (SELECT o.seq FROM hub.work_start o WHERE o.closed_at IS NULL AND o.target IS NULL AND o.kind = 'run'"
    "  ORDER BY o.seq LIMIT %(step)s)"
    " UNION ALL (SELECT o.seq FROM hub.work_start o WHERE o.closed_at IS NULL AND o.target IS NOT NULL"
    "  AND o.kind = 'run' ORDER BY o.seq LIMIT %(step)s))"
    " ORDER BY w.seq LIMIT %(step)s FOR UPDATE OF w SKIP LOCKED"
)
"""The tickets of one step, locked: those of live attempts (`run_placement_live`; a running attempt's ticket closed at
its start) and the open tickets of kind `run` (`work_start_waiting` and `work_start_granted`), each arm bounded."""
END_ATTEMPTS = (
    "UPDATE hub.run_placement SET state = 'cancelled', reason = %(reason)s, ended_at = %(now)s"
    " WHERE work_start = ANY(%(tickets)s::bigint[]) AND state IN ('placed','accepted','running') RETURNING task_id"
)
"""End the live attempts of the locked tickets (at most one each, `run_placement_live`); the task of each."""
CLOSE_TICKETS = (
    "UPDATE hub.work_start SET closed_at = %(now)s, target = NULL"
    " WHERE seq = ANY(%(tickets)s::bigint[]) AND closed_at IS NULL"
)
"""Close the locked tickets that are still open, as the source's `close` closes one (`starts._close`)."""


def step(connection: Any, now: datetime) -> tuple[int, list[UUID], int]:
    """One step (module docstring): the tickets taken, the task of each attempt ended and the tickets closed."""
    tickets = [row[0] for row in connection.execute(TICKETS, {"step": STEP}).fetchall()]
    if not tickets:
        return 0, [], 0
    values = {"tickets": tickets, "now": now, "reason": REASON}
    ended = [row[0] for row in connection.execute(END_ATTEMPTS, values).fetchall()]
    closed = connection.execute(CLOSE_TICKETS, values).rowcount
    return len(tickets), ended, closed


def switched_off(context: Any) -> int:
    """One pass of `runplace.switched_off` (module docstring); the number of attempts ended and tickets closed, logged
    when there were some. Nothing while the switch is on."""
    if context.config.features.enabled(PLACED_TEST_RUNS):
        return 0
    ended = closed = 0
    for _ in range(PASS_STEPS):
        with transaction(context.pool) as connection:
            taken, attempts, tickets = step(connection, context.clock())
        ended, closed = ended + len(attempts), closed + tickets
        for task in sorted(set(attempts)):
            signals.emit(store.SIGNAL, task_id=task)
        if taken < STEP:
            break
    if ended or closed:
        LOG.info("runplace.switched_off attempts_ended=%d tickets_closed=%d", ended, closed)
    return ended + closed


JOBS = (Job("runplace.switched_off", INTERVAL_SECONDS, switched_off),)

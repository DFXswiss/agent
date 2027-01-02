"""Jobs of the scheduler area (ADR-027 section 4).

`scheduler.reschedule` binds the process's hub context for the signal subscribers (`agent_hub.scheduler.signals`) and
the scheduler settings (`agent_hub.scheduler.settings`) and sweeps every waiting session: a safety net for signals that
arrived before a context was bound or in another hub process. Every 15 s (the heartbeat interval of 03-api.md section
6.2), and when a session that is held back until a time may be placed (`session.not_before`: an automatic attempt,
`agent_hub.sessions.recovery`, `agent_hub.sessions.retry`, `agent_hub.sessions.child_retry`): each sweep ends by asking
for its next pass at the earliest of these times (`reschedule.next_due`, `agent_hub.jobs.runner.next_pass`, #5159), at
most one pass per `SWEEP_SPACING_SECONDS`. A hold is 30 s or longer unless `AGENT_HUB_REFUSAL_HOLD_SECONDS` names less,
so a sweep sees each of them before it ends, also after a restart. The placements come first, since they wait for no
audit lock (ADR-2964); what appends audit rows comes after them and runs also when they failed.

- The attempts after a stored model credential that no path created (`agent_hub.sessions.model_retry.catch_up`: those a
  credential write left for the scheduler's worker, which keeps them only in memory, read from at most 20 open marks of
  `hub.model_retry_due`, at most 20 tasks of each from its cursor, ADR-2431) are queued on the scheduler's second
  thread (`agent_hub.scheduler.signals.catch_up_later`), so the next sweep never waits for them. Their sessions are
  placed right after they are created (signal `sessions.waiting`).
- The next VM of the open sessions whose named VM is deleted, replaced or foreign is named on the same thread
  (`agent_hub.scheduler.signals.follow_vms_later`): those the signal of the device's report did not reach, and those of
  the time before the hub named VMs (rule E-113).
- While the hub switch `child_anywhere` is off, the next batch of first children left waiting from a time it was on is
  ended, and while it is on those that waited longer than `agent_hub.sessions.child_retry.OVERDUE`
  (`agent_hub.scheduler.reschedule.end_leftovers`): a pass of its own that logs and passes over a leftover that fails.

`scheduler.delivery` measures every 15 s how long prompts wait for their delivery on each device and how far its reports
run behind, also those that do not come at all (`agent_hub.scheduler.delivery`): the placement takes a device whose
runner is delayed last, and the hub's textfile names the wait for the alarm. A failed pass keeps the measurement before
it, which counts for 45 s. Its first pass comes one interval after the hub's start (plus its start offset,
`agent_hub.jobs.runner`); until then no device counts as delayed.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, next_pass
from agent_hub.scheduler import delivery, load, settings, signals
from agent_hub.scheduler.reschedule import end_leftovers, next_due, reschedule, waiting_wgs

SWEEP_JOB = "scheduler.reschedule"
SWEEP_INTERVAL_SECONDS = 15.0
SWEEP_SPACING_SECONDS = 1.0
"""The least time between the beginnings of two sweeps: the attempts due within it are placed by one sweep."""


def sweep(context: Any) -> int:
    """Bind the context, place every waiting session that can be placed, then queue the attempts after a model
    credential no path created, end the next batch of leftovers and ask for the next pass (module docstring); the number
    placed."""
    signals.bind(context)
    settings.bind(context.config)
    begun = context.clock()
    try:
        with transaction(context.pool) as connection:
            wgs = waiting_wgs(connection, begun)
        return reschedule(context, wgs)
    finally:
        signals.catch_up_later()
        signals.follow_vms_later()
        end_leftovers(context)
        _ask_again(context, begun)


def _ask_again(context: Any, begun: datetime) -> None:
    """Ask for the next sweep when the next held session may be placed. One whose time came since this sweep `begun`
    may have been left out by it, so it counts as well."""
    with transaction(context.pool) as connection:
        due = next_due(connection, begun)
    if due is not None:
        next_pass(SWEEP_JOB, (due - context.clock()).total_seconds())


def measure_delivery(context: Any) -> int:
    """Measure the prompts that wait too long per device and how far its reports run behind, and keep the result for the
    placement and the textfile (`agent_hub.scheduler.delivery`); the number of devices with one of both."""
    from agent_hub.failover import watchdog  # noqa: PLC0415 - the failover area imports the scheduler

    now = context.clock()
    after = load.online_after(now, context.config.device_online_seconds)
    with transaction(context.pool) as connection:
        waits = delivery.measure(connection, now, after)
        late = delivery.delivered(connection, after, delivery.STATE.since(now))
        unheard = watchdog.unheard(connection, after, delivery.STATE.unheard())
        behind = delivery.behind(connection, now, after, unheard)
    delivery.STATE.keep(delivery.Measured(now, waits, late, behind, unheard))
    return len(waits.keys() | behind.keys())


JOBS = (
    Job(SWEEP_JOB, SWEEP_INTERVAL_SECONDS, sweep, wakeable=True, spacing_seconds=SWEEP_SPACING_SECONDS),
    Job(
        "scheduler.delivery",
        delivery.INTERVAL_SECONDS,
        measure_delivery,
        initial_delay_seconds=delivery.INTERVAL_SECONDS,
    ),
)

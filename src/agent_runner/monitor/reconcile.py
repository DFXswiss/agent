"""Reconcile step of the monitor area (ADR-940 sections 3, 4 and 7): `monitor` (order 59, after the sessions, their
pauses and the drivers of working modes) starts a task for every run, every wake and every watched turn of the section
`monitor` of the desired state that is not being worked (`runs.Work`, which first drops the kept reports of runs no
longer listed): the run executes once and its report goes to the hub (`runs.execute`), the wake is
delivered (`wakes.deliver`), and the end of a watched turn is reported once it ended here (`turns.report`, P3). The
notices to the owner's hosted orchestrator are the hub's notices of `agent_runner.notices` since ADR-1316 P4. Without
a desired state, or without the section (an older hub), nothing starts."""

from __future__ import annotations

from functools import partial

from agent_runner.monitor import runs, turns, wakes
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep


async def monitor_step(run: Run) -> None:
    if run.desired is None:
        return
    orders, ordered_wakes = runs.section(run.desired)
    work = runs.work_of(run.context)
    work.forget({order.run_id for order in orders})
    for order in orders:
        work.start(f"run:{order.run_id}", partial(runs.execute, run.context, order))
    for wake in ordered_wakes:
        work.start(f"wake:{wake.wake_id}", partial(wakes.deliver, run.context, wake))
    for turn in turns.section(run.desired):
        work.start(f"turn:{turn.ref}", partial(turns.report, run.context, turn))


STEPS = [ReconcileStep(59, "monitor", monitor_step)]

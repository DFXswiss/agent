"""Reconcile step `mac` (order 46, after the work VMs; ADR-112 section 5): on every desired state of the hub the Macs
of the tasks it names closed are released (`task_closed`) and those of organizations whose credit is used up on a
platform device (`credit_exhausted`). The hub is untrusted: it can only make the device give up a Mac early."""

from __future__ import annotations

from agent_runner.mac import records
from agent_runner.mac.service import existing
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.workvm.reconcile import closed_tasks


async def step(run: Run) -> None:
    macs = existing(run.context)
    if run.desired is None or macs is None:
        return
    for task_id in closed_tasks(run.desired):
        await macs.close_task(task_id)
    for mac in await records.live(macs.deps.db, "assigned"):
        if macs.deps.exhausted(mac.org_id):
            await macs.end(mac, reason="credit_exhausted")


STEPS = [ReconcileStep(46, "mac", step)]

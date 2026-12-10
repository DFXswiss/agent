"""Reconcile step `telegram` (05-runner.md section 2.2 step 8, section 17.8): after the sessions and the credentials of
a run (orders 50 and 70), start, keep or stop the bridge of every owner whose hosted orchestrator's newest main session
runs on this device (`telegram.bridge.Bridge.align`). The step only starts and stops the owners' asyncio tasks; the
polling, the hand-over and the mirror run in those tasks, outside the reconcile run."""

from __future__ import annotations

from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.telegram.bridge import bridge_for


async def step(run: Run) -> None:
    await bridge_for(run.context).align()


STEPS = [ReconcileStep(75, "telegram", step)]

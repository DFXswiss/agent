"""Reconcile step `orchestrator` (order 55: after the sessions step, so a session the same run started is known;
05-runner.md section 17.1): the rows of ended sessions go (`work.sweep`), then every item of the desired state's
`orchestrators` list in order (`work.due`, `work.run_item`; the step `restore` by `moves.restore_ordered`), then the
claim of every handed-over orchestrator in its session's VM is measured, its state kept and a changed claim reported
(`moves.step`, ADR-320 section 4)."""

from __future__ import annotations

from agent_runner.orchestrator import moves
from agent_runner.orchestrator.env import orchestrator_for
from agent_runner.orchestrator.work import due, run_item, sweep, work_items
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep


async def step(run: Run) -> None:
    if run.desired is None:
        return
    env = orchestrator_for(run.context)
    if env is None:
        return
    await sweep(env)
    for item in await due(env, work_items(run.desired)):
        if item.step == "restore":
            assert item.pairing_id is not None  # work_items
            await moves.restore_ordered(env, item.session_id, item.pairing_id)
        else:
            await run_item(env, item)
    await moves.step(env)


STEPS = [ReconcileStep(55, "orchestrator", step)]

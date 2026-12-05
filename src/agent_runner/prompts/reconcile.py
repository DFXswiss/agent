"""Reconcile step 6 of 05-runner.md section 2.2 (order number 60): the prompts of the desired state; and step 62, the
release requests of a move (ADR-631 sections 3 and 6, `release.py`).

Runs after the sessions step (50), so new sessions are known locally. The hub's `delivered_prompt_event_ids` and
`pending_prompts` are applied by `deliver.Deliverer.apply_desired` (checked routings, rows, a wake-up of the delivery
task); a malformed list fails the step like any malformed answer (`wire.ResponseInvalid`). The release requests come
after the routings of the same answer, so a prompt routed to a session in the same round is an open row when the
release decides. Before a hub sends `capacity_move` the step builds nothing and does nothing.
"""

from __future__ import annotations

from agent_runner.prompts import release
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.release import releaser_for
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep


async def prompts_step(run: Run) -> None:
    if run.desired is None:
        return
    deliverer = deliverer_for(run.context)
    if deliverer is not None:
        await deliverer.apply_desired(run.desired)


async def release_step(run: Run) -> None:
    if run.desired is None:
        return
    if run.desired.get("capacity_move") is None and release.existing(run.context) is None:
        return  # a hub without `capacity_move` asks nothing: nothing is built, kept or sent (ADR-631 compatibility)
    releaser = releaser_for(run.context)
    if releaser is not None:
        await releaser.apply(run.desired)


STEPS = [ReconcileStep(60, "prompts", prompts_step), ReconcileStep(62, "release", release_step)]

"""Reconcile step 6 of 05-runner.md section 2.2 (order number 60): the prompts of the desired state; and step 62, the
release requests of a move (ADR-631 sections 3 and 6, `release.py`).

Runs after the sessions step (50), so new sessions are known locally. The hub's `delivered_prompt_event_ids` and
`pending_prompts` are applied by `deliver.Deliverer.apply_desired` (checked routings, rows, a wake-up of the delivery
task); a malformed list fails the step like any malformed answer (`wire.ResponseInvalid`). The release requests come
after the routings of the same answer, so a prompt routed to a session in the same round is an open row when the
release decides. Before a hub sends `capacity_move` or `queue_move` (ADR-953) the step builds nothing and sends
nothing; it only drops the marks
a former daemon left once their sessions ended (`sessions.moving.drop_marks`), and stops looking when none is left.
"""

from __future__ import annotations

from agent_runner.prompts import release
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.release import releaser_for
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.sessions import moving


async def prompts_step(run: Run) -> None:
    if run.desired is None:
        return
    deliverer = deliverer_for(run.context)
    if deliverer is not None:
        await deliverer.apply_desired(run.desired)


MARKS_CHECKED = "_moving_marks_checked"
"""Set on the daemon's context once no mark a former daemon left is in the store any more (`moving.drop_marks`)."""


async def release_step(run: Run) -> None:
    if run.desired is None:
        return
    if not release.answers(run.desired) and release.existing(run.context) is None:
        # a hub without `capacity_move` or `queue_move` asks nothing: nothing is built, kept or sent (ADR-631 and
        # ADR-953 compatibility); the
        # marks a former daemon left go once their sessions ended - one that still stops keeps its refusal and its end
        await _drop_old_marks(run)
        return
    releaser = releaser_for(run.context)
    if releaser is not None:
        await releaser.apply(run.desired)


async def _drop_old_marks(run: Run) -> None:
    """The marks of sessions that are no longer `stopping` go, each run until none is left; then the step reads the
    store no more (a daemon without a releaser writes no mark)."""
    deliverer = deliverer_for(run.context)
    if getattr(run.context, MARKS_CHECKED, False) or deliverer is None:
        return
    async with deliverer.env.transaction() as conn:
        left = await moving.drop_marks(conn)
    if not left:
        setattr(run.context, MARKS_CHECKED, True)


STEPS = [ReconcileStep(60, "prompts", prompts_step), ReconcileStep(62, "release", release_step)]

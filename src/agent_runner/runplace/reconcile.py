"""Reconcile step of placed runs: `run_placements` (order 76) - the device carries out the attempts the hub placed on
it and stops those it no longer lists (`agent_runner.runplace.target`, rule E-92, ADR-1776). Every desired state
records whether the hub sends the section (`wiring.record_served`): its presence is the hub's word that it places this
device's test runs. Without a desired state, or while the hub sends no `run_placements` (a hub without placed runs, a
device that did not announce `run.placed`), nothing is carried out and nothing is stopped."""

from __future__ import annotations

from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.runplace.wiring import record_served, target_for


async def step(run: Run) -> None:
    if run.desired is None:
        return
    record_served(run.context, "run_placements" in run.desired)
    if "run_placements" not in run.desired:
        return
    target = target_for(run.context)
    if target is None:
        return
    target.follow(list(run.desired.get("run_placements") or []))


STEPS = [ReconcileStep(76, "run_placements", step)]

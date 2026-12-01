"""Reconcile step of the local sessions (ADR-114 section 7): the `local_sessions` of the desired state against the tmux
sessions of this Mac. Order 55, after the session step (50); it runs only with the desired state of an active device."""

from __future__ import annotations

from agent_runner.localsessions.adopt import manager_for
from agent_runner.localsessions.desired import desired_local
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep


async def local_step(run: Run) -> None:
    if run.desired is None:
        return
    manager = manager_for(run.context)
    if manager is None:
        return
    await manager.reconcile(desired_local(run.desired))


STEPS = [ReconcileStep(55, "local-sessions", local_step)]

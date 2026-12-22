"""Reconcile step of the CI area:

- `ci_placed_checks` (order 77, after the central steps): a runner device runs the CI checks the hub placed on it from
  another device's controller (`ci_placements` of the device state, ML-20, `agent_runner.ci.placed`).

Without a desired state, or while the hub names no `ci_placements` (the switch `ci_check_anywhere` off), nothing
happens.
"""

from __future__ import annotations

from agent_runner.ci import placed
from agent_runner.registry import ReconcileStep

STEPS = [ReconcileStep(77, "ci_placed_checks", placed.device_step)]

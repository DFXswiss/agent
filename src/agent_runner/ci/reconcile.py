"""Reconcile steps of the CI area:

- `ci_placed_checks` (order 77, after the central steps): a runner device runs the CI checks the hub placed on it from
  another device's controller (`ci_placements` of the device state, ML-20, `agent_runner.ci.placed`).
- `ci_measuring` (order 78): it hosts the VMs of the measuring runs the hub placed on it (`measuring` of the device
  state, ADR-2852, `agent_runner.ci.measuring`).
- `ci_log_reads` (order 79): it answers the pages of CI logs it kept that readers wait for (`ci_log_reads` of the device
  state, ADR-889, `agent_runner.ci.logreads`).

Without a desired state, or while the hub names no work for a step, that step does nothing. `ci_measuring` still ends
the VMs of the jobs the hub names no more.

The hub names `ci_placements` while the switch
`ci_check_anywhere` is on, and while it is off as long as placements on this device are open, so those finish; whether
this device may hand a check to the hub is `ci_place`, which the CI area reads (`agent_runner.ci.area.Area._anywhere`).
"""

from __future__ import annotations

from agent_runner.ci import logreads, measuring, placed
from agent_runner.registry import ReconcileStep

STEPS = [
    ReconcileStep(77, "ci_placed_checks", placed.device_step),
    ReconcileStep(78, "ci_measuring", measuring.device_step),
    ReconcileStep(79, "ci_log_reads", logreads.device_step),
]

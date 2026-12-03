"""Reconcile step of the platform key (`<area>/reconcile.py:STEPS`, 05-runner.md section 2.5b, ADR-470): order 35,
after the device's own key wraps (30) and before anything opens a credential (`platformkey.sync`). A device of an
organization and a device the verified platform log does not certify skip it."""

from __future__ import annotations

from agent_runner.platformkey.sync import step
from agent_runner.registry import ReconcileStep

STEPS = [ReconcileStep(35, "platform_key", step)]

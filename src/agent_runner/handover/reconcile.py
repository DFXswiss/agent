"""Reconcile step `handover` (order 57, after the sessions step that keeps the desired state for the session
environment; ADR-631 section 8): the CI checks of the device state (`ci_handovers`, `ci_handovers_out`) through the
CI area of this daemon (`agent_runner.handover.ci`). A device without a CI area (no CI controller configured) cannot run
a handed check: it reports each one `gone` at once, so its source answers the controller `not_found` instead of
waiting for the hub to give up on it.
"""

from __future__ import annotations

from typing import Any

from agent_runner.handover.ci import CiHandover
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep

ATTRIBUTE = "handover_ci"
AREA_ATTRIBUTE = "ci_area"


def handover_for(context: Any) -> CiHandover | None:
    """The CI handover of a daemon (one per daemon); None while the device has no context environment."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, CiHandover):
        return found
    from agent_runner.contexts.env import contexts_for  # noqa: PLC0415 - the environment imports the extension points
    from agent_runner.sessions.service import service_for  # noqa: PLC0415

    env, service = contexts_for(context), service_for(context)
    if env is None or service is None:
        return None
    built = CiHandover(env, lambda: service.env.desired)
    setattr(context, ATTRIBUTE, built)
    return built


async def step(run: Run) -> None:
    if run.desired is None:
        return
    handover = handover_for(run.context)
    if handover is None:
        return
    area = getattr(run.context, AREA_ATTRIBUTE, None)
    if area is None:
        for item in run.desired.get("ci_handovers") or []:
            if isinstance(item, dict) and isinstance(item.get("handover_id"), str):
                await handover.report(item["handover_id"], {"state": "gone"})
        return
    if area.handover is None:
        area.handover = handover  # the area hands its checks over from now on (`agent_runner.ci.area.Area._hand`)
    await handover.reconcile(run.desired, area)


STEPS = [ReconcileStep(57, "handover", step)]

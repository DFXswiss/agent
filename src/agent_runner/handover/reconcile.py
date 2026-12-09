"""Reconcile step `handover` (order 57, after the sessions step that keeps the desired state for the session
environment; ADR-631 section 8): the test runs of `handed_runs`, each recorded once for the operation pipeline
(`agent_runner.handover.runs.take`), and the CI checks of the device state (`ci_handovers`, `ci_handovers_out`)
through the CI area of this daemon (`agent_runner.handover.ci`). The hub hands checks only to a device that announces
a CI area (feature `ci.checks`, `agent_runner.sync.ws.features`); one whose area did not start after all (no work
VMs) cannot run a handed check: it reports each one `gone` at once, before it started (no `started_at`), so its source
takes the check back instead of waiting an hour for the hub to give up on it. The source keeps it queued at its
controller until its own admission would start the VM (`agent_runner.ci.area.Area.result`, `CiHandover.never_ran`).
"""

from __future__ import annotations

from typing import Any

from agent_runner.handover import runs
from agent_runner.handover.ci import CiHandover
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep

ATTRIBUTE = "handover_ci"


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


async def take_runs(run: Run) -> None:
    """The `test.run`s of `handed_runs`, each recorded once for the pipeline (`agent_runner.handover.runs.take`)."""
    from agent_runner.operations.pipeline import pipeline_for  # noqa: PLC0415 - the pipeline imports this package
    from agent_runner.sessions.service import service_for  # noqa: PLC0415

    found = (run.desired or {}).get("handed_runs")
    if not isinstance(found, list) or not found:
        return
    service = service_for(run.context)
    if service is None:
        return
    from agent_runner.workvm.service import testruns_for  # noqa: PLC0415 - the work VMs import this package

    hub_time = (run.desired or {}).get("hub_time")

    def active() -> Any:
        return testruns_for(run.context)

    new = [
        await runs.take(service.env, item, hub_time=hub_time, runs=active) for item in found if isinstance(item, dict)
    ]
    pipeline = pipeline_for(run.context)
    if any(new) and pipeline is not None:
        pipeline.wake()


async def step(run: Run) -> None:
    if run.desired is None:
        return
    await take_runs(run)
    handover = handover_for(run.context)
    if handover is None:
        return
    from agent_runner.ci.tasks import AREA_ATTRIBUTE  # noqa: PLC0415 - the CI area imports this package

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

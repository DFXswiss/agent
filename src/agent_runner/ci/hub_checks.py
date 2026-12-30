"""The checks of the hub's own queue on this device (ADR-1316 P11b; the hub's side: `agent_hub.cicontrol`).

The hub's CI controller names them in the field `ci_checks` of the desired state: the check with its command from the
base branch, the head it runs on, the session that bears it and GitHub's short-lived link of the head's code. The device
decides nothing. It claims the check (`placed._claim`: no VM before the hub agreed), runs it in a fresh CI VM that
downloads the code from the link itself, and reports the end with the plain facts of the result. The page of the head
gets its states and the masked failure tail as events `ci.check` of the session, through the device's outbox, as for a
check a CI controller on a device ordered.

An order whose link the hub has not fetched yet waits. A device without work VMs, or whose VM was refused before it
existed, gives the check back (`refused`) and the hub takes another device. A `running` order this runner knows nothing
of ends `runner_restarted`: it may have run, and only the hub orders it again."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner.ci import placed
from agent_runner.ci.area import CANCEL_REASONS, FINAL, STOPPED, Area, Check, class_of, head_env, owner_of, spec_of
from agent_runner.ci.link import LinkRefused

FEATURE = "ci.hub_check"
"""Announced by every runner device (`agent_runner.sync.ws`)."""
FIELD = "ci_checks"
WATCH_S = 2.0
"""How often a check is asked whether its VM is there, or whether its end can be reported."""
REPORT_TRIES = 30
RESULT = ("state", "reason", "exit_code", "duration_ms", "workvm_id", "job_id")
COUNTS = ("passed", "failed", "skipped", "errors")


@dataclass
class HubState(placed.TargetState):
    """What this device keeps of the hub's checks, by placement ID."""

    since: dict[str, Any] = field(default_factory=dict)
    """The placement an order was last seen under: one the hub placed here again is a new one."""


_state: dict[int, HubState] = {}


def state_of(context: Any) -> HubState:
    return _state.setdefault(id(context), HubState())


async def _said(area: Area, order: Mapping[str, Any], state: str, found: Check | None = None) -> None:
    """One state of the check as an event of its session's page; the page never holds up or ends a check."""
    head = order["head"]
    body = {
        "owner": order["owner"],
        "run": order["run"],
        "head": {"repo": head["repo"], "number": head["number"], "sha": head["sha"]},
        "check": order["check"]["name"],
        "state": state,
        "reason": None if found is None or state not in FINAL else found.reason,
        "check_id": None if found is None else found.check_id,
        "queued_at": order["queued_at"],
    }
    for _ in range(REPORT_TRIES):
        try:
            await area.report(body)
        except LinkRefused as refused:
            if refused.code != "not_ready":  # the area still deletes the VM of the check
                area.log(f"runner.ci hub_check_not_shown placement={order['id']} code={refused.code}")
                return
            await asyncio.sleep(WATCH_S)
        except Exception as error:
            area.log(f"runner.ci hub_check_not_shown placement={order['id']} error={type(error).__name__}")
            return
        else:
            return


async def _ended(hub: placed.Hub, order: Mapping[str, Any], found: Check | None, kept: HubState, reason: str) -> None:
    """Report the end, again on every pass until the hub no longer lists the order. Without a check of the area it ends
    `error` with `reason`."""
    ident = str(order["id"])
    if found is None:
        result = {**dict.fromkeys(RESULT), "state": "error", "reason": reason, "duration_ms": 0, "counts": None}
        result["check_id"] = None
    else:
        counts = None if found.summary is None else {name: found.summary.get(name) for name in COUNTS}
        result = {name: getattr(found, name) for name in (*RESULT, "check_id")} | {"counts": counts}
    kept.outcomes[ident] = {"id": ident, "state": "ended", "result": result}
    await placed._report(hub, kept.outcomes[ident], None if kept.area is None else kept.area.log)


async def _refuse(hub: placed.Hub, ident: str, kept: HubState) -> None:
    kept.outcomes[ident] = {"id": ident, "state": "refused"}
    await placed._report(hub, kept.outcomes[ident], None if kept.area is None else kept.area.log)


async def carry(hub: placed.Hub, order: Mapping[str, Any], kept: HubState) -> None:
    """One check from its order to its reported end (module docstring)."""
    from agent_runner.ci.central_build import refused_before_start  # noqa: PLC0415 - it imports the area

    area: Area = kept.area
    ident, head = str(order["id"]), order["head"]
    try:
        owner, spec = owner_of(order["owner"]), spec_of(order["check"], class_of(area.workvms))
        head_env(head)
        if not placed.allowed(order["url"]):
            raise LinkRefused("url_refused")
    except (LinkRefused, KeyError, TypeError) as error:  # an order out of form ends, it never waits in silence
        area.log(f"runner.ci hub_check_order_failed placement={ident} error={type(error).__name__}")
        if ident not in kept.dropped:
            await _ended(hub, order, None, kept, "transfer_failed")
        return
    claim = await placed._claim(hub, ident, kept)
    if claim is None:
        area.log(f"runner.ci hub_check_claim_refused placement={ident}")
        return
    await _said(area, order, "queued")
    key = f"{head['repo']}#{head['number']}@{head['sha']}/{spec.name}"
    found = area.placed_check(owner, key, spec, str(order["url"]), head)
    kept.checks[ident] = found
    assert found.task is not None  # `placed_check` starts it
    while found.started is None and not found.task.done():
        await asyncio.wait({found.task}, timeout=WATCH_S)
    if found.started is not None:
        await _said(area, order, "running", found)
    await asyncio.gather(found.task, return_exceptions=True)
    if ident not in kept.dropped and refused_before_start(found):
        area.log(f"runner.ci hub_check_refused placement={ident}")
        await _refuse(hub, ident, kept)
        return
    if ident not in kept.dropped:
        await _ended(hub, order, found, kept, "")
    await _said(area, order, "superseded" if found.reason == "superseded" else found.state, found)


async def step(hub: placed.Hub, orders: Sequence[Mapping[str, Any]], kept: HubState) -> None:
    """One pass over the orders: start each new one that has its link, pass a cancel on, report a kept end again, and
    stop a check the hub no longer lists."""
    placed._settled(kept)
    listed = {str(order["id"]): order for order in orders}
    for ident in [ident for ident in {*kept.tasks, *kept.outcomes} if ident not in listed]:
        kept.since.pop(ident, None)
        await placed._drop(kept, ident)
    for ident, order in listed.items():
        if kept.since.get(ident) != order["placed_at"] and ident not in kept.tasks:
            kept.outcomes.pop(ident, None)  # placed here again after this device gave it back
            kept.since[ident] = order["placed_at"]
        cancel, found = order["cancel"], kept.checks.get(ident)
        if cancel is not None and found is not None and found.cancel is None:
            reason = cancel if cancel in CANCEL_REASONS else STOPPED
            await kept.area.cancel({"check_id": found.check_id, "reason": reason})
        if ident in kept.outcomes:
            await placed._report(hub, kept.outcomes[ident], None if kept.area is None else kept.area.log)
        elif ident in kept.tasks:
            continue
        elif order["state"] == "placed":
            if order["url"] is not None:
                kept.tasks[ident] = asyncio.ensure_future(carry(hub, order, kept))
        else:
            await _ended(hub, order, None, kept, placed.RUNNER_RESTARTED)


async def device_step(run: Any) -> None:
    """The reconcile step. A desired state without the field counts as an empty list, so a check the hub no longer lists
    is stopped; without a desired state the pass changes nothing."""
    context, desired = run.context, run.desired
    if desired is None:
        return
    orders, known = desired.get(FIELD) or [], _state.get(id(context))
    if not orders and (known is None or not (known.tasks or known.outcomes)):
        return
    from agent_runner.ci.tasks import emitter  # noqa: PLC0415 - the task imports the session service
    from agent_runner.credentials import cache  # noqa: PLC0415 - the credentials area imports the service
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points
    from agent_runner.workvm.service import workvms_for  # noqa: PLC0415

    kept, client = state_of(context), cache._sync(context).client
    if kept.area is None:
        workvms, service = workvms_for(context), service_for(context)
        if workvms is None or service is None:
            for order in orders:
                if order["state"] == "placed":
                    await placed._report(client, {"id": str(order["id"]), "state": "refused"})
            return
        env = service.env
        log = lambda text: placed._line(context, text)  # noqa: E731
        kept.area = Area(workvms, placed._no_audit, log, env=env, emit=emitter(env))
    await step(client, [dict(order) for order in orders], kept)

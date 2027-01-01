"""The checks of the hub's own queue on this device (ADR-1316 P11b; the hub's side: `agent_hub.cicontrol`).

The hub's CI controller names them in the field `ci_checks` of the desired state: the check with its command from the
base branch, the head it runs on, the session that bears it and GitHub's short-lived link of the head's code. The device
decides nothing. It claims the check (`placed._claim`: no VM before the hub agreed), runs it in a fresh CI VM that
downloads the code from the link itself, and reports the end with the plain facts of the result. The page of the head
gets its states and the masked failure tail as events `ci.check` of the session, through the device's outbox, as for a
check a CI controller on a device ordered.

An order also names the merge base of the head with its base branch (`base`: the commit and its link). The VM unpacks it
beside the head, and the command finds it by `AGENT_CI_BASE_DIR` and `AGENT_CI_BASE_SHA` (`area.Base`). A hub before this
field sends none, and the command runs without these two.

An order whose link the hub has not fetched yet waits. A device without work VMs, or whose VM was refused before it
existed, gives the check back (`refused`) and the hub takes another device.

A restart of the runner hands a check whose job began over to the next one, as for the other checks (ADR-1929,
`ci.keep`): the stopping runner reports nothing of it, and the next one's first pass takes it up (`Area.take_up`) and
reports its end. A `running` order this runner knows nothing
of ends `runner_restarted`: it may have run, and only the hub orders it again."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner.ci import keep, placed
from agent_runner.ci.area import (
    CANCEL_REASONS,
    FINAL,
    SHA,
    STOPPED,
    Area,
    Base,
    Check,
    class_of,
    head_env,
    owner_of,
    spec_of,
)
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


def base_of(value: object) -> Base | None:
    """The merge base an order names, None from a hub that names none; one out of form refuses the order."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise LinkRefused("request_invalid")
    sha, url = value.get("sha"), value.get("url")
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        raise LinkRefused("request_invalid")
    if not isinstance(url, str) or not placed.allowed(url):
        raise LinkRefused("url_refused")
    return Base(sha, url)


async def carry(hub: placed.Hub, order: Mapping[str, Any], kept: HubState) -> None:
    """One check from its order to its reported end (module docstring)."""
    area: Area = kept.area
    ident, head = str(order["id"]), order["head"]
    try:
        owner, spec = owner_of(order["owner"]), spec_of(order["check"], class_of(area.workvms))
        head_env(head)
        if not placed.allowed(order["url"]):
            raise LinkRefused("url_refused")
        base = base_of(order.get("base"))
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
    found = area.placed_check(owner, key, spec, str(order["url"]), head, order=keep.QUEUED + ident, base=base)
    kept.checks[ident] = found
    assert found.task is not None  # `placed_check` starts it
    while found.started is None and not found.task.done():
        await asyncio.wait({found.task}, timeout=WATCH_S)
    if found.started is not None:
        await _said(area, order, "running", found)
    await _attend(hub, ident, order, found, kept)


async def _attend(hub: placed.Hub, ident: str, order: Mapping[str, Any] | None, found: Check, kept: HubState) -> None:
    """Wait for the end of a check of the area and report it: one just started (`carry`), or one the runner before this
    one began (`step`; without an order when the hub no longer lists it)."""
    from agent_runner.ci.central_build import refused_before_start  # noqa: PLC0415 - it imports the area

    area: Area = kept.area
    if found.task is not None:
        await asyncio.gather(found.task, return_exceptions=True)
    if order is None or ident in kept.dropped:  # stopped in the area: nothing to report (`step`)
        await area.forget(found)
    elif found.state not in FINAL:  # this runner stops and leaves the check to the next one, which reports its end
        area.log(f"runner.ci hub_check_left placement={ident}")
        kept.left.add(ident)
        return
    else:
        kept.done[ident] = found
        if refused_before_start(found):
            area.log(f"runner.ci hub_check_refused placement={ident}")
            await _refuse(hub, ident, kept)
            return
        await _ended(hub, order, found, kept, "")
    if order is not None:
        await _said(area, order, "superseded" if found.reason == "superseded" else found.state, found)


async def _resume(hub: placed.Hub, listed: Mapping[str, Mapping[str, Any]], kept: HubState) -> None:
    """Go on with the checks taken up after a restart. One the hub no longer lists as `running` here is stopped and
    forgotten; when it was placed here anew, a later pass starts that placement."""
    for ident in list(kept.resumed):
        found, order = kept.resumed.pop(ident), listed.get(ident)
        if order is not None and order["state"] == "running":
            kept.since[ident] = order["placed_at"]
        else:
            order = None
            kept.dropped.add(ident)
            await kept.area.cancel({"check_id": found.check_id, "reason": STOPPED})
        kept.checks[ident] = found
        kept.tasks[ident] = asyncio.ensure_future(_attend(hub, ident, order, found, kept))


async def step(hub: placed.Hub, orders: Sequence[Mapping[str, Any]], kept: HubState) -> None:
    """One pass over the orders: start each new one that has its link, pass a cancel on, report a kept end again, and
    stop a check the hub no longer lists."""
    placed._settled(kept)
    listed = {str(order["id"]): order for order in orders}
    await _resume(hub, listed, kept)
    for ident in [ident for ident in {*kept.tasks, *kept.outcomes} if ident not in listed]:
        kept.since.pop(ident, None)
        await placed._drop(kept, ident)
    for ident, order in listed.items():
        if kept.since.get(ident) != order["placed_at"] and ident not in kept.tasks:
            kept.outcomes.pop(ident, None)  # placed here again after this device gave it back
            kept.since[ident] = order["placed_at"]
            before = kept.done.pop(ident, None)
            if before is not None:
                await kept.area.forget(before)
        cancel, found = order["cancel"], kept.checks.get(ident)
        if cancel is not None and found is not None and found.cancel is None:
            reason = cancel if cancel in CANCEL_REASONS else STOPPED
            await kept.area.cancel({"check_id": found.check_id, "reason": reason})
        if ident in kept.outcomes:
            await placed._report(hub, kept.outcomes[ident], None if kept.area is None else kept.area.log)
        elif ident in kept.tasks or ident in kept.left:
            continue
        elif order["state"] == "placed":
            if order["url"] is not None:
                kept.tasks[ident] = asyncio.ensure_future(carry(hub, order, kept))
        else:
            await _ended(hub, order, None, kept, placed.RUNNER_RESTARTED)


async def device_step(run: Any) -> None:
    """The reconcile step. A desired state without the field counts as an empty list, so a check the hub no longer lists
    is stopped; without a desired state the pass changes nothing. The first pass with work VMs makes the area and takes
    up the checks of the runner before this one, whether the hub lists any or not."""
    context, desired = run.context, run.desired
    if desired is None:
        return
    orders, kept = desired.get(FIELD) or [], state_of(context)
    if not orders and kept.area is not None and not (kept.tasks or kept.outcomes or kept.resumed):
        return
    from agent_runner.ci.tasks import emitter  # noqa: PLC0415 - the task imports the session service
    from agent_runner.credentials import cache  # noqa: PLC0415 - the credentials area imports the service
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points
    from agent_runner.workvm.service import kept_files, workvms_for  # noqa: PLC0415

    if kept.area is None:
        workvms, service = workvms_for(context), service_for(context)
        if workvms is None or service is None:
            for order in orders:
                if order["state"] == "placed":
                    await placed._report(cache._sync(context).client, {"id": str(order["id"]), "state": "refused"})
            return
        env, files = service.env, kept_files(context, workvms)
        log = lambda text: placed._line(context, text)  # noqa: E731
        area = Area(workvms, placed._no_audit, log, env=env, emit=emitter(env), keep=files)
        taken = await area.take_up(queued=True)
        kept.resumed = {str(found.order).removeprefix(keep.QUEUED): found for found in taken}
        kept.area = area
    await step(cache._sync(context).client, [dict(order) for order in orders], kept)

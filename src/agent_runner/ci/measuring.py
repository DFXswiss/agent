"""The VMs of the measuring runs this device hosts (ADR-2852; the hub's side: `agent_hub.measuring`).

The device decides nothing about them (rule E-76): the hub names in the desired state the jobs placed on it
(`measuring`), and for each (`device_step`, reconcile step 78) the device

1. asks the hub to start it with a claim it made for this one start (`_start`), and does nothing without an order: a
   runner that restarted asks with another claim, and the hub then counts the VM it had as lost;
2. runs the order in a fresh CI VM of the task the order names (`agent_runner.ci.area.Area.measure`): the VM downloads
   the commit from GitHub's archive host itself, and the platform's program (`measuring_program`) renews the rows with
   the repository's own commands. The VM gets no credential;
3. reports the end with the rows the program wrote: `done`, `lost` when the platform failed the VM, or `refused` when
   the device refused the VM before it existed (`central_build.refused_before_start`), so nothing ran. An end is
   reported again on every pass until the hub lists the job no more.

A job the hub lists no more, or with another placement, is cancelled and its VM deleted. The rows are what the
repository's scripts printed: content, which the device passes on and never reads.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.ci import central_build
from agent_runner.ci.area import Area, Check, owner_of
from agent_runner.ci.placed import Hub, allowed
from agent_runner.credentials import cache
from agent_runner.crypto.ids import uuid7
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.workvm.service import workvms_for

FEATURE = "ci.measuring"
JOBS = "/v1/device/measuring-jobs"
RETRY_S = 5.0
"""How long the device waits before it asks again for a start whose answer was lost, with the same claim."""
MAX_ROWS = 200
Key = tuple[str, int]
"""A job and its placement."""


@dataclass
class State:
    """What this device keeps of its jobs, by job and placement."""

    tasks: dict[Key, asyncio.Task[None]] = field(default_factory=dict)
    ends: dict[Key, dict[str, Any]] = field(default_factory=dict)
    """The report of an end, sent again until the hub lists the job no more."""


_state: dict[int, State] = {}


def state_of(context: Any) -> State:
    return _state.setdefault(id(context), State())


async def _start(hub: Hub, key: Key) -> dict[str, Any] | None:
    """The order of the job, None when nothing may start. A lost answer is asked again with the same claim, which the
    hub answers with the same order."""
    body = {"placement": key[1], "claim": uuid7()}
    while True:
        try:
            order = (await hub.request("POST", f"{JOBS}/{key[0]}/start", body)).get("order")
        except HubRefusal as refused:
            if refused.status < 500:
                return None
        except HubTransportError:
            pass
        else:
            return dict(order) if isinstance(order, dict) else None
        await asyncio.sleep(RETRY_S)


async def _end(hub: Hub, key: Key, body: Mapping[str, Any]) -> None:
    try:
        await hub.request("POST", f"{JOBS}/{key[0]}/end", dict(body))
    except (HubRefusal, HubTransportError):
        return  # sent again on the next pass


def end_of(found: Check) -> dict[str, Any]:
    """The end of a job from the area's record of its VM and the file the program left in it. A program that was ended
    before it wrote the file, and a file that is none, lost the VM: the repository's rows have no result then."""
    if central_build.refused_before_start(found):
        return {"outcome": "refused", "reason": found.reason}
    try:
        report = json.loads(found.report or b"")
        rows = [{name: row[name] for name in ("list", "entry", "line", "verdict")} for row in report["rows"]]
        outcome, reason = report["outcome"], report["reason"]
    except (ValueError, KeyError, TypeError):
        return {"outcome": "lost", "reason": found.reason or "no_report"}
    if outcome not in ("done", "lost") or len(rows) > MAX_ROWS:
        return {"outcome": "lost", "reason": "report_invalid"}
    return {"outcome": outcome, "reason": reason, "rows": rows}


async def carry(area: Area, hub: Hub, key: Key, kept: State, record: Any) -> None:
    """One job on this device, from its start to its reported end."""
    order = await _start(hub, key)
    if order is None:
        return
    if not allowed(order["url"]):
        end: dict[str, Any] = {"outcome": "lost", "reason": "url_refused"}
    else:
        work = {name: order[name] for name in ("kind", "timeout_seconds", "rows", "results")}
        await record(key, order, None)
        found = await area.measure(
            owner_of({name: order[name] for name in ("org_id", "wg_id", "task_id", "session_id")}),
            str(order["url"]),
            cpus=int(order["cpus"]),
            timeout_seconds=int(order["timeout_seconds"]),
            order=json.dumps(work).encode(),
        )
        end = end_of(found)
        await record(key, order, found)
    kept.ends[key] = {"placement": key[1], **end}
    await _end(hub, key, kept.ends[key])


async def step(area: Area, hub: Hub, jobs: list[Key], kept: State, record: Any) -> None:
    """One pass over the jobs the hub lists (module docstring)."""
    for key in [key for key, task in kept.tasks.items() if task.done()]:
        task = kept.tasks.pop(key)
        if not task.cancelled() and task.exception() is not None and key not in kept.ends:
            kept.ends[key] = {"placement": key[1], "outcome": "lost", "reason": "device_failed"}
    gone = [task for key, task in kept.tasks.items() if key not in jobs]
    for task in gone:
        task.cancel()  # its VM goes with it (`Area.measure`)
    await asyncio.gather(*gone, return_exceptions=True)
    kept.tasks = {key: task for key, task in kept.tasks.items() if key in jobs}
    kept.ends = {key: end for key, end in kept.ends.items() if key in jobs}
    for key in jobs:
        if key in kept.ends:
            await _end(hub, key, kept.ends[key])
        elif key not in kept.tasks:
            kept.tasks[key] = asyncio.ensure_future(carry(area, hub, key, kept, record))


async def device_step(run: Run) -> None:
    context, desired = run.context, run.desired
    if desired is None:
        return
    listed = desired.get("measuring")
    jobs = [(str(job["job_id"]), int(job["placement"])) for job in listed] if isinstance(listed, list) else []
    kept = state_of(context)
    workvms = workvms_for(context)
    if workvms is None or not (jobs or kept.tasks or kept.ends):
        return
    area = Area(workvms, central_build._no_audit, lambda text: central_build._line(context, text))

    async def record(key: Key, order: Mapping[str, Any], found: Check | None) -> None:
        await central_build.audit(context, job_item(key, order, found))

    await step(area, cache._sync(context).client, jobs, kept, record)


def job_item(key: Key, order: Mapping[str, Any], found: Check | None) -> dict[str, Any]:
    """The `ci.job` audit item of a job, as of a central build: `accepted` before its VM, `ended` after it."""
    named = {**order, "build_id": key[0], "placement": key[1]}
    built = None
    if found is not None:
        outcome = "built" if found.report is not None else "failed"
        built = central_build.Built(outcome, reason=found.reason, workvm_id=found.workvm_id)
    item = central_build.job_item(
        named,
        stage="accepted" if found is None else "ended",
        built=built,
        duration_ms=None if found is None else found.duration_ms,
    )
    item["detail"]["event"] = "measuring"
    return item

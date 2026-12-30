"""The VMs of the measuring runs this device hosts (ADR-2852; the hub's side: `agent_hub.measuring`).

The device decides nothing about them (rule E-76): the hub names in the desired state the jobs placed on it
(`measuring`), and for each (`device_step`, reconcile step 78) the device

1. asks the hub to start it with a claim it made for this one start (`_start`), and does nothing without an order: a
   runner that restarted asks with another claim, and the hub then counts the VM it had as lost;
2. runs the order in a fresh CI VM of the task the order names (`agent_runner.ci.area.Area.measure`). Once
   the VM is there, the device repeats the start with `sources` until the hub gives it GitHub's short-lived links
   (`_sources`): the VM downloads the commit, and the repositories it needs beside it, from GitHub's archive host
   itself. Then the platform's program (`measuring_program`) renews the rows with the repository's own commands. The VM
   gets no credential;
3. reports the end with the rows the program wrote: `done`, `lost` when the platform failed the VM, or `refused` when
   the device refused the VM before it existed (`central_build.refused_before_start`) or has no work VMs at all
   (`NO_WORK_VMS`), so nothing ran. An end is reported again on every pass until the hub lists the job no more.

A job the hub lists no more, or with another placement, is cancelled and its VM deleted. The rows are what the
repository's scripts printed: content, which the device passes on and never reads.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.ci import central_build
from agent_runner.ci.area import Area, Check, Source, owner_of
from agent_runner.ci.central_build import Built
from agent_runner.ci.placed import Hub, allowed
from agent_runner.credentials import cache
from agent_runner.crypto.ids import uuid7
from agent_runner.github import merge_lists
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.workvm.service import workvms_for

FEATURE = "ci.measuring"
JOBS = "/v1/device/measuring-jobs"
RETRY_S = 5.0
"""How long the device waits before it asks again for a start whose answer was lost, with the same claim, and for the
links the hub has not fetched yet."""
FOLDER = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}")
"""The directory of a repository beside the measured one."""
MAX_ROWS = 200
LISTS = {"test-results", "response-times"}
REASON = re.compile(r"[a-z][a-z0-9_]{0,63}")
"""The form of a reason the hub takes (`POST /v1/device/measuring-jobs/{id}/end`)."""
NO_WORK_VMS = "no_work_vms"
Key = tuple[str, int]
"""A job and its placement."""
Record = Callable[[Mapping[str, Any]], Awaitable[None]]
"""Writes an audit item."""


@dataclass
class State:
    """What this device keeps of its jobs, by job and placement."""

    tasks: dict[Key, asyncio.Task[None]] = field(default_factory=dict)
    ends: dict[Key, dict[str, Any]] = field(default_factory=dict)
    """The report of an end, sent again until the hub lists the job no more."""


_state: dict[int, State] = {}


def state_of(context: Any) -> State:
    return _state.setdefault(id(context), State())


async def _asked(hub: Hub, key: Key, body: Mapping[str, Any]) -> Mapping[str, Any]:
    """The hub's answer to a start, empty when it refuses it; a lost answer is asked again."""
    while True:
        try:
            return await hub.request("POST", f"{JOBS}/{key[0]}/start", dict(body))
        except HubRefusal as refused:
            if refused.status < 500:
                return {}
        except HubTransportError:
            pass
        await asyncio.sleep(RETRY_S)


async def _start(hub: Hub, key: Key, claim: str) -> dict[str, Any] | None:
    """The order of the job, None when nothing may start. The hub answers the same claim with the same order."""
    order = (await _asked(hub, key, {"placement": key[1], "claim": claim})).get("order")
    return dict(order) if isinstance(order, dict) else None


def _source(link: Mapping[str, Any]) -> Source:
    folder, url = link["folder"], link["url"]
    if not allowed(url) or (folder is not None and FOLDER.fullmatch(folder) is None):
        raise ValueError
    return folder, url


async def _sources(hub: Hub, key: Key, claim: str) -> list[Source] | None:
    """What the VM of the start downloads, once the hub has the links; None when it gives none, or one that is no
    archive of GitHub."""
    while True:
        answer: Any = (await _asked(hub, key, {"placement": key[1], "claim": claim, "sources": True})).get("sources")
        try:
            if answer["state"] == "ready":
                return [_source(link) for link in answer["links"]]
            if answer["state"] != "waiting":
                return None
        except (KeyError, TypeError, ValueError):
            return None
        await asyncio.sleep(RETRY_S)


async def _end(hub: Hub, key: Key, body: Mapping[str, Any]) -> None:
    try:
        await hub.request("POST", f"{JOBS}/{key[0]}/end", dict(body))
    except (HubRefusal, HubTransportError):
        return  # sent again on the next pass


def _texts(found: Mapping[str, Any], *names: str) -> dict[str, Any]:
    """These fields of a report, each a text; anything else would make the hub refuse the whole report for ever."""
    if not all(isinstance(found[name], str) for name in names):
        raise TypeError
    return {name: found[name] for name in names}


def _number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise TypeError
    return float(value)


def end_of(found: Check) -> dict[str, Any]:
    """The end of a job from the area's record of its VM and the file the program left in it. A program that was ended
    before it wrote the file, and a file that is none, lost the VM: the repository's rows have no result then."""
    if central_build.refused_before_start(found):
        return {"outcome": "refused", "reason": found.reason}
    try:
        report = json.loads(found.report or b"")
        rows = [
            {**_texts(row, "list", "entry", "line", "verdict"), "milliseconds": _number(row.get("milliseconds"))}
            for row in report["rows"]
        ]
        changes = [_texts(one, "list", "entry", "was", "becomes") for one in report.get("changes", ())]
        outcome, reason = report["outcome"], report["reason"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"outcome": "lost", "reason": found.reason or "no_report"}
    named = reason is None or (isinstance(reason, str) and REASON.fullmatch(reason))
    known = {one["list"] for one in (*rows, *changes)} <= LISTS
    if outcome not in ("done", "lost") or not named or not known or max(len(rows), len(changes)) > MAX_ROWS:
        return {"outcome": "lost", "reason": "report_invalid"}
    return {"outcome": outcome, "reason": reason, "rows": rows, "changes": changes}


async def carry(area: Area, hub: Hub, key: Key, kept: State, record: Record) -> None:
    """One job on this device, from its start to its reported end. The report is kept before anything else can fail, so
    it reaches the hub; a job the hub took back ends its row `withdrawn` before the cancel goes on."""
    claim = uuid7()
    order = await _start(hub, key, claim)
    if order is None:
        return
    work = {name: order[name] for name in ("kind", "timeout_seconds", "head", "rows", "results")}
    work["maximum_ms"] = float(merge_lists.UNSAID_MS)  # of a row that names none
    await record(job_item(key, order))
    begun = time.monotonic()
    try:
        found = await area.measure(
            owner_of({name: order[name] for name in ("org_id", "wg_id", "task_id", "session_id")}),
            lambda: _sources(hub, key, claim),
            cpus=int(order["cpus"]),
            timeout_seconds=int(order["timeout_seconds"]),
            order=json.dumps(work).encode(),
        )
    except asyncio.CancelledError:
        withdrawn = Built("failed", reason=central_build.WITHDRAWN)
        await record(job_item(key, order, withdrawn, int((time.monotonic() - begun) * 1000)))
        raise
    kept.ends[key] = {"placement": key[1], **end_of(found)}
    await _end(hub, key, kept.ends[key])
    outcome = "built" if found.report is not None else "failed"
    built = Built(outcome, reason=found.reason, workvm_id=found.workvm_id)
    await record(job_item(key, order, built, found.duration_ms))


async def step(area: Area, hub: Hub, jobs: list[Key], kept: State, record: Record) -> None:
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
    if not (jobs or kept.tasks or kept.ends):
        return
    workvms, client = workvms_for(context), cache._sync(context).client
    if workvms is None:  # every device announces the feature: refused at once, so the hub takes the next one
        for key in jobs:
            await _end(client, key, {"placement": key[1], "outcome": "refused", "reason": NO_WORK_VMS})
        return
    area = Area(workvms, central_build._no_audit, lambda text: central_build._line(context, text))

    async def record(item: Mapping[str, Any]) -> None:
        await central_build.audit(context, item)

    await step(area, client, jobs, kept, record)


def job_item(
    key: Key, order: Mapping[str, Any], built: Built | None = None, duration_ms: int | None = None
) -> dict[str, Any]:
    """The `ci.job` audit item of a job, as of a central build: `accepted` before its VM, `ended` after it."""
    named = {**order, "build_id": key[0], "placement": key[1]}
    stage = "accepted" if built is None else "ended"
    item = central_build.job_item(named, stage=stage, built=built, duration_ms=duration_ms)
    item["detail"]["event"] = "measuring"
    return item

"""The runner device's job of a central image build (ADR-538 section 4c point 3; the hub's order: `central_builds` of
the desired state, `agent_hub.centralbuilds.store.device_orders`).

The device decides nothing about a build (rule E-76): what, when and where come from the hub. For each order of the
newest desired state (`device_step`, reconcile step 75):

- **building**: once per build and placement the device reports `started` (`POST /v1/device/central-builds/reports`),
  writes the `ci.job` audit row `accepted` of the rule's fixed task (basis `repository_task`, so the hub bills the VM to
  that task's organization as every CI job), takes the head archive from the executor the hub named over its archive
  channel (`seams.fetch_head`, kind `ci_head`), and runs the platform's fixed build command
  (`agent_runner.ci.build.command`) in a fresh CI VM of scope `ci` with the order's cores, time limit and size limit
  (`seams.run_build`) - no credential enters the VM. It reports `built` with the size and SHA-256 of the image archive,
  or `failed` with `exit`, `timeout` or `oversized`, and writes the `ci.job` row `ended`. A build runs in a task of its
  own, so the pass never waits for it.
- **upload**: once per build and placement the device sends the image archive to the executor over its archive
  channel (`seams.upload_image`, kind `ci_image`); the executor confirms the complete upload to the hub.

The order names the task, the cores and the limits, never the repository, branch, image or tag. The archive channel and
the CI area's build without a repository come with #1384 (`agent_runner.central.buildseams`); until then the device
announces no `ci.central_build`, so the hub places no build on it.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner.central import buildseams
from agent_runner.credentials import cache
from agent_runner.orgs.db import session as store_session
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

FEATURE = "ci.central_build"
REPORTS = "/v1/device/central-builds/reports"
SPOOL = "central-builds"


@dataclass(frozen=True)
class Built:
    """The end of a build in its VM: `built` with the archive, or `failed` with its reason."""

    outcome: str
    path: Path | None = None
    size: int | None = None
    sha256: str | None = None
    reason: str | None = None
    workvm_id: str | None = None


def target(order: Mapping[str, Any]) -> str:
    """The opaque `ci.job` target of a build and its placement (`ci:<24 hex>:<8 hex>`, spec 16 section 18.1)."""
    return f"ci:{hashlib.sha256(str(order['build_id']).encode()).hexdigest()[:24]}:{int(order['placement']):08x}"


def job_item(order: Mapping[str, Any], *, stage: str, built: Built | None, duration_ms: int | None) -> dict[str, Any]:
    """The `ci.job` audit item of a build (module docstring)."""
    result = None if built is None else ("ok" if built.outcome == "built" else "failed")
    return {
        "action": "ci.job",
        "result": "ok" if result is None else result,
        "task_id": str(order["task_id"]),
        "target_kind": "ci_job",
        "target_id": target(order),
        "detail": {
            "stage": stage,
            "event": "central_build",
            "basis": "repository_task",
            "reason": None if built is None else built.reason,
            "result": result,
            "cpus": int(order["cpus"]),
            "duration_ms": duration_ms,
            "workvm_id": None if built is None else built.workvm_id,
        },
    }


async def audit(context: Any, item: Mapping[str, Any]) -> None:
    """Queue a `ci.job` row in the device's outbox."""
    sync = runtime(context)
    if sync is None:
        return
    async with store_session(context.pool) as conn, conn.transaction():
        await sync.enqueue(conn, "audit", dict(item))
    sync.pusher.notify()


async def report(context: Any, body: Mapping[str, Any]) -> bool:
    """One report of the build to the hub; False when the hub was not reached (the hub decides by its presence rule
    whether the build is lost)."""
    try:
        await cache._sync(context).client.request("POST", REPORTS, dict(body))
    except (HubRefusal, HubTransportError):
        return False
    return True


@dataclass
class State:
    """The builds and uploads this device began, by build and placement, and their tasks."""

    started: set[tuple[str, int]] = field(default_factory=set)
    uploaded: set[tuple[str, int]] = field(default_factory=set)
    tasks: dict[tuple[str, int], asyncio.Task[None]] = field(default_factory=dict)


_state: dict[int, State] = {}


def state_of(context: Any) -> State:
    return _state.setdefault(id(context), State())


async def carry(context: Any, order: Mapping[str, Any], spool: Path, clock: Any = time.monotonic) -> None:
    """One build on this device (module docstring, **building**)."""
    build_id = str(order["build_id"])
    await report(context, {"build_id": build_id, "outcome": "started"})
    await audit(context, job_item(order, stage="accepted", built=None, duration_ms=None))
    begun = clock()
    head = spool / f"{build_id}.head"
    await buildseams.fetch_head(context, order, head)
    built = await buildseams.run_build(context, order, head)
    head.unlink(missing_ok=True)
    if built.outcome == "built":
        body = {"build_id": build_id, "outcome": "built", "size": built.size, "sha256": built.sha256}
    else:
        body = {"build_id": build_id, "outcome": "failed", "reason": built.reason}
    await report(context, body)
    took = int((clock() - begun) * 1000)
    await audit(context, job_item(order, stage="ended", built=built, duration_ms=took))


async def device_step(run: Run) -> None:
    """The pass (module docstring)."""
    context, desired = run.context, run.desired
    if desired is None:
        return
    orders = list(desired.get("central_builds") or [])
    kept = state_of(context)
    spool = Path(context.config.home) / SPOOL
    spool.mkdir(mode=0o700, exist_ok=True)
    for order in orders:
        key = (str(order["build_id"]), int(order["placement"]))
        if order["state"] == "building" and key not in kept.started:
            kept.started.add(key)
            kept.tasks[key] = asyncio.ensure_future(carry(context, order, spool))
        elif order["state"] == "upload" and key not in kept.uploaded:
            kept.uploaded.add(key)
            await buildseams.upload_image(context, order, spool / f"{key[0]}.image")

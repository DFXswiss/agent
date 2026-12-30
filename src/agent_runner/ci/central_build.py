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
  or `failed` with `exit`, `timeout` or `oversized`, or `refused` with its placement when the device provably refused
  the VM before it existed (`refused_before_start`: the work VMs' own cause of a refused placed VM, no VM, no job; only
  to a hub whose order names `replace_refused`, ADR-1774 section 1.4), or `error` when the head's download or the VM
  failed otherwise, and writes the `ci.job` row `ended`. A build runs in a task of its own, so the pass never waits for
  it; its outcome is kept and reported again every pass until the hub's state of the placement moved past `building`.
- **upload**: the device sends the image archive to the executor over its archive channel (`seams.upload_image`, kind
  `ci_image`) in a task of its own; a placement counts as uploaded only once that succeeded, and a failed upload is
  sent again by the next pass. The executor confirms the complete upload to the hub.
- **no longer ordered** (`_forget`): a placement the newest desired state no longer names is cancelled - its build's VM
  is deleted, its upload stops -, a cancelled build writes its `ci.job` row `ended` with the result `failed`, the
  reason `withdrawn`, its duration and the VM it had, and its kept outcome is forgotten; every head or image archive
  in the spool of a build that no ordered placement names and no running task holds is removed, also one left by a
  daemon before a restart. The files are read and removed in the file pool (`agent_runner.bulkio`), off the loop.

The device's spool is `<home>/central-device-builds` (`SPOOL`), never the central executor's `<home>/central-builds`
(`agent_runner.central.buildrun`): the pass runs on every device, also on an executor that is ordered no build, and
its sweep touches only its own directory.

The order names the task with its organization, workgroup and main session, the cores and the limits, never the
repository, branch, image or tag. The build itself is the CI area's build without a repository (`build`,
`agent_runner.ci.area.Area.build_head`): its VM belongs to that task and is billed to that session, the organization's
credit is checked when the VM is asked for and ends the build when it is used up, and the VM gets no credential.
The seams are wired (`agent_runner.central.buildseams`): the build, and the archive channel's reads and writes
(`fetch_head`, `upload_image`) over the executor's archive channel. A device with a CI area announces
`ci.central_build` (`agent_runner.sync.ws`); the hub places a build on it only while a central executor serves the
builds and reported its archive channel.

**A refused VM** (ADR-1774 section 1.4): `refused` says that nothing ran on this device - no VM, no command - so the
hub may give just that VM to another eligible device without repeating a started command. The device reports it only
for the one refusal it can prove and only with the placement it was ordered, so a late or repeated copy never moves a
later placement. A refusal for the organization's credit, rights or size, a failed download of the head, a lost VM, a
failed transfer or start of the command and every end after the VM existed stay `error` or their own reason and end
the build: no other device would admit it either, or something may have run.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner import bulkio
from agent_runner.central import buildseams
from agent_runner.ci.area import IMAGE_TOO_LARGE, Area, Owner
from agent_runner.credentials import cache
from agent_runner.orgs.db import session as store_session
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime
from agent_runner.workvm.manager import PLACED_REFUSED
from agent_runner.workvm.service import workvms_for

FEATURE = "ci.central_build"
EXTERNAL = "external"
"""The `kind` of an order of an external image rule: the device runs that rule's fixed command
(`build.external_command`; the hub decides it, rule E-76); every other order runs the root `Dockerfile`'s."""
ERROR = "error"
"""The reason of a build that failed outside its own command: the head's download or the VM (module docstring)."""
REFUSED = "refused"
"""The reason of a build whose VM this device provably refused before it existed (`refused_before_start`): the hub
places just that VM on another eligible device (ADR-1774 section 1.4); reported only to a hub whose order offers it
(`REPLACES`), else `error` as before."""
REPLACES = "replace_refused"
"""The field of an order by which the hub says it takes `refused` with the placement (`agent_hub.centralbuilds.store
.device_orders`): an older hub sends none and would refuse the reason, so the device reports `error` to it."""
OVERSIZED = "oversized"
"""The reason of a build whose image archive is larger than the order's `max_bytes`."""
WITHDRAWN = "withdrawn"
"""The `ci.job` reason of a build the hub no longer orders on this device, cancelled by `_forget` (no report: the hub
already moved the placement on)."""
REPORTS = "/v1/device/central-builds/reports"
SPOOL = "central-device-builds"
"""The device's spool below its home, a directory of its own: the central executor keeps its fetched heads and
received images as `<build_id>.head` and `<build_id>.image` in `central-builds` (`agent_runner.central.buildrun.SPOOL`),
and this job runs on the executor too, where its sweep must never reach them."""
ARCHIVES = frozenset({".head", ".image"})
"""The suffixes of a build's files in the spool: its head archive and its image archive (`_forget`)."""


@dataclass(frozen=True)
class Built:
    """The end of a build in its VM: `built` with the archive, or `failed` with its reason."""

    outcome: str
    path: Path | None = None
    size: int | None = None
    sha256: str | None = None
    reason: str | None = None
    workvm_id: str | None = None


class Withdrawn(asyncio.CancelledError):
    """The cancel of a build in its VM (`build`), with the VM the build had, for the `ci.job` row of `carry`."""

    def __init__(self, workvm_id: str | None) -> None:
        super().__init__()
        self.workvm_id = workvm_id


REASONS = {"failed": "exit", "timed_out": "timeout"}
"""The report's reason of a build that ended in its VM without its archive, by the check's state; an archive above the
order's `max_bytes` is `oversized` (`IMAGE_TOO_LARGE`), a VM the device provably refused before it existed `refused`
(`refused_before_start`), every other end `error` - also a VM refused for the organization's credit, which no other
device could admit either, and the credit's cancel. The `ci.job` row of a build `_forget` cancelled ends with
`withdrawn` (`WITHDRAWN`), never reported."""


def refused_before_start(found: Any) -> bool:
    """The device refused the build's VM before it existed (ADR-1774 section 1.4): the check ended `error` with the work
    VMs' own cause of a refused placed VM (`manager.PLACED_REFUSED`, the device's one physical check found no room),
    without a VM and without a job. Never inferred from another `error`: a refusal for credit, rights or size, a lost
    VM, a failed transfer or start of the command and every state after the VM existed stay `error`."""
    return (
        found.state == "error"
        and found.reason == PLACED_REFUSED
        and found.workvm_id is None
        and found.job_id is None
        and found.started is None
    )


def owner_of(order: Mapping[str, Any]) -> Owner:
    """The owner of a build's VM: the rule's fixed task with its organization, workgroup and main session as the hub's
    order names them (ADR-538 section 4c point 3)."""
    return Owner(str(order["org_id"]), str(order["wg_id"]), str(order["task_id"]), str(order["session_id"]))


async def build(context: Any, order: Mapping[str, Any], head: Path) -> Built:
    """The build of an order from its head archive `head` (`seams.run_build`): the CI area's build without a repository
    (`agent_runner.ci.area.Area.build_head`) in a fresh CI VM of scope `ci` with the order's cores, time limit and size
    limit; the image archive at `<spool>/<build_id>.image`, where the upload takes it. `refused` on a device without work
    VMs, so the hub places the VM on the next one."""
    workvms = workvms_for(context)
    if workvms is None:
        return Built("failed", reason=REFUSED)
    area = Area(workvms, _no_audit, lambda text: _line(context, text))
    try:
        found = await area.build_head(
            owner_of(order),
            str(order["head"]),
            cpus=int(order["cpus"]),
            timeout_seconds=int(order["timeout_seconds"]),
            max_bytes=int(order["max_bytes"]),
            head=head,
            image=head.parent / f"{order['build_id']}.image",
            external=order.get("kind") == EXTERNAL,
        )
    except asyncio.CancelledError as cancelled:  # the VM is deleted (`Area.build_head`); `carry` writes its row
        raise Withdrawn(next((check.workvm_id for check in area.checks.values()), None)) from cancelled
    finally:
        await area.close()  # the throwaway area holds no check any more, also after a cancel
    if found.image is not None and found.image_target is not None:
        size, digest = int(found.image["bytes"]), str(found.image["sha256"])
        return Built("built", found.image_target, size, digest, workvm_id=found.workvm_id)
    if refused_before_start(found):  # no VM, no command: the hub may place just this VM elsewhere (`carry`)
        return Built("failed", reason=REFUSED)
    reason = OVERSIZED if found.reason == IMAGE_TOO_LARGE else REASONS.get(found.state, ERROR)
    return Built("failed", reason=reason, workvm_id=found.workvm_id)


async def _no_audit(item: Mapping[str, Any]) -> None:
    """The area's socket operation `audit` is not used by a central build: its `ci.job` rows are written by `carry`."""
    del item


def _line(context: Any, text: str) -> None:
    context.log.write(text + "\n")
    context.log.flush()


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


Key = tuple[str, int]
"""A build and its placement."""


@dataclass
class State:
    """What this device keeps of its builds, by build and placement (module docstring)."""

    tasks: dict[Key, asyncio.Task[None]] = field(default_factory=dict)
    """The running build or upload of a placement."""
    outcomes: dict[Key, dict[str, Any]] = field(default_factory=dict)
    """The report of a build's end, sent again every pass until the hub's state moved past `building`."""
    uploaded: set[Key] = field(default_factory=set)
    """The placements whose image archive reached the executor."""


_state: dict[int, State] = {}


def state_of(context: Any) -> State:
    return _state.setdefault(id(context), State())


async def carry(context: Any, order: Mapping[str, Any], spool: Path, kept: State, clock: Any = time.monotonic) -> None:
    """One build on this device (module docstring, **building**): every failure of the head's download or the build
    ends it `failed` with the reason `error`, and the outcome is kept for the next passes; a cancel (`_forget`) writes
    the row `ended` with the reason `withdrawn` before it goes on."""
    build_id = str(order["build_id"])
    await report(context, {"build_id": build_id, "outcome": "started"})
    await audit(context, job_item(order, stage="accepted", built=None, duration_ms=None))
    begun = clock()
    head = spool / f"{build_id}.head"
    try:
        await buildseams.fetch_head(context, order, head)
        built = await buildseams.run_build(context, order, head)
    except asyncio.CancelledError as cancelled:  # the hub no longer orders it: the row ends, the cancel goes on
        withdrawn = Built("failed", reason=WITHDRAWN, workvm_id=getattr(cancelled, "workvm_id", None))
        took = int((clock() - begun) * 1000)
        await audit(context, job_item(order, stage="ended", built=withdrawn, duration_ms=took))
        raise
    except Exception:  # every failure is reported, never a silent wait (rule E-76); never a refusal (`REFUSED`)
        built = Built("failed", reason=ERROR)
    finally:
        await bulkio.run(head.unlink, missing_ok=True)
    if built.reason == REFUSED and order.get(REPLACES) is not True:  # an older hub: `error`, final as before
        built = Built("failed", reason=ERROR)
    if built.outcome == "built":
        body: dict[str, Any] = {"build_id": build_id, "outcome": "built", "size": built.size, "sha256": built.sha256}
    elif built.reason == REFUSED:  # bound to this placement: a late copy never moves a later one (`loop.on_device`)
        body = {"build_id": build_id, "outcome": "failed", "reason": REFUSED, "placement": int(order["placement"])}
    else:
        body = {"build_id": build_id, "outcome": "failed", "reason": built.reason}
    kept.outcomes[(build_id, int(order["placement"]))] = body
    await report(context, body)
    took = int((clock() - begun) * 1000)
    await audit(context, job_item(order, stage="ended", built=built, duration_ms=took))


async def upload(context: Any, order: Mapping[str, Any], path: Path, kept: State) -> None:
    """The image archive to the executor; once it has it, the placement counts as uploaded and the spool drops it."""
    await buildseams.upload_image(context, order, path)
    await bulkio.run(path.unlink, missing_ok=True)
    kept.uploaded.add((str(order["build_id"]), int(order["placement"])))


def offered(body: Mapping[str, Any], order: Mapping[str, Any]) -> dict[str, Any]:
    """The kept report `body` as the hub of `order` takes it: a `refused` for an order that no longer names
    `replace_refused` (a hub rolled back to a version without the reason, which would refuse it every pass and leave
    the build `building` here) becomes `error`, as `carry` reports it to such a hub (Review 2 at 9119d8a4)."""
    if body.get("reason") == REFUSED and order.get(REPLACES) is not True:
        return {"build_id": body["build_id"], "outcome": "failed", "reason": ERROR}
    return dict(body)


def _settled(kept: State) -> None:
    """Forget every task that ended: a failed upload or build is started again by the next pass."""
    for key, task in list(kept.tasks.items()):
        if task.done():
            del kept.tasks[key]
            if not task.cancelled():
                task.exception()  # retrieved: an upload that failed is sent again


async def _forget(kept: State, spool: Path, ordered: set[Key]) -> None:
    """Drop every placement the hub no longer orders on this device (lost and placed elsewhere, `executor_lost`, an
    ended build): its build or upload is cancelled and awaited (the build's VM goes with it, `Area.build_head`), its
    kept outcome and upload mark are forgotten. Then every head and image archive in the spool (`<build_id>.head`,
    `<build_id>.image`) whose build no ordered placement names and no running task holds is removed - also one a
    daemon before a restart left behind, which this daemon's memory never knew."""
    gone = {key for key in (*kept.tasks, *kept.outcomes, *kept.uploaded) if key not in ordered}
    tasks = [kept.tasks.pop(key) for key in sorted(gone) if key in kept.tasks]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    for key in gone:
        kept.outcomes.pop(key, None)
        kept.uploaded.discard(key)
    held = {build_id for build_id, _placement in (*ordered, *kept.tasks)}
    for path in await bulkio.run(_left_over, spool, held):
        await bulkio.run(path.unlink, missing_ok=True)


def _left_over(spool: Path, held: set[str]) -> list[Path]:
    """The head and image archives in the spool of no held build (`_forget`; in the file pool, off the event loop)."""
    return [path for path in spool.iterdir() if path.suffix in ARCHIVES and path.is_file() and path.stem not in held]


async def device_step(run: Run) -> None:
    """The pass (module docstring)."""
    context, desired = run.context, run.desired
    if desired is None:
        return
    orders = list(desired.get("central_builds") or [])
    kept = state_of(context)
    spool = Path(context.config.home) / SPOOL
    spool.mkdir(mode=0o700, exist_ok=True)
    _settled(kept)
    await _forget(kept, spool, {(str(order["build_id"]), int(order["placement"])) for order in orders})
    for order in orders:
        key = (str(order["build_id"]), int(order["placement"]))
        if order["state"] == "building":
            if key in kept.outcomes:
                kept.outcomes[key] = offered(kept.outcomes[key], order)  # a hub rolled back meanwhile: `error`
                await report(context, kept.outcomes[key])  # again, until the hub's state moved past building
            elif key not in kept.tasks:
                kept.tasks[key] = asyncio.ensure_future(carry(context, order, spool, kept))
        else:  # `upload`, the only other state the hub names a device in
            kept.outcomes.pop(key, None)
            if key not in kept.uploaded and key not in kept.tasks:
                kept.tasks[key] = asyncio.ensure_future(upload(context, order, spool / f"{key[0]}.image", kept))

"""The proof that this device starts work VMs, asked for after an update (runbooks/platform-release.md section 2).

On 2026-12-26 a release left every runner device with a network boundary its runner did not know: the runner was healthy
and connected, and no work VM started. So an update ends green only after the running daemon itself proved both:

1. `agent-runner workvm prove` (`ask`) writes a request into `runner.sync_state` (`REQUEST_KEY`: `<id> <UTC time>`) and
   waits for the answer (`RESULT_KEY`: `<id> <cause>`, `-` for none). The daemon is asked, never the files on the disk:
   it counted its slots at its start, and only it knows whether the boundary is the one it expects.
2. The daemon's task `workvm_proof` (`answer`) looks at the boundary anew (`Deps.boundary_look`, no cached answer),
   clones and starts a work VM of the size every work VM has (`PROOF_CPUS`, so never one of the warm pool) in the scope
   of a login (`WorkVms.obtain_login`: no session, task or organization, no order of the hub) until it answers a helper
   call, looks at the boundary once more beside the running VM and deletes the VM, which must be gone (`_gone`).

A device that is not ready yet - the start reconciliation, a watcher that was just reloaded, no room for the VM - is
looked at again every `RETRY_S` for `SETTLE_S`; then the last cause is the answer (`CAUSES`).

Test runs and CI checks outlive the update and hold their VMs for up to 88 minutes (ADR-3021, ADR-1929). When the
proof's VM was refused for RAM, disk or a slot and still lacks it, but there would be room with what the host measured
for those VMs (`WorkVms.held_by_runs`; never a figure of their guests), and the boundary holds at a last fresh look, the
answer is `OCCUPIED`: no fault of the device, so it stops no rollout; that a new work VM starts is then not proven.
Every other refusal, a busy CPU too, stays `no_room`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import Connection

from agent_runner.crypto.ids import uuid7
from agent_runner.operations.extensions import OperationFailed
from agent_runner.workvm import records
from agent_runner.workvm.manager import NoRoom, WorkVms
from agent_runner.workvm.records import WorkVm

REQUEST_KEY = "workvm_proof_request"
RESULT_KEY = "workvm_proof_result"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
WAIT_S = 900
"""How long the command waits, and how long a request counts: a daemon that finds an older one leaves it alone."""
POLL_S = 2.0
SETTLE_S = 300
RETRY_S = 10.0
GONE_S = 120
"""How long a VM whose deletion failed may stay before there is no proof: the daemon's sweep deletes it again."""
PROOF_CPUS = 1
"""The cores of a work VM (ADR-2054)."""
CAUSES = ("starting", "slots", "image", "volume", "boundary", "no_room", "start", "delete", "silent")
"""Why there is no proof: the daemon still reconciles; it counts no slot; no work image is ready; the volume of the slot
homes is away; the network boundary does not hold; no room for a VM; the VM did not start; the VM could not be deleted;
the daemon did not answer."""
OCCUPIED = "test_runs"
"""The answer of a device whose room the runs and checks that outlived the restart hold (`WorkVms.kept_runs`): no
`CAUSES`."""
NONE = "-"
_SET = (
    "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
)
_GET = "SELECT value FROM runner.sync_state WHERE key = %s"
_DROP = "DELETE FROM runner.sync_state WHERE key = %s AND value = %s"


def ask(conn: Connection[Any], clock: Callable[[], float], sleep: Callable[[float], None]) -> str | None:
    """Ask the running daemon and wait for its answer: None when it proved its work VMs, else the cause."""
    request = uuid7()
    value = f"{request} {datetime.now(UTC).strftime(TIME_FORMAT)}"
    conn.execute(_SET, (REQUEST_KEY, value))
    until = clock() + WAIT_S
    while clock() < until:
        row = conn.execute(_GET, (RESULT_KEY,)).fetchone()
        found, _, cause = ("" if row is None else str(row[0])).partition(" ")
        if found == request:
            return None if cause == NONE else cause
        sleep(POLL_S)
    conn.execute(_DROP, (REQUEST_KEY, value))
    return "silent"


def _open(value: str, now: datetime) -> str | None:
    """The ID of a request that still counts."""
    request, _, at = value.partition(" ")
    try:
        asked = datetime.strptime(at, TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None
    return request if now - asked < timedelta(seconds=WAIT_S) else None


async def answer(workvms: WorkVms) -> None:
    """Answer the open request, if there is one; the request goes only with its answer, so a daemon that restarts
    meanwhile answers it again."""
    async with workvms.deps.db.connection() as conn:
        row = await (await conn.execute(_GET, (REQUEST_KEY,))).fetchone()
    if row is None:
        return
    value = str(row[0])
    request = _open(value, workvms.deps.now())
    if request is not None:
        cause = await prove(workvms, request)
        workvms.deps.log(f"runner.workvm proof cause={cause or NONE}")
        async with workvms.deps.db.connection() as conn:
            await conn.execute(_SET, (RESULT_KEY, f"{request} {cause or NONE}"))
    async with workvms.deps.db.connection() as conn:
        await conn.execute(_DROP, (REQUEST_KEY, value))


async def prove(workvms: WorkVms, request: str) -> str | None:
    """None once the boundary held, a real work VM ran, and the boundary still held beside it; else the cause, or
    `OCCUPIED` (module docstring)."""
    until = workvms.deps.now() + timedelta(seconds=SETTLE_S)
    while True:
        cause, refusal = await _unready(workvms), None
        if cause is None:
            found = await _start(workvms, request)
            if isinstance(found, WorkVm):
                break
            cause, refusal = found
        if workvms.deps.now() >= until:
            if await workvms.held_by_runs(PROOF_CPUS, refusal):
                return OCCUPIED if await _boundary(workvms) else "boundary"
            return cause
        await workvms.deps.sleep(RETRY_S)
    held = gone = False
    try:
        held = await _boundary(workvms)
    finally:
        gone = await _gone(workvms, found)
    if not held:
        return "boundary"
    return None if gone else "delete"


async def _gone(workvms: WorkVms, vm: WorkVm) -> bool:
    """Delete the VM; whether it is really gone, by this call or, after a failed one, by the sweep within `GONE_S`."""
    if await workvms.delete(vm, reason="released"):
        return True
    until = workvms.deps.now() + timedelta(seconds=GONE_S)
    while True:
        current = await records.get(workvms.deps.db, vm.id)
        if current is None or current.state == "deleted":
            return True
        if workvms.deps.now() >= until:
            return False
        await workvms.deps.sleep(RETRY_S)


async def _boundary(workvms: WorkVms) -> bool:
    return await (workvms.deps.boundary_look or workvms.deps.boundary_ok)()


async def _unready(workvms: WorkVms) -> str | None:
    if not workvms.reconciled:
        return "starting"  # the reconciliation may still delete VMs it takes for the old daemon's
    if not await _boundary(workvms):
        return "boundary"
    _image, cause = await workvms._availability()
    return cause


async def _start(workvms: WorkVms, request: str) -> WorkVm | tuple[str, str | None]:
    """The running VM, else the cause and, for a start that found no room, what refused it (`NoRoom.reason`)."""
    try:
        return await workvms.obtain_login(request, cpus=PROOF_CPUS)
    except OperationFailed as failed:
        refusal = failed.reason if isinstance(failed, NoRoom) else None
        workvms.deps.log(f"runner.workvm proof_start_failed error={failed.code} held_back={refusal or NONE}")
        return "no_room" if failed.code == "timeout" else "start", refusal

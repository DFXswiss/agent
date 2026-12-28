"""One device of the end-to-end test of placed runs (`test_run_placed_end_to_end.py`), run in a process of its own.

Each device is a separate process (multiprocessing `spawn`): its own runner home, its own store of task keys
(`agent_runner.taskkeys`, below that home), its own runner database, its own fakes of Lima, the job helper and the
guest (`tests/platform/runner/workvm/kit.py`), and its own device keys. It reaches the hub only as a device does: the
production `agent_runner.sync.http.HubClient` (signed requests, answers verified with the hub's key) and the production
device socket `agent_runner.sync.ws.WsClient` (`GET /v1/device/ws`: signed upgrade, its features, heartbeats with the
scene's capacity), on which its channel (`agent_runner.runplace.stream.channel_for`) carries the run's stream. Nothing
is shared with another device's process but the hub.

`run_device(spec)` is the process's entry point. Like a runner daemon, every device follows its desired state
(`run_placements`) with `Target` until the parent creates its stop file; the session's device also runs the one
`test.run` through `TestRuns` and `Source` and writes its result to `spec["result"]` as soon as it has it. With
`spec["next_operation"]` it tries that run again as the operation pipeline would, and then runs a second one. While the
file `hold` lies beside its stop file, the device sends the hub no ask for a run and says so with the file `held`. At
the end each device writes what it saw as JSON to `spec["out"]`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import json
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner import taskkeys
from agent_runner.contexts import offload
from agent_runner.crypto import vault as vault_format
from agent_runner.crypto.keys import ed25519_private, x25519_private
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.runplace import stream
from agent_runner.runplace.source import WORK_START, Keys, Source
from agent_runner.runplace.stream import channel_for
from agent_runner.runplace.target import Target
from agent_runner.store.pool import open_pool
from agent_runner.sync.extensions import HeartbeatSection
from agent_runner.sync.http import HubClient
from agent_runner.sync.ws import WsClient
from agent_runner.vaultuse import item
from agent_runner.vm import capacity as vm_capacity
from agent_runner.workvm import sync
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import Store
from agent_runner.workvm.testrun import TestRuns as Runs
from tests.platform.runner.workvm.kit import START
from tests.platform.runner.workvm.kit import World as Machine
from tests.platform.runner.workvm.kit import session as local_session

# the key of `_members` under which the mirror's deletion lists are reported (no workspace path can be empty)
DELETIONS_KEY = ""


class Loopback(httpx.AsyncBaseTransport):
    """The device's requests to the hub reach the test hub on its loopback port (network plumbing only: the URL, the
    signed host line and the verification stay those of the hub's public address)."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=self.port)
        return await self.inner.handle_async_request(request)


def run_device(spec: dict[str, Any]) -> None:
    """The process of one device (module docstring)."""
    home = Path(spec["home"])
    keys = taskkeys.TaskKeys.for_home(home)
    taskkeys.install(keys)
    # the host memory is not read in a test (as `tests/platform/runner/conftest.py` sets it)
    vm_capacity.VM_STAT = "/nonexistent/vm_stat"
    vm_capacity.HELD = vm_capacity.HeldReading()
    try:
        out = asyncio.run(_main(spec, home))
    finally:
        offload.shutdown()
    out["task_keys"] = {
        task: hashlib.sha256(cast(bytes, keys.key(task, create=False))).hexdigest() for task in keys.tasks()
    }
    Path(spec["out"]).write_text(json.dumps(out, default=str))


async def _quota_vms(conn: Any, spec: dict[str, Any], machine: Machine) -> None:
    """#4234: A's work VM disk quota is taken by work VMs of 50 GiB of other tasks, which keep running throughout."""
    for index in range(int(spec.get("quota_vms", 0))):
        name = f"quota-{index}"
        machine.instances[name] = "Running"
        await conn.execute(
            "INSERT INTO runner.workvm (id, lima_name, slot, scope, task_id, requested_by, org_id, wg_id, size,"
            " cpus, memory_mib, disk_gib, image, state, created_at, last_used_at) VALUES (%s, %s, %s, 'task',"
            " %s, %s, %s, %s, 'standard', 2, 4096, 50, %s, 'running', %s, %s)",
            (
                f"wvm-0000aa{index:02d}",
                name,
                200 + index,
                f"0193002d-0000-7000-8000-0000000000a{index}",  # another task of A's
                spec["task"],
                spec["org"],
                spec["wg"],
                machine.image,
                START,
                START,
            ),
        )


async def _main(spec: dict[str, Any], home: Path) -> dict[str, Any]:
    machine = Machine(dsn=spec["dsn"], tmp=home / "tmp")
    # the device's clock reads the hub's time, as in production (the hub's `keep_until` and the device's store agree)
    machine.now = datetime.fromtimestamp(float(spec["wall"]), UTC)
    (home / "tmp").mkdir(parents=True, exist_ok=True)
    machine.workspace = {name: bytes.fromhex(data) for name, data in spec.get("workspace", {}).items()}
    machine.executable = set(spec.get("executable", [])) or None
    machine.scripts["pytest -q"] = (
        bytes.fromhex(spec["output"]),
        *(("running", None) if spec.get("never_ends") else ("exited", 0)),
    )
    machine.free_mib = int(spec.get("free_mib", machine.free_mib))
    if spec["role"] == "source":

        async def guest_for(env: Any, local: Any) -> Any:
            return machine.guest()

        snapshot.guest_for = cast(Any, guest_for)  # this process is the source device
    db = await open_pool(machine.dsn)
    try:
        async with db.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, 'ready', %s)"
                " ON CONFLICT DO NOTHING",
                (machine.image, START),
            )
            await _quota_vms(conn, spec, machine)
        vms = WorkVms(machine.deps(db))
        runs = Runs(
            workvms=vms, store=Store(db=db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log), poll_seconds=0.0
        )
        signing = ed25519_private(bytes.fromhex(spec["sig"]))
        hub = HubClient(
            hub_url=spec["hub_url"],
            key_id=spec["key_id"],
            signing_key=signing,
            hub_key=bytes.fromhex(spec["hub_key"]),
            transport=Loopback(spec["port"]),
            wall=lambda: float(spec["wall"]),
        )
        socket, stopping, running = _device_socket(spec, db, hub)
        channel = channel_for(socket.context)
        deadline = time.monotonic() + 30
        while channel._send is None and time.monotonic() < deadline:  # the socket is open, the channel attached
            await asyncio.sleep(0.02)
        client: Any = channel
        peers = {device: Keys(kem=bytes.fromhex(k), sig=bytes.fromhex(s)) for device, (k, s) in spec["peers"].items()}

        post = _posts(spec, hub)
        kem = x25519_private(bytes.fromhex(spec["kem"]))
        follow = asyncio.ensure_future(_target(spec, runs, post, client, peers, kem, signing, machine, hub))
        out: dict[str, Any] = {}
        if spec["role"] == "source":
            try:
                out.update(await _source(spec, runs, post, client, peers, kem, signing, machine))
            except OperationFailed as failed:
                out["failed"] = {"code": failed.code, "retryable": failed.retryable}
            Path(spec["result"]).write_text(json.dumps(out, default=str))
        out.update(await follow)
        stopping.set()
        await asyncio.wait_for(running, 30)
        out |= {"started": len(machine.started), "placed_items": [job.get("vault") for job in machine.started]}
        out["members"] = _members(machine)
        async with db.connection() as conn:
            cursor = await conn.execute(
                "SELECT scope, session_id::text, task_id::text, state, delete_reason FROM runner.workvm"
                " ORDER BY created_at"
            )
            out["workvms"] = [list(row) for row in await cursor.fetchall()]
            cursor = await conn.execute("SELECT count(*) FROM runner.session")
            counted = await cursor.fetchone()
            out["sessions"] = None if counted is None else counted[0]
        return out
    finally:
        await db.close()


def _posts(spec: dict[str, Any], hub: HubClient) -> Any:
    """The signed requests of this device to the hub, its uses of vault items included."""
    if "vault" in spec:
        _vault(spec, hub)

    hold = Path(spec["stop"]).with_name("hold")

    async def post(path: str, body: Any) -> Any:
        while path == WORK_START and hold.exists():
            # the parent decides what the hub does before this ask: it holds the ask here and is told so
            hold.with_name("held").touch()
            await asyncio.sleep(0.02)
        named = dict(body)
        if spec.get("names_no_items"):  # a runner of before ADR-1776's amendment of 2026-12-28
            named.pop("vault", None)
        return await hub.request("POST", path, named)

    return post


def _vault(spec: dict[str, Any], hub: HubClient) -> None:
    """The vault items of the run on this device: each use is the production request of `vaultuse.item` to the hub with
    this device's own signature; the sealed record the hub answers is opened with the collection's key and the author's
    key of the specification, in place of the ones a daemon reads from its verified logs and its key store."""

    async def opened(_context: Any, item_id: str, answer: Any) -> item.Opened:
        body = vault_format.open_item(
            bytes.fromhex(spec["vault_key"]), answer["record"], bytes.fromhex(spec["vault_author"])
        )
        return item.Opened(item_id, answer["scope"], answer["kind"], json.loads(body)["fields"])

    patched = cast(Any, item)
    patched.runtime = lambda _context: SimpleNamespace(client=hub)
    patched.opened = opened


async def _source(  # noqa: PLR0917 - one device's parts
    spec: dict[str, Any],
    runs: Runs,
    post: Any,
    client: Any,
    peers: dict[str, Keys],
    kem: Any,
    signing: Ed25519PrivateKey,
    machine: Machine,
) -> dict[str, Any]:
    source = Source(
        device=spec["device"],
        post=post,
        client=client,
        peer_keys=lambda device, _org: peers.get(device),
        kem=kem,
        signing=signing,
        log=machine.logs.append,
        poll=0.05,
        follow_poll=0.05,
        queue_seconds=float(spec["queue_seconds"]),
    )
    local = dataclasses.replace(
        local_session(spec["session"], task_id=spec["task"]), org_id=spec["org"], wg_id=spec["wg"]
    )
    params = {"cpus": spec["cpus"], "kind": "unit", "command": "pytest -q", "cwd": "/workspace/repos/o/r"}
    if spec.get("vault"):
        params["vault"] = spec["vault"]

    def ctx(operation: str, attempt: int = 1) -> OperationContext:
        return OperationContext(
            context=None,
            operation=cast(Any, SimpleNamespace(id=operation, actor_id=None)),
            session=local,
            params=params,
            data={},
            attempt=attempt,
            env="env",
        )

    runs.placed = lambda _context: source
    first = ctx(spec["operation"])
    if "next_operation" not in spec:
        return {"result": await asyncio.wait_for(runs.execute(first), 120)}
    found: dict[str, Any] = {"retried": []}
    try:
        found["result"] = await asyncio.wait_for(runs.execute(first), 120)
    except OperationFailed as failed:
        if not runs._goes_again(first, failed):
            raise
        found["retried"].append(failed.code)
        await _switched_off(runs)  # the pipeline waits a minute, and by then the device knows
        found["result"] = await asyncio.wait_for(runs.execute(ctx(spec["operation"], 2)), 120)
    await _switched_off(runs)
    found["next"] = await asyncio.wait_for(runs.execute(ctx(spec["next_operation"])), 120)
    return found


async def _switched_off(runs: Runs) -> None:
    """The newest desired state of this device says that the hub places none of its runs."""
    async with asyncio.timeout(30):
        while runs.served is None or runs.served(None) is not False:
            await asyncio.sleep(0.05)


async def _target(  # noqa: PLR0917 - one device's parts
    spec: dict[str, Any],
    runs: Runs,
    post: Any,
    client: Any,
    peers: dict[str, Keys],
    kem: Any,
    signing: Ed25519PrivateKey,
    machine: Machine,
    hub: HubClient,
) -> dict[str, Any]:
    # a target whose attempt ends while it waits for the workspace notices it at the end of this wait
    stream.PAIR_SECONDS = float(spec.get("pair_seconds", stream.PAIR_SECONDS))
    target = Target(
        device=spec["device"],
        runs=runs,
        post=post,
        client=client,
        peer_keys=lambda device, _org: peers.get(device),
        kem=kem,
        signing=signing,
        scratch=machine.tmp,
        log=machine.logs.append,
        pause=0.05,
        report_seconds=1.0,
    )
    stop = Path(spec["stop"])
    deadline = time.monotonic() + 150
    while not stop.exists() and time.monotonic() < deadline:
        state = cast(dict[str, Any], await hub.request("GET", "/v1/device/state"))
        word = "run_placements" in state
        runs.served = lambda _context, word=word: word  # as `agent_runner.runplace.reconcile.step`
        if word:
            target.follow(list(state["run_placements"] or []))
        if machine.started:
            stop.with_name("started").touch()
        await asyncio.sleep(0.05)
    for task in list(target.tasks.values()):
        if not task.done():
            await asyncio.wait_for(task, 30)
    return {"logs": [line for line in machine.logs if line.startswith("runner.runplace")]}


class _Pusher:
    """No outbox to push in this scene (the run's row and events stay in the device's own store)."""

    async def drain(self) -> None:
        return None


class _Device(WsClient):
    """The production device socket with the features the scene gave this device (a daemon computes them from its
    home, `agent_runner.sync.ws.connection_features`)."""

    features: tuple[str, ...] = ()

    async def announcement(self) -> tuple[str, ...]:
        return self.features


def _device_socket(spec: dict[str, Any], db: Any, hub: HubClient) -> tuple[_Device, asyncio.Event, asyncio.Task[None]]:
    """The device's socket to the hub, running in a task of its own until `stopping`; its heartbeats report the
    scene's capacity of this device."""

    async def capacity(_context: Any) -> object:
        return dict(spec["capacity"])

    device = _Device(
        context=SimpleNamespace(pool=db),
        signer=hub.signer,
        ws_base_url=f"ws://127.0.0.1:{spec['port']}",
        handlers={},
        hooks={},
        sections={"capacity": HeartbeatSection("capacity", capacity)},
        pusher=cast(Any, _Pusher()),
        log=io.StringIO(),
        clock=time.monotonic,
        sleep=asyncio.sleep,
        device_name=lambda: None,
    )
    device.features = tuple(spec["features"])
    stopping = asyncio.Event()
    return device, stopping, asyncio.ensure_future(device.run(stopping))


def _members(machine: Machine) -> dict[str, list[Any]]:
    """Every file the VM received, dotfiles included, with its mode and bytes. Only the mirror's own first member, the
    deletion list of `agent_runner.workvm.sync` (`DELETIONS`), is no workspace file; it is reported under its
    own key."""
    found: dict[str, list[Any]] = {}
    for _root, packed in machine.helper.applied:
        raw = Path(packed).read_bytes() if not isinstance(packed, bytes | bytearray) else bytes(packed)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            for index, member in enumerate(archive.getmembers()):
                data = archive.extractfile(member)
                if not member.isfile() or data is None:
                    continue
                content = data.read()
                if index == 0 and member.name == sync.DELETIONS:
                    found.setdefault(DELETIONS_KEY, []).append(json.loads(content))
                    continue
                found[member.name] = [member.mode & 0o777, content.hex()]
    return found

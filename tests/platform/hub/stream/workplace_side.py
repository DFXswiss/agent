"""One device of the end-to-end test of placed work VMs (`test_work_placed_end_to_end.py`), run in a process of its own.

As in `runplace_side.py`, each device is a separate process with its own runner home, store of task keys, runner
database, device keys and fakes of Lima, the job helper, the browser helper and the guest
(`tests/platform/runner/workvm/kit.py`), and it reaches the hub only through the production `HubClient` and the
production device socket. On these run the production sides of a placed work VM: `WorkVms` with `PlacedSource` for the
sessions of this device, and `PlacedTarget` with its `Calls`, which follows the device's desired state as the runner's
reconcile step does and joins a stream at the hub's hint `work.call`.

`run_device(spec, pipe)` is the process's entry point. The parent sends one order at a time (`Orders`) and gets its
answer; `kill` of the process is the loss of the runner. A runner that starts again gets the same home and database, and
in `spec["machine"]` the instances its predecessor's Lima held.
"""

from __future__ import annotations

import asyncio
import dataclasses
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from agent_runner import taskkeys
from agent_runner.contexts import offload
from agent_runner.crypto.keys import ed25519_private, x25519_private
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.runplace.source import Keys
from agent_runner.runplace.stream import channel_for
from agent_runner.sessions.records import LocalSession
from agent_runner.store.pool import open_pool
from agent_runner.sync.http import HubClient
from agent_runner.vaultuse import ssh
from agent_runner.vm import capacity as vm_capacity
from agent_runner.workvm import hints, jobs, placed_target
from agent_runner.workvm.browser import Browsers
from agent_runner.workvm.browser_live import spawn_process
from agent_runner.workvm.calls import Calls
from agent_runner.workvm.manager import CallFailed, WorkVms
from agent_runner.workvm.placed_source import Party, PlacedSource
from agent_runner.workvm.placed_target import PlacedTarget
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.service import HubLink
from tests.platform.hub.stream.runplace_side import Loopback, _device_socket
from tests.platform.runner.workvm.kit import START, pack_tar
from tests.platform.runner.workvm.kit import World as Machine
from tests.platform.runner.workvm.kit import session as local_session
from tests.platform.runner.workvm.test_ssh_jobs import make_key

STORAGE_KEY = bytes(range(32))
PAUSE = 0.05
RELAY = """
import struct, sys
said, heard = sys.stdout.buffer, sys.stdin.buffer
def frame(channel, payload):
    said.write(struct.pack(">II", channel, len(payload)) + payload)
    said.flush()
frame(0, b"ready")
frame(1, bytes([11]))
channel, size = struct.unpack(">II", heard.read(8))
with open(sys.argv[1], "wb") as out:
    out.write(heard.read(size))
"""
"""`workvm-job agent` of a job that asks its agent socket once for its keys (SSH_AGENTC_REQUEST_IDENTITIES) and ends."""


def run_device(spec: dict[str, Any], pipe: Any) -> None:
    """The process of one device (module docstring)."""
    home = Path(spec["home"])
    taskkeys.install(taskkeys.TaskKeys.for_home(home))
    # the host memory is not read in a test (as `tests/platform/runner/conftest.py` sets it)
    vm_capacity.VM_STAT = "/nonexistent/vm_stat"
    vm_capacity.HELD = vm_capacity.HeldReading()
    try:
        asyncio.run(_main(spec, home, pipe))
    finally:
        offload.shutdown()


class _Shell:
    """The shell of a VM of this device's machine; its long-lived processes are `RELAY`."""

    def __init__(self, shell: Any, answer: Path) -> None:
        self.shell, self.answer = shell, answer

    def argv(self, _argv: Sequence[str]) -> list[str]:
        return [sys.executable, "-c", RELAY, str(self.answer)]

    async def __call__(self, argv: Sequence[str], **options: Any) -> jobs.ShellResult:
        found: jobs.ShellResult = await self.shell(argv, **options)
        return found


class _Link(HubLink):
    """The production reading of the hub's answer to a work start, over this device's own hub client."""

    def __init__(self, post: Callable[[str, Mapping[str, Any]], Any]) -> None:
        super().__init__(None)
        self._post = post

    async def post(self, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        answer: Mapping[str, Any] = await self._post(target, body)
        return answer


def _machine(spec: dict[str, Any], home: Path) -> Machine:
    machine = Machine(dsn=spec["dsn"], tmp=home / "tmp")
    (home / "tmp").mkdir(parents=True, exist_ok=True)
    for name, (status, slot) in spec.get("machine", {}).items():
        machine.instances[name], machine.slot_of[name] = status, slot
    machine.workspace = {name: bytes.fromhex(data) for name, data in spec.get("workspace", {}).items()}
    machine.scripts = {
        command: (bytes.fromhex(output), state, code)
        for command, (output, state, code) in spec.get("scripts", {}).items()
    }
    return machine


async def _short(seconds: float) -> None:
    await asyncio.sleep(min(seconds, PAUSE))


async def _main(spec: dict[str, Any], home: Path, pipe: Any) -> None:
    machine, wall = _machine(spec, home), [float(spec["wall"])]
    machine.now = datetime.fromtimestamp(wall[0], UTC)

    async def guest_for(_env: Any, _local: Any) -> Any:
        return machine.guest()

    async def open_keys(_context: Any, _session: str, items: list[str]) -> list[ssh.Key]:
        return [make_key(item) for item in items]

    snapshot.guest_for = cast(Any, guest_for)
    ssh.open_keys = cast(Any, open_keys)  # opening a vault item has its own suite (`runner/vaultuse/test_ssh.py`)
    db = await open_pool(machine.dsn)
    try:
        async with db.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, 'ready', %s)"
                " ON CONFLICT DO NOTHING",
                (machine.image, START),
            )
        signing = ed25519_private(bytes.fromhex(spec["sig"]))
        hub = HubClient(
            hub_url=spec["hub_url"],
            key_id=spec["key_id"],
            signing_key=signing,
            hub_key=bytes.fromhex(spec["hub_key"]),
            transport=Loopback(spec["port"]),
            wall=lambda: wall[0],
        )

        async def post(path: str, body: Mapping[str, Any]) -> Any:
            return await hub.request("POST", path, dict(body))

        socket, stopping, connection = _device_socket(spec, db, hub)
        socket.handlers.update({"work.call": hints.HANDLERS["work.call"]})
        channel = channel_for(socket.context)
        peers = {device: Keys(kem=bytes.fromhex(k), sig=bytes.fromhex(s)) for device, (k, s) in spec["peers"].items()}
        orders = Orders(machine, wall, socket.context, home / "relay.answer")
        vms = _workvms(spec, orders, db, post, Party(spec["device"], channel, lambda d, _org: peers.get(d), signing))
        await vms.reconcile()
        target = PlacedTarget(
            device=spec["device"],
            workvms=vms,
            calls=Calls(
                channel,
                kem=x25519_private(bytes.fromhex(spec["kem"])),
                peer_keys=lambda device, _org: peers.get(device),
                log=machine.logs.append,
            ),
            post=post,
            log=machine.logs.append,
            report_seconds=1.0,
            pause=PAUSE,
        )
        setattr(socket.context, placed_target.ATTRIBUTE, target)  # where the hint's handler finds it
        deadline = time.monotonic() + 30
        while channel._send is None and time.monotonic() < deadline:  # the socket is open, the channel attached
            await asyncio.sleep(0.02)
        follow = asyncio.ensure_future(_follow(hub, target, machine))
        pipe.send(("ready", None))
        await orders.serve(pipe)
        follow.cancel()
        await asyncio.wait({follow})
        await vms.ssh_agents.stop_all()
        for shell in list(orders.placed.shells.values()):
            await shell.close()
        stopping.set()
        await asyncio.wait_for(connection, 30)
    finally:
        await db.close()
    pipe.send(("answer", None))


def _workvms(spec: dict[str, Any], orders: Orders, db: Any, post: Any, party: Party) -> WorkVms:
    """The device's work VMs wired as `agent_runner.workvm.service.workvms_for` wires the placed ones."""
    machine = orders.machine
    deps = machine.deps(db)
    here, ask = deps.shell_for, _Link(post).start_request
    placed = PlacedSource(
        db=db,
        storage_key=lambda: STORAGE_KEY,
        post=post,
        party=lambda: party,
        log=machine.logs.append,
        announced=lambda: "work.placed" in spec["features"],
        ask=ask,
    )

    def shell_for(vm: WorkVm) -> Any:
        return _Shell(here(vm), orders.relayed) if vm.remote_placement is None else placed.shell(vm)

    async def spawn(vm: WorkVm, argv: Sequence[str]) -> Any:
        return await spawn_process(shell_for(vm), argv)

    async def audit(row: Mapping[str, Any]) -> None:
        orders.audited.append(dict(row))

    async def allowed(_context: Any, _session: str, key: ssh.Key, *, own_vm: bool) -> None:
        del own_vm
        key.valid_seconds = 300

    deps.shell_for, deps.spawn, deps.audit, deps.sleep = shell_for, spawn, audit, _short
    deps.start_request, deps.placed = ask, placed
    deps.asks_elsewhere = lambda: "work.placed" in spec["features"]
    vms = WorkVms(deps)
    vms.ssh_agents.link.allowed = allowed
    orders.vms, orders.placed, orders.browsers = vms, placed, Browsers(workvms=vms)
    return vms


async def _follow(hub: HubClient, target: PlacedTarget, machine: Machine) -> None:
    """The reconcile step `work_placements` of the runner, at the test's pace."""
    while True:
        try:
            state = await hub.request("GET", "/v1/device/state")
            target.follow(list(cast(Any, state).get(placed_target.SECTION) or []))
        except Exception as error:  # the next list follows, as after a failed pass of the runner
            machine.logs.append(f"follow_failed error={type(error).__name__}")
        await asyncio.sleep(PAUSE)


class Orders:
    """What the parent may ask of the device; each method is one order, its answer plain data."""

    vms: WorkVms
    placed: PlacedSource
    browsers: Browsers

    def __init__(self, machine: Machine, wall: list[float], context: Any, relayed: Path) -> None:
        self.machine, self.wall, self.relayed = machine, wall, relayed
        self.env: Any = SimpleNamespace(context=context)
        self.audited: list[dict[str, Any]] = []
        self.sessions: dict[str, LocalSession] = {}

    async def serve(self, pipe: Any) -> None:
        """Answer the parent's orders one after the other until `stop`."""
        while True:
            while not pipe.poll():
                await asyncio.sleep(0.01)
            name, options = pipe.recv()
            if name == "stop":
                return
            try:
                found = await asyncio.wait_for(getattr(self, name)(**options), 60)
            except CallFailed as failed:
                pipe.send(("failed", (failed.error, failed.message)))
            except OperationFailed as failed:
                pipe.send(("failed", (failed.code, str(failed.message))))
            except Exception as error:
                lines = "\n".join(self.machine.logs[-20:])
                pipe.send(("broken", f"{name}: {type(error).__name__}: {error}\n{lines}"))
            else:
                pipe.send(("answer", found))

    async def clock(self, wall: float) -> None:
        """The hub's clock moved on: the device's signatures and its own clock follow."""
        self.wall[0] = wall
        self.machine.now = datetime.fromtimestamp(wall, UTC)

    async def session(self, session: str, task: str, org: str, wg: str) -> None:
        """A working main session of this device."""
        local = dataclasses.replace(local_session(session, task_id=task), org_id=org, wg_id=wg)
        self.sessions[session] = local
        async with self.vms.deps.db.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
                " VALUES (%s, %s, %s, %s, 'working', 0, %s)",
                (session, task, org, wg, self.machine.now),
            )

    async def request(self, session: str) -> str:
        found = await self.vms.request(self.sessions[session], {"cpus": 1})
        return str(found["workvm_id"])

    async def tool(self, session: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await self.vms.call(self.env, self.sessions[session], name, arguments)

    async def browse(self, session: str, operation: str) -> dict[str, Any]:
        """The session opens the platform browser, looks at its page and closes it."""

        def ctx(params: dict[str, Any]) -> OperationContext:
            return OperationContext(
                context=None,
                operation=cast(Any, SimpleNamespace(id=operation)),
                session=self.sessions[session],
                params=params,
                data={},
                attempt=1,
                env=self.env,
            )

        opened = await self.browsers.open(ctx({"idle_seconds": 60}))
        page = await self.browsers.call(self.env, self.sessions[session], "browser_snapshot", {})
        closed = await self.browsers.close(ctx({}))
        return {"opened": opened["state"], "url": page["url"], "closed": closed["closed"], "vm": opened["workvm_id"]}

    async def pause(self, session: str) -> list[str]:
        return await self.vms.pause(self.sessions[session], reason="paused")

    async def release(self, session: str) -> dict[str, Any]:
        return await self.vms.release(self.sessions[session], {})

    async def settle(self) -> list[str]:
        """One pass of the runner's task `workvm_placed`."""
        return await self.placed.settle(self.vms)

    async def job(self, command: str, output: bytes, state: str, code: int | None) -> None:
        """The job that runs `command` in a VM of this device goes on."""
        [job] = [job for job in self.machine.helper.jobs.values() if job.command == command]
        job.output, job.state, job.exit_code = output, state, code

    async def workspace(self, files: dict[str, bytes]) -> None:
        self.machine.workspace = files

    async def pack(self, files: dict[str, bytes]) -> None:
        """What a VM of this device holds when its directory is brought back."""
        self.machine.helper.pack = pack_tar(files)

    async def look(self) -> dict[str, Any]:
        """What this device holds and what reached it."""
        machine = self.machine
        async with self.vms.deps.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT id, scope, state, delete_reason, remote_target::text FROM runner.workvm ORDER BY created_at, id"
            )
            rows = [list(row) for row in await cursor.fetchall()]
            cursor = await conn.execute("SELECT count(*) FROM runner.workvm_placement_end")
            [ends] = cast(Any, await cursor.fetchone())
        return {
            "machine": {name: (state, machine.slot_of.get(name, 0)) for name, state in machine.instances.items()},
            "clones": sum(operation == "clone" for operation, _slot in machine.calls),
            "started": [job["command"] for job in machine.started],
            "applied": [data for _root, data in machine.helper.applied],
            "imports": [(directory, data) for directory, data, _replace in machine.imports],
            "browsed": len(machine.browser.requests),
            "relayed": self.relayed.read_bytes() if self.relayed.exists() else b"",
            "audited": self.audited,
            "vms": rows,
            "ends": ends,
            "logs": list(machine.logs),
        }

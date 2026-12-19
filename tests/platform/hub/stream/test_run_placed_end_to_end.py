"""Placed test runs end to end (rule E-92, ADR-1774 section 6, ADR-1776): the real hub with PostgreSQL, signed device
requests and signed stream WebSockets, and the production runner code on two devices, in one test.

Joined in each test, all real:

- the hub: the app of the test harness (signed device requests, contract checks of every answer) and the same hub
  served by uvicorn on a loopback port for the stream WebSockets (`live`), one database;
- the devices `A` (the session's) and `B` with their registered device keys: every request and every WebSocket upgrade
  is signed with them, and each runner seals to and verifies its peer by those keys;
- the runner code of production on each device: `agent_runner.runplace.Source` and `Target`, `TestRuns` and
  `WorkVms` over a migrated runner store of that device alone (two databases), the target's reconcile pass fed from
  its real desired state (`GET /v1/device/state`, `run_placements`).

Stubbed, because a work VM cannot run them: Lima, the VMs' job helper and the session's guest (the fakes of
`tests/platform/runner/workvm/kit.py`; the guest exports the workspace below with its executable bit, the helper
applies the mirror and runs the scripted command). Everything above them - admission, mirror, job, tail, teardown -
is the production code. One limit of a single test process: both runners share its one store of task keys
(`agent_runner.taskkeys`), which seals each device's scratch files; on two devices each has its own.

The scene of #4234, controlled: `A` reports a work VM disk quota of 100 GiB taken by two VMs of 50 GiB (no room for a
new work VM now), `B` has room. Fresh runs of 1 and 2 cores go to `B` at once; `A` and its session stay. The same run
on `A` (one device: `B` busier, `A` with room) gives the same result and the same workspace in the VM. A target whose
runner refuses the VM physically leaves no run anywhere. Every hub request of these runs is recorded by the hub's own
timing (`agent_hub.http.timing.Timings.request`): each single one within 100 ms, the stream WebSockets up to their
accept and the device states included.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import os
import tarfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_cli.pg import create_database, drop_database
from agent_hub.capacity import disk
from agent_hub.http import timing
from agent_runner import taskkeys
from agent_runner.contexts import offload
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.runplace.source import Keys, Source
from agent_runner.runplace.target import Target
from agent_runner.store.migrate import migrate
from agent_runner.store.pool import open_pool
from agent_runner.sync.http import HubRefusal
from agent_runner.vm import capacity as vm_capacity
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import Store
from agent_runner.workvm.testrun import TestRuns as Runs
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import ROOMY, busy, operation, placed
from tests.platform.hub.conftest import TEST_POSTGRES
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.stream.support import LiveHub, signed_headers
from tests.platform.hub.tasks.conftest import fleet
from tests.platform.hub.tasks.support import Desk
from tests.platform.runner.workvm.kit import START
from tests.platform.runner.workvm.kit import World as Machine
from tests.platform.runner.workvm.kit import session as local_session

__all__ = ["fleet"]

GIB = 1024
QUOTA_TAKEN = {**ROOMY, disk.ROOM: 0, disk.RECLAIM: 0, disk.MAX: 100 * GIB}
"""`A` of #4234: a work VM disk quota of 100 GiB, taken by two work VMs of 50 GiB - no room for a new work VM now."""
PYTEST_PASS = b"collected 3 items\n...\n==== 3 passed in 0.10s ====\n"
WORKSPACE = {
    "repos/o/r/test_calc.py": b"assert 1 + 1 == 2\n",
    "repos/o/r/run.sh": b"#!/bin/sh\npytest -q\n",
    "repos/o/r/uncommitted.txt": b"not committed, not pushed\n",
}
EXECUTABLE = {"repos/o/r/run.sh"}
BOUND = 0.1
ROUTES = {
    ("POST", "/v1/device/work-start"),
    ("POST", "/v1/device/run-placements/report"),
    ("POST", "/v1/device/run-placements/cancel"),
    ("GET", "/v1/device/run-placements/{placement}/stream/{phase}/{role}"),
    ("GET", "/v1/device/state"),
}


@dataclasses.dataclass
class Device:
    actor: Actor
    machine: Machine
    vms: WorkVms | None = None

    def keys(self) -> Keys:
        return Keys(kem=self.actor.identity.kem_public(), sig=self.actor.identity.sig_public())


@pytest.fixture(autouse=True)
def runner_process(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """What the runner suite gives every runner test (`tests/platform/runner/conftest.py`): the task keys of the test
    and a host memory that is not read from the machine running the test."""
    keys = taskkeys.TaskKeys(tmp_path_factory.mktemp("taskkeys") / "keys" / "tasks")
    taskkeys.install(keys)
    monkeypatch.setattr(vm_capacity, "VM_STAT", "/nonexistent/vm_stat")
    monkeypatch.setattr(vm_capacity, "HELD", vm_capacity.HeldReading())
    yield
    offload.shutdown()
    taskkeys.install(None)


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    placed(moves, moves.short, moves.room)
    return moves


@pytest.fixture
def machines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Machine, Machine]]:
    """The runner stores and fakes of `A` and `B` (two databases on the test server)."""
    admin = os.environ[TEST_POSTGRES]
    names = ["t_run_" + uuid.uuid4().hex[:12] for _ in range(2)]
    found = []
    for name in names:
        dsn = create_database(admin, name)
        assert migrate(dsn).status == "applied"
        home = tmp_path / name
        home.mkdir()
        found.append(Machine(dsn=dsn, tmp=home))
    a, b = found
    a.workspace, a.executable = dict(WORKSPACE), set(EXECUTABLE)
    for machine in found:
        machine.scripts["pytest -q"] = (PYTEST_PASS, "exited", 0)

    async def guest_for(env: Any, local: Any) -> Any:
        return a.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    yield a, b
    for name in names:
        drop_database(admin, name)


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str, float]]:
    """Every request the hub times (`Timings.request`: a WebSocket up to its accept), as the hub measures it."""
    found: list[tuple[str, str, str, float]] = []
    request = timing.TIMINGS.request

    def record(method: str, route: str, kind: str, seconds: float) -> None:
        found.append((method, route, kind, seconds))
        request(method, route, kind, seconds)

    monkeypatch.setattr(timing.TIMINGS, "request", record)
    return found


def _client(scene: Moves, live: LiveHub, device: Actor) -> Any:
    key = scene.fleet.client(device).key
    assert key is not None
    signer = SimpleNamespace(
        sign=lambda _method, path, _body: SimpleNamespace(headers=signed_headers(key, live.clock, path))
    )
    return SimpleNamespace(signer=signer, origin=SimpleNamespace(ws_base_url=f"ws://127.0.0.1:{live.port}"))


def _post(scene: Moves, device: Actor) -> Any:
    client = scene.fleet.client(device)

    async def post(path: str, body: Any) -> Any:
        response = await asyncio.to_thread(client.post, path, json=dict(body))
        if response.status_code != 200:
            raise HubRefusal(response.status_code, str(response.json().get("error", "refused")))
        return response.json()

    return post


def _runs(vms: WorkVms, placed_source: Any = None) -> Runs:
    return Runs(
        workvms=vms,
        store=Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log),
        poll_seconds=0.0,
        placed=placed_source,
    )


def _play(
    scene: Moves,
    live: LiveHub,
    a: Device,
    b: Device,
    *,
    session_id: str,
    op: str,
    cpus: int,
    queue_seconds: float = 30,
) -> dict[str, Any]:
    ((task, org, wg),) = scene.desk.rows(
        "SELECT task_id::text, org_id::text, wg_id::text FROM hub.session WHERE id = %s", session_id
    )
    local = dataclasses.replace(local_session(session_id, task_id=task), org_id=org, wg_id=wg)
    devices = {a.actor.id: a, b.actor.id: b}
    keys = {device_id: device.keys() for device_id, device in devices.items()}

    async def main() -> dict[str, Any]:
        pools = []
        for device in devices.values():
            db = await open_pool(device.machine.dsn)
            pools.append(db)
            async with db.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, 'ready', %s)"
                    " ON CONFLICT DO NOTHING",
                    (device.machine.image, START),
                )
            device.vms = WorkVms(device.machine.deps(db))
        targets = {
            device_id: Target(
                device=device_id,
                runs=_runs(device.vms),  # type: ignore[arg-type]
                post=_post(scene, device.actor),
                client=_client(scene, live, device.actor),
                peer_keys=keys.get,
                kem=device.actor.identity.kem,
                signing=device.actor.identity.sig,
                scratch=device.machine.tmp,
                log=device.machine.logs.append,
                pause=0.05,
                report_seconds=1.0,
            )
            for device_id, device in devices.items()
        }
        source = Source(
            device=a.actor.id,
            post=_post(scene, a.actor),
            client=_client(scene, live, a.actor),
            peer_keys=keys.get,
            kem=a.actor.identity.kem,
            signing=a.actor.identity.sig,
            log=a.machine.logs.append,
            poll=0.05,
            follow_poll=0.05,
            queue_seconds=queue_seconds,
        )

        async def reconcile() -> None:
            while True:
                for device_id, target in targets.items():
                    state = await asyncio.to_thread(
                        scene.fleet.client(devices[device_id].actor).get, "/v1/device/state"
                    )
                    target.follow(list(state.json().get("run_placements") or []))
                await asyncio.sleep(0.05)

        loop = asyncio.ensure_future(reconcile())
        params = {"cpus": cpus, "kind": "unit", "command": "pytest -q", "cwd": "/workspace/repos/o/r"}
        ctx = OperationContext(
            context=None,
            operation=cast(Any, SimpleNamespace(id=op, actor_id=None)),
            session=local,
            params=params,
            data={},
            attempt=1,
            env="env",
        )
        try:
            assert a.vms is not None
            return await asyncio.wait_for(_runs(a.vms, lambda _context: source).execute(ctx), 120)
        finally:
            loop.cancel()
            for target in targets.values():
                for task_ in target.tasks.values():
                    task_.cancel()
            await asyncio.sleep(0.1)
            for db in pools:
                await db.close()

    return asyncio.run(main())


def _members(machine: Machine) -> dict[str, tuple[int, bytes]]:
    found = {}
    for _root, packed in machine.helper.applied:
        raw = Path(packed).read_bytes() if not isinstance(packed, bytes | bytearray) else bytes(packed)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            for member in archive.getmembers():
                data = archive.extractfile(member)
                if member.name in WORKSPACE:
                    found[member.name] = (member.mode & 0o777, b"" if data is None else data.read())
    return found


def _same(result: dict[str, Any]) -> dict[str, Any]:
    return {key: result[key] for key in ("state", "exit_code", "summary", "log", "tail", "reason")}


def _timed(recorded: list[tuple[str, str, str, float]]) -> dict[str, list[float]]:
    found: dict[str, list[float]] = {}
    for method, route, kind, seconds in recorded:
        if (method, route) in ROUTES:
            found.setdefault(f"{method} {route} ({kind})", []).append(seconds)
    return found


@pytest.mark.parametrize("cpus", [1, 2])
def test_issue_4234_runs_on_b_and_gives_the_same_result_as_on_a(  # noqa: PLR0917 - the scene's fixtures
    hub: Any,
    live: LiveHub,
    scene: Moves,
    machines: tuple[Machine, Machine],
    recorded: list[tuple[str, str, str, float]],
    cpus: int,
) -> None:
    machine_a, machine_b = machines
    a, b = Device(scene.short, machine_a), Device(scene.room, machine_b)
    expected = {name: (0o755 if name in EXECUTABLE else 0o644, data) for name, data in WORKSPACE.items()}

    # two devices: A's quota is taken, B has room - the run goes to B, A and its session stay
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, QUOTA_TAKEN)
    op = operation(scene, session)
    two = _play(scene, live, a, b, session_id=session, op=op, cpus=cpus)
    assert two["state"] == "passed"
    assert two["resources"]["cpus"] == cpus
    ((target, state),) = scene.desk.rows(
        "SELECT target::text, state FROM hub.run_placement WHERE operation_id = %s", op
    )
    assert (target, state) == (scene.room.id, "ended")
    assert scene.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session) == [(scene.short.id,)]
    assert scene.mark(session).target is None
    assert len(machine_b.started) == 1
    assert machine_a.started == []
    assert _members(machine_b) == expected

    # one device: B carries more work, A has room again - the same run on A, by the same path
    machine_b.helper.applied.clear()
    _, session_one = scene.task(state="working")
    busy(scene, scene.room, 3)
    scene.desk.online(scene.short, ROOMY)
    op_one = operation(scene, session_one)
    one = _play(scene, live, a, b, session_id=session_one, op=op_one, cpus=cpus)
    ((target_one,),) = scene.desk.rows("SELECT target::text FROM hub.run_placement WHERE operation_id = %s", op_one)
    assert target_one == scene.short.id
    assert _same(one) == _same(two)
    assert _members(machine_a) == expected
    assert len(machine_b.started) == 1  # nothing more ran on B

    timed = _timed(recorded)
    print("\n".join(f"E2E {name}: slowest {max(v) * 1000:.1f} ms of {len(v)}" for name, v in sorted(timed.items())))
    assert any("stream" in name for name in timed), timed
    assert all(max(values) < BOUND for values in timed.values()), timed


def test_a_target_that_refuses_the_vm_runs_nothing_anywhere(
    hub: Any,
    live: LiveHub,
    scene: Moves,
    machines: tuple[Machine, Machine],
    recorded: list[tuple[str, str, str, float]],
) -> None:
    """A's quota is taken, B's runner finds no room for the VM and refuses: the attempt ends `refused`, the run
    waits visibly and ends without running - on neither device."""
    machine_a, machine_b = machines
    machine_b.free_mib = 1
    a, b = Device(scene.short, machine_a), Device(scene.room, machine_b)
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, QUOTA_TAKEN)
    op = operation(scene, session)
    with pytest.raises(OperationFailed) as failed:
        _play(scene, live, a, b, session_id=session, op=op, cpus=1, queue_seconds=4)
    assert failed.value.code == "timeout"
    assert [row[0] for row in scene.desk.rows("SELECT state FROM hub.run_placement WHERE operation_id = %s", op)] == [
        "refused"
    ]
    assert machine_a.started == []
    assert machine_b.started == []
    timed = _timed(recorded)
    assert all(max(values) < BOUND for values in timed.values()), timed

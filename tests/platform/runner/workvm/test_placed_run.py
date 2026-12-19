"""Placed test runs end to end at the runner (rule E-92, ADR-1774 gaps V2, V3 and V9, ADR-1776): the session's device
`A` and a second device `B`, each with its own store, its own fake Lima, its own job helper and its own device keys,
run the same `test.run`:

- on `B` (two devices), on `A` itself by the same placed path (one device), and on `A` the way it ran before placed
  runs (the built path) - and get the same result, the same workspace with its executable bits in the VM, and the
  run's row and events only on `A`;
- with `B` refusing the VM (no room), so the hub places the run on `A` instead and `B` keeps nothing;
- with an order that does not open on its target (refused, nothing runs);
- with `B` lost after the start (the run ends `error`/`vm_lost`, the command ran once and never again).

What is real: the sealing (HPKE to the devices' X25519 keys, AES-GCM parts, Ed25519 signatures), the framing of the
stream, the export of the workspace, the VM admission, the mirror into the VM, the job, the tail and the teardown
(`TestRuns`, `WorkVms` over the fake Lima and helper of `kit`). What is simulated: the hub - `FakeHub` keeps the
protocol of `agent_hub.runplace` in memory (one attempt per operation, a target chosen by the test, the paired stream
as two queues that hand each record on and keep none); the hub itself is tested against PostgreSQL in
`tests/platform/hub/capacity/test_run_placement.py` and `tests/platform/hub/stream/test_run_stream.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import ids
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationContext
from agent_runner.runplace import stream
from agent_runner.runplace.source import Keys, Source
from agent_runner.runplace.target import Target
from agent_runner.store.migrate import migrate
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import Store
from agent_runner.workvm.testrun import TestRuns as Runs

from ..conftest import create_database, drop_database
from .kit import START, World, open_pool, session

OP = "0193000a-0000-7000-8000-0000000000f1"
ACTOR = "0193000a-0000-7000-8000-0000000000f3"
OP_TWO = "0193000a-0000-7000-8000-0000000000f4"
OP_ONE = "0193000a-0000-7000-8000-0000000000f5"
DEVICE_A = "0193000a-0000-7000-8000-0000000000a1"
DEVICE_B = "0193000a-0000-7000-8000-0000000000b1"
PAIR_SECONDS = 1.0
"""The fake hub's pairing wait (the hub's own is `agent_hub.runplace.stream.PAIR_SECONDS`)."""
PYTEST_PASS = b"collected 3 items\n...\n==== 3 passed in 0.10s ====\n"
WORKSPACE = {
    "repos/o/r/test_calc.py": b"assert 1 + 1 == 2\n",
    "repos/o/r/run.sh": b"#!/bin/sh\npytest -q\n",
    "repos/o/r/uncommitted.txt": b"not committed, not pushed\n",
}
EXECUTABLE = {"repos/o/r/run.sh"}
PARAMS = {"cpus": 2, "kind": "unit", "command": "pytest -q", "cwd": "/workspace/repos/o/r"}


@dataclass
class Device:
    """One device of the scene: its store and fakes (`World`), its keys and, once opened, its work VMs."""

    id: str
    world: World
    kem: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate)
    signing: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    vms: WorkVms | None = None

    def keys(self) -> Keys:
        return Keys(kem=self.kem.public_key().public_bytes_raw(), sig=self.signing.public_key().public_bytes_raw())


class Ends:
    """One paired stream: two queues, each record handed on as it is and kept nowhere once read."""

    def __init__(self) -> None:
        self.queues = {"source": asyncio.Queue[bytes | str](), "target": asyncio.Queue[bytes | str]()}
        self.joined: set[str] = set()
        self.paired = asyncio.Event()


@dataclass
class FakeHub:
    """The hub's protocol of placed runs in memory (module docstring: simulated)."""

    choose: Callable[[set[str]], str]
    """The target among the devices not refused for the operation (the test's stand-in for the hub's order)."""
    attempts: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_operation: dict[str, str] = field(default_factory=dict)
    refused: dict[str, set[str]] = field(default_factory=dict)
    streams: dict[tuple[str, str], Ends] = field(default_factory=dict)
    started: dict[str, str] = field(default_factory=dict)
    """The start token of each operation's one started attempt (exactly once)."""
    records: int = 0
    lose_after_start: set[str] = field(default_factory=set)

    def post_for(self, device: str) -> Callable[[str, Mapping[str, Any]], Any]:
        async def post(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            await asyncio.sleep(0)
            if path == "/v1/device/work-start":
                return self._poll(device, body)
            if path == "/v1/device/run-placements/report":
                return self._report(device, body)
            if path == "/v1/device/run-placements/cancel":
                attempt = self.attempts[str(body["placement_id"])]
                attempt["state"] = "cancelled"
                return {"state": "cancelled"}
            raise AssertionError(path)

        return post

    def _poll(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        operation = str(body["operation_id"])
        current = self.by_operation.get(operation)
        if current is None or self.attempts[current]["state"] in ("refused", "lost") and operation not in self.started:
            target = self.choose(self.refused.get(operation, set()))
            placement = ids.uuid7()
            self.attempts[placement] = {
                "placement_id": placement,
                "operation_id": operation,
                "session_id": str(body["session_id"]),
                "source": device,
                "target": target,
                "cpus": int(body["cpus"]),
                "state": "placed",
            }
            self.by_operation[operation] = placement
            current = placement
        attempt = self.attempts[current]
        return {
            "state": "placed",
            "placement_id": current,
            "device_id": attempt["target"],
            "placement_state": attempt["state"],
            "duplicate": False,
            "reason": attempt.get("reason"),
            "outcome": attempt.get("outcome"),
        }

    def _report(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        attempt = self.attempts[str(body["placement_id"])]
        assert attempt["target"] == device
        event = body["event"]
        if attempt["state"] in ("refused", "lost", "cancelled", "ended"):
            return {"state": attempt["state"], "go": False}
        if event == "accepted":
            attempt["state"] = "accepted"
        elif event == "refused":
            attempt["state"] = "refused"
            self.refused.setdefault(attempt["operation_id"], set()).add(device)
        elif event == "started":
            operation = attempt["operation_id"]
            if self.started.get(operation, body["token"]) != body["token"]:
                return {"state": attempt["state"], "go": False}
            self.started[operation] = body["token"]
            attempt["state"] = "running"
            if body["placement_id"] in self.lose_after_start:
                attempt["state"] = "lost"
                return {"state": "running", "go": True}
        elif event == "ended":
            attempt["state"], attempt["outcome"] = "ended", body["outcome"]
        return {"state": attempt["state"], "go": event == "started"}

    def orders(self, device: str) -> list[dict[str, Any]]:
        return [
            {**attempt, "task_id": session().task_id, "org_id": session().org_id, "wg_id": session().wg_id,
             "expires_at": "2026-12-19T12:00:00.000Z"}
            for attempt in self.attempts.values()
            if attempt["target"] == device and attempt["state"] in ("placed", "accepted", "running")
        ]

    def connect(self, url: str, headers: Mapping[str, str]) -> Any:
        parts = url.split("/")
        placement, phase, role = parts[-4], parts[-2], parts[-1]
        hub = self

        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Any]:
            ends = hub.streams.setdefault((placement, phase), Ends())
            assert role not in ends.joined, "one end per role"
            ends.joined.add(role)
            other = "target" if role == "source" else "source"
            if len(ends.joined) == 2:
                ends.paired.set()
            try:
                await asyncio.wait_for(ends.paired.wait(), PAIR_SECONDS)
            except TimeoutError:
                ends.joined.discard(role)
                raise stream.StreamBroken("unpaired") from None

            class End:
                first = True

                async def send(self, message: bytes | str) -> None:
                    assert isinstance(message, bytes) and len(message) <= stream.RECORD_MAX
                    hub.records += 1
                    await ends.queues[other].put(message)

                async def recv(self) -> bytes | str:
                    if self.first:
                        self.first = False
                        return stream.PAIRED
                    return await ends.queues[role].get()

            try:
                yield End()
            finally:
                ends.joined.discard(role)
                if not ends.joined:
                    hub.streams.pop((placement, phase), None)

        return opened()


CLIENT = SimpleNamespace(
    signer=SimpleNamespace(sign=lambda *_args: SimpleNamespace(headers={})),
    origin=SimpleNamespace(ws_base_url="ws://hub"),
)


@pytest.fixture
def scene(runner_pg_admin: str, runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    second = "t_run_" + uuid.uuid4().hex[:12]
    second_dsn = create_database(runner_pg_admin, second)
    devices = {}
    for device_id, dsn in ((DEVICE_A, runner_dsn), (DEVICE_B, second_dsn)):
        assert migrate(dsn).status == "applied"
        home = tmp_path / device_id
        home.mkdir()
        world = World(dsn=dsn, tmp=home)
        devices[device_id] = Device(device_id, world)
    a = devices[DEVICE_A].world
    a.workspace = dict(WORKSPACE)
    a.executable = set(EXECUTABLE)
    for device in devices.values():
        device.world.scripts["pytest -q"] = (PYTEST_PASS, "exited", 0)

    async def guest_for(env: Any, local: Any) -> Any:
        return a.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    yield devices
    drop_database(runner_pg_admin, second)


def ctx(operation: str = OP) -> OperationContext:
    op: Any = SimpleNamespace(id=operation, actor_id=ACTOR)
    return OperationContext(context=None, operation=op, session=session(), params=dict(PARAMS), data={}, attempt=1,
                            env="env")


def runs_of(device: Device, placed: Callable[[Any], Any] | None = None) -> Runs:
    vms = device.vms
    assert vms is not None
    return Runs(
        workvms=vms,
        store=Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log),
        poll_seconds=0.0,
        placed=placed,
    )


def play(
    devices: dict[str, Device], hub: FakeHub | None, *, source: str = DEVICE_A, operation: str = OP
) -> dict[str, Any]:
    """Run the scene's `test.run` once from `A`: placed through `hub`, or on `A` as built when `hub` is None."""

    async def main() -> dict[str, Any]:
        pools = []
        for device in devices.values():
            db = await open_pool(device.world.dsn)
            pools.append(db)
            async with db.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, 'ready', %s)"
                    " ON CONFLICT DO NOTHING",
                    (device.world.image, START),
                )
            device.vms = WorkVms(device.world.deps(db))
        try:
            keys = {device_id: device.keys() for device_id, device in devices.items()}
            if hub is None:
                return await runs_of(devices[source]).execute(ctx(operation))
            targets = {
                device_id: Target(
                    device=device_id,
                    runs=runs_of(device),
                    post=hub.post_for(device_id),
                    client=CLIENT,
                    peer_keys=keys.get,
                    kem=device.kem,
                    signing=device.signing,
                    scratch=device.world.tmp,
                    log=device.world.logs.append,
                    connect=hub.connect,
                    pause=0.01,
                    report_seconds=0.05,
                )
                for device_id, device in devices.items()
            }
            origin = devices[source]
            placed = Source(
                device=source,
                post=hub.post_for(source),
                client=CLIENT,
                peer_keys=keys.get,
                kem=origin.kem,
                signing=origin.signing,
                log=origin.world.logs.append,
                connect=hub.connect,
                poll=0.01,
                follow_poll=0.01,
            )

            async def reconcile() -> None:
                while True:
                    for device_id, target in targets.items():
                        target.follow(hub.orders(device_id))
                    await asyncio.sleep(0.01)

            loop = asyncio.ensure_future(reconcile())
            try:
                return await asyncio.wait_for(runs_of(origin, lambda _context: placed).execute(ctx(operation)), 60)
            finally:
                loop.cancel()
                for target in targets.values():
                    for task in target.tasks.values():
                        task.cancel()
                await asyncio.sleep(0.05)
        finally:
            for db in pools:
                await db.close()

    return asyncio.run(main())


def same(result: Mapping[str, Any]) -> dict[str, Any]:
    """What must not differ between one device, two devices and the built path."""
    return {key: result[key] for key in ("state", "exit_code", "summary", "log", "tail", "reason", "resources")}


def vm_runs(world: World) -> list[tuple[str, str]]:
    return [(vm["scope"], vm["delete_reason"]) for vm in world.vm_rows()] if hasattr(world, "vm_rows") else []


def test_two_devices_one_device_and_the_built_path_give_the_same_run(scene: dict[str, Device]) -> None:
    """V9: the same run on `B`, on `A` by the placed path and on `A` as built: the same result; the same workspace in the
    VM (every file, the uncommitted one included, and the executable bit); the row and the events only on `A`."""
    built = play(scene, None)
    applied_built = [entry for entry in scene[DEVICE_A].world.helper.applied]
    for device in scene.values():
        device.world.helper.applied.clear()
    two = play(scene, FakeHub(choose=lambda refused: DEVICE_B), operation=OP_TWO)
    assert scene[DEVICE_B].world.helper.applied, "the run's workspace was mirrored into a VM on B"
    applied_two = list(scene[DEVICE_B].world.helper.applied)
    for device in scene.values():
        device.world.helper.applied.clear()
    one = play(scene, FakeHub(choose=lambda refused: DEVICE_A), operation=OP_ONE)
    applied_one = list(scene[DEVICE_A].world.helper.applied)
    assert same(two) == same(one) == same(built)
    assert two["state"] == "passed"
    assert applied_two == applied_one == applied_built
    run_events = [body["state"] for _i, kind, body in scene[DEVICE_A].world.events if kind == "test.run"]
    assert run_events == ["running", "passed"] * 3
    assert not [kind for _i, kind, _b in scene[DEVICE_B].world.events if kind == "test.run"]


def test_a_refusing_target_hands_the_run_to_the_next_device(scene: dict[str, Device]) -> None:
    """`B` has no room for the VM: it refuses, the hub places the run on `A`, and it passes there."""
    scene[DEVICE_B].world.free_mib = 1
    hub = FakeHub(choose=lambda refused: DEVICE_A if DEVICE_B in refused else DEVICE_B)
    result = play(scene, hub)
    assert result["state"] == "passed"
    assert [attempt["target"] for attempt in hub.attempts.values()] == [DEVICE_B, DEVICE_A]
    assert [attempt["state"] for attempt in hub.attempts.values()] == ["refused", "ended"]
    assert scene[DEVICE_B].world.started == []


def test_a_run_lost_after_its_start_is_never_run_again(scene: dict[str, Device]) -> None:
    """The attempt on `B` is lost right after its start: the run ends `error`/`vm_lost` and no second start is
    authorized, on `B` or anywhere."""

    class Losing(FakeHub):
        def _poll(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            answer = super()._poll(device, body)
            self.lose_after_start.add(answer["placement_id"])
            return answer

    hub = Losing(choose=lambda refused: DEVICE_B)
    result = play(scene, hub)
    assert (result["state"], result["reason"]) == ("error", "vm_lost")
    assert len(hub.started) == 1
    assert len(hub.attempts) == 1


def test_an_order_that_does_not_open_is_refused_and_nothing_runs(scene: dict[str, Device]) -> None:
    """`A` seals to a key `B` does not hold (a wrong key in `A`'s view): `B` refuses the transfer, nothing runs on `B`,
    and the hub places the run elsewhere."""
    hub = FakeHub(choose=lambda refused: DEVICE_A if DEVICE_B in refused else DEVICE_B)
    stranger = X25519PrivateKey.generate().public_key().public_bytes_raw()
    real = scene[DEVICE_B].keys

    scene[DEVICE_B].keys = lambda: Keys(kem=stranger, sig=real().sig)  # type: ignore[method-assign]
    result = play(scene, hub)
    assert result["state"] == "passed"
    assert [attempt["state"] for attempt in hub.attempts.values()] == ["refused", "ended"]
    assert scene[DEVICE_B].world.started == []

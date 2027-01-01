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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_cli.pg import create_database, drop_database
from agent_runner.crypto import ids
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationContext
from agent_runner.runplace import stream
from agent_runner.runplace.source import Keys, Source
from agent_runner.runplace.target import Target
from agent_runner.store.migrate import migrate
from agent_runner.store.pool import open_pool
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import jobs, manager
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import Store
from agent_runner.workvm.testrun import TestRuns as Runs

from .kit import START, World, session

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
    files: Callable[[WorkVms], Any] | None = None
    """The result files the device keeps (`resultfiles.Kept`, ADR-2488); None: none."""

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

    choose: Callable[[set[str]], str | None]
    """The target among the devices not refused for the operation (the test's stand-in for the hub's order); None: no
    device takes the run now."""
    attempts: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_operation: dict[str, str] = field(default_factory=dict)
    refused: dict[str, set[str]] = field(default_factory=dict)
    streams: dict[tuple[str, str], Ends] = field(default_factory=dict)
    started: dict[str, str] = field(default_factory=dict)
    """The start token of each operation's one started attempt (exactly once)."""
    records: int = 0
    lose_after_start: set[str] = field(default_factory=set)
    break_workspace: int = 0
    """Break this many workspace streams after their third record (a dropped connection)."""
    lose_results: bool = False
    """Hand no result record on (a result that never reaches the source)."""
    result_asks: int = 3
    """With `lose_results`: the asks after the end before the hub answers `result_expired`."""
    on_taken: Callable[[], None] | None = None
    """Called when the source's `T` passes (the test checks what the source recorded by then)."""
    cancels: list[str] = field(default_factory=list)
    tickets: set[str] = field(default_factory=set)
    """The tickets the source asked with."""
    closes: list[str] = field(default_factory=list)
    """The tickets that were closed."""

    def post_for(self, device: str) -> Callable[[str, Mapping[str, Any]], Any]:
        async def post(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            await asyncio.sleep(0)
            if path == "/v1/device/work-start":
                return self._close(body) if body["action"] == "close" else self._poll(device, body)
            if path == "/v1/device/run-placements/report":
                return self._report(device, body)
            if path == "/v1/device/run-placements/cancel":
                attempt = self.attempts[str(body["placement_id"])]
                self.cancels.append(str(body["reason"]))
                if attempt["state"] in ("placed", "accepted", "running"):
                    attempt["state"] = "cancelled"
                return {"state": attempt["state"]}
            raise AssertionError(path)

        return post

    def _close(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The ticket ends with its live attempt, whether its source knew that one or not."""
        self.closes.append(str(body["ticket"]))
        attempt = self.attempts.get(self.by_operation.get(str(body["operation_id"]), ""))
        if attempt is not None and attempt["state"] in ("placed", "accepted", "running"):
            attempt["state"] = "cancelled"
        return {"state": "closed"}

    def _poll(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        operation = str(body["operation_id"])
        self.tickets.add(str(body["ticket"]))
        current = self.by_operation.get(operation)
        ended = current is not None and self.attempts[current]["state"] in ("refused", "lost")
        if current is None or (ended and operation not in self.started):
            target = self.choose(self.refused.get(operation, set()))
            if target is None:
                return {"state": "unplaced", "reason": "busy"}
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
        reason = attempt.get("reason")
        if attempt["state"] == "ended" and self.lose_results:
            # the hub keeps a result open for `RESULT_KEEP`: here it has passed after a few asks
            attempt["asked"] = attempt.get("asked", 0) + 1
            if attempt["asked"] > self.result_asks:
                reason = "result_expired"
        return {
            "state": "placed",
            "placement_id": current,
            "device_id": attempt["target"],
            "placement_state": attempt["state"],
            "duplicate": False,
            "reason": reason,
            "outcome": attempt.get("outcome"),
        }

    def _report(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        attempt = self.attempts[str(body["placement_id"])]
        assert attempt["target"] == device
        event = body["event"]
        if attempt["state"] == "ended":  # as the hub: the time its result stays open (`RESULT_KEEP` after the end)
            return {"state": "ended", "go": False, "keep_until": attempt["keep_until"]}
        if attempt["state"] in ("refused", "lost", "cancelled"):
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
            attempt["keep_until"] = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
            return {"state": "ended", "go": False, "keep_until": attempt["keep_until"]}
        return {"state": attempt["state"], "go": event == "started"}

    def orders(self, device: str) -> list[dict[str, Any]]:
        return [
            {
                **attempt,
                "task_id": session().task_id,
                "org_id": session().org_id,
                "wg_id": session().wg_id,
                "expires_at": "2026-12-19T12:00:00.000Z",
            }
            for attempt in self.attempts.values()
            if attempt["target"] == device and attempt["state"] in ("placed", "accepted", "running")
        ]

    def connect(self, placement: str, phase: str, role: str) -> Any:
        """A phase's end, paired (`agent_runner.runplace.stream.Channel.connect` over the device socket in production);
        the records pass through in-memory queues, one end per role."""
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
                sent = 0

                async def send(self, message: bytes | str) -> None:
                    assert isinstance(message, bytes)
                    assert len(message) <= stream.RECORD_MAX
                    hub.records += 1
                    self.sent += 1
                    if phase == "workspace" and role == "source" and hub.break_workspace and self.sent == 3:
                        hub.break_workspace -= 1
                        await ends.queues[other].put("")  # the target's socket ends
                        raise ConnectionError("dropped")
                    if message[:1] == stream.RESULT and hub.lose_results:
                        return
                    if message[:1] == stream.TAKEN and hub.on_taken is not None:
                        hub.on_taken()
                    await ends.queues[other].put(message)

                async def recv(self) -> bytes | str:
                    return await ends.queues[role].get()

            try:
                yield End()
            finally:
                ends.joined.discard(role)
                if not ends.joined:
                    hub.streams.pop((placement, phase), None)

        return opened()


CLIENT = None
"""The channel of a device: unused, every end comes from the in-memory hub's `connect`."""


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


def ctx(operation: str = OP, params: Mapping[str, Any] | None = None) -> OperationContext:
    op: Any = SimpleNamespace(id=operation, actor_id=ACTOR)
    return OperationContext(
        context=None,
        operation=op,
        session=session(),
        params=dict(params or PARAMS),
        data={},
        attempt=1,
        env="env",
    )


def runs_of(device: Device, placed: Callable[[Any], Any] | None = None) -> Runs:
    vms = device.vms
    assert vms is not None
    return Runs(
        workvms=vms,
        store=Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log),
        poll_seconds=0.0,
        placed=placed,
        files=None if device.files is None else device.files(vms),
    )


@contextlib.asynccontextmanager
async def stores(
    devices: Mapping[str, Device], lifetimes: Mapping[str, Callable[[], Any]] | None = None
) -> AsyncIterator[None]:
    """Every device with its store open and its work VMs (`Device.vms`)."""
    pools = []
    try:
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
            device.vms.deps.default_cpus = lambda: 1  # the hub's default size in the device state (KONZEPT E-84)
            if lifetimes is not None and device.id in lifetimes:
                device.vms.deps.run_lifetime = lifetimes[device.id]
        yield
    finally:
        for db in pools:
            await db.close()


def target_of(devices: Mapping[str, Device], hub: FakeHub, device_id: str, runs: Runs) -> Target:
    """The device as a target over its `runs`."""
    keys = {found: device.keys() for found, device in devices.items()}
    device = devices[device_id]
    return Target(
        device=device_id,
        runs=runs,
        post=hub.post_for(device_id),
        client=CLIENT,
        peer_keys=lambda peer, _org: keys.get(peer),
        kem=device.kem,
        signing=device.signing,
        scratch=device.world.tmp,
        log=device.world.logs.append,
        connect=hub.connect,
        pause=0.01,
        report_seconds=0.05,
    )


@contextlib.asynccontextmanager
async def placing(
    devices: Mapping[str, Device],
    hub: FakeHub,
    source: str = DEVICE_A,
    targets: dict[str, Target] | None = None,
) -> AsyncIterator[Source]:
    """Every device as a target that follows its orders at `hub` (`targets`: these alone, which the test may replace
    meanwhile); the source of the runs of `source`."""
    keys = {device_id: device.keys() for device_id, device in devices.items()}
    if targets is None:
        targets = {device_id: target_of(devices, hub, device_id, runs_of(devices[device_id])) for device_id in devices}
    origin = devices[source]

    async def reconcile() -> None:
        while True:
            for device_id, target in list(targets.items()):
                target.follow(hub.orders(device_id))
            await asyncio.sleep(0.01)

    loop = asyncio.ensure_future(reconcile())
    try:
        yield Source(
            device=source,
            post=hub.post_for(source),
            client=CLIENT,
            peer_keys=lambda device, _org: keys.get(device),
            kem=origin.kem,
            signing=origin.signing,
            log=origin.world.logs.append,
            connect=hub.connect,
            poll=0.01,
            follow_poll=0.01,
        )
    finally:
        loop.cancel()
        for target in targets.values():
            for task in target.tasks.values():
                task.cancel()
        await asyncio.sleep(0.05)


def play(
    devices: dict[str, Device],
    hub: FakeHub | None,
    *,
    source: str = DEVICE_A,
    operation: str = OP,
    cancel_after: float | None = None,
    no_source: bool = False,
    params: Mapping[str, Any] | None = None,
    failing_source: bool = False,
    lifetimes: Mapping[str, Callable[[], Any]] | None = None,
) -> dict[str, Any]:
    """Run the scene's `test.run` once from `A`: placed through `hub`, or on `A` as built when `hub` is None;
    `lifetimes`: the hub's run VM lifetime (ADR-1849) per device, else none."""

    async def main() -> dict[str, Any]:
        async with stores(devices, lifetimes):
            if no_source:
                return await runs_of(devices[source], lambda _context: None).execute(ctx(operation, params))
            if hub is None:
                return await runs_of(devices[source]).execute(ctx(operation, params))
            async with placing(devices, hub, source) as placed:
                runs = runs_of(devices[source], lambda _context: FailingSource() if failing_source else placed)

                async def cancel() -> None:
                    assert cancel_after is not None
                    await asyncio.sleep(cancel_after)
                    runs.cancel(reason="session_ended", session_id=session().id)

                canceller = None if cancel_after is None else asyncio.ensure_future(cancel())
                try:
                    return await asyncio.wait_for(runs.execute(ctx(operation, params)), 60)
                finally:
                    if canceller is not None:
                        canceller.cancel()

    return asyncio.run(main())


def members(applied: list[tuple[str, Any]]) -> list[tuple[str, int, bytes]]:
    """The files the mirror applied in the VM: name, mode and content of every member (the archive's header times
    are not compared)."""
    import io  # noqa: PLC0415
    import tarfile  # noqa: PLC0415

    found = []
    for _root, packed in applied:
        raw = packed.read_bytes() if isinstance(packed, Path) else bytes(packed)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            for member in archive.getmembers():
                data = archive.extractfile(member)
                found.append((member.name, member.mode & 0o777, b"" if data is None else data.read()))
    return sorted(found)


def same(result: Mapping[str, Any]) -> dict[str, Any]:
    """What must not differ between one device, two devices and the built path."""
    return {key: result[key] for key in ("state", "exit_code", "summary", "log", "tail", "reason", "resources")}


def vm_runs(world: World) -> list[tuple[str, str]]:
    return [(vm["scope"], vm["delete_reason"]) for vm in world.vm_rows()] if hasattr(world, "vm_rows") else []


def test_two_devices_one_device_and_the_built_path_give_the_same_run(scene: dict[str, Device]) -> None:
    """V9: the same run on `B`, on `A` by the placed path and on `A` as built: the same result; the same workspace in
    the VM (every file, the uncommitted one included, and the executable bit); the row and the events only on `A`."""
    built = play(scene, None)
    applied_built = list(scene[DEVICE_A].world.helper.applied)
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
    assert members(applied_two) == members(applied_one) == members(applied_built)
    files = {name: (mode, data) for name, mode, data in members(applied_two) if name in WORKSPACE}
    assert files == {name: (0o755 if name in EXECUTABLE else 0o644, data) for name, data in WORKSPACE.items()}
    run_events = [body["state"] for _i, kind, body in scene[DEVICE_A].world.events if kind == "test.run"]
    assert run_events == ["running", "passed"] * 3
    assert not [kind for _i, kind, _b in scene[DEVICE_B].world.events if kind == "test.run"]


def test_a_placed_run_tells_its_session_why_it_waits_for_a_device(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run hands its source the way to its session (`manager.Deps.wait_said`), and the sentence ends with the
    placement."""
    heard: list[tuple[str, str | None]] = []
    monkeypatch.setattr(manager, "_no_wait_said", lambda operation, said, _end: heard.append((operation, said)))
    answers = iter([None])
    result = play(scene, FakeHub(choose=lambda refused: next(answers, DEVICE_B)))
    assert result["state"] == "passed"
    told = [said for operation, said in heard if operation == OP]
    assert len(told) == len(heard)
    assert told[0] is not None
    assert told[0].startswith("Waiting for a device that takes the test run: no device that has the disk for it")
    assert set(told[1:]) == {None}


def test_an_operation_that_joined_a_placed_run_hears_whether_it_runs(scene: dict[str, Device]) -> None:
    """Rule E-106, ADR-4759: the hub sees the attempt of the run's own operation, so the runner says nothing of it; an
    operation that joined the run has no attempt, and gets the word of the run - also one that joins while it runs."""
    said: list[tuple[str, str]] = []
    placeable, goes_on = asyncio.Event(), asyncio.Event()

    async def report(operation_id: str, word: str) -> None:
        said.append((operation_id, word))

    async def until(met: Callable[[], bool]) -> None:
        async with asyncio.timeout(30):
            while not met():
                await asyncio.sleep(0.01)

    async def main() -> list[dict[str, Any]]:
        async with stores(scene):
            vms = scene[DEVICE_B].vms
            assert vms is not None
            original = vms.deps.shell_for

            def shell_for(vm: Any) -> Any:
                call = original(vm)

                async def wrapped(argv: Any, **kwargs: Any) -> Any:
                    if argv[3] == "start":
                        await goes_on.wait()
                    return await call(argv, **kwargs)

                return wrapped

            vms.deps.shell_for = shell_for
            hub = FakeHub(choose=lambda refused: DEVICE_B if placeable.is_set() else None)
            async with placing(scene, hub) as placed:
                runs = runs_of(scene[DEVICE_A], lambda _context: placed)
                runs.report = report
                own = asyncio.ensure_future(runs.execute(ctx(OP)))
                await until(lambda: bool(runs.active))
                joined = asyncio.ensure_future(runs.execute(ctx(OP_TWO)))
                (active,) = runs.active.values()
                await until(lambda: OP_TWO in active.operations)
                assert said == []  # no device took the run yet: every one of them waits
                placeable.set()
                await until(lambda: bool(said))
                assert said == [(OP_TWO, "running")]
                late = asyncio.ensure_future(runs.execute(ctx(OP_ONE)))
                await until(lambda: OP_ONE in active.operations and len(said) > 1)
                assert said == [(OP_TWO, "running"), (OP_ONE, "running")]
                goes_on.set()
                async with asyncio.timeout(60):
                    return [await own, await joined, await late]

    results = asyncio.run(main())
    assert [result["state"] for result in results] == ["passed"] * 3
    assert len({result["run_id"] for result in results}) == 1
    assert OP not in {operation for operation, _word in said}


def test_the_target_applies_the_hub_s_lifetime_to_the_placed_run_s_vm(scene: dict[str, Device]) -> None:
    """ADR-1849 for a placed run: the target holds its VM, so the target reads the hub's lifetime and bounds it; the
    result the session's device records names that lifetime, as a run on the session's own device does."""
    from agent_runner.workvm.lifetime import Policy  # noqa: PLC0415

    policy = Policy(limit=5400, finalize=60, teardown=60)
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    result = play(scene, hub, lifetimes={DEVICE_B: lambda: policy})
    assert result["state"] == "passed"
    ((stored,),) = rows(scene[DEVICE_A], "SELECT result FROM runner.test_run")
    assert stored["lifetime"]["limit_seconds"] == 5400
    assert (stored["lifetime"]["reached"], stored["lifetime"]["cleanup"]) == (False, "deleted")


def test_a_target_that_cannot_apply_the_hub_s_lifetime_refuses_and_the_run_goes_elsewhere(
    scene: dict[str, Device],
) -> None:
    """A malformed lifetime on `B` refuses the attempt visibly (`decision_missing`) before any VM; the hub places the
    run on `A`, and it passes there."""
    from agent_runner.workvm import lifetime  # noqa: PLC0415

    def malformed() -> Any:
        raise lifetime.PolicyMissing("no object")

    hub = FakeHub(choose=lambda refused: DEVICE_A if DEVICE_B in refused else DEVICE_B)
    result = play(scene, hub, lifetimes={DEVICE_B: malformed})
    assert result["state"] == "passed"
    assert [attempt["state"] for attempt in hub.attempts.values()] == ["refused", "ended"]
    assert scene[DEVICE_B].world.started == []


def test_a_refusing_target_hands_the_run_to_the_next_device(scene: dict[str, Device]) -> None:
    """`B` has no room for the VM: it refuses, the hub places the run on `A`, and it passes there."""
    scene[DEVICE_B].world.free_mib = 1
    hub = FakeHub(choose=lambda refused: DEVICE_A if DEVICE_B in refused else DEVICE_B)
    result = play(scene, hub)
    assert result["state"] == "passed"
    assert [attempt["target"] for attempt in hub.attempts.values()] == [DEVICE_B, DEVICE_A]
    assert [attempt["state"] for attempt in hub.attempts.values()] == ["refused", "ended"]
    assert scene[DEVICE_B].world.started == []


@pytest.mark.parametrize(("code", "again"), [(jobs.CRYPT_FAILED, False), (EXIT_TIMEOUT, True)])
def test_a_run_whose_volume_does_not_open_says_so_and_goes_to_no_other_device(
    scene: dict[str, Device], code: int, again: bool
) -> None:
    """A refusal would make the hub start the run elsewhere without a word. The run ends unstarted instead, and its
    session reads which VM on which device failed, and whether to ask again."""
    scene[DEVICE_B].world.helper_fail["crypt"] = jobs.ShellResult(code, b"", False)
    hub = FakeHub(choose=lambda refused: DEVICE_A if DEVICE_B in refused else DEVICE_B)
    result = play(scene, hub)
    ((vm_id, *ended),) = rows(scene[DEVICE_B], "SELECT id::text, state, delete_reason FROM runner.workvm")
    said = manager.VOLUME_UNANSWERED if again else manager.VOLUME_FAILED
    where = f"the test VM {vm_id} on the device {DEVICE_B}"
    assert (result["state"], result["reason"]) == ("error", "start_failed")
    assert result["tail"] == said.format(where=where)
    assert ended == ["deleted", "run_ended"]
    assert [(attempt["target"], attempt["state"]) for attempt in hub.attempts.values()] == [(DEVICE_B, "ended")]
    assert scene[DEVICE_B].world.started == scene[DEVICE_A].world.started == []


@pytest.mark.parametrize("lacks", ["order", "workspace", "source-keys"])
def test_a_volume_failure_is_not_lost_when_the_order_does_not_arrive_either(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, lacks: str
) -> None:
    """Review 2 of #4639: the refused transfer was reported as a refusal, and the hub started the run elsewhere, as it
    did once a transfer that kept breaking was out of time. With the source's verified key it reads which volume
    failed; without one the run ends without a result, on no device."""
    scene[DEVICE_B].world.helper_fail["crypt"] = jobs.ShellResult(jobs.CRYPT_FAILED, b"", False)
    hub = FakeHub(choose=lambda refused: DEVICE_A if DEVICE_B in refused else DEVICE_B)
    if lacks == "order":  # sealed to a key `B` does not hold
        real, stranger = scene[DEVICE_B].keys, X25519PrivateKey.generate().public_key().public_bytes_raw()
        monkeypatch.setattr(scene[DEVICE_B], "keys", lambda: Keys(kem=stranger, sig=real().sig))
    elif lacks == "workspace":
        hub.break_workspace = 1_000_000  # every stream
    else:
        monkeypatch.setattr(Target, "_sealed", _nothing)  # it asks for the source's keys first
        hub.lose_results = True
    result = play(scene, hub)
    ((vm_id, *ended),) = rows(scene[DEVICE_B], "SELECT id::text, state, delete_reason FROM runner.workvm")
    assert ended == ["deleted", "run_ended"]
    if lacks != "source-keys":
        said = manager.VOLUME_FAILED.format(where=f"the test VM {vm_id} on the device {DEVICE_B}")
        assert (result["state"], result["reason"], result["tail"]) == ("error", "start_failed", said)
    else:
        assert (result["state"], result["reason"]) == ("error", "result_lost")
    assert [(attempt["target"], attempt["state"]) for attempt in hub.attempts.values()] == [(DEVICE_B, "ended")]
    assert scene[DEVICE_B].world.started == scene[DEVICE_A].world.started == []


async def _nothing(*_arguments: Any) -> None:
    return None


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


def rows(device: Device, query: str) -> list[tuple[Any, ...]]:
    import psycopg  # noqa: PLC0415

    with psycopg.connect(device.world.dsn, autocommit=True) as conn:
        return list(conn.execute(query))


def test_the_guest_session_s_vm_on_b_is_billed_to_it_and_goes_without_a_session_row(scene: dict[str, Device]) -> None:
    """B holds no row of A's session: the run VM on B is a `run` VM of that session and task (its billing key, as for a
    run on A), deleted `run_ended`; B keeps no run row, no event and no result once taken."""
    result = play(scene, FakeHub(choose=lambda refused: DEVICE_B))
    assert result["state"] == "passed"
    b = scene[DEVICE_B]
    assert rows(b, "SELECT count(*) FROM runner.session") == [(0,)]
    assert rows(b, "SELECT scope, session_id::text, task_id::text, state, delete_reason FROM runner.workvm") == [
        ("run", session().id, session().task_id, "deleted", "run_ended")
    ]
    assert rows(b, "SELECT count(*) FROM runner.test_run") == [(0,)]
    assert rows(b, "SELECT count(*) FROM runner.placed_result") == [(0,)]
    assert rows(scene[DEVICE_A], "SELECT count(*) FROM runner.workvm") == [(0,)]
    ((placement,),) = rows(scene[DEVICE_A], "SELECT placement_id::text FROM runner.test_run")
    assert placement is not None


def test_no_local_run_when_the_device_cannot_take_part(scene: dict[str, Device]) -> None:
    """The placed side cannot be built (no hub client, no identity): the run fails retryable, no VM starts on A."""
    from agent_runner.operations.extensions import OperationFailed  # noqa: PLC0415

    with pytest.raises(OperationFailed) as failed:
        play(scene, None, no_source=True)
    assert (failed.value.code, failed.value.retryable) == ("workvm_unavailable", True)
    assert rows(scene[DEVICE_A], "SELECT count(*) FROM runner.workvm") == [(0,)]
    assert scene[DEVICE_A].world.started == []


def test_a_size_the_source_cannot_hold_runs_on_a_target_that_can(scene: dict[str, Device]) -> None:
    """A's own limit is 2 cores: the built path refuses 8 cores, the placed path runs them on B (the hub judges B)."""
    import dataclasses  # noqa: PLC0415

    from agent_runner.operations.extensions import OperationFailed  # noqa: PLC0415

    a = scene[DEVICE_A].world
    a.settings = dataclasses.replace(a.settings, max_cpus=2)
    big = {**PARAMS, "cpus": 8}
    with pytest.raises(OperationFailed) as refused:
        play(scene, None, params=big)
    assert refused.value.code == "limit_exceeded"
    result = play(scene, FakeHub(choose=lambda refused: DEVICE_B), operation=OP_TWO, params=big)
    assert result["state"] == "passed"
    assert result["resources"]["cpus"] == 8


def test_a_dropped_workspace_stream_is_begun_again_and_runs_once(scene: dict[str, Device]) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B, break_workspace=2)
    result = play(scene, hub)
    assert result["state"] == "passed"
    assert len(scene[DEVICE_B].world.started) == 1
    assert any("transfer_broken" in line for line in scene[DEVICE_A].world.logs)


def test_the_target_drops_its_copy_only_after_the_source_recorded_the_result(scene: dict[str, Device]) -> None:
    """When `T` passes, A's run row holds the final result already: a restart after it loses nothing."""
    seen: list[list[tuple[Any, ...]]] = []
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    hub.on_taken = lambda: seen.append(rows(scene[DEVICE_A], "SELECT state FROM runner.test_run"))
    assert play(scene, hub)["state"] == "passed"
    assert seen == [[("passed",)]]


def test_a_cancel_while_the_run_runs_on_b_stops_it_there(scene: dict[str, Device]) -> None:
    """The session ends while the command runs on B: the hub hears it, B kills the job and its VM goes."""
    for device in scene.values():
        device.world.scripts["pytest -q"] = (b"running ...\n", "running", None)
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    result = play(scene, hub, cancel_after=0.5)
    assert (result["state"], result["reason"]) == ("cancelled", "cancelled")
    assert hub.cancels == ["session_ended"]
    assert rows(scene[DEVICE_B], "SELECT state, delete_reason FROM runner.workvm") == [("deleted", "run_ended")]


def test_a_result_that_never_arrives_ends_the_run_visibly(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The result never reaches A: once the hub answers that the result expired (`result_expired`, the hub's keep, rule
    E-76) the run ends `error`/`result_lost`, never a wait without end; the command ran once."""
    monkeypatch.setattr(stream, "PAIR_SECONDS", 0.5)
    hub = FakeHub(choose=lambda refused: DEVICE_B, lose_results=True)
    result = play(scene, hub)
    assert (result["state"], result["reason"]) == ("error", "result_lost")
    assert len(scene[DEVICE_B].world.started) == 1


def test_no_peer_text_reaches_a_log(scene: dict[str, Device]) -> None:
    """A refusal's text from the peer is not logged by the source (only that it was a refusal)."""
    hub = FakeHub(choose=lambda refused: DEVICE_A if DEVICE_B in refused else DEVICE_B)
    stranger = X25519PrivateKey.generate().public_key().public_bytes_raw()
    real = scene[DEVICE_B].keys
    scene[DEVICE_B].keys = lambda: Keys(kem=stranger, sig=real().sig)  # type: ignore[method-assign]
    play(scene, hub)
    lines = [line for line in scene[DEVICE_A].world.logs if "transfer_refused" in line]
    assert lines
    assert all(line.endswith("record=refused") for line in lines)
    assert not any("decrypt_failed" in line for line in scene[DEVICE_A].world.logs)


def test_a_result_kept_before_a_restart_is_offered_again_and_nothing_runs_again(scene: dict[str, Device]) -> None:
    """B kept the sealed result and restarted before the hub heard `ended` (or before A took it): the next pass
    reports `ended` again and offers the kept copy; A records it, then `T`; B starts no job and drops its copy."""
    from agent_runner.runplace import seal  # noqa: PLC0415
    from agent_runner.runplace.source import Order, _Follow  # noqa: PLC0415

    a, b = scene[DEVICE_A], scene[DEVICE_B]
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    placement = ids.uuid7()
    hub.attempts[placement] = {
        "placement_id": placement,
        "operation_id": OP,
        "session_id": session().id,
        "source": DEVICE_A,
        "target": DEVICE_B,
        "cpus": 2,
        "state": "running",
    }
    fields = seal.placement_fields(
        placement_id=placement, operation_id=OP, session_id=session().id, source=DEVICE_A, target=DEVICE_B
    )
    kept = {
        "state": "passed",
        "exit_code": 0,
        "duration_ms": 5,
        "ready_ms": 1,
        "summary": None,
        "log": None,
        "tail": "3 passed",
        "reason": None,
        "resources": None,
    }
    sealed = seal.seal_result(a.keys().kem, fields, kept)
    sig = seal.sign_result(b.signing, fields, sealed)
    keys = {device_id: device.keys() for device_id, device in scene.items()}
    recorded: list[Mapping[str, Any]] = []

    async def main() -> dict[str, Any] | None:
        db = await open_pool(b.world.dsn)
        try:
            async with db.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.placed_result (placement_id, operation_id, session_id, source, sealed, sig,"
                    " outcome, kept_at) VALUES (%s, %s, %s, %s, %s, %s, 'passed', %s)",
                    (placement, OP, session().id, DEVICE_A, sealed, sig, b.world.now),
                )
            target = Target(
                device=DEVICE_B,
                runs=runs_of_vms(WorkVms(b.world.deps(db))),
                post=hub.post_for(DEVICE_B),
                client=CLIENT,
                peer_keys=lambda device, _org: keys.get(device),
                kem=b.kem,
                signing=b.signing,
                scratch=b.world.tmp,
                log=b.world.logs.append,
                connect=hub.connect,
                pause=0.01,
            )
            source = Source(
                device=DEVICE_A,
                post=hub.post_for(DEVICE_A),
                client=CLIENT,
                peer_keys=lambda device, _org: keys.get(device),
                kem=a.kem,
                signing=a.signing,
                log=a.world.logs.append,
                connect=hub.connect,
            )
            target.follow([])  # the first pass after the start: `resume`
            order = Order(
                session_id=session().id,
                task_id=session().task_id,
                operation_id=OP,
                cpus=2,
                kind="unit",
                command="pytest -q",
                cwd="/workspace",
                timeout_seconds=60,
                digest="d",
            )

            async def record(result: Mapping[str, Any]) -> None:
                recorded.append(result)

            taken = await asyncio.wait_for(source._result(order, placement, DEVICE_B, record, follow=_Follow()), 10)
            for _ in range(100):
                if not target.kept:
                    break
                await asyncio.sleep(0.01)
            return taken
        finally:
            await db.close()

    taken = asyncio.run(main())
    assert taken is not None
    assert taken["tail"] == "3 passed"
    assert recorded == [taken]
    assert hub.attempts[placement]["state"] == "ended"
    assert b.world.started == []
    assert rows(b, "SELECT count(*) FROM runner.placed_result") == [(0,)]


def runs_of_vms(vms: WorkVms) -> Runs:
    return Runs(workvms=vms, store=Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log))


class FailingSource:
    """A source whose placement fails before any result (the hub away for good, a refused admission)."""

    unstarted = True

    async def run(self, run_id: str, order: Any, exported: Path, **_kwargs: Any) -> dict[str, Any]:
        from agent_runner.operations.extensions import OperationFailed  # noqa: PLC0415

        raise OperationFailed("timeout", retryable=True, message="No device could take the test run in time.")


def test_a_placement_that_fails_ends_the_run_start_failed_and_runs_nothing(scene: dict[str, Device]) -> None:
    """The source fails before a target's result (here without a named size: the hub's default is asked for): the run's
    row ends `error` (`start_failed`), the failure reaches the operation, and no VM starts on either device. The size
    is the hub's default of 1 core, judged by every class's table (the target's class decides at the hub)."""
    from agent_runner.operations.extensions import OperationFailed  # noqa: PLC0415

    params = {key: value for key, value in PARAMS.items() if key != "cpus"}
    with pytest.raises(OperationFailed) as failed:
        play(scene, FakeHub(choose=lambda refused: DEVICE_B), params=params, failing_source=True)
    assert (failed.value.code, failed.value.retryable) == ("timeout", True)
    kept = rows(scene[DEVICE_A], "SELECT state, result->>'reason', result->'unstarted' FROM runner.test_run")
    assert kept == [("error", "start_failed", True)]
    assert scene[DEVICE_A].world.started == scene[DEVICE_B].world.started == []


MODEL = {"models": ["model-a"], "max_tokens": 1000}


@dataclass
class RelayHub(FakeHub):
    """The hub with a central model relay (ADR-2970): it answers `alive` with a key by a grant sealed to it, as the
    executor issues it (`agent_runner.relay.runs.issue`), or that none serves (`online` False)."""

    online: bool = True
    asked: list[Any] = field(default_factory=list)
    """The `model` of each new ticket."""
    sealed: dict[str, dict[str, str]] = field(default_factory=dict)

    def _poll(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        self.asked.append(body.get("model"))
        return super()._poll(device, body)

    def _report(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        from agent_runner.relay import book as books  # noqa: PLC0415
        from agent_runner.relay import runs as grants  # noqa: PLC0415

        answer = dict(super()._report(device, body))
        if body.get("run_key") is None:
            return answer
        if not self.online:
            return {**answer, "relay": {"state": "unserved"}}
        placement, key = str(body["placement_id"]), str(body["run_key"])
        if placement not in self.sealed:
            of = books.Listed(session().id, "", "o", "w", key, "claude", None, None)
            run = grants.Listed(placement, key, ("model-a",), 1000, of)
            self.sealed[placement] = grants.issue(run, executor=DEVICE_A, relay=RELAY, now=START).item()
            return {**answer, "relay": {"state": "waiting"}}
        item = self.sealed[placement]
        return {**answer, "relay": {"state": "granted", "grant_id": item["grant_id"], "sealed": item["sealed"]}}


RELAY = "https://relay.example/relay/v1"

ITEMS = ["0193000a-0000-7000-8000-0000000000e2", "0193000a-0000-7000-8000-0000000000e1"]
VAULT = [
    {"item": ITEMS[0], "name": "API_KEY"},
    {"item": ITEMS[1], "name": "KEY_FILE", "as": "file"},
    {"item": ITEMS[0], "name": "AGAIN"},
]
SECRET = "canary-value-of-the-item"


@dataclass
class VaultHub(FakeHub):
    """The hub that keeps what each ask names as the run's vault items."""

    named: list[Any] = field(default_factory=list)

    def _poll(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        self.named.append(body.get("vault"))
        return super()._poll(device, body)


def test_a_run_names_its_vault_items_and_only_its_target_opens_them(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1776 section 5: every ask names the IDs of the items, each once; the session's device opens none, the target
    opens them in its VM's turn, and no value is in an ask, a log, a row, an event or the result."""
    import json  # noqa: PLC0415

    from agent_runner.vaultuse import vm as vault_vm  # noqa: PLC0415

    opened: list[tuple[str, list[Any], str, int]] = []

    async def precheck(_context: Any, _session: str, entries: Any, _tool: str) -> None:
        assert list(entries) == VAULT

    async def place(_context: Any, session_id: str, entries: Any, tool: str) -> list[vault_vm.Placed]:
        opened.append((session_id, list(entries), tool, len(hub.started)))
        return [vault_vm.Placed(entry["name"], entry.get("as", "env"), SECRET) for entry in entries]

    monkeypatch.setattr(vault_vm, "precheck", precheck)
    monkeypatch.setattr(vault_vm, "place", place)
    hub = VaultHub(choose=lambda refused: DEVICE_B)
    result = play(scene, hub, params={**PARAMS, "vault": VAULT})
    assert result["state"] == "passed"
    assert hub.named
    assert all(named == ITEMS for named in hub.named)
    assert opened == [(session().id, VAULT, "test_env", 1)]  # once, after the hub's `go`
    assert scene[DEVICE_A].world.started == []
    [started] = scene[DEVICE_B].world.started
    assert [(entry["name"], entry["as"]) for entry in started["vault"]] == [
        ("API_KEY", "env"),
        ("KEY_FILE", "file"),
        ("AGAIN", "env"),
    ]
    for device in scene.values():
        assert not any(SECRET in line for line in device.world.logs)
        assert SECRET not in json.dumps(device.world.events, default=str)
        assert SECRET not in json.dumps(rows(device, "SELECT to_jsonb(t) FROM runner.test_run t"), default=str)
    assert SECRET not in json.dumps(result)


def test_a_run_whose_target_is_refused_an_item_starts_no_command(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_runner.operations.extensions import CheckFailed  # noqa: PLC0415
    from agent_runner.vaultuse import vm as vault_vm  # noqa: PLC0415

    async def precheck(*_args: Any) -> None:
        return None

    async def place(*_args: Any) -> list[vault_vm.Placed]:
        raise CheckFailed("rights_denied", message=vault_vm.WORDS.reasons["vm"])

    monkeypatch.setattr(vault_vm, "precheck", precheck)
    monkeypatch.setattr(vault_vm, "place", place)
    result = play(scene, VaultHub(choose=lambda refused: DEVICE_B), params={**PARAMS, "vault": VAULT})
    assert (result["state"], result["reason"]) == ("error", "vault_refused")
    assert result["tail"] == vault_vm.WORDS.reasons["vm"]
    assert scene[DEVICE_A].world.started == scene[DEVICE_B].world.started == []


def test_a_run_without_vault_items_names_none(scene: dict[str, Device]) -> None:
    """The ask of a run without items is the one of before, which an older hub takes."""
    hub = VaultHub(choose=lambda refused: DEVICE_B)
    assert play(scene, hub)["state"] == "passed"
    assert set(hub.named) == {None}


def test_a_run_with_model_access_carries_a_grant_only_its_vm_can_open(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2970: the models and the limit go with the ticket, the VM's key with the target's report, and the sealed
    grant with the job; neither device's key opens it, and nothing of the token is in a log, a row or the result."""
    import json  # noqa: PLC0415

    from agent_runner.crypto import hpke  # noqa: PLC0415
    from agent_runner.crypto.encoding import b64u_decode  # noqa: PLC0415
    from agent_runner.crypto.errors import CryptoError  # noqa: PLC0415
    from agent_runner.relay import runs as grants  # noqa: PLC0415
    from agent_runner.runplace import modelaccess  # noqa: PLC0415

    monkeypatch.setattr(modelaccess, "POLL_SECONDS", 0.01)
    hub = RelayHub(choose=lambda refused: DEVICE_B)
    result = play(scene, hub, params={**PARAMS, "model": MODEL})
    assert result["state"] == "passed"
    assert hub.asked[0] == MODEL
    [started] = scene[DEVICE_B].world.started
    relay = started["relay"]
    [placement] = hub.sealed
    assert relay == {key: hub.sealed[placement][key] for key in ("placement_id", "grant_id", "sealed")}
    sealed, info = b64u_decode(relay["sealed"]), grants.info(placement)
    token = json.loads(hpke.open_(scene[DEVICE_B].world.helper.relay_key, info, sealed))["token"]
    for device in scene.values():
        with pytest.raises(CryptoError):
            hpke.open_(device.kem, info, sealed)
        assert not any(token in line for line in device.world.logs)
        assert token not in json.dumps(device.world.events, default=str)
        assert token not in json.dumps(rows(device, "SELECT to_jsonb(t) FROM runner.test_run t"), default=str)
    assert token not in json.dumps(result)


def test_a_run_whose_relay_is_away_says_so_and_starts_no_command(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_runner.runplace import modelaccess  # noqa: PLC0415

    monkeypatch.setattr(modelaccess, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(modelaccess, "WAIT_SECONDS", 0.05)
    hub = RelayHub(choose=lambda refused: DEVICE_B, online=False)
    result = play(scene, hub, params={**PARAMS, "model": MODEL})
    assert (result["state"], result["reason"], result["tail"]) == ("error", "start_failed", modelaccess.UNSERVED)
    assert scene[DEVICE_B].world.started == scene[DEVICE_A].world.started == []
    assert len(hub.attempts) == 1  # another device would meet the same relay
    assert rows(scene[DEVICE_B], "SELECT state, delete_reason FROM runner.workvm") == [("deleted", "run_ended")]


@dataclass
class RestartedHub(RelayHub):
    """The first attempt is bound to the key of a VM that went with its daemon's restart: every other key is refused as
    the hub refuses it (`agent_hub.runplace.relay`)."""

    def _report(self, device: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        from agent_runner.sync.http import HubRefusal  # noqa: PLC0415

        if body.get("run_key") is not None and body["placement_id"] == next(iter(self.attempts)):
            raise HubRefusal(409, "id_conflict")
        return super()._report(device, body)


def test_an_attempt_bound_to_the_key_of_a_lost_vm_goes_back_and_the_run_starts_on_a_new_one(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The target restarted between the key and the start: the attempt ends before `started`, so the operation's one
    start is still there for the next attempt."""
    from agent_runner.runplace import modelaccess  # noqa: PLC0415

    monkeypatch.setattr(modelaccess, "POLL_SECONDS", 0.01)
    hub = RestartedHub(choose=lambda refused: DEVICE_A if DEVICE_B in refused else DEVICE_B)
    result = play(scene, hub, params={**PARAMS, "model": MODEL})
    assert result["state"] == "passed"
    assert [(attempt["target"], attempt["state"]) for attempt in hub.attempts.values()] == [
        (DEVICE_B, "refused"),
        (DEVICE_A, "ended"),
    ]
    assert (scene[DEVICE_B].world.started, len(scene[DEVICE_A].world.started)) == ([], 1)
    assert any("cause=run_key_taken" in line for line in scene[DEVICE_B].world.logs)
    assert rows(scene[DEVICE_B], "SELECT state, delete_reason FROM runner.workvm") == [("deleted", "run_ended")]


def test_a_vm_that_cannot_open_its_grant_says_so(scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_runner.runplace import modelaccess  # noqa: PLC0415
    from agent_runner.workvm import testrun  # noqa: PLC0415
    from agent_runner.workvm.jobs import ShellResult  # noqa: PLC0415

    monkeypatch.setattr(modelaccess, "POLL_SECONDS", 0.01)
    scene[DEVICE_B].world.helper_fail["start"] = ShellResult(2, b"", False)
    result = play(scene, RelayHub(choose=lambda refused: DEVICE_B), params={**PARAMS, "model": MODEL})
    assert (result["state"], result["reason"]) == ("error", "start_failed")
    assert result["tail"] == testrun.MODEL_NOT_STARTED


def test_model_access_is_refused_on_a_run_the_hub_does_not_place(scene: dict[str, Device]) -> None:
    from agent_runner.operations.extensions import OperationFailed  # noqa: PLC0415
    from agent_runner.workvm import testrun  # noqa: PLC0415

    with pytest.raises(OperationFailed) as refused:
        play(scene, None, params={**PARAMS, "model": MODEL})
    assert (refused.value.code, refused.value.message) == ("params_invalid", testrun.MODEL_UNPLACED)
    assert scene[DEVICE_A].world.started == []


@pytest.mark.parametrize("hub_answers", [True, False], ids=["cancelled", "hub-away"])
def test_a_restart_of_the_session_device_ends_its_placed_run_and_cancels_the_attempt(
    scene: dict[str, Device], hub_answers: bool
) -> None:
    """A placed run still `running` on A when its daemon restarts ends `error` (`restart`) like every run, and A asks
    the hub to end its attempt (reason `restart`); a hub that does not answer is logged, the run still ends."""
    play(scene, FakeHub(choose=lambda refused: DEVICE_B))
    a = scene[DEVICE_A]
    ((placement,),) = rows(a, "SELECT placement_id::text FROM runner.test_run")
    cancelled: list[str] = []

    async def cancel(found: str) -> None:
        cancelled.append(found)
        if not hub_answers:
            raise ConnectionError("hub away")

    async def main() -> int | None:
        db = await open_pool(a.world.dsn)
        try:
            async with db.connection() as conn:
                await conn.execute("UPDATE runner.test_run SET state = 'running', result = NULL")
            vms = WorkVms(a.world.deps(db))
            runs = Runs(
                workvms=vms,
                store=Store(db=db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log),
                cancel_placement=cancel,
            )
            return await runs.reconcile()
        finally:
            await db.close()

    assert asyncio.run(main()) == 1
    assert cancelled == [placement]
    assert rows(a, "SELECT state, result->>'reason' FROM runner.test_run") == [("error", "restart")]
    failed = [line for line in a.world.logs if "placement_cancel_failed" in line]
    assert len(failed) == (0 if hub_answers else 1)

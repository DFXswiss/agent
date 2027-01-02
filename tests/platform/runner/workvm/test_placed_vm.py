"""The device a placed work VM runs on (ML-18; `agent_runner.workvm.placed_target`, its reconcile step
`work_placements` and the hint `work.call`).

The target is the runner's own `WorkVms` over the kit's fake Lima with real PostgreSQL; the session's calls come through
the runner's own `RemoteShell` over the hub's own `Channels` (`Hub` of `test_remote_calls_stream.py`), and `Reports`
answers `POST /v1/device/work-placements/report` as `agent_hub.workplace.store.report` does. The device asks for no
second work start ticket: `start_request` of the kit fails every test that sends one.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import random
import sys
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner import bulkio, sealfile
from agent_runner.crypto.encoding import format_time
from agent_runner.errors import RunnerError
from agent_runner.metrics import workvm as workvm_metrics
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace.source import Keys
from agent_runner.runplace.target import REPORT_TRIES
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import browser_helper, calls, hints, jobs, placed_target, reconcile, records, remote
from agent_runner.workvm.manager import PLACED_SCOPE, POOL_CPUS, START_WITHIN, WorkVms
from agent_runner.workvm.placed_target import PlacedTarget
from agent_runner.workvm.shell import EXIT_REFUSED
from agent_runner.workvm.work_cap import Cap

from ..runplace.test_stream_wiring import context as device_context
from .kit import TASK, WG, FakeLima, World, session
from .test_remote_calls_stream import ORG, PLACEMENT, SESSION, Hub
from .test_remote_processes import AGENT, ECHO
from .test_remote_shell import tar_of

OTHER = "0193002d-0000-7000-8000-0000000000d2"
AWAY = HubTransportError("hub_unreachable")
KEEP = timedelta(days=1)
"""How long a hub before ADR-5898 step 3 has the disk of a stopped placement kept (`Reports`). The device has no such
time."""


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path) -> World:
    return World(dsn=migrated_dsn, tmp=tmp_path)


class Reports:
    """The hub's answers to the reports of the target: the state after each event, unless `script` names the next
    answers of an event (a state, or the error the hub client raises). An answer `stopped` is one of a hub before
    ADR-5898 step 3 and names until when the disk is kept, as that hub does: from the first stop on, by the clock of the
    device (`carrier`), until the VM runs again. An attempt (`resumed_at`) that heard `stopped` hears nothing else but
    the end of its disk, a refused resume is `stopped` again, and only an attempt that reported `started` is
    `running`."""

    STATES: Mapping[str, str] = {
        "accepted": "accepted",
        "started": "running",
        "alive": "running",
        "stopped": "stopped",
        "ending": "ended",
        "ended": "ended",
        "refused": "refused",
    }

    def __init__(self, **script: Sequence[str | Exception]) -> None:
        self.script = {event: list(answers) for event, answers in script.items()}
        self.seen: list[dict[str, Any]] = []
        self.vms: WorkVms | None = None
        self.kept_until: datetime | None = None
        self.halted: set[str | None] = set()
        """The attempts that heard `stopped`."""

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        assert path == "/v1/device/work-placements/report"
        self.seen.append(dict(body))
        event, attempt = body["event"], body.get("resumed_at")
        served = any(seen["event"] == "started" and seen.get("resumed_at") == attempt for seen in self.seen)
        if event == "alive" and not served and attempt not in self.halted:
            return {"state": "placed"}  # a scripted renewal is one of the running placement
        answers = self.script.get(event)
        answer = answers.pop(0) if answers else self.answer(event, attempt)
        if isinstance(answer, Exception):
            raise answer
        if answer == "running":
            self.kept_until = None
        if answer == "stopped":
            self.halted.add(attempt)
        if answer != "stopped" or self.vms is None:
            return {"state": answer}
        self.kept_until = self.kept_until or self.vms.deps.now() + KEEP
        return {"state": answer, "kept_until": format_time(self.kept_until)}

    def answer(self, event: str, attempt: str | None) -> str:
        """The state after an event no script names."""
        over = attempt in self.halted or (event == "refused" and attempt is not None)
        return "stopped" if over and event != "ended" else self.STATES[event]

    def life(self) -> list[tuple[str, str | None]]:
        """The reported events with their reasons, without the renewals of the lease."""
        return [(body["event"], body.get("reason")) for body in self.seen if body["event"] != "alive"]


def order(state: str = "placed", *, cpus: int = 1, placement: str = PLACEMENT) -> dict[str, Any]:
    """An entry of `work_placements` (`agent_hub.workplace.store.orders`): a session of another device."""
    return {
        "placement_id": placement,
        "session_id": SESSION,
        "task_id": TASK,
        "org_id": ORG,
        "wg_id": WG,
        "source": "0193002d-0000-7000-8000-0000000000a1",
        "cpus": cpus,
        "state": state,
        "expires_at": "2026-12-26T12:00:00.000Z",
    }


def carrier(vms: WorkVms, reports: Reports, link: Hub | None = None) -> PlacedTarget:
    """The target over `vms`; `link` joins it to its session's device."""
    link = link or Hub()
    source = link.source

    def peer(device: str, org: str) -> Keys | None:
        return source.keys if (device, org) == (str(source.device_id), ORG) else None

    async def no_ticket(_body: Mapping[str, Any]) -> str:
        raise AssertionError("a placed VM asks for no second work start ticket")

    vms.deps.start_request = no_ticket
    reports.vms = vms
    link.target.calls = calls.Calls(link.target.channel, kem=link.target.kem, peer_keys=peer)
    return PlacedTarget(
        device=str(link.target.device_id),
        workvms=vms,
        calls=link.target.calls,
        post=reports.post,
        log=vms.deps.log,
        report_seconds=0.02,
        pause=0.001,
    )


def source_shell(link: Hub) -> remote.RemoteShell:
    """The session's side: its shell of the placed VM over the stream."""
    key = remote.new_key()
    opener = calls.source_opener(
        link.source.channel, link.fields(), key, target_kem=link.target.keys.kem, signing=link.source.signing
    )
    return remote.RemoteShell(opener, remote.RecordSeal(key, PLACEMENT))


async def until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not check():
            await asyncio.sleep(0.005)


async def started(target: PlacedTarget, reports: Reports) -> records.WorkVm:
    """The placement carried to `started`; its VM."""
    target.follow([order()])
    await until(lambda: ("started", None) in reports.life())
    (vm,) = await records.live(target.workvms.deps.db)
    return vm


async def served(world: World, target: PlacedTarget, reports: Reports) -> records.WorkVm:
    """`started` by a target that looked at its VM once and looks again only when told (`report_seconds`): the hub is
    not asked for the end of the placement when the VM idles meanwhile (`PlacedTarget._idled`)."""
    target.report_seconds = 60.0
    vm = await started(target, reports)
    await until(lambda: any("runner.workvm placed_started " in line for line in world.logs))
    return vm


async def over(target: PlacedTarget) -> None:
    """Every placement ended and the deletion the last pass began is done."""
    await until(lambda: all(task.done() for task in target.tasks.values()))
    if target.clearing is not None:
        await target.clearing


async def lost(world: World, vms: WorkVms) -> None:
    """The instance of the placement's VM is gone, and the slot pass finds it so: its row goes with it."""
    vm = await records.at_placement(vms.deps.db, PLACEMENT)
    assert vm is not None
    del world.instances[vm.lima_name]
    assert await vms.slot_pass() == [vm.id]
    found = await records.get(vms.deps.db, vm.id)
    assert found is not None
    assert (found.state, found.disk_proof) == ("deleted", records.GONE)


async def version(shell: remote.RemoteShell) -> int | None:
    return jobs.helper_version(await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64))


async def nothing_left(world: World, target: PlacedTarget, vm: records.WorkVm) -> None:
    """The device looks as before the placement: no instance, no live row, no scratch, no record of its calls."""
    vms = target.workvms
    assert world.instances == {}
    assert await records.live(vms.deps.db) == []
    assert list(world.tmp.iterdir()) == []
    assert target.calls.placed == {}
    assert (target.stops, target.owned, target.begun, target.boots) == ({}, {}, set(), {})
    assert vms.placed_deciding == set()
    assert vm.id not in vms.last_call
    assert vm.id not in vms.calls
    assert vm.id not in vms.placed_jobs
    assert vm.id not in vms.placed_processes


@pytest.mark.parametrize("same", [False, True], ids=["two-devices", "one-device"])
def test_a_placed_vm_serves_its_session_until_the_hub_lists_it_no_more(world: World, same: bool) -> None:
    """Obtained in the hub's size, `accepted`, `started`, the session's calls over the stream, then withdrawn: `ended`
    and nothing stays; a session of another device and one of this device take the same path (rule E-92)."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(same=same), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        assert (vm.scope, vm.cpus, vm.session_id, vm.task_id, vm.org_id) == (PLACED_SCOPE, 1, SESSION, TASK, ORG)
        shell = source_shell(link)
        world.now += timedelta(seconds=30)
        assert await version(shell) == jobs.HELPER_VERSION
        pushed = await shell(["sudo", "-n", jobs.HELPER, "apply", "."], stdin=b"workspace", timeout=10.0, limit=4096)
        assert pushed.returncode == 0
        assert world.helper.applied == [(".", b"workspace")]
        used = await records.get(vms.deps.db, vm.id)
        assert used is not None
        assert used.last_used_at == vms.last_call[vm.id] == world.now
        target.follow([order("running")])  # still listed: nothing changes
        assert await vms.slot_pass() == []  # its session has no row here: no reason to release it
        await until(lambda: any(seen["event"] == "alive" for seen in reports.seen))
        target.follow([])
        target.follow([])  # the first reason stays
        await over(target)
        await shell.close()
        assert reports.life() == [("accepted", None), ("started", None), ("ended", "withdrawn")]
        assert await records.delete_reason(vms.deps.db, vm.id) == "placement_ended"
        await nothing_left(world, target, vm)
        target.follow([])
        assert (target.tasks, target.over) == ({}, {})

    world.run(body)
    assert world.events == []  # the session's device writes the session's events


def test_the_scratch_files_of_a_placement_are_sealed_with_its_tasks_key(world: World) -> None:
    """The directory is bound to the task the hub's order names, the VM gets the input plain, and the binding goes with
    the placement."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        scratch = target.calls.placed[PLACEMENT].scratch
        assert sealfile.seal_for(scratch) == sealfile.task_seal(TASK)
        world.helper.pack = b"the packed workspace"
        shell = source_shell(link)
        helper = ["sudo", "-n", jobs.HELPER]
        await shell([*helper, "apply", "."], stdin=b"workspace", timeout=10.0, limit=4096)
        packed = await shell([*helper, "pack", "."], stdin=None, timeout=10.0, limit=4096)
        assert (world.helper.applied, packed.stdout) == ([(".", b"workspace")], b"the packed workspace")
        stored = [path.read_bytes() for path in scratch.rglob("*") if path.is_file()]
        assert len(stored) == 2
        assert all(raw.startswith(sealfile.MAGIC) and b"workspace" not in raw for raw in stored)
        target.follow([])
        await over(target)
        await shell.close()
        assert sealfile.seal_for(scratch) is None
        await nothing_left(world, target, vm)

    world.run(body)


def test_the_device_keeps_a_tasks_workspace_contents_after_the_placement(world: World) -> None:
    """The second push carries almost nothing over the stream, the VM gets it whole, and what stays after the end is
    sealed and goes with the task's wipe."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        await started(target, reports)
        shell = source_shell(link)
        workspace = tar_of({"big.bin": (0o644, random.Random(4).randbytes(3_000_000))})
        tar = world.tmp / "push.tar"
        tar.write_bytes(workspace)
        carried = [0]
        for _push in range(2):
            pushed = await shell(["sudo", "-n", jobs.HELPER, "apply", "."], stdin=tar, timeout=30.0, limit=4096)
            assert pushed.returncode == 0
            carried.append(sum(len(frame["data"]) for frame in link.data()))
        tar.unlink()
        assert world.helper.applied == [(".", workspace)] * 2
        assert carried[1] > len(workspace)
        assert carried[2] - carried[1] < 50_000
        target.follow([])
        await over(target)
        await shell.close()
        assert target.contents is not None
        assert target.contents.serving == {}
        (kept,) = world.tmp.iterdir()
        assert kept == target.contents.tasks[TASK].directory
        assert TASK in kept.name
        assert all(path.read_bytes().startswith(sealfile.MAGIC) for path in kept.iterdir())

    world.run(body)


@pytest.mark.parametrize(("late", "ran"), [(0, True), (1, False)], ids=["in-time", "too-late"])
def test_a_start_whose_vm_is_ready_too_late_starts_no_process(world: World, late: int, ran: bool) -> None:
    """Its source waits no longer and forgets the start later, so it may not run then; any other call goes on."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        await started(target, reports)
        ready = target._ready

        async def slow(*args: Any) -> records.WorkVm:
            world.now += timedelta(seconds=START_WITHIN + late)
            return await ready(*args)

        target._ready = slow  # type: ignore[assignment, method-assign]
        shell = target.calls.placed[PLACEMENT].shell
        argv = jobs.start_argv(jobs.new_job_id(), "/workspace", None)
        found = await shell(argv, stdin=jobs.start_input("make", [], None), timeout=30.0, limit=4096)
        assert found.returncode == (0 if ran else EXIT_REFUSED)
        assert len(world.started) == int(ran)
        assert bool(vms.placed_jobs) is ran
        looked = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(looked) == jobs.HELPER_VERSION
        target.follow([])
        await over(target)

    world.run(body)


@pytest.mark.parametrize(("late", "ran"), [(0, True), (1, False)], ids=["in-time", "too-late"])
@pytest.mark.parametrize("file", ["_input_file", "_output_file"])
def test_a_start_whose_file_opens_too_late_starts_no_process(
    world: World, monkeypatch: pytest.MonkeyPatch, file: str, late: int, ran: bool
) -> None:
    """The disk of the target hangs at a scratch file of the call. Its source waits no longer, and a later look finds no
    such job, so it is forgotten there: once the file opens, the command may not start any more."""
    make, opening, go = getattr(remote, file), threading.Event(), threading.Event()

    def held(*args: Any) -> Any:
        opening.set()
        assert go.wait(20)
        return make(*args)

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        shell, job, plain = source_shell(link), jobs.new_job_id(), vms.deps.shell_for

        def from_file(found: records.WorkVm) -> Any:
            async def call(argv: Sequence[str], *, stdin: Any, **options: Any) -> jobs.ShellResult:
                read = sealfile.read_bytes(stdin) if argv[3] == "start" else stdin  # the kit takes a start's as bytes
                return await plain(found)(argv, stdin=read, **options)

            return call

        vms.deps.shell_for = from_file

        async def known() -> bool:
            found = await shell(jobs.wait_argv(job, None, 4096, 0), stdin=None, timeout=10.0, limit=8192)
            return b"not_found" not in found.stdout

        assert await version(shell) == jobs.HELPER_VERSION
        argv, spec = jobs.start_argv(job, "/workspace", None), jobs.start_input("make", [], None)
        try:
            with monkeypatch.context() as patched:
                patched.setattr(remote, file, held)
                starting = asyncio.ensure_future(shell(argv, stdin=spec, timeout=30.0, limit=4096))
                await until(opening.is_set)
            world.now += timedelta(seconds=START_WITHIN + late)
            assert not await known()
        finally:
            go.set()
        assert (await starting).returncode == (0 if ran else EXIT_REFUSED)
        assert await known() is ran
        assert len(world.started) == int(ran)
        await shell.close()
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_start_that_waits_too_long_for_its_process_is_given_up(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The VM is ready, and the device has no process for the call (`spawner.RUNNING`): that wait is none of the time
    the VM's shell gives the command. Any other call has only its own time."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        await started(target, reports)
        plain, given_up = vms.deps.shell_for, list[str]()

        def waiting(found: records.WorkVm) -> Any:
            async def call(argv: Sequence[str], **kwargs: Any) -> jobs.ShellResult:
                try:
                    await asyncio.sleep(0.5)
                except asyncio.CancelledError:
                    given_up.append(argv[3])
                    raise
                return await plain(found)(argv, **kwargs)

            return call

        vms.deps.shell_for = waiting
        monkeypatch.setattr(placed_target, "START_WITHIN", 0.1)
        shell = target.calls.placed[PLACEMENT].shell
        argv = jobs.start_argv(jobs.new_job_id(), "/workspace", None)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(
                shell(argv, stdin=jobs.start_input("make", [], None), timeout=30.0, limit=4096), 10.0
            )
        looked = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(looked) == jobs.HELPER_VERSION
        assert (given_up, world.started, vms.placed_jobs) == (["start"], [], set())
        target.follow([])
        await over(target)

    world.run(body)


def test_a_vm_that_does_not_fit_is_refused_with_its_reason(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        async def refused(cpus: int = 1) -> list[tuple[str, str | None]]:
            reports = Reports()
            target = carrier(vms, reports)
            target.follow([order(cpus=cpus)])
            await over(target)
            target.follow([order(cpus=cpus)])  # still listed: never tried again, nothing reported again
            assert target.tasks == {}
            assert target.over == {PLACEMENT: None}
            return reports.life()

        world.free_mib = 0
        assert await refused() == [("refused", "workvm_unavailable")]
        world.free_mib = 1_000_000
        world.exhausted.add(ORG)
        assert await refused() == [("refused", "credit_exhausted")]
        world.exhausted.clear()
        # more than the device gives a VM the hub placed: the default limit of work VMs (8) without a bound of its own
        assert await refused(cpus=12) == [("refused", "limit_exceeded")]

        async def broken(*_: Any, **__: Any) -> records.WorkVm:
            raise KeyError("secret")

        vms.obtain = broken  # type: ignore[method-assign]
        assert await refused() == [("refused", "failed")]

    world.run(body)
    assert world.instances == {}
    assert [line for line in world.logs if "placed_failed" in line] == [
        f"runner.workvm placed_failed placement_id={PLACEMENT} error=KeyError"
    ]


@pytest.mark.parametrize("cpus", [2, 12])
def test_a_placed_vm_of_several_cores_starts_while_the_cap_holds_for_the_sessions(world: World, cpus: int) -> None:
    """The test VM of a `test.run` the hub placed with its cores (13-work-vm.md sections 12.0b and 12.2d): the size is
    the hub's decision, so neither its cap of the session scopes nor the default limit of work VMs (8) holds the VM of
    scope `placed`, only what the device gives a test VM (`Settings.run_max_cpus`). An ordinary work VM above one core
    still starts nowhere: the session's device refuses it before it asks the hub (`carrier` fails every ask)."""

    async def body(vms: WorkVms) -> None:
        vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([order(cpus=cpus)])
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        assert (vm.scope, vm.cpus) == (PLACED_SCOPE, cpus)
        for scope in ("task", "session"):
            with pytest.raises(OperationFailed) as refused:
                await vms.obtain(session(), scope=scope, cpus=2)
            assert refused.value.code == "vm_size_invalid"
        target.follow([])
        await over(target)
        assert reports.life() == [("accepted", None), ("started", None), ("ended", "withdrawn")]

    world.run(body)


@pytest.mark.parametrize("scope", ["task", "session", "browser", None])
def test_an_ordinary_placed_vm_above_the_cap_is_refused(world: World, scope: str | None) -> None:
    """The defect of #4329: the target held no placed VM to the cap, so an ordinary work VM above one core the hub
    placed started. While the hub names scopes (`work_start_scope`) an order of an ordinary scope, and one that names
    none, is an ordinary work VM: refused with `vm_size_invalid` before any VM is obtained."""

    async def body(vms: WorkVms) -> None:
        vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
        vms.deps.names_scope = lambda: True
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([{**order(cpus=2), **({"scope": scope} if scope else {})}])
        await over(target)
        assert reports.life() == [("refused", "vm_size_invalid")]
        assert await records.live(vms.deps.db) == []

    world.run(body)
    assert world.instances == {}


def test_an_ordinary_placed_vm_above_the_bound_of_work_vms_is_refused(world: World) -> None:
    """Without a cap an ordinary placed VM is held to the bound of this device's work VMs (8), not to the larger one
    of its test VMs."""

    async def body(vms: WorkVms) -> None:
        vms.deps.names_scope = lambda: True
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([{**order(cpus=12), "scope": "task"}])
        await over(target)
        assert reports.life() == [("refused", "limit_exceeded")]

    world.run(body)
    assert world.instances == {}


@pytest.mark.parametrize("cpus", [2, 12])
def test_a_placed_test_vm_named_so_starts_under_the_cap_and_is_sampled_as_one(world: World, cpus: int) -> None:
    """The order names the test VM (`scope` `run`): it starts with its cores under the cap of the session scopes, and
    its metric samples name the purpose `test_run` (to-do 01a2c18b) from its first row on, while it boots, until its
    end takes the entry out (Review 2 of #4367: the purpose was recorded only after the boot)."""

    async def body(vms: WorkVms) -> None:
        vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
        vms.deps.names_scope = lambda: True
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        boot = vms._boot
        booting: list[str | None] = []

        async def sampled(vm: records.WorkVm, phases: dict[str, float]) -> records.WorkVm:
            booting.extend(workvm_metrics.purpose_of(vms, row) for row in await records.live(vms.deps.db))
            return await boot(vm, phases)

        vms._boot = sampled  # type: ignore[method-assign]
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([{**order(cpus=cpus), "scope": "run"}])
        await until(lambda: ("started", None) in reports.life())
        assert booting == ["test_run"]
        (vm,) = await records.live(vms.deps.db)
        assert (vm.scope, vm.cpus) == (PLACED_SCOPE, cpus)
        assert vms.placed_scopes == {vm.id: "run"}
        assert workvm_metrics.purpose_of(vms, vm) == "test_run"
        assert workvm_metrics.purpose_of(vms, vm, ended=True) == "test_run"
        assert vms.placed_scopes == {}
        target.follow([])
        await over(target)

    world.run(body)


def test_a_placed_test_vm_is_sampled_as_one_after_a_restart_of_the_runner(world: World) -> None:
    """Review 2 of #4367: the purpose lived only in memory, so after a restart the VM was sampled `work`. The hub's
    list names the order's scope again, and the samples take it from there (`WorkVms.placed_orders`)."""

    async def body(vms: WorkVms) -> None:
        vms.deps.names_scope = lambda: True
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        reports = Reports()
        target = carrier(vms, reports)
        named = {**order(cpus=2), "scope": "run"}
        target.follow([named])
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        vms.placed_scopes.clear()  # what a new daemon holds in memory
        vms.placed_orders.clear()
        target.follow([named])
        assert workvm_metrics.purpose_of(vms, vm) == "test_run"
        target.follow([])
        await over(target)

    world.run(body)


def test_a_placed_test_vm_deleted_before_a_restart_claims_no_purpose_at_its_end(world: World) -> None:
    """Review 2 of #4367 (to-do 01a2c246-89bd-7522): a placed test VM deleted between two samples and followed by a
    restart had neither its scope (memory) nor its order (the hub lists the ended placement no more), and its end
    sample said `work`. It names no purpose then; a placed VM whose scope is known keeps it."""

    async def body(vms: WorkVms) -> None:
        vms.deps.names_scope = lambda: True
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([{**order(cpus=2), "scope": "run"}])
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        target.follow([])
        await over(target)
        gone = await records.get(vms.deps.db, vm.id)
        assert gone is not None
        assert gone.state == "deleted"
        vms.placed_scopes.clear()  # the restart: nothing in memory, and no order names the placement any more
        vms.placed_orders.clear()
        assert workvm_metrics.purpose_of(vms, gone, ended=True) is None
        vms.placed_scopes[vm.id] = "run"
        assert workvm_metrics.purpose_of(vms, gone, ended=True) == "test_run"

    world.run(body)


def test_an_ordinary_placed_vm_is_refused_when_the_cap_comes_while_it_is_prepared(world: World) -> None:
    """Review 2 of #4367: the target checked the order's scope only before the admission, whose tries and the boot
    checked the scope `placed` alone. A cap that comes after the VM's row was written ends the start before the VM
    boots: nothing started, and what the clone made is gone."""

    async def body(vms: WorkVms) -> None:
        vms.deps.names_scope = lambda: True
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        insert = vms._insert

        async def capped(row: records.WorkVm) -> records.WorkVm:
            inserted = await insert(row)
            vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
            return inserted

        vms._insert = capped  # type: ignore[method-assign]
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([{**order(cpus=2), "scope": "task"}])
        await over(target)
        assert reports.life() == [("refused", "vm_size_invalid")]
        assert await records.live(vms.deps.db) == []
        assert "start" not in {name for name, _ in world.calls}

    world.run(body)
    assert world.instances == {}


def test_an_ordinary_placed_vm_is_refused_when_the_cap_comes_during_its_clone(world: World) -> None:
    """Review 2 of #4367 (to-do 01a2c246-89bd-71a2): the last check of the order's scope came before the asynchronous
    clone, so a cap that came during it let the VM boot above it. The check is directly before `limactl start`, with no
    await between: the VM never starts, and the clone and the row go."""

    async def body(vms: WorkVms) -> None:
        vms.deps.names_scope = lambda: True
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        clone = vms._clone

        async def capped(lima: Any, probe: records.WorkVm) -> records.WorkVm:
            cloned = await clone(lima, probe)
            vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
            return cloned

        vms._clone = capped  # type: ignore[method-assign]
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([{**order(cpus=2), "scope": "task"}])
        await over(target)
        assert reports.life() == [("refused", "vm_size_invalid")]
        assert await records.live(vms.deps.db) == []
        names = [name for name, _ in world.calls]
        assert "clone" in names
        assert "start" not in names

    world.run(body)
    assert world.instances == {}


@pytest.mark.parametrize("named", [True, False])
def test_an_order_without_scope_follows_the_hub_that_sent_it(world: World, named: bool) -> None:
    """An order without `scope`: from a hub that names scopes an ordinary work VM (one core starts); from a hub before
    them the VM of #4329, held to the bound of the test VMs alone, whose two cores start. Either may be a test VM the
    hub placed before it took scopes, so neither claims a purpose in its samples (Review 2 of #4367, to-do
    01a2c246-89bd-7522; Review 1 of 0fec1c82): the first is held to the cap all the same."""

    async def body(vms: WorkVms) -> None:
        vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
        vms.deps.names_scope = lambda: named
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        reports = Reports()
        target = carrier(vms, reports)
        cpus = 1 if named else 2
        target.follow([order(cpus=cpus)])
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        assert vm.cpus == cpus
        assert vms.placed_scopes == ({vm.id: "task"} if named else {})
        assert vms.placed_orders == {}
        assert workvm_metrics.purpose_of(vms, vm) is None
        target.follow([])
        await over(target)

    world.run(body)


def test_a_test_vm_the_old_hub_placed_runs_on_unknown_through_the_release_of_the_hub(world: World) -> None:
    """Review 1 of 0fec1c82: a VM of two cores the hub before scopes placed runs; the new hub lists its order on, still
    without a scope, and the runner restarts its samples' view. It is never sampled `work` (its purpose stays unknown),
    and it is no VM above the cap that takes no job (`drained`): it may be a test VM, whose run goes on."""

    async def body(vms: WorkVms) -> None:
        vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
        vms.deps.names_scope = lambda: False
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)
        reports = Reports()
        target = carrier(vms, reports)
        listed = [order(cpus=2)]
        target.follow(listed)
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        assert workvm_metrics.purpose_of(vms, vm) is None
        vms.deps.names_scope = lambda: True  # the new hub
        target.follow(listed)
        assert vms.placed_orders == {}
        assert workvm_metrics.purpose_of(vms, vm) is None
        vms.placed_scopes.clear()  # as after a restart of the runner
        vms.placed_unnamed.clear()
        target.follow(listed)
        assert workvm_metrics.purpose_of(vms, vm) is None
        assert vms.drained(vm) is None
        (still,) = await records.live(vms.deps.db)
        assert (still.id, still.state, still.cpus) == (vm.id, "running", 2)
        target.follow([])
        await over(target)

    world.run(body)


@pytest.mark.parametrize("cpus", [1, 2])
def test_an_unnamed_order_obtained_under_the_new_hub_is_capped_and_claims_no_purpose(world: World, cpus: int) -> None:
    """An order without a scope that the new hub lists (a placement from before the scope) is an ordinary work VM: one
    within the cap starts, and its samples name no purpose, also at its end; one above the cap is refused
    `vm_size_invalid`, never starts and leaves no purpose behind (Review 1 of 10d5839b)."""

    async def body(vms: WorkVms) -> None:
        vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
        vms.deps.names_scope = lambda: True
        vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12)  # the bound of a test VM would let 2 through
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([order(cpus=cpus)])
        if cpus > 1:
            await over(target)
            assert reports.life() == [("refused", "vm_size_invalid")]
            assert await records.live(vms.deps.db) == []
            assert "start" not in {name for name, _ in world.calls}
            assert (vms.placed_scopes, vms.placed_unnamed) == ({}, set())
            return
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        assert (vms.placed_scopes, vms.placed_unnamed) == ({vm.id: "task"}, {vm.id})
        assert workvm_metrics.purpose_of(vms, vm) is None
        assert workvm_metrics.purpose_of(vms, vm, ended=True) is None
        assert (vms.placed_scopes, vms.placed_unnamed) == ({}, set())
        target.follow([])
        await over(target)

    world.run(body)


def test_a_failed_insert_of_a_placed_vm_leaves_no_purpose_behind(world: World) -> None:
    """Review 1 of 10d5839b: the purpose of a placed VM is registered just before its row is inserted
    (`placed_scopes`, `placed_unnamed`); an insert that fails takes it back (`WorkVms._unplaced`), so nothing of a VM
    that never had a row stays in the runner's memory. Red before: both entries stayed."""

    async def body(vms: WorkVms) -> None:
        vms.deps.names_scope = lambda: True

        async def failing(_row: records.WorkVm) -> records.WorkVm:
            raise RuntimeError("the insert failed")

        vms._insert = failing  # type: ignore[method-assign,assignment]
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([order(cpus=1)])  # no scope: both `placed_scopes` and `placed_unnamed` get an entry
        await until(lambda: any(event == "refused" for event, _ in reports.life()))
        await over(target)
        assert await records.live(vms.deps.db) == []
        assert (vms.placed_scopes, vms.placed_unnamed) == ({}, set())

    world.run(body)


def warm(vms: WorkVms) -> None:
    """A warm pool of one entry of `POOL_CPUS` cores, and the bound of a test VM that lets such a VM through."""
    vms.deps.names_scope = lambda: True
    vms.deps.settings = replace(vms.deps.settings, run_max_cpus=12, pool_size=1, slots=2)


def health_watched(vms: WorkVms, seen: list[tuple[str, str | None]]) -> None:
    """Every health check of a pool entry (`jobs.list_argv`) records the VM and the purpose a sample of its row would
    name at that moment (`purpose_of`)."""
    shell_for = vms.deps.shell_for

    def watched(vm: records.WorkVm) -> Any:
        shell = shell_for(vm)

        async def call(argv: Sequence[str], **kwargs: Any) -> Any:
            if list(argv) == list(jobs.list_argv()) and vm.scope == PLACED_SCOPE:
                seen.append((vm.id, workvm_metrics.purpose_of(vms, vm)))
            return await shell(argv, **kwargs)

        return call

    vms.deps.shell_for = watched


def test_a_placed_test_vm_from_the_warm_pool_names_its_purpose_while_its_health_is_checked(world: World) -> None:
    """To-do 01a2c306-b8b4-7b7e-841c-41ba1a97e642 of Review 2 of 10d5839b: the running row of a pool entry is visible
    from its assignment on, and a sample during the health check that follows read it without its purpose. The purpose
    is registered in the transaction of the row (`_from_pool`, `placed`), so the check already sees `test_run`. Red
    before: the sample named no purpose."""

    async def body(vms: WorkVms) -> None:
        warm(vms)
        assert await vms.pool_pass() == 1
        seen: list[tuple[str, str | None]] = []
        health_watched(vms, seen)
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([{**order(cpus=POOL_CPUS), "scope": "run"}])
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        assert any("pooled=1" in line for line in world.logs)
        assert seen[0] == (vm.id, "test_run")
        assert workvm_metrics.purpose_of(vms, vm) == "test_run"
        target.follow([])
        await over(target)

    world.run(body)


def test_an_unhealthy_placed_test_vm_from_the_warm_pool_keeps_its_purpose_for_its_end(world: World) -> None:
    """To-do 01a2c306-b8b4-7b7e-841c-41ba1a97e642: an unhealthy pool entry was deleted before its purpose was ever
    registered, so the sample of its end named none. Its purpose is there during the check, stays after the deletion
    for the sample of its end, which takes it out, and the start goes on cold with its cores. Red before: no purpose
    at the check and none at the end."""

    def heal(w: World) -> None:
        w.helper_fail.clear()

    async def body(vms: WorkVms) -> None:
        warm(vms)
        assert await vms.pool_pass() == 1
        seen: list[tuple[str, str | None]] = []
        health_watched(vms, seen)
        world.helper_fail["list"] = jobs.ShellResult(255, b"", False)
        world.on_sleep = heal
        reports = Reports()
        target = carrier(vms, reports)
        target.follow([{**order(cpus=POOL_CPUS), "scope": "run"}])
        await until(lambda: ("started", None) in reports.life())
        assert any("pool_unhealthy" in line for line in world.logs)
        pooled, purpose = seen[0]
        assert purpose == "test_run"
        gone = await records.get(vms.deps.db, pooled)
        assert gone is not None
        assert gone.state == "deleted"
        assert vms.placed_scopes.get(pooled) == "run"
        assert workvm_metrics.purpose_of(vms, gone, ended=True) == "test_run"
        assert pooled not in vms.placed_scopes
        (vm,) = await records.live(vms.deps.db)
        assert (vm.cpus, workvm_metrics.purpose_of(vms, vm)) == (POOL_CPUS, "test_run")
        target.follow([])
        await over(target)

    world.run(body)


@pytest.mark.parametrize("outcome", ["taken", "failed", "none"])
def test_a_pool_assignment_that_fails_or_takes_nothing_leaves_no_purpose_behind(
    world: World, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    """To-do 01a2c306-b8b4-7b7e-841c-41ba1a97e642: the purpose registered while the row of a pool entry is built goes
    again when the assignment raises - the entry was taken meanwhile (`workvm_exists`, a retryable failure) or the
    database failed - and none is registered when the pool has no entry. Red before: `_from_pool` took no `placed`."""

    async def body(vms: WorkVms) -> None:
        warm(vms)
        if outcome != "none":
            assert await vms.pool_pass() == 1
        image = await vms.available()
        assert image is not None
        registered: list[str] = []

        def placed(vm_id: str) -> None:
            vms.placed_scopes[vm_id] = "run"
            registered.append(vm_id)

        async def raising(_db: Any, _image: str, _memory: int, _disk: int, build: Callable[[str, int], Any]) -> Any:
            build("pooled", 0)
            raise RunnerError("workvm_exists") if outcome == "taken" else RuntimeError("the database failed")

        if outcome != "none":
            monkeypatch.setattr(records, "pool_assign", raising)
        call = vms._from_pool(session(), PLACED_SCOPE, POOL_CPUS, image, implicit=False, placed=placed)
        if outcome == "taken":
            with pytest.raises(OperationFailed):
                await call
        elif outcome == "failed":
            with pytest.raises(RuntimeError):
                await call
        else:
            assert await call is None
        assert len(registered) == (0 if outcome == "none" else 1)
        assert (vms.placed_scopes, vms.placed_unnamed) == ({}, set())

    world.run(body)


def test_a_placement_withdrawn_while_its_vm_boots_is_never_accepted(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        obtain, release = vms.obtain, asyncio.Event()
        made: list[records.WorkVm] = []

        async def slow(*args: Any, **kwargs: Any) -> records.WorkVm:
            made.append(await obtain(*args, **kwargs))
            await release.wait()
            return made[0]

        vms.obtain = slow  # type: ignore[method-assign]
        target.follow([order()])
        await until(lambda: bool(made))
        target.follow([])
        assert target.clearing is not None
        await target.clearing
        assert [found.state for found in await records.live(vms.deps.db)] == ["running"]  # its start still owns it
        release.set()
        await over(target)
        assert reports.life() == [("ended", "withdrawn")]
        await nothing_left(world, target, made[0])

    world.run(body)


@pytest.mark.parametrize(
    ("script", "life"),
    [
        ({"accepted": ["cancelled"]}, [("accepted", None), ("ended", "cancelled")]),
        ({"accepted": ["running"]}, [("accepted", None), ("ended", "restart")]),
        ({"started": ["lost"]}, [("accepted", None), ("started", None), ("ended", "lost")]),
        ({"alive": ["running", "cancelled"]}, [("accepted", None), ("started", None), ("ended", "cancelled")]),
        (
            {"alive": [HubRefusal(404, "not_found")]},
            [("accepted", None), ("started", None), ("ended", "gone")],
        ),
    ],
    ids=["cancelled", "started-before", "lost", "cancelled-while-it-runs", "unknown-at-the-hub"],
)
def test_a_placement_the_hub_ended_ends_here(
    world: World, script: dict[str, list[str | Exception]], life: list[tuple[str, str | None]]
) -> None:
    """The answer to a report that names an ended placement ends it at once, without the next desired state."""

    async def body(vms: WorkVms) -> None:
        reports = Reports(**script)
        target = carrier(vms, reports)
        target.follow([order()])
        await until(lambda: PLACEMENT in target.over)
        await over(target)
        assert reports.life() == life
        assert world.instances == {}
        assert target.calls.placed == {}

    world.run(body)


def test_a_refused_renewal_ends_no_running_placement(world: World) -> None:
    """Only `not_found` and a named end do: the next renewal follows, and the hub's lease decides."""

    async def body(vms: WorkVms) -> None:
        refusals = [HubRefusal(401, "unauthorized"), HubRefusal(403, "forbidden"), HubRefusal(400, "request_invalid")]
        reports = Reports(alive=refusals)
        target = carrier(vms, reports)
        vm = await started(target, reports)
        since = len(reports.seen)
        await until(lambda: len(reports.seen) >= since + 5)
        assert not reports.script["alive"]
        assert not target.stops[PLACEMENT].done()
        assert list(world.instances.values()) == ["Running"]
        target.follow([])
        await over(target)
        assert reports.life()[-1] == ("ended", "withdrawn")
        await nothing_left(world, target, vm)

    world.run(body)


def test_reports_are_asked_again_while_the_hub_is_away(world: World) -> None:
    """`accepted` and `started` are asked until the hub answers, or until the placement is to end meanwhile."""

    async def body(vms: WorkVms) -> None:
        reports = Reports(accepted=[AWAY, HubRefusal(503, "unavailable"), HubRefusal(429, "rate_limited"), "accepted"])
        target = carrier(vms, reports)
        await started(target, reports)
        assert reports.life() == [("accepted", None)] * 4 + [("started", None)]
        target.follow([])
        await over(target)

        silent = Reports(accepted=[AWAY] * 100_000)
        target = carrier(vms, silent)
        target.follow([order()])
        await until(lambda: len(silent.life()) > REPORT_TRIES)
        target.follow([])
        await over(target)
        assert silent.life()[-1] == ("ended", "withdrawn")

    world.run(body)
    assert world.instances == {}


def test_an_end_the_hub_did_not_answer_is_reported_again(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        reports = Reports(ended=[AWAY] * REPORT_TRIES)
        target = carrier(vms, reports)
        target.follow([order("running")])
        await over(target)
        assert reports.life() == [("ended", "restart")] * REPORT_TRIES
        assert target.over == {PLACEMENT: ("ended", "restart")}
        target.follow([order("running")])
        await over(target)
        assert reports.life() == [("ended", "restart")] * (REPORT_TRIES + 1)
        assert target.over == {PLACEMENT: None}
        target.follow([order("running")])
        assert target.tasks == {}
        target.follow([])
        assert target.over == {}

    world.run(body)


def test_a_restart_never_takes_a_running_placement_up_again(world: World) -> None:
    """The former daemon's VM goes with the work VM reconciliation, although its instance runs, and the hub hears
    `ended` with the reason `restart`: the calls that ran were known to that daemon only, so none runs twice. A
    placement that was not started yet is carried from its beginning."""

    async def body(vms: WorkVms) -> None:
        former = carrier(vms, Reports())
        left = await vms.obtain(former._holder(order()), scope=PLACED_SCOPE, cpus=1, hub_placed=True)
        assert list(world.instances.values()) == ["Running"]
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        assert await records.delete_reason(vms.deps.db, left.id) == "restart"
        assert world.instances == {}

        reports = Reports()
        target = carrier(fresh, reports)
        target.follow([order("running"), order("accepted", placement=OTHER)])
        await until(lambda: ("started", None) in reports.life())
        target.follow([])
        await over(target)

        def life(placement: str) -> list[tuple[str, str | None]]:
            found = [seen for seen in reports.seen if seen["placement_id"] == placement and seen["event"] != "alive"]
            return [(seen["event"], seen.get("reason")) for seen in found]

        assert life(PLACEMENT) == [("ended", "restart")]
        assert life(OTHER) == [("accepted", None), ("started", None), ("ended", "withdrawn")]

    world.run(body)
    assert world.instances == {}


def test_an_idle_vm_is_deleted_completely(world: World) -> None:
    """ADR-5898 step 3: nobody keeps the disk of an idle VM. The device stops it, the hub confirms the end at the next
    look, and no instance, disk, slot or scratch file is left; nothing else has to happen for it."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        vm = await started(target, reports)
        assert (await vms.slot_state()).held == 1
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert await vms.idle_pass() == [vm.id]
        await over(target)
        assert reports.life()[-2:] == [("ending", "idle"), ("ended", "idle")]
        await nothing_left(world, target, vm)
        state = await vms.slot_state()
        assert (state.held, state.stopped) == (0, 0)
        assert await vms.stopped_figures() == {"work_vms_stopped": 0, "work_vms_stopped_bytes": 0}

    world.run(body)


@pytest.mark.parametrize("kept_by", ["boundary", "call", "start"])
def test_an_idle_vm_stays_while_a_call_waits_for_it_or_the_boundary_fails(world: World, kept_by: str) -> None:
    """The hub is asked for the end only when nothing waits for the VM and the network boundary holds."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        vm = await served(world, target, reports)
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert await vms.idle_pass() == [vm.id]
        before, one = reports.life(), Counter({vm.id: 1})
        if kept_by == "boundary":
            world.boundary = False
        elif kept_by == "call":
            vms.calls += one
        else:
            vms.resuming += one
        await target._idled(PLACEMENT, vm)
        assert reports.life() == before
        assert list(world.instances.values()) == ["Stopped"]
        world.boundary = True
        vms.calls -= one
        vms.resuming -= one
        await target._idled(PLACEMENT, vm)
        await over(target)
        assert reports.life()[len(before) :] == [("ending", "idle"), ("ended", "idle")]
        await nothing_left(world, target, vm)

    world.run(body)


def test_an_idle_vm_stops_starts_at_a_call_before_the_hub_was_asked_and_goes_with_its_end(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        shell = source_shell(link)

        async def state() -> str:
            found = await records.get(vms.deps.db, vm.id)
            assert found is not None
            return found.state

        idle = timedelta(seconds=world.settings.idle_seconds + 1)
        world.now += idle
        assert await version(shell) == jobs.HELPER_VERSION
        assert await vms.idle() == []  # the call was its last use; whether its session works is not known here
        assert await vms.idle_pass() == []
        world.now += idle
        assert [found.id for found in await vms.idle()] == [vm.id]
        assert await vms.idle_pass() == [vm.id]
        assert await state() == "stopped"
        opened = len(world.volumes)
        versions = list(await asyncio.gather(version(shell), version(shell)))  # side by side: one start
        assert versions == [jobs.HELPER_VERSION] * 2
        assert await state() == "running"
        assert world.volumes[opened:] == [world.volumes[0]]  # the task volume again, with the same key

        world.now += idle
        assert await vms.idle_pass() == [vm.id]
        world.exhausted.add(ORG)
        with pytest.raises(remote.CallFailed):
            await version(shell)
        assert await state() == "stopped"  # never started without the organization's credit
        assert vm.id not in vms.calls
        assert not target.tasks[PLACEMENT].done()  # a stopped VM is no end

        assert await vms.idle_pass() == []  # its placement runs: only the hub ends it
        await target._idled(PLACEMENT, vm)
        await over(target)
        await shell.close()
        assert reports.life()[-2:] == [("ending", "idle"), ("ended", "idle")]
        await nothing_left(world, target, vm)

    world.run(body)
    assert world.events == []


def test_the_job_list_of_a_stopped_vm_neither_starts_nor_uses_it(world: World) -> None:
    """The source's idle pass asks for the job list just when both devices count the VM as unused: a stopped VM answers
    that no job runs, stays stopped and keeps its last use."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        shell = source_shell(link)
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert await vms.idle_pass() == [vm.id]
        before = await records.get(vms.deps.db, vm.id)
        assert before is not None
        assert before.state == "stopped"
        world.now += timedelta(seconds=5)
        answer = await shell(jobs.list_argv(), stdin=None, timeout=10.0, limit=jobs.LIST_LIMIT)
        assert jobs.parse_list(answer) == []
        assert await records.get(vms.deps.db, vm.id) == before
        assert vm.id not in vms.calls
        await shell.close()
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("asked", ["list", "version"])
def test_a_job_list_during_a_stop_does_not_start_the_vm_again(
    world: World, monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    """The request comes while Lima stops the VM and waits for that stop: the job list is empty then, the VM stays
    stopped and its last use stays, while a real call starts the VM again."""
    stopping, go, stop = threading.Event(), threading.Event(), FakeLima.stop

    def held(self: FakeLima, name: str) -> None:
        stopping.set()
        assert go.wait(10)
        stop(self, name)

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        shell = source_shell(link)
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        monkeypatch.setattr(FakeLima, "stop", held)
        idling = asyncio.ensure_future(vms.idle_pass())
        try:
            await until(stopping.is_set)
            argv = jobs.list_argv() if asked == "list" else jobs.version_argv()
            asking = asyncio.ensure_future(shell(argv, stdin=None, timeout=10.0, limit=jobs.LIST_LIMIT))
            await until(lambda: bool(vms._lock(vm.id)._waiters))  # it met the stop, not the stopped VM
        finally:
            go.set()
        assert await idling == [vm.id]
        answer = await asking
        found = await records.get(vms.deps.db, vm.id)
        assert found is not None
        if asked == "list":
            assert jobs.parse_list(answer) == []
            assert (found.state, found.last_used_at) == ("stopped", vm.last_used_at)
        else:
            assert jobs.helper_version(answer) == jobs.HELPER_VERSION
            assert (found.state, found.last_used_at) == ("running", world.now)
        assert vm.id not in vms.calls
        await shell.close()
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_the_volume_of_a_placed_vm_opens_with_its_own_devices_key(world: World) -> None:
    """The source's `crypt` brings a key of the source's own VM ID, which does not open the volume the target made (a
    reboot inside the VM ended every later call in `key_mismatch`): the target opens it with its own key, and the source
    hears what the helper said."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        shell = source_shell(link)
        own = world.volumes[-1]
        opened = len(world.volumes)

        async def crypt() -> int:
            foreign = bytes(range(64))
            result = await shell(jobs.crypt_argv(vm.disk_gib), stdin=foreign, timeout=10.0, limit=4096)
            return result.returncode

        assert await crypt() == 0
        assert world.volumes[opened:]
        assert set(world.volumes[opened:]) == {own}
        world.helper_fail["crypt"] = jobs.ShellResult(3, b"", False)
        assert await crypt() not in (0, jobs.UNKNOWN_COMMAND)
        world.helper_fail["crypt"] = jobs.ShellResult(jobs.UNKNOWN_COMMAND, b"", False)  # an older work image
        assert await crypt() == jobs.UNKNOWN_COMMAND
        await shell.close()
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("stopped", [False, True], ids=["running", "stopped"])
@pytest.mark.parametrize("code", [jobs.CRYPT_FAILED, EXIT_TIMEOUT, EXIT_REFUSED, remote.LOST])
def test_the_source_hears_why_the_volume_of_a_placed_vm_did_not_open(world: World, code: int, stopped: bool) -> None:
    """A VM that gave its own device no answer is not one that reported a failure, and the other way round: the source
    hears the code of the target's call, also when the volume fails while the call starts the stopped VM again."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        shell = source_shell(link)
        if stopped:
            world.now += timedelta(seconds=world.settings.idle_seconds + 1)
            assert await vms.idle_pass() == [vm.id]
        world.helper_fail["crypt"] = jobs.ShellResult(code, b"", False)
        result = await shell(jobs.crypt_argv(vm.disk_gib), stdin=bytes(64), timeout=10.0, limit=4096)
        assert (result.returncode, result.stdout, result.truncated) == (code, b"", False)
        assert result.lost is None  # the answer came: the code is the target's own call, not a broken stream
        await shell.close()
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("code", [jobs.CRYPT_FAILED, EXIT_TIMEOUT])
def test_a_volume_that_does_not_open_at_the_start_is_heard_by_the_session(world: World, code: int) -> None:
    """The placement is not refused, which the hub would answer with another start that nobody hears of: it goes on, the
    session's first call hears the code of this device's own call, and the next one opens the volume of the same VM."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        world.helper_fail["crypt"] = jobs.ShellResult(code, b"", False)
        vm = await started(target, reports)
        del world.helper_fail["crypt"]
        assert (reports.life(), world.volumes) == ([("accepted", None), ("started", None)], [])
        shell = source_shell(link)

        async def crypt() -> jobs.ShellResult:
            return await shell(jobs.crypt_argv(vm.disk_gib), stdin=bytes(64), timeout=10.0, limit=4096)

        heard = await crypt()
        assert (heard.returncode, heard.stdout, heard.lost) == (code, b"", None)
        assert world.volumes == []
        assert (await crypt()).returncode == 0
        assert {opened for opened, *_ in world.volumes} == {vm.id}  # opening an open volume again changes nothing
        await shell.close()
        target.follow([])
        await over(target)
        assert reports.life()[2:] == [("ended", "withdrawn")]
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_placed_browser_ends_only_with_its_source(world: World) -> None:
    """A browser's VM belongs to its browser session, whose idle time the source keeps (`browser.open` takes up to an
    hour): the target's idle passes leave it, also as a VM that gives way, until the placement ends. A browser that did
    not start makes no such VM."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        plain, code = vms.deps.shell_for, 1

        def with_browser(found: records.WorkVm) -> Any:
            async def call(argv: Sequence[str], **kwargs: Any) -> jobs.ShellResult:
                if argv[2] == browser_helper.HELPER:
                    return jobs.ShellResult(code, b"{}", False)
                return await plain(found)(argv, **kwargs)

            return call

        vms.deps.shell_for = with_browser
        shell = source_shell(link)
        idle = timedelta(seconds=world.settings.idle_seconds + 1)

        async def selftest() -> int:
            return (await shell(browser_helper.selftest_argv(), stdin=None, timeout=10.0, limit=4096)).returncode

        assert await selftest() == 1
        world.now += idle
        assert [found.id for found in await vms.idle()] == [vm.id]
        code = 0
        assert await selftest() == 0
        world.now += idle
        assert await vms.idle() == []
        assert await vms.idle_pass() == []
        await vms.health_pass()
        assert vms.placed_browsers == {vm.id}
        await shell.close()
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)
        assert vms.placed_browsers == set()

    world.run(body)


def test_a_placed_vm_whose_end_was_not_confirmed_starts_again_at_the_next_call(world: World) -> None:
    """Review 1 of #3189: left `stopping`, it was reported gone. The next call ends it, and is refused while that
    fails."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        shell = source_shell(link)

        async def state() -> str:
            found = await records.get(vms.deps.db, vm.id)
            assert found is not None
            return found.state

        await records.update(vms.deps.db, vm.id, state="stopping")
        world.fail = {"halt"}
        with pytest.raises(remote.CallFailed):
            await version(shell)
        assert await state() == "stopping"
        world.fail = set()
        assert await version(shell) == jobs.HELPER_VERSION
        assert await state() == "running"
        assert [name for name, _ in world.calls].count("halt") == 2
        await shell.close()
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_the_vm_of_a_closed_task_goes_with_its_placement(world: World) -> None:
    """The hub ends the placement of a closed task: the end of the task on this device deletes no disk by itself."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        vm = await started(target, reports)
        assert await vms.close_task(TASK) == []
        assert not target.stops[PLACEMENT].done()
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        reports.script["alive"] = ["cancelled"]
        await over(target)
        assert reports.life()[-1] == ("ended", "cancelled")
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_process_that_outlives_its_vm_leaves_no_last_use(world: World) -> None:
    """The VM is deleted while a long-lived process still counts as its use: the end of the process comes after the
    deletion and keeps no time of the VM that went."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        plain = vms.deps.shell_for
        vms.deps.shell_for = lambda found: Machine(plain(found), [])
        shell = source_shell(link)
        relay = await shell.spawn(AGENT)
        await echoed(relay)
        await lost(world, vms)
        await over(target)
        assert await asyncio.wait_for(relay.wait(), 10.0) == remote.LOST
        await shell.close()
        assert reports.life()[-1] == ("ended", "failed")
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_call_that_still_runs_ends_with_its_placement(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        hung: list[str] = []

        def hanging(found: records.WorkVm) -> Any:
            async def call(argv: Sequence[str], **kwargs: Any) -> jobs.ShellResult:
                if argv[3] == "version":
                    hung.append(argv[3])
                    await asyncio.Event().wait()
                return await world.helper(found, argv, **kwargs)

            return call

        vms.deps.shell_for = hanging
        shell = source_shell(link)
        waiting = asyncio.ensure_future(version(shell))
        await until(lambda: hung == ["version"])
        assert vms.calls[vm.id] == 1
        server = target.calls.server(PLACEMENT)
        assert server is not None
        target.follow([])
        await over(target)
        assert server.running == {}
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        await shell.close()
        assert reports.life()[-1] == ("ended", "withdrawn")
        await nothing_left(world, target, vm)

    world.run(body)


class Machine:
    """The shell of the world's VM whose long-lived processes are the Python program `ECHO`."""

    def __init__(self, shell: Any, started: list[list[str]]) -> None:
        self.shell, self.started = shell, started

    def argv(self, argv: Sequence[str]) -> list[str]:
        self.started.append(list(argv))
        return [sys.executable, "-c", ECHO]

    async def __call__(self, argv: Sequence[str], **options: Any) -> jobs.ShellResult:
        found: jobs.ShellResult = await self.shell(argv, **options)
        return found


async def echoed(process: Any) -> None:
    process.stdin.write(b"one\n")
    await process.stdin.drain()
    assert await asyncio.wait_for(process.stdout.readuntil(b"\n"), 10.0) == b"one\n"


def test_a_long_lived_process_keeps_its_vm_in_use_and_ends_with_its_placement(world: World) -> None:
    """The relay of a job, as a watched browser or its screen: it starts a stopped VM like a call, runs through the VM's
    own shell, and the VM does not idle while it lives; it ends with the placement."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        plain, begun = vms.deps.shell_for, list[list[str]]()
        vms.deps.shell_for = lambda found: Machine(plain(found), begun)
        shell = source_shell(link)
        idle = timedelta(seconds=world.settings.idle_seconds + 1)
        world.now += idle
        assert await vms.idle_pass() == [vm.id]

        relay = await shell.spawn(AGENT)
        assert [found.state for found in await records.live(vms.deps.db)] == ["running"]
        assert (begun, vms.last_call[vm.id]) == ([AGENT], world.now)
        assert vm.id not in vms.calls
        await echoed(relay)
        world.now += idle
        assert await vms.idle() == []
        assert await vms.idle_pass() == []

        relay.kill()
        await asyncio.wait_for(relay.wait(), 10.0)
        server = target.calls.server(PLACEMENT)
        assert server is not None
        await until(lambda: server.processes == 0)
        world.now += idle
        assert [found.id for found in await vms.idle()] == [vm.id]  # nothing uses it any more

        last = await shell.spawn(AGENT)
        await echoed(last)
        target.follow([])
        await over(target)
        assert server.processes == 0
        assert await asyncio.wait_for(last.wait(), 10.0) == remote.LOST
        await shell.close()
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_vm_with_a_live_process_stays_while_the_look_at_its_row_is_delayed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store answers the target's look at the VM only long after the idle time of its last call: whether the VM is
    in use never depends on that look. The end of the process is its last use."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        plain = vms.deps.shell_for
        vms.deps.shell_for = lambda found: Machine(plain(found), [])
        shell = source_shell(link)
        relay = await shell.spawn(AGENT)
        looking, answer = asyncio.Event(), asyncio.Event()

        async def delayed(*args: Any) -> records.WorkVm | None:
            looking.set()
            await answer.wait()
            return await records.get(*args)

        with monkeypatch.context() as patched:
            patched.setattr(placed_target, "records", SimpleNamespace(**{**vars(records), "get": delayed}))
            await asyncio.wait_for(looking.wait(), 10.0)
            world.now += timedelta(seconds=world.settings.idle_seconds + 1)
            assert await vms.idle() == []
            assert await vms.idle_pass() == []
            assert not await vms.stop(vm, reason="idle")  # the look under the VM's lock
            await echoed(relay)

            ended = world.now
            relay.kill()
            await asyncio.wait_for(relay.wait(), 10.0)
            await until(lambda: vm.id not in vms.placed_processes)
            row = await records.get(vms.deps.db, vm.id)
            assert row is not None
            assert row.last_used_at == vms.last_call[vm.id] == ended
            world.now += timedelta(seconds=world.settings.idle_seconds - 1)
            assert await vms.idle_pass() == []
            world.now += timedelta(seconds=1)
            assert await vms.idle_pass() == [vm.id]
            answer.set()
        target.follow([])
        await over(target)
        await shell.close()
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_process_started_while_the_idle_pass_looks_keeps_its_vm(world: World) -> None:
    """The pass counted the VM as unused and asks for its jobs; before the answer a person opens a process there, which
    is no call in progress and in no job list."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        plain, listed, relays = vms.deps.shell_for, vms._jobs, list[Any]()
        vms.deps.shell_for = lambda found: Machine(plain(found), [])
        shell = source_shell(link)

        async def busy_meanwhile(vm: records.WorkVm) -> list[dict[str, Any]]:
            relays.append(await shell.spawn(AGENT))
            await until(lambda: vm.id not in vms.calls)
            return await listed(vm)

        vms._jobs = busy_meanwhile  # type: ignore[method-assign]
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert await vms.idle_pass() == []
        assert [found.state for found in await records.live(vms.deps.db)] == ["running"]
        (relay,) = relays
        await echoed(relay)
        target.follow([])
        await over(target)
        await shell.close()
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_vm_stays_while_the_input_of_a_call_moves_on_and_stops_once_it_stands_still(world: World) -> None:
    """No call runs in the VM while its input travels: every piece is a use, and the last one ages like any other."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        shell = source_shell(link)
        assert await version(shell) == jobs.HELPER_VERSION  # the stream brought the key
        server = target.calls.server(PLACEMENT)
        assert server is not None
        pieces: remote.Input = asyncio.Queue()
        storing = asyncio.ensure_future(server._stored(pieces))
        for _ in range(3):
            world.now += timedelta(seconds=world.settings.idle_seconds - 1)
            pieces.put_nowait((b"piece", True))
            await until(lambda: vms.last_call[vm.id] == world.now)
            assert vm.id not in vms.calls
            assert await vms.idle_pass() == []
        world.now += timedelta(seconds=world.settings.idle_seconds)
        assert await vms.idle_pass() == [vm.id]
        pieces.put_nowait(None)
        with pytest.raises(EOFError):
            await storing
        target.follow([])
        await over(target)
        await shell.close()
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_vm_stays_while_the_output_of_a_call_moves_on(world: World) -> None:
    """The call ended in the VM and its large answer travels for longer than the idle time."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        shell = source_shell(link)
        assert await version(shell) == jobs.HELPER_VERSION  # the stream brought the key
        server = target.calls.server(PLACEMENT)
        assert server is not None
        answer, stopped = server._answer, list[list[str]]()

        async def slowly(call: str, kept: Any, put: remote.Put) -> None:
            async def late(name: str, number: int, plain: bytes) -> None:
                world.now += timedelta(seconds=world.settings.idle_seconds - 1)
                stopped.append(await vms.idle_pass())
                await put(name, number, plain)

            await answer(call, kept, late)

        server._answer = slowly  # type: ignore[method-assign]
        world.helper.pack = bytes(3 * remote.CHUNK)
        argv = ["sudo", "-n", jobs.HELPER, "pack", "."]
        packed = await shell(argv, stdin=None, timeout=10.0, limit=4 * remote.CHUNK)
        assert packed.stdout == world.helper.pack
        assert stopped == [[]] * 4  # three pieces and the close
        target.follow([])
        await over(target)
        await shell.close()
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("case", ["the-vm-does-not-start", "the-process-does-not-start"])
def test_a_process_that_fails_to_start_on_the_target_leaves_no_use(world: World, case: str) -> None:
    """The source hears `SpawnFailed`; the target counts no process and no call, and the next start works."""

    class Broken(Machine):
        def argv(self, _argv: Sequence[str]) -> list[str]:
            raise OSError(2, "secret")

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        plain = vms.deps.shell_for
        shell = source_shell(link)
        if case == "the-vm-does-not-start":
            world.now += timedelta(seconds=world.settings.idle_seconds + 1)
            assert await vms.idle_pass() == [vm.id]
            world.exhausted.add(ORG)  # never started without the organization's credit
        else:
            vms.deps.shell_for = lambda found: Broken(plain(found), [])
        with pytest.raises(remote.SpawnFailed) as failed:
            await shell.spawn(AGENT)
        assert "secret" not in str(failed.value)
        server = target.calls.server(PLACEMENT)
        assert server is not None
        await until(lambda: server.processes == 0)
        assert vm.id not in vms.calls
        world.exhausted.clear()
        vms.deps.shell_for = lambda found: Machine(plain(found), [])
        await echoed(await shell.spawn(AGENT))
        target.follow([])
        await over(target)
        await shell.close()
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_last_use_that_cannot_be_written_takes_no_answer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The call ran and the process runs: both reach the session although the VM's row could not be written."""

    async def body(vms: WorkVms) -> None:
        async def update(*_: Any, **__: Any) -> None:
            raise RuntimeError("secret")

        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        plain = vms.deps.shell_for
        vms.deps.shell_for = lambda found: Machine(plain(found), [])
        monkeypatch.setattr(placed_target, "records", SimpleNamespace(**{**vars(records), "update": update}))
        shell = source_shell(link)
        assert await version(shell) == jobs.HELPER_VERSION
        relay = await shell.spawn(AGENT)
        await echoed(relay)
        line = f"runner.workvm placed_use_unwritten workvm_id={vm.id} error=RuntimeError"
        assert world.logs.count(line) == 2
        target.follow([])
        await over(target)
        await shell.close()
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_process_whose_start_is_given_up_does_not_stay(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancelled right after the process started, before its server had it: the process is ended."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        vm = await started(target, reports)
        writing, ended = asyncio.Event(), list[object]()

        async def update(*_: Any, **__: Any) -> None:
            writing.set()
            await asyncio.Event().wait()

        async def process(_shell: Any, _argv: Any) -> str:
            return "process"

        with monkeypatch.context() as patched:
            patched.setattr(placed_target, "records", SimpleNamespace(**{**vars(records), "update": update}))
            patched.setattr(placed_target, "spawn_process", process)
            patched.setattr(placed_target, "spawner", SimpleNamespace(end=ended.append))
            _call, spawn = target._shell(vm, target._holder(order()))
            starting = asyncio.ensure_future(cast(Any, spawn(AGENT)))
            await asyncio.wait_for(writing.wait(), 10.0)
            starting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await starting
            assert ended == ["process"]
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)

    world.run(body)


@contextlib.contextmanager
def held_boot(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[threading.Event, threading.Event]]:
    """`limactl start` says that it began (the first event) and holds until the second."""
    start, begun, go = FakeLima.start, threading.Event(), threading.Event()

    def held(self: FakeLima, name: str, **options: Any) -> None:
        begun.set()
        go.wait(20)
        start(self, name, **options)

    with monkeypatch.context() as patched:
        patched.setattr(FakeLima, "start", held)
        try:
            yield begun, go
        finally:
            go.set()


async def given_up(
    world: World, target: PlacedTarget, shell: remote.RemoteShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The VM idled and stopped, and its session gave up the start of a process that found it so."""
    assert await version(shell) == jobs.HELPER_VERSION  # the stream is open: only the VM is waited for
    world.now += timedelta(seconds=world.settings.idle_seconds + 1)
    assert len(await target.workvms.idle_pass()) == 1
    with monkeypatch.context() as patched:
        patched.setattr(remote, "START_SECONDS", 0.3)
        with pytest.raises(remote.SpawnFailed, match="timeout"):
            await shell.spawn(AGENT)
    server = target.calls.server(PLACEMENT)
    assert server is not None
    await until(lambda: server.processes == 0)


@pytest.mark.parametrize("ready", [False, True], ids=["while-it-starts", "once-it-runs"])
def test_a_vm_that_starts_slower_than_a_process_is_waited_for_still_comes_up(
    world: World, monkeypatch: pytest.MonkeyPatch, ready: bool
) -> None:
    """The process given up never starts, the VM's one start goes on, and the next process runs in that VM."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        plain, processes = vms.deps.shell_for, list[list[str]]()
        vms.deps.shell_for = lambda found: Machine(plain(found), processes)
        shell = source_shell(link)
        starts, opened = world.calls.count(("start", vm.slot)), len(world.volumes)
        with held_boot(monkeypatch) as (begun, go):
            await given_up(world, target, shell, monkeypatch)
            await until(begun.is_set)
            assert [found.state for found in await records.live(vms.deps.db)] == ["starting"]
            assert (processes, vms.calls[vm.id]) == ([], 1)  # its start alone uses the VM
            if ready:
                go.set()
                await until(lambda: not target.boots)
                assert [found.state for found in await records.live(vms.deps.db)] == ["running"]
                assert (processes, vm.id in vms.calls) == ([], False)
            following = asyncio.ensure_future(shell.spawn(AGENT))
            await asyncio.sleep(0.05)
            go.set()
            relay = await following
        await echoed(relay)
        assert processes == [AGENT]
        assert world.calls.count(("start", vm.slot)) == starts + 1
        assert world.volumes[opened:] == [world.volumes[0]]
        assert not any("resume_cancelled" in line for line in world.logs)
        target.follow([])
        await over(target)
        await shell.close()
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_start_of_a_vm_nobody_waits_for_ends_with_its_placement(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The VM is deleted only after its start was cancelled and put back, so nothing starts it behind the deletion."""

    async def body(vms: WorkVms) -> None:
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        shell = source_shell(link)
        with held_boot(monkeypatch) as (begun, go):
            await given_up(world, target, shell, monkeypatch)
            await until(begun.is_set)
            boot = target.boots[vm.id]
            target.follow([])
            await until(lambda: boot.cancelling() > 0)
            go.set()
            await over(target)
        await shell.close()
        assert boot.cancelled()
        assert reports.life()[-1] == ("ended", "withdrawn")
        assert f"runner.workvm resume_cancelled workvm_id={vm.id}" in world.logs
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_stop_ends_a_start_of_the_vm_nobody_waits_for_and_keeps_its_disk(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start is cancelled and put back before the stop looks at the VM; the next resume starts the same disk."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await served(world, target, reports)
        shell = source_shell(link)
        with held_boot(monkeypatch) as (begun, go):
            await given_up(world, target, shell, monkeypatch)
            await until(begun.is_set)
            boot = target.boots[vm.id]
            reports.script["alive"] = ["stopped"]
            target.asks[PLACEMENT].set()
            await until(lambda: boot.cancelling() > 0)
            go.set()
            await over(target)
        await shell.close()
        assert boot.cancelled()
        assert (target.boots, target.kept, vm.id in vms.placed_processes) == ({}, {PLACEMENT}, False)
        assert list(world.instances.values()) == ["Stopped"]
        assert [(found.id, found.state) for found in await records.live(vms.deps.db)] == [(vm.id, "stopped")]

        again = {"kept_until": "2026-12-28T12:00:00.000Z", "resumed_at": "2026-12-27T12:00:00.001Z"}
        target.follow([{**order(), **again}])
        await until(lambda: reports.life().count(("started", None)) == 2)
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        target.follow([])
        await over(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_vm_whose_deletion_failed_goes_at_the_next_pass(world: World) -> None:
    """The hub hears the end all the same, once, and the log names only the type of the error."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        vm = await started(target, reports)
        delete = vms.delete

        async def broken(*_: Any, **__: Any) -> bool:
            raise RuntimeError("secret")

        vms.delete = broken  # type: ignore[method-assign]
        target.follow([])
        await over(target)
        assert target.stops == {}
        assert reports.life()[-1] == ("ended", "withdrawn")
        assert [found.id for found in await records.live(vms.deps.db)] == [vm.id]
        renewed = len(reports.seen)
        await asyncio.sleep(3 * target.report_seconds)
        assert len(reports.seen) == renewed  # its lease is renewed no more
        vms.delete = delete  # type: ignore[method-assign]
        target.follow([order("running")])  # the hub's list of just before the report
        await over(target)
        assert len(reports.seen) == renewed
        await nothing_left(world, target, vm)

    world.run(body)
    failed = [line for line in world.logs if "step_failed step=placed_end workvm_id=" in line]
    assert failed
    assert all("error=RuntimeError" in line for line in failed)
    assert not any("secret" in line for line in world.logs)


def test_a_vm_whose_start_failed_after_it_ran_goes_with_its_placement(world: World) -> None:
    """The VM runs when the opening of its task volume raises, so `obtain` hands none over: the hub hears `refused`
    after the VM went."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target = carrier(vms, reports)
        made: list[records.WorkVm] = []
        plain = vms.deps.shell_for

        def failing(found: records.WorkVm) -> Any:
            async def call(argv: Sequence[str], **kwargs: Any) -> jobs.ShellResult:
                if "crypt" in argv:
                    made.append(found)
                    raise RuntimeError("secret")
                return await plain(found)(argv, **kwargs)

            return call

        vms.deps.shell_for = failing
        target.follow([order()])
        await until(lambda: PLACEMENT in target.over)
        await over(target)
        assert [found.state for found in made] == ["running"]
        assert reports.life() == [("refused", "failed")]
        await nothing_left(world, target, made[0])

    world.run(body)


def test_a_device_failure_before_started_ends_the_vm_and_after_it_keeps_the_disk(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once `started` was sent the hub may count the placement as running, or a stop or a resume of it: the disk waits
    for the next list."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True

        def full(*_: Any) -> Path:
            raise OSError(28, "secret")

        reports = Reports()
        target = carrier(vms, reports)
        with monkeypatch.context() as patched:
            patched.setattr(bulkio, "make_scratch", full)
            target.follow([order()])
            await until(lambda: PLACEMENT in target.over)
            await over(target)
        assert reports.life() == [("accepted", None), ("refused", "failed")]
        assert world.instances == {}
        assert await records.live(vms.deps.db) == []

        reports = Reports(started=[KeyError("secret")])
        target = carrier(vms, reports)
        target.follow([order()])
        await over(target)
        assert reports.life() == [("accepted", None), ("started", None), ("refused", "failed")]
        assert (target.owned, target.begun, target.calls.placed) == ({}, set(), {})
        assert (target.kept, target.over) == ({PLACEMENT}, {})
        assert list(world.instances.values()) == ["Stopped"]
        target.follow([])
        await over(target)

    world.run(body)
    assert world.instances == {}
    assert list(world.tmp.iterdir()) == []
    assert [line.rsplit(" ", 1)[1] for line in world.logs if "placed_failed" in line] == [
        "error=OSError",
        "error=KeyError",
    ]


def test_one_failed_renewal_or_look_ends_no_running_placement(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(vms: WorkVms) -> None:
        looks: list[str] = []

        async def get(db: Any, workvm_id: str) -> records.WorkVm | None:
            looks.append(workvm_id)
            if len(looks) == 1:
                raise RuntimeError("secret")
            return await records.get(db, workvm_id)

        monkeypatch.setattr(placed_target, "records", SimpleNamespace(**{**vars(records), "get": get}))
        reports = Reports(alive=[KeyError("secret")])
        target = carrier(vms, reports)
        vm = await started(target, reports)

        def renewals() -> int:
            return sum(1 for seen in reports.seen if seen["event"] == "alive")

        before = renewals()
        await until(lambda: len(looks) >= 3 and renewals() >= before + 3)
        assert not target.tasks[PLACEMENT].done()
        assert [found.state for found in await records.live(vms.deps.db)] == ["running"]
        target.follow([])
        await over(target)
        assert reports.life() == [("accepted", None), ("started", None), ("ended", "withdrawn")]
        await nothing_left(world, target, vm)

    world.run(body)
    failed = sorted(line.rsplit(" ", 1)[1] for line in world.logs if "placed_failed" in line)
    assert failed == ["error=KeyError", "error=RuntimeError"]


def test_a_pass_deletes_only_the_placed_vms_no_placement_owns(world: World) -> None:
    """Held while the volume of the slot homes is away, as every pass that deletes; the device's own VM stays."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        own = await vms.obtain(session(), scope="session", cpus=1)
        target = carrier(vms, reports)
        left = await vms.obtain(target._holder(order()), scope=PLACED_SCOPE, cpus=1, hub_placed=True)

        async def live() -> set[str]:
            target.follow([])
            await over(target)
            return {vm.id for vm in await records.live(vms.deps.db)}

        world.volume = False
        assert await live() == {own.id, left.id}
        world.volume = True
        assert await live() == {own.id}
        assert await records.delete_reason(vms.deps.db, left.id) == "placement_ended"
        assert reports.seen == []

    world.run(body)
    assert len(world.instances) == 1


def test_a_last_report_that_fails_is_sent_again(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        reports = Reports(ended=[RuntimeError("secret")])
        target = carrier(vms, reports)
        for left in (("ended", "restart"), None):
            target.follow([order("running")])
            await over(target)
            assert target.over == {PLACEMENT: left}
            assert target.stops == {}
        assert reports.life() == [("ended", "restart")] * 2

    world.run(body)
    assert f"runner.workvm placed_failed placement_id={PLACEMENT} error=RuntimeError" in world.logs
    assert not any("secret" in line for line in world.logs)


# -- the reconcile step, the hint and the wiring -------------------------------------------------------------------


def test_an_empty_list_of_placements_ends_the_live_ones(world: World) -> None:
    """The hub names no placement any more: every live one ends cleanly. A desired state without the section, or none at
    all, says nothing about them and changes nothing."""

    async def body(vms: WorkVms) -> None:
        reports, ctx = Reports(), SimpleNamespace()
        target = carrier(vms, reports)
        setattr(ctx, placed_target.ATTRIBUTE, target)

        async def step(state: dict[str, Any] | None) -> None:
            await reconcile.placements_step(cast(Any, SimpleNamespace(desired=state, context=ctx)))

        await step({"work_placements": [order()]})
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        for silent in (None, {}, {"work_placements": None}):
            await step(silent)
            assert not target.stops[PLACEMENT].done()
        await step({"work_placements": []})
        await over(target)
        assert reports.life()[-1] == ("ended", "withdrawn")
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_device_without_placements_is_left_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing or empty section builds no target, and orders on a device that cannot take part change nothing."""

    async def body() -> None:
        ctx = device_context(monkeypatch, enrolled=False)
        sections: list[dict[str, Any]] = [{}, *({"work_placements": orders} for orders in ([], None, [order()]))]
        for desired in sections:
            await reconcile.placements_step(cast(Any, SimpleNamespace(desired=desired, context=ctx)))
            assert placed_target.existing_placed_target(ctx) is None

    asyncio.run(body())


def test_the_target_is_built_once_from_the_devices_own_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = device_context(monkeypatch)
    workvms = SimpleNamespace()
    monkeypatch.setattr(placed_target, "workvms_for", lambda _context: None)
    assert placed_target.placed_target_for(ctx) is None
    monkeypatch.setattr(placed_target, "workvms_for", lambda _context: workvms)
    target: Any = placed_target.placed_target_for(ctx)
    assert isinstance(target, PlacedTarget)
    target = cast(Any, target)
    assert (target.device, target.workvms, target.calls.kem) == ("device-a", workvms, "kem")
    assert target.calls.peer_keys("known", "org-1") == Keys(kem=b"k" * 32, sig=b"s" * 32)
    target.log("runner.workvm test")
    assert cast(io.StringIO, ctx.log).getvalue() == "runner.workvm test\n"
    assert placed_target.placed_target_for(ctx) is target
    assert placed_target.existing_placed_target(ctx) is target


def test_the_hint_joins_the_stream_of_a_placement_held_here() -> None:
    joined: list[str] = []
    target = PlacedTarget(
        device="device-a",
        workvms=cast(Any, None),
        calls=cast(Any, SimpleNamespace(join=joined.append)),
        post=Reports().post,
        log=joined.append,
    )

    async def body() -> None:
        ctx = SimpleNamespace()
        join = hints.HANDLERS["work.call"]
        await join(ctx, {"type": "work.call", "placement_id": PLACEMENT})  # nothing is placed here
        setattr(ctx, placed_target.ATTRIBUTE, target)
        for malformed in (None, 7, "x", PLACEMENT.upper()):
            await join(ctx, {"type": "work.call", "placement_id": malformed})
        assert joined == []
        await join(ctx, {"type": "work.call", "placement_id": PLACEMENT})

    asyncio.run(body())
    assert joined == [PLACEMENT]

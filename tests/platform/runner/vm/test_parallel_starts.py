"""U-RUN-vm starts of one workgroup side by side (intern#800, ADR-2928; 05-runner.md section 3.3): the workgroup's lock
covers the short look only, a clone, a restart or a stop holds its VM by a claim (`vm.claims`). A start waits only for
work on the VM the hub named for it, never for a clone of another one; what it waits for is logged when the wait begins.

Lima is the fake of `guests.py`; `Gate` holds its calls of one kind until the test lets them go.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import lifecycle
from agent_runner.vm.claims import Claims, Work
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.named import NamedVm, NewVm

from ..held import no_frame_kept
from .guests import ORG, WG_A, WG_B, Harness, hub_start
from .test_placement import new_session, sessions, settings


class Gate:
    """Holds every `limactl <op>` until `open`; `seen` are the instances it was called for."""

    def __init__(self, harness: Harness, op: str) -> None:
        self.op = op
        self.seen: list[str] = []
        self.gate = threading.Event()
        harness.fake.hook = self

    def __call__(self, argv: list[str]) -> None:
        if argv[0] == self.op:
            self.seen.append(argv[-1])
            assert self.gate.wait(20)

    def open(self) -> None:
        self.gate.set()

    async def called(self, times: int = 1) -> None:
        await until(lambda: len(self.seen) >= times)


async def until(reached: Callable[[], bool]) -> None:
    async with asyncio.timeout(15):
        while not reached():
            await asyncio.sleep(0.01)


def start(manager: VmManager, session_id: str, wg_id: str = WG_A, **asked: Any) -> asyncio.Future[Any]:
    return asyncio.ensure_future(hub_start(manager, wg_id, session_id=session_id, **asked))


def logged(harness: Harness, name: str) -> list[dict[str, str | int]]:
    return [fields for found, fields in harness.logs if found == name]


def test_starts_of_one_workgroup_clone_side_by_side(harness: Harness) -> None:
    """2026-12-26: 36 starts stood behind one another's clones on one device while its machine was idle. Two starts the
    hub named a new VM each clone at the same time."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    clones = Gate(harness, "clone")
    named = {new_session(harness): f"vm-0000000{n}" for n in range(1, 3)}

    async def body(manager: VmManager) -> set[str]:
        started = [
            asyncio.ensure_future(
                manager.ensure_vm(ORG, WG_A, vm=NamedVm(vm_id, NewVm(4, 8192, 60)), session_id=session_id)
            )
            for session_id, vm_id in named.items()
        ]
        await clones.called(2)  # both run now: neither waits for the other
        assert not manager.lock(WG_A).locked()
        clones.open()
        return {row.id for row in await asyncio.gather(*started)}

    assert harness.run(body) == set(named.values())
    assert {session: vm for session, (vm, _state) in sessions(harness).items()} == named
    assert logged(harness, "vm.start_waits") == []


def test_starts_that_come_together_share_the_vm_the_first_one_makes(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    ids = [new_session(harness) for _ in range(3)]
    clones = Gate(harness, "clone")

    async def body(manager: VmManager) -> set[str]:
        first = start(manager, ids[0])
        await clones.called()
        others = [start(manager, session_id) for session_id in ids[1:]]
        await until(lambda: len(logged(harness, "vm.start_waits")) == 2)
        clones.open()
        return {row.id for row in await asyncio.gather(first, *others)}

    assert len(harness.run(body)) == 1
    assert len(clones.seen) == 1
    waits = logged(harness, "vm.start_waits")
    assert [(line["wg_id"], line["for"], line["session_id"]) for line in waits] == [
        (WG_A, "session", session_id) for session_id in ids[1:]
    ]


def test_a_start_that_waits_for_one_clone_never_holds_another_workgroup(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    clones = Gate(harness, "clone")

    async def body(manager: VmManager) -> set[str]:
        started = [start(manager, new_session(harness)), start(manager, new_session(harness), WG_B)]
        await clones.called(2)
        clones.open()
        return {row.id for row in await asyncio.gather(*started)}

    assert len(harness.run(body)) == 2


def test_a_start_waits_for_the_stop_of_its_vm_and_restarts_it(harness: Harness) -> None:
    """Somebody stops the named VM now: the start waits until that ended, then the VM restarts. A start the hub named
    another VM goes on meanwhile."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, resumed, other = (new_session(harness) for _ in range(3))
    stops = Gate(harness, "stop")

    async def body(manager: VmManager) -> tuple[str, str, str]:
        own = await hub_start(manager, WG_A, session_id=first)
        stopping = asyncio.ensure_future(manager.stop_vm(own.id))
        await stops.called()
        waiting = start(manager, resumed, vm=own.id)
        await until(lambda: bool(logged(harness, "vm.start_waits")))
        free = await hub_start(manager, WG_A, session_id=other, new=True)
        assert not waiting.done()
        stops.open()
        await stopping
        return own.id, (await waiting).id, free.id

    own, waited, free = harness.run(body)
    assert waited == own != free
    assert [(line["vm_id"], line["for"]) for line in logged(harness, "vm.start_waits")] == [(own, "stop")]


def test_a_stop_and_a_deletion_leave_a_vm_somebody_starts_alone(harness: Harness) -> None:
    """The stop of the VM waits for the start on it, the passes come again; the deletion of the workgroup takes the VM
    a start was still making as well."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    clones = Gate(harness, "clone")

    async def body(manager: VmManager) -> list[str]:
        started = start(manager, new_session(harness))
        await clones.called()
        deleting = asyncio.ensure_future(manager.delete_workgroup(WG_A))
        await asyncio.sleep(0.1)
        clones.open()
        made = await started
        gone = await deleting
        assert [row.id for row in gone] == [made.id]
        return [row["id"] for row in harness.live()]

    assert harness.run(body) == []


def test_a_start_that_gets_no_turn_to_give_room_back_is_refused_when_the_hub_places_it_again(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    harness.physical_mib = 32768  # nothing beyond the reserve: the start has to make room
    monkeypatch.setattr(lifecycle, "LOCK_WAIT_S", 0.05)

    async def body(manager: VmManager) -> tuple[str, str | None]:
        async with manager.room_lock:
            with pytest.raises(RunnerError) as caught:
                await hub_start(manager, WG_A, session_id=new_session(harness), task_id=str(uuid.uuid4()))
        return caught.value.code, caught.value.name

    assert harness.run(body) == ("capacity_exhausted", "memory")
    assert [line for line in logged(harness, "vm.slot_refused") if "room_wait_ms" in line] == [
        {"wg_id": WG_A, "reason": "memory", "room_wait_ms": 50}
    ]


def test_a_start_refused_for_want_of_a_turn_leaves_no_failure_behind(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    harness.physical_mib = 32768
    monkeypatch.setattr(lifecycle, "LOCK_WAIT_S", 0.05)

    async def body(manager: VmManager) -> None:
        session_id = new_session(harness)
        async with manager.room_lock:
            with no_frame_kept(VmManager._room_turn):
                with contextlib.suppress(RunnerError):
                    await hub_start(manager, WG_A, session_id=session_id, task_id=str(uuid.uuid4()))
                    raise AssertionError("the refusal passed")
                await asyncio.sleep(0.01)  # the loop lets the timeout of the wait go

    harness.run(body)


def test_a_start_cancelled_while_it_waits_for_another_one_leaves_no_frame_behind(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)
    clones = Gate(harness, "clone")

    async def body(manager: VmManager) -> None:
        making = start(manager, first)
        await clones.called()
        with no_frame_kept(VmManager.ensure_vm):
            waiting = start(manager, second)
            await until(lambda: bool(logged(harness, "vm.start_waits")))
            waiting.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await waiting
            assert waiting.cancelled()
            del waiting
            await asyncio.sleep(0)  # the loop lets the cancellation go it woke this test with
        clones.open()
        await making

    harness.run(body)


def test_a_cancelled_start_frees_its_vm_and_the_lock(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    clones = Gate(harness, "clone")

    async def body(manager: VmManager) -> None:
        started = start(manager, new_session(harness))
        await clones.called()
        started.cancel()
        clones.open()
        await asyncio.gather(started, return_exceptions=True)
        assert manager.claims.works == []
        assert not manager.lock(WG_A).locked()
        await hub_start(manager, WG_A, session_id=new_session(harness))

    harness.run(body)


def test_a_device_without_a_golden_reports_no_free_memory(harness: Harness) -> None:
    """ADR-2928: the hub judges by the free RAM, so a device that can start no VM reports none."""
    harness.measured = 1024

    async def body(manager: VmManager) -> list[Any]:
        found = await manager.report()
        return [found[name] for name in ("memory_free_mib", "memory_measured_free_mib")]

    assert harness.run(body) == [0, 0]
    harness.add_golden()
    assert min(harness.run(body)) > 0


# -- the claims themselves -------------------------------------------------------------------------------------------


def test_a_vm_is_held_by_one_work_at_a_time() -> None:
    async def body() -> None:
        claims, order = Claims(), []

        async def hold(name: str, done: asyncio.Event) -> None:
            async with claims.alone("wg", "vm", name) as mine:
                order.append((name, mine))
                await done.wait()

        first, second = asyncio.Event(), asyncio.Event()
        one = asyncio.ensure_future(hold("one", first))
        await asyncio.sleep(0)
        two = asyncio.ensure_future(hold("two", second))
        await asyncio.sleep(0)
        async with claims.alone("wg", "vm", "pass", wait=False) as mine:
            assert not mine
        async with claims.alone("wg", "other", "pass", wait=False) as mine:
            assert mine
        assert order == [("one", True)]
        first.set()
        second.set()
        await asyncio.gather(one, two)
        assert order == [("one", True), ("two", True)]
        assert claims.works == []

    asyncio.run(body())


def test_a_work_takes_a_further_vm_once_nobody_else_holds_it() -> None:
    async def body() -> None:
        claims = Claims()
        claims.claim("nobody")  # outside a work (the pool's refill)
        await claims.own("wg", "nobody")
        assert claims.works == []
        free = asyncio.Event()

        async def hold() -> None:
            async with claims.alone("wg", "successor", "stop"):
                await free.wait()

        holding = asyncio.ensure_future(hold())
        await asyncio.sleep(0)
        work = claims.begin(Work("wg", "replace", {"old"}))
        with claims.scope(work):
            taking = asyncio.ensure_future(claims.own("wg", "successor"))
            await asyncio.sleep(0.01)
            assert not taking.done()
            free.set()
            await asyncio.gather(holding, taking)
            await claims.own("wg", "successor")  # its own already
            claims.claim("made")
            assert work.vms == {"old", "successor", "made"}
            assert claims.holder("made") is work
            assert claims.of_workgroup("wg") == [work]
        assert work.done.is_set()
        assert claims.holder("made") is None

    asyncio.run(body())

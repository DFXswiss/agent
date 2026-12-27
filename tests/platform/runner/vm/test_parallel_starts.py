"""U-RUN-vm starts of one workgroup side by side (intern#800, ADR-2928; 05-runner.md section 3.3): the workgroup's lock
covers the short decision only, a clone, a restart or a stop holds its VM by a claim (`vm.claims`). A start waits for a
VM somebody else makes only for `JOIN_WAIT_S`, a session tied to its VM until the work on it ended, and what it waits
for is logged when the wait begins and on the placement line.

Lima is the fake of `guests.py`; `Gate` holds its calls of one kind until the test lets them go.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import lifecycle
from agent_runner.vm.claims import Claims, Work
from agent_runner.vm.lifecycle import Bond, VmManager

from ..held import no_frame_kept
from .guests import ORG, WG_A, WG_B, Harness
from .test_placement import FULL, measured, new_session, placements, sessions, settings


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


def real_time(manager: VmManager) -> None:
    """The placement measures its waits on the real clock (the harness's stands still)."""
    manager.env.clock = time.monotonic


def start(manager: VmManager, session_id: str, wg_id: str = WG_A, **asked: Any) -> asyncio.Future[Any]:
    return asyncio.ensure_future(manager.ensure_vm(ORG, wg_id, session_id=session_id, **asked))


def logged(harness: Harness, name: str) -> list[dict[str, str | int]]:
    return [fields for found, fields in harness.logs if found == name]


def test_starts_of_one_workgroup_clone_side_by_side(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-26: 36 starts stood behind one another's clones on one device while its machine was idle. Two starts that
    need a VM each clone at the same time, and each books its own."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    monkeypatch.setattr(lifecycle, "JOIN_WAIT_S", 0.0)  # nobody waits for the other's VM
    first, second = new_session(harness), new_session(harness)
    clones = Gate(harness, "clone")

    async def body(manager: VmManager) -> set[str]:
        started = [start(manager, first), start(manager, second)]
        await clones.called(2)  # both run now: neither waits for the other
        assert not manager.lock(WG_A).locked()
        clones.open()
        return {row.id for row in await asyncio.gather(*started)}

    vms = harness.run(body)
    assert len(vms) == 2
    assert {vm for vm, _state in sessions(harness).values()} == vms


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
        (WG_A, "new_vm", session_id) for session_id in ids[1:]
    ]


def test_a_start_makes_its_own_vm_when_the_other_one_takes_too_long(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The placement line says how long it waited for the other's VM and how long its own took."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    monkeypatch.setattr(lifecycle, "JOIN_WAIT_S", 0.3)
    monkeypatch.setattr(lifecycle, "WG_WAIT_NOTED_S", 0.1)
    first, second = new_session(harness), new_session(harness)
    clones = Gate(harness, "clone")

    async def body(manager: VmManager) -> tuple[str, str]:
        real_time(manager)
        one = start(manager, first)
        await clones.called()
        two = start(manager, second)
        await clones.called(2)
        await asyncio.sleep(0.2)
        clones.open()
        return (await one).id, (await two).id

    one, two = harness.run(body)
    assert one != two
    lines = {str(line["session_id"]): line for line in placements(harness)}
    assert int(lines[second]["joined_ms"]) >= 300
    assert int(lines[second]["vm_ms"]) >= 100
    assert "joined_ms" not in lines[first]
    assert int(lines[first]["vm_ms"]) >= 500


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


def test_a_resume_waits_for_its_own_vm_and_others_pass_a_busy_one_over(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session tied to a VM somebody stops now has no other one: it waits until that ended, then the VM restarts. A
    session that only prefers it goes on without it (`busy`)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, resumed, other = (new_session(harness) for _ in range(3))
    stops = Gate(harness, "stop")
    monkeypatch.setattr(lifecycle, "JOIN_WAIT_S", 0.0)

    async def body(manager: VmManager) -> tuple[str, str, str]:
        own = await manager.ensure_vm(ORG, WG_A, session_id=first)
        stopping = asyncio.ensure_future(manager.stop_vm(own.id))
        await stops.called()
        tied = start(manager, resumed, prefer=[own.id], bond=Bond(resumed, str(uuid.uuid4()), vm_id=own.id))
        await until(lambda: bool(logged(harness, "vm.start_waits")))
        free = await manager.ensure_vm(ORG, WG_A, session_id=other, prefer=[own.id])
        assert not tied.done()
        stops.open()
        await stopping
        return own.id, (await tied).id, free.id

    own, tied, free = harness.run(body)
    assert tied == own
    assert free != own
    lines = {str(line["session_id"]): line for line in placements(harness)}
    assert f"{own}:busy" in str(lines[other]["passed_over"])
    assert [line["vm_id"] for line in logged(harness, "vm.start_waits")] == [own]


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
                await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness), task_id=str(uuid.uuid4()))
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
                    await manager.ensure_vm(ORG, WG_A, session_id=session_id, task_id=str(uuid.uuid4()))
                    raise AssertionError("the refusal passed")
                await asyncio.sleep(0.01)  # the loop lets the timeout of the wait go

    harness.run(body)


def test_a_start_cancelled_while_it_waits_for_another_one_leaves_no_frame_behind(harness: Harness) -> None:
    """`Joining` tells `ensure_vm` what to wait for: with the traceback of its way there it would hold the frames of
    the choice, and they it, once the wait fails."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, second = new_session(harness), new_session(harness)
    clones = Gate(harness, "clone")

    async def body(manager: VmManager) -> None:
        making = start(manager, first)
        await clones.called()
        with no_frame_kept(VmManager._place):
            waiting = start(manager, second)
            await until(lambda: bool(logged(harness, "vm.start_waits")))
            waiting.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await waiting
            assert waiting.cancelled()
            del waiting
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
        await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))

    harness.run(body)


def test_a_full_vm_makes_the_starts_share_one_new_vm(harness: Harness) -> None:
    """The running VM has no room: the first start clones, the second takes the VM the first one made."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> tuple[str, set[str]]:
        full = await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))
        measured(manager, {full.id: FULL})
        rows = await asyncio.gather(*(start(manager, new_session(harness)) for _ in range(2)))
        return full.id, {row.id for row in rows}

    full, made = harness.run(body)
    assert len(made) == 1
    assert full not in made


def test_a_device_without_a_golden_reports_no_free_memory(harness: Harness) -> None:
    """ADR-2928: the hub judges by the free RAM and no more by slots, so a device that can start no VM reports none."""
    harness.measured = 1024

    async def body(manager: VmManager) -> list[Any]:
        found = await manager.report()
        return [found[name] for name in ("vm_slots_free", "memory_free_mib", "memory_measured_free_mib")]

    assert harness.run(body) == [0, 0, 0]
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

"""U-RUN-vm host check (ADR-626 addendum of 2026-12-07; 05-runner.md section 3.3): a new main session joins no running
VM while the host is over its CPU bound or short of really free memory - the room check of a running VM measures that
VM only. It is refused `capacity_exhausted` with the hold of every refusal, so the hub places its next attempt on
another device; the attempt right after that refusal that the hub sends back here (its last resort: the store holds the
refusal, and the hub's `resume_from` names no session created after it) is placed as without the check. A start placed
on a running VM counts as a start in flight for the next check, and the check books that core with its verdict under
the device's lock: new main sessions of two workgroups that arrive together do not both pass, a start that takes a slot
is counted once, and a start refused after the check leaves no booking. Subagents, resumes, the restart of a failed
start and a test task's own VM pass no such check.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database. The harness
(`guests.SETTINGS`): `physical_mib` 32768 + 4 x 8400, `memory_reserve_mib` 32768, so 33600 MiB above the reserve and a
tenth of it (`LOW_FRACTION`) is 3360; the admission's former CPU rule (`cpu_sample` None) with `cpu_load_max` 1.0.
"""

from __future__ import annotations

import asyncio
import itertools
import uuid
from typing import Any

import pytest

from agent_runner.admission import CpuSample
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.vm.capacity import LOW_FRACTION, compute
from agent_runner.vm.lifecycle import Bond, VmManager

from .guests import ORG, WG_A, WG_B, Harness
from .test_placement import measured, new_session, placements, settings

_MS = itertools.count(1_796_000_000_000)


def hub_id() -> str:
    """A session ID as the hub makes it (UUIDv7), newer than every one made before."""
    return uuid7(next(_MS))


def attempt(harness: Harness, task: str | None = None, *, wg: str = WG_A) -> tuple[str, str]:
    """A new main session in `vm_assigning` of `task` (a new task when None) in the workgroup `wg`, newer than every
    one before: its ID and its task."""
    session, found = hub_id(), task or str(uuid.uuid4())
    harness.sql(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, created_at)"
        " VALUES (%s, %s, %s, %s, 'vm_assigning', clock_timestamp())",
        (session, found, ORG, wg),
    )
    return session, found


async def start(
    manager: VmManager,
    session: str,
    task: str,
    *,
    depth: int = 0,
    resume_from: str | None = None,
    wg: str = WG_A,
) -> Any:
    """The start's step `vm` of a new session (`sessions.start.Starter._ensure_vm`)."""
    bond = Bond(session, task, depth, resume_from=resume_from)
    return await manager.ensure_vm(ORG, wg, session_id=session, bond=bond, task_id=task)


async def own_vm(manager: VmManager, session: str, task: str, *, prefer: tuple[str, ...] = ()) -> Any:
    """The start's step `vm` of a new main session of a test workgroup's task (`dedicated`, ADR-112)."""
    bond = Bond(session, task)
    return await manager.ensure_vm(
        ORG, WG_A, session_id=session, prefer=list(prefer), dedicated=task, bond=bond, task_id=task
    )


def failed(harness: Harness, session: str) -> None:
    """The session ended `failed` (the start ends a refused session so, `sessions.start`)."""
    harness.sql("UPDATE runner.session SET state = 'failed' WHERE id = %s", (session,))


def logged(harness: Harness, name: str) -> list[dict[str, str | int]]:
    return [fields for found, fields in harness.logs if found == name]


def holds(manager: VmManager) -> dict[str | None, str | None]:
    """The holds of refused sessions: task -> reason (VM-QUEUE)."""
    return {item.task_id: item.reason for item in manager.env.admission.live() if item.until is not None}


def busy(manager: VmManager) -> None:
    """The CPU over the admission's bound: a load of 1.5 per core over the bound 1.0 (`Admission.cpu_ok`)."""

    async def load() -> float:
        return 1.5

    manager.env.admission.cpu_load = load


def test_the_measured_memory_alone_makes_a_host_short() -> None:
    """32 GiB with the default reserve of 4096 MiB (`HOST_BASE_MIB`): 28672 MiB above it, short below 2867."""
    budget = 32768 - 4096
    free = compute(physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=[], measured_used_mib=8192)
    short = compute(physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=[], measured_used_mib=27000)
    assert (free.measured_short, free.measured_free_mib) == (False, budget - 8192)
    assert (short.measured_short, short.measured_free_mib) == (True, 1672)
    assert short.measured_free_mib < budget * LOW_FRACTION
    # the promise does not count: every byte promised (7 x 8400 MiB over 2 x 28672), but the RAM really free
    vms = [("running", 8192)] * 7
    promised = compute(physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=vms, measured_used_mib=4096)
    assert (promised.memory_free_mib, promised.capacity_low, promised.measured_short) == (0, True, False)
    assert compute(physical_mib=4096, reserve_mib=None, vm_memory_mib=8192, vms=[]).measured_short  # no RAM to spare


def test_a_host_over_its_cpu_bound_takes_no_new_session_into_a_running_vm_until_it_is_the_last_resort(
    harness: Harness,
) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    second, other = attempt(harness)

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {})  # every running VM has room
        vm = await start(manager, first, task)
        busy(manager)
        with pytest.raises(RunnerError) as caught:
            await start(manager, second, other)
        refused = (caught.value.code, caught.value.name, holds(manager), list(seen))
        failed(harness, second)  # the start ends the refused session (`sessions.start`)
        # the hub's next attempt of the task comes back here: no other device could take it (the task never ran, so
        # the hub names no `resume_from`)
        again, _task = attempt(harness, other)
        back = await start(manager, again, other)
        return vm.id, refused, back.id, holds(manager)

    vm, refused, back, after = harness.run(body)
    assert refused == ("capacity_exhausted", "host_cpu", {other: "cpu"}, [])  # refused before any VM was measured
    assert back == vm  # the running VM takes the last resort
    assert after == {}  # its hold ended with the placement
    slot = logged(harness, "vm.slot_refused")[-1]
    assert (slot["reason"], slot["load_pct"], slot["max_pct"], slot["source"]) == ("host_cpu", 150, 100, "load")
    assert logged(harness, "vm.host_last_resort") == [
        {"wg_id": WG_A, "reason": "cpu", "load_pct": 150, "max_pct": 100, "source": "load"}
    ]
    lines = placements(harness)
    refusal = (lines[-2]["reason"], lines[-2]["code"], lines[-2]["detail"])
    assert refusal == ("refused", "capacity_exhausted", "host_cpu")
    assert (lines[-1]["reason"], lines[-1]["vm_id"]) == ("room", vm)


def test_the_last_resort_is_the_attempt_right_after_a_refusal_however_long_the_hub_waited(harness: Harness) -> None:
    """The hold of the refusal ran out (or the runner restarted) before the hub sent the task back - its refusal hold
    may be up to a day: the refusal in the store still makes the next attempt the last resort, also when the hub names
    a `resume_from` older than the refusal (the session that ran before it). A task whose earlier session here was
    placed is refused again: only a refusal right before lets it through."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    earlier = hub_id()  # the task's session that ran (on another device) before the refusal
    first, task = attempt(harness)
    second, other = attempt(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        vm = await start(manager, first, task)
        busy(manager)
        with pytest.raises(RunnerError):
            await start(manager, second, other, resume_from=earlier)
        failed(harness, second)
        manager.env.admission.tickets.clear()  # no hold left
        again, _task = attempt(harness, other)
        back = await start(manager, again, other, resume_from=earlier)
        failed(harness, again)  # it ended later; the task's next session here is checked again
        later, _task = attempt(harness, other)
        with pytest.raises(RunnerError) as caught:
            await start(manager, later, other, resume_from=again)
        return vm.id, back.id, caught.value.name

    vm, back, name = harness.run(body)
    assert (back, name) == (vm, "host_cpu")
    assert [fields["reason"] for fields in logged(harness, "vm.host_last_resort")] == ["cpu"]


def test_an_old_refusal_lets_no_later_session_through(harness: Harness) -> None:
    """The device refused the task once; the task then ran on another device (days, in the finding's case), and a
    follow-up comes here while the host is over its capacity again: the hub's `resume_from` names the session that ran
    after the refusal, so the follow-up is refused like any new session. A `resume_from` that is no UUIDv7 ties
    nothing either."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    second, other = attempt(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        await start(manager, first, task)
        busy(manager)
        with pytest.raises(RunnerError):
            await start(manager, second, other)
        failed(harness, second)
        elsewhere = hub_id()  # the session that ran on another device after the refusal
        names: list[str | None] = []
        for resume_from in (elsewhere, str(uuid.uuid4())):
            follow_up, _task = attempt(harness, other)
            with pytest.raises(RunnerError) as caught:
                await start(manager, follow_up, other, resume_from=resume_from)
            names.append(caught.value.name)
            failed(harness, follow_up)
        return names

    assert harness.run(body) == ["host_cpu", "host_cpu"]
    assert logged(harness, "vm.host_last_resort") == []


def test_a_host_short_of_really_free_memory_refuses_a_new_session(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    second, other = attempt(harness)
    reserve = harness.settings.memory_reserve_mib
    assert reserve is not None

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        await start(manager, first, task)
        # 1000 MiB really free above the reserve of 32768: less than a tenth of the 33600 above it
        harness.measured = harness.physical_mib - reserve - 1000
        with pytest.raises(RunnerError) as caught:
            await start(manager, second, other)
        return caught.value.name, holds(manager)

    name, held = harness.run(body)
    assert (name, held) == ("host_memory", {other: "memory"})
    slot = logged(harness, "vm.slot_refused")[-1]
    assert (slot["reason"], slot["measured_free_mib"], slot["budget_mib"]) == ("host_memory", 1000, 33600)
    assert logged(harness, "vm.host_last_resort") == []


def test_a_start_on_a_running_vm_is_a_start_in_flight_for_the_next_check(harness: Harness) -> None:
    """1.5 idle cores of 16 (no reserve with the bound 1.0) admit one start (`START_CORES`); the start placed on the
    running VM holds its core like a boot, so the next new session finds 0.5 and is refused. The check's booking is
    replaced, not doubled: while the placement still awaits the store (`Admission.placed`), a check of another
    workgroup would count one core for it, not two."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    second, two = attempt(harness)
    third, three = attempt(harness)
    idle = [16.0]

    async def body(manager: VmManager) -> Any:
        admission = manager.env.admission
        placed = admission.placed
        during: list[int] = []

        async def sample() -> CpuSample:
            return CpuSample(idle[0], 16, "top")

        async def placing(kind: str) -> None:
            during.append(len(admission.starts))
            await placed(kind)

        admission.cpu_sample = sample
        measured(manager, {})
        vm = await start(manager, first, task)  # a new VM: its boot holds a core (`_slot`)
        admission.starts.clear()
        idle[0], admission.sample = 1.5, None
        admission.placed = placing  # type: ignore[method-assign]
        joined = await start(manager, second, two)
        booked = len(admission.starts)
        with pytest.raises(RunnerError) as caught:
            await start(manager, third, three)
        return vm.id, joined.id, booked, caught.value.name, during

    vm, joined, booked, name, during = harness.run(body)
    assert (joined, booked, name, during) == (vm, 1, "host_cpu", [1])
    slot = logged(harness, "vm.slot_refused")[-1]
    assert (slot["idle_cores"], slot["starting_cores"], slot["source"]) == ("1.5", "1", "top")


def test_new_sessions_of_two_workgroups_that_arrive_together_do_not_both_pass(harness: Harness) -> None:
    """Review 2 of 61ae9fb1: 1.5 idle cores admit one start. Each workgroup has a running VM with room and gets a new
    main session at the same time; the workgroup's lock serializes neither against the other, so the check books its
    core under the device's lock: exactly one passes, the other one counts it and is refused."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    other, other_task = attempt(harness, wg=WG_B)
    second, two = attempt(harness)
    third, three = attempt(harness, wg=WG_B)
    idle = [16.0]

    async def body(manager: VmManager) -> Any:
        admission = manager.env.admission

        async def sample() -> CpuSample:
            return CpuSample(idle[0], 16, "top")

        admission.cpu_sample = sample
        measured(manager, {})
        a = await start(manager, first, task)
        b = await start(manager, other, other_task, wg=WG_B)
        admission.starts.clear()  # both boots are over
        idle[0], admission.sample = 1.5, None
        found = await asyncio.gather(
            start(manager, second, two), start(manager, third, three, wg=WG_B), return_exceptions=True
        )
        return {a.id, b.id}, found, len(admission.starts), holds(manager)

    vms, found, booked, held = harness.run(body)
    placed = [item.id for item in found if not isinstance(item, BaseException)]
    refused = [(item.code, item.name) for item in found if isinstance(item, RunnerError)]
    assert len(vms) == 2  # a VM per workgroup
    assert len(placed) == 1
    assert placed[0] in vms
    assert refused == [("capacity_exhausted", "host_cpu")]
    assert booked == 1  # the core of the start that passed, once
    assert list(held.values()) == ["cpu"]
    slot = logged(harness, "vm.slot_refused")[-1]
    assert (slot["reason"], slot["idle_cores"], slot["starting_cores"]) == ("host_cpu", "1.5", "1")


def test_a_start_that_takes_a_slot_after_the_host_check_is_counted_once(harness: Harness) -> None:
    """1.5 idle cores admit one start. The workgroup has no VM yet: the host check books the start's core, and the
    slot of the new VM takes that booking over under the device's lock - its own check does not count the start
    against itself (it would find 0.5 cores and refuse `cpu`), and the boot holds one core, not two."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)

    async def body(manager: VmManager) -> Any:
        admission = manager.env.admission

        async def sample() -> CpuSample:
            return CpuSample(1.5, 16, "top")

        admission.cpu_sample = sample
        measured(manager, {})
        vm = await start(manager, first, task)
        return vm.state, len(admission.starts)

    assert harness.run(body) == ("running", 1)
    assert logged(harness, "vm.slot_refused") == []
    assert logged(harness, "vm.slot_wait") == []
    assert placements(harness)[-1]["reason"] == "new_vm"


def test_a_start_refused_after_the_host_check_gives_its_core_back(harness: Harness) -> None:
    """The host check passes and books the start's core; the device has no ready golden, so the start is refused
    (`golden`, no passing peak) and does not go on: the booking is given back, no core stays held for nothing."""
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await start(manager, first, task)
        return caught.value.code, caught.value.name, len(manager.env.admission.starts)

    assert harness.run(body) == ("capacity_exhausted", "golden", 0)


def test_a_test_tasks_own_vm_passes_no_host_check(harness: Harness) -> None:
    """ADR-112: a new main session of a test workgroup's task (`dedicated`) with its bond on a host over its CPU bound
    takes the task's own running VM - no host check refuses it, and it books no core."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    second, _task = attempt(harness, task)

    async def body(manager: VmManager) -> Any:
        own = await own_vm(manager, first, task)
        manager.env.admission.starts.clear()  # the boot of the task's VM is over
        busy(manager)
        again = await own_vm(manager, second, task, prefer=(own.id,))
        return own.id, again.id, len(manager.env.admission.starts)

    own, again, booked = harness.run(body)
    assert again == own
    assert booked == 0
    assert logged(harness, "vm.slot_refused") == []
    assert harness.sql("SELECT dedicated_task_id::text AS t FROM runner.vm WHERE id = %s", (own,)) == [{"t": task}]


def test_subagents_resumes_and_restarts_pass_no_host_check(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    child = new_session(harness)
    restarted = new_session(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        vm = await start(manager, first, task)
        manager.env.admission.starts.clear()  # the boot of the first VM is over
        busy(manager)
        found = [(await start(manager, child, task, depth=1)).id]  # a subagent of a running parent
        found.append((await manager.ensure_vm(ORG, WG_A, session_id=restarted, task_id=task)).id)  # HOT-42 restart
        bond = Bond(first, task, 0, vm.id)  # a resume on its own VM
        found.append((await manager.ensure_vm(ORG, WG_A, prefer=[vm.id], bond=bond, task_id=task)).id)
        return vm.id, found, len(manager.env.admission.starts)

    vm, found, booked = harness.run(body)
    assert found == [vm, vm, vm]
    assert booked == 0  # only a new main session's start counts here
    assert logged(harness, "vm.slot_refused") == []

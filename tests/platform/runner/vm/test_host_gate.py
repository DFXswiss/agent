"""U-RUN-vm host check (ADR-626 addendum of 2026-12-07; 05-runner.md section 3.3): a new main session joins no running
VM while the host is over its CPU bound or short of really free memory - the room check of a running VM measures that
VM only. It is refused `capacity_exhausted` with the hold of every refusal, so the hub places its next attempt on
another device; the task's next attempt that the hub sends back here after that refusal (its last resort, read from
the store) is placed as without the check. A start
placed on a running VM counts as a start in flight for the next check. Subagents, resumes and the restart of a failed
start pass no such check.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.admission import CpuSample
from agent_runner.errors import RunnerError
from agent_runner.vm.capacity import compute
from agent_runner.vm.lifecycle import Bond, VmManager

from .guests import ORG, WG_A, Harness
from .test_placement import measured, new_session, placements, settings
from .test_preferred_room import task_of


def attempt(harness: Harness, task: str | None = None) -> tuple[str, str]:
    """A new main session in `vm_assigning` of `task` (a new task when None), newer than every one before: its ID and
    its task."""
    session = new_session(harness)
    harness.sql("UPDATE runner.session SET created_at = clock_timestamp() WHERE id = %s", (session,))
    if task is None:
        return session, task_of(harness, session)
    harness.sql("UPDATE runner.session SET task_id = %s WHERE id = %s", (task, session))
    return session, task


async def start(manager: VmManager, session: str, task: str, *, depth: int = 0) -> Any:
    """The start's step `vm` of a new session (`sessions.start.Starter._ensure_vm`)."""
    return await manager.ensure_vm(ORG, WG_A, session_id=session, bond=Bond(session, task, depth), task_id=task)


def failed(harness: Harness, session: str) -> None:
    """The session ended `failed` (the start ends a refused session so, `sessions.start`)."""
    harness.sql("UPDATE runner.session SET state = 'failed' WHERE id = %s", (session,))


def logged(harness: Harness, name: str) -> list[dict[str, str | int]]:
    return [fields for found, fields in harness.logs if found == name]


def holds(manager: VmManager) -> dict[str | None, str | None]:
    """The holds of refused sessions: task -> reason (VM-QUEUE)."""
    return {item.task_id: item.reason for item in manager.env.admission.live() if item.until is not None}


def busy(manager: VmManager) -> None:
    """The CPU over the admission's bound (the former rule by the load per core, `Admission.cpu_ok`)."""

    async def load() -> float:
        return 1.5

    manager.env.admission.cpu_load = load


def test_the_measured_memory_alone_makes_a_host_short() -> None:
    budget = 32768 - 4096
    free = compute(physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=[], measured_used_mib=8192)
    short = compute(physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=[], measured_used_mib=27000)
    assert not free.measured_short and free.measured_free_mib == budget - 8192
    assert short.measured_short and short.measured_free_mib == 1672 < budget // 10
    # the promise does not count: every byte promised, but the RAM really free
    vms = [("running", 8192)] * 7
    promised = compute(physical_mib=32768, reserve_mib=None, vm_memory_mib=8192, vms=vms, measured_used_mib=4096)
    assert promised.memory_free_mib == 0 and promised.capacity_low and not promised.measured_short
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
        # the hub's next attempt of the task comes back here: no other device could take it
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


def test_the_last_resort_follows_the_store_not_a_hold_in_memory(harness: Harness) -> None:
    """The hold of the refusal ran out (or the runner restarted) before the hub sent the task back - its refusal hold
    may be longer than `REFUSAL_HOLD_S`: the refused session in the store still makes the attempt the last resort. A
    task whose earlier session here was placed is refused again: only a refusal in a row lets it through."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    second, other = attempt(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        vm = await start(manager, first, task)
        busy(manager)
        with pytest.raises(RunnerError):
            await start(manager, second, other)
        failed(harness, second)
        manager.env.admission.tickets.clear()  # no hold left
        again, _task = attempt(harness, other)
        back = await start(manager, again, other)
        failed(harness, again)  # it ended later; the task's next session here is checked again
        later, _task = attempt(harness, other)
        with pytest.raises(RunnerError) as caught:
            await start(manager, later, other)
        return vm.id, back.id, caught.value.name

    vm, back, name = harness.run(body)
    assert (back, name) == (vm, "host_cpu")
    assert [fields["reason"] for fields in logged(harness, "vm.host_last_resort")] == ["cpu"]


def test_a_host_short_of_really_free_memory_refuses_a_new_session(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    second, other = attempt(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        await start(manager, first, task)
        harness.measured = harness.physical_mib - 4096 - 1000  # 1000 MiB really free above the reserve
        with pytest.raises(RunnerError) as caught:
            await start(manager, second, other)
        return caught.value.name, holds(manager)

    name, held = harness.run(body)
    assert (name, held) == ("host_memory", {other: "memory"})
    slot = logged(harness, "vm.slot_refused")[-1]
    assert (slot["reason"], slot["measured_free_mib"]) == ("host_memory", 1000)
    assert logged(harness, "vm.host_last_resort") == []


def test_a_start_on_a_running_vm_is_a_start_in_flight_for_the_next_check(harness: Harness) -> None:
    """1.5 idle cores admit one start (`START_CORES`); the start placed on the running VM holds its core like a boot,
    so the next new session finds 0.5 and is refused."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first, task = attempt(harness)
    second, two = attempt(harness)
    third, three = attempt(harness)
    idle = [16.0]

    async def body(manager: VmManager) -> Any:
        admission = manager.env.admission

        async def sample() -> CpuSample:
            return CpuSample(idle[0], 16, "top")

        admission.cpu_sample = sample
        measured(manager, {})
        vm = await start(manager, first, task)  # a new VM: its boot holds a core (`_slot`)
        admission.starts.clear()
        idle[0], admission.sample = 1.5, None
        joined = await start(manager, second, two)
        booked = len(admission.starts)
        with pytest.raises(RunnerError) as caught:
            await start(manager, third, three)
        return vm.id, joined.id, booked, caught.value.name

    vm, joined, booked, name = harness.run(body)
    assert (joined, booked, name) == (vm, 1, "host_cpu")
    slot = logged(harness, "vm.slot_refused")[-1]
    assert (slot["idle_cores"], slot["starting_cores"], slot["source"]) == ("1.5", "1", "top")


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

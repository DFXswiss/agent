"""U-RUN-vm A session VM holds the sessions of one agent program (ADR-3028, 05-runner.md section 3.3): a new session is
never put on a VM, running or stopped, preferred or not, that holds a session of another program, and no start waits for
a VM made for another program.

Lima is the fake of `guests.py`, the store a real PostgreSQL database; the room of a VM is set per test.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import lifecycle
from agent_runner.vm.lifecycle import Bond, VmManager, hub_programs
from agent_runner.vm.records import VmRow

from .guests import ORG, WG_A, Harness
from .test_golden_switch_store import StoreHook
from .test_parallel_starts import Gate, logged, start, until
from .test_placement import FULL, measured, new_session, placements, sessions, set_state, settings
from .test_preferred_room import complete, resume_bond, task_of

CLAUDE, CODEX = "claude-code", "codex-app-server"
TASK = "0193001e-0000-7000-8000-0000000000aa"
ONE_SLOT = 32768 + 8400
"""Room on the host for one VM: no further one can be had."""


@pytest.fixture
def host(harness: Harness) -> Harness:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    return harness


def provisioned(harness: Harness, session_id: str, program: str) -> None:
    """The device recorded the program of the session (`model.access.remember`) and the session works."""
    harness.sql("UPDATE runner.session SET agent_program = %s, state = 'working' WHERE id = %s", (program, session_id))


def vm_of(harness: Harness, program: str, state: str = "working") -> tuple[VmRow, str]:
    """A VM with one session of `program` in `state`, and that session."""
    session_id = new_session(harness)
    row = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=session_id, program=program))
    provisioned(harness, session_id, program)
    set_state(harness, session_id, state)
    return row, session_id


def place(harness: Harness, program: str | None, **asked: Any) -> VmRow:
    """The VM of a new session of `program`, which works there afterwards."""
    session_id = new_session(harness)
    row = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=session_id, program=program, **asked))
    provisioned(harness, session_id, program or CLAUDE)
    return row


def test_a_session_of_the_other_program_gets_a_vm_of_its_own(host: Harness) -> None:
    """The running VM has room, but holds a session of the first program: not measured, passed over as `program`."""
    first, _ = vm_of(host, CLAUDE)
    second = place(host, CODEX)
    assert second.id != first.id
    line = placements(host)[-1]
    assert (line["reason"], line["passed_over"]) == ("new_vm", f"{first.id}:program")
    assert place(host, CLAUDE).id == first.id  # the next ones join the VM of their program
    assert place(host, None).id == first.id  # none named: the first program


def test_sessions_placed_a_moment_ago_count_with_the_program_of_their_placement(host: Harness) -> None:
    """Neither session is provisioned yet, so the store names no program: the placement does (`VmEnv.programs`)."""

    async def body(manager: VmManager) -> tuple[str, str, str]:
        one = await manager.ensure_vm(ORG, WG_A, session_id=new_session(host), program=CODEX)
        two = await manager.ensure_vm(ORG, WG_A, session_id=new_session(host), program=CLAUDE)
        three = await manager.ensure_vm(ORG, WG_A, session_id=new_session(host), program=CODEX)
        return one.id, two.id, three.id

    one, two, three = host.run(body)
    assert one == three != two


def test_after_a_restart_of_the_runner_the_hubs_entry_names_the_program(host: Harness) -> None:
    session_id = new_session(host)
    first = host.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=session_id, program=CODEX))
    listed = {"sessions": [{"session_id": session_id, "agent_program": CODEX}, {"session_id": "x"}, 1]}

    async def body(manager: VmManager) -> str:
        assert manager.env.programs == {}  # a new process
        manager.env.desired = lambda: listed
        return (await manager.ensure_vm(ORG, WG_A, session_id=new_session(host), program=CODEX)).id

    assert host.run(body) == first.id
    assert hub_programs(listed) == {session_id: CODEX}
    assert hub_programs(None) == hub_programs({"sessions": {}}) == {}


@pytest.mark.parametrize("state", ["suspended", "working"])
def test_an_ended_session_frees_the_vm_and_a_suspended_one_does_not(host: Harness, state: str) -> None:
    """A suspended session comes back to its VM, so the VM stays with its program until the session ended."""
    vm, session_id = vm_of(host, CLAUDE, state)
    assert place(host, CODEX, task_id=TASK).id != vm.id
    host.sql("UPDATE runner.session SET state = 'stopped' WHERE vm_id <> %s", (vm.id,))
    set_state(host, session_id, "stopped")
    host.physical_mib = ONE_SLOT
    assert vm.id in {place(host, CODEX).id, place(host, CODEX).id}


def test_a_child_leaves_its_parents_vm_of_another_program(host: Harness) -> None:
    """A subagent of its own program: the VM of its parent is preferred, but holds the parent's program."""
    vm, parent = vm_of(host, CLAUDE)
    child = new_session(host)
    placed = host.run(
        lambda manager: manager.ensure_vm(
            ORG, WG_A, session_id=child, prefer=[vm.id], bond=Bond(child, task_of(host, parent), 1), program=CODEX
        )
    )
    assert placed.id != vm.id
    line = placements(host)[-1]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == (
        "moved", vm.id, "new_vm", f"{vm.id}:program",
    )  # fmt: skip


def test_a_stopped_vm_of_another_program_is_neither_restarted_nor_replaced(host: Harness) -> None:
    vm, _ = vm_of(host, CLAUDE, "suspended")
    host.run(lambda manager: manager.stop_vm(vm.id))
    other = place(host, CODEX, prefer=[vm.id])
    assert other.id != vm.id
    assert {row["id"]: row["state"] for row in host.live()}[vm.id] == "stopped"
    assert f"{vm.id}:program" in str(placements(host)[-1]["passed_over"])
    # the first program restarts it
    assert place(host, CLAUDE).id == vm.id


def test_a_resume_goes_back_to_its_own_vm_whatever_runs_there(host: Harness) -> None:
    """A VM with two programs from before the rule: its suspended session resumes there; a new session of either program
    goes elsewhere until one program is left."""
    vm, _ = vm_of(host, CLAUDE)
    session_id = new_session(host)
    provisioned(host, session_id, CODEX)
    host.sql("UPDATE runner.session SET vm_id = %s, state = 'suspended' WHERE id = %s", (vm.id, session_id))
    bond = Bond(session_id, task_of(host, session_id), 0, vm.id)
    resumed = host.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[vm.id], bond=bond))
    assert resumed.id == vm.id
    codex = place(host, CODEX)
    assert codex.id != vm.id
    assert place(host, CLAUDE).id not in (vm.id, codex.id)


def test_a_resume_on_its_way_to_a_vm_counts_with_its_program(host: Harness) -> None:
    """A resume that left its full VM holds room on the new one, while its row still names the old one: the device's
    record names its program (`program` left out), and a session of the other program does not follow it."""
    old, session_id = vm_of(host, CODEX, "resuming")
    complete(host, session_id)

    async def body(manager: VmManager) -> tuple[str, str]:
        StoreHook().install(manager)
        measured(manager, {old.id: FULL})
        moved = await manager.ensure_vm(ORG, WG_A, prefer=[old.id], bond=resume_bond(host, session_id))
        assert sessions(host)[session_id][0] == old.id
        other = await manager.ensure_vm(ORG, WG_A, session_id=new_session(host), program=CLAUDE)
        return moved.id, other.id

    moved, other = host.run(body)
    assert len({old.id, moved, other}) == 3


def test_no_start_waits_for_a_vm_made_for_the_other_program(host: Harness) -> None:
    ids = [new_session(host) for _ in range(3)]
    clones = Gate(host, "clone")

    async def body(manager: VmManager) -> list[str]:
        one = start(manager, ids[0], program=CLAUDE)
        await clones.called()
        two = start(manager, ids[1], program=CODEX)
        await clones.called(2)  # its own VM at once
        three = start(manager, ids[2], program=CODEX)
        await until(lambda: len(logged(host, "vm.start_waits")) == 1)
        clones.open()
        return [row.id for row in await asyncio.gather(one, two, three)]

    one, two, three = host.run(body)
    assert one != two == three
    assert [line["session_id"] for line in logged(host, "vm.start_waits")] == [ids[2]]


def test_no_last_resort_mixes_the_programs(host: Harness) -> None:
    """No further VM can be had: a session of the other program is refused - on a VM of an older golden and on its
    parent's VM of an older golden or size, where a session of the VM's own program would be taken."""
    vm, parent = vm_of(host, CLAUDE)
    host.add_golden("g2", minute=5)
    host.physical_mib = ONE_SLOT

    def refused(**asked: Any) -> str:
        with pytest.raises(RunnerError) as caught:
            place(host, CODEX, task_id=TASK, **asked)
        return caught.value.code

    child = Bond(new_session(host), task_of(host, parent), 1)
    assert refused() == "capacity_exhausted"
    assert refused(prefer=[vm.id], bond=child) == "capacity_exhausted"
    assert place(host, CLAUDE, task_id=TASK).id == vm.id


@pytest.mark.parametrize("why", ["size", "golden"])
def test_a_parents_vm_that_takes_another_program_meanwhile_is_no_last_resort(host: Harness, why: str) -> None:
    """The parent's VM is passed over for its size or golden before any program is there; while the child's new VM fails
    a session of the other program is booked on it: the child is refused."""
    vm, parent = vm_of(host, CLAUDE)
    if why == "golden":
        host.add_golden("g2", minute=5)
    late = new_session(host)

    async def body(manager: VmManager) -> str:
        async def none(*_args: Any, **_kwargs: Any) -> VmRow:
            provisioned(host, late, CODEX)
            host.sql("UPDATE runner.session SET vm_id = %s WHERE id = %s", (vm.id, late))
            raise RunnerError("capacity_exhausted", "memory")

        manager._new_vm = none  # type: ignore[method-assign]
        child = new_session(host)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(
                ORG, WG_A, session_id=child, prefer=[vm.id], bond=Bond(child, task_of(host, parent), 1), task_id=TASK,
                cpus=8 if why == "size" else 4, program=CLAUDE,
            )  # fmt: skip
        return caught.value.code

    assert host.run(body) == "capacity_exhausted"
    assert f"{vm.id}:program" in str(placements(host)[-1]["passed_over"])


def test_only_the_newest_placements_keep_their_program(host: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, "PROGRAMS_KEPT", 2)

    async def body(manager: VmManager) -> dict[str, str]:
        for name in ("a", "b", "a", "c"):
            manager._remember_program(name, CODEX)
        return manager.env.programs

    assert list(host.run(body)) == ["a", "c"]

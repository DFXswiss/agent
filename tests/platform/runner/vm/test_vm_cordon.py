"""U-RUN-vm cordon (05-runner.md section 3.3, ADR-075 addendum 10): an operator closes one workgroup VM for new
sessions (`agent-runner vm cordon`) and opens it again (`vm uncordon`); a requested `vm replace` closes it the same way
until it is carried out. A closed VM takes no new session in any step of the placement - not as a running VM with
room, not as a stopped VM to restart, not as a preferred VM a session may leave (the rule of a full preferred VM,
HOT-48) -; a session tied to it stays with the reason when the VM has room for a new task or, a resume on its own VM,
room for itself, else it waits (`vm_full`, ADR-364 addendum 1). A resume that left its own closed VM and finds no other
one takes it back with that room (the last resort); a new session is refused. The sessions on it are not touched; the
state survives a restart of the runner and ends with the VM.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database; every
`harness.run` builds a new `VmManager` over the same instances and store, as the daemon does after a restart. The
command runs end to end through `run_cli` like `test_vm_replace.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.cli import run_cli
from agent_runner.errors import RunnerError
from agent_runner.store.cluster import ClusterTools
from agent_runner.vm import records
from agent_runner.vm.lifecycle import Bond, VmManager
from agent_runner.vm.room import Room

from .conftest import STATE_ENV, FakeLimactl, install_binary
from .guests import NOW, ORG, WG_A, Harness
from .test_choice import add_row, rows_only
from .test_golden_switch import Checkpoints
from .test_golden_switch_store import StoreHook, accept, context_row
from .test_lifecycle import ensure, stop_vm_of
from .test_placement import FULL, ROOM, measured, new_session, placements, sessions, set_state, settings
from .test_preferred_room import alerts, complete, paused, resume_bond, two_vms
from .test_vm_replace import lose, replace, request, running_vm

TASK = "01930003-0000-7000-8000-000000000001"


def cordon(harness: Harness, vm_id: str) -> None:
    harness.sql("INSERT INTO runner.vm_cordon (vm_id, cordoned_at) VALUES (%s, %s)", (vm_id, NOW))


def with_golden(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)


# -- new tasks ----------------------------------------------------------------------------------------------------


def test_a_new_task_passes_over_a_closed_running_vm_with_room_whose_sessions_stay(harness: Harness) -> None:
    """The finding: the placement kept putting new sessions on the VMs an operator wanted to drain. A closed VM is not
    even measured; its working session is not touched."""
    with_golden(harness)
    first = new_session(harness)
    closed = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=first))
    set_state(harness, first, "working")
    cordon(harness, closed.id)
    second = new_session(harness)

    async def body(manager: VmManager) -> Any:
        seen = measured(manager, {})  # it would have room
        new = await manager.ensure_vm(ORG, WG_A, session_id=second)
        return new, seen, dict(manager.env.room_checks), dict(manager.env.placements)

    new, seen, checks, counted = harness.run(body)
    assert new.id != closed.id
    assert seen == []
    assert (checks, counted) == ({"cordoned": 1}, {"new_vm": 1})
    line = placements(harness)[-1]
    assert (line["reason"], line["vm_id"], line["passed_over"]) == ("new_vm", new.id, f"{closed.id}:cordoned")
    assert "cordoned" not in line  # the chosen VM is open
    assert sessions(harness)[first] == (closed.id, "working")
    assert {row["id"]: row["state"] for row in harness.live()} == {closed.id: "running", new.id: "running"}


def test_a_new_task_neither_restarts_nor_replaces_a_closed_stopped_vm(harness: Harness) -> None:
    """A stopped closed VM is not restarted for a new task, and a closed one of an older golden whose sessions may move
    is not replaced either: both stay as they are, a new VM takes the task."""
    with_golden(harness)
    stopped = stop_vm_of(harness)
    cordon(harness, stopped.id)
    new = harness.run(ensure())
    assert new.id != stopped.id
    assert {row["id"]: row["state"] for row in harness.live()} == {stopped.id: "stopped", new.id: "running"}
    assert placements(harness)[-1]["passed_over"] == f"{stopped.id}:cordoned"
    assert placements(harness)[-1]["reason"] == "new_vm"

    harness.add_golden("g2", minute=5)  # the stopped VM is outdated now and has no session: it could be replaced

    async def body(manager: VmManager) -> Any:
        measured(manager, {new.id: Room(False)})
        return await manager.ensure_vm(ORG, WG_A)

    third = harness.run(body)
    assert third.id not in (stopped.id, new.id)
    assert harness.sql("SELECT state FROM runner.vm WHERE id = %s", (stopped.id,)) == [{"state": "stopped"}]
    assert "vm.golden_replaced" not in [name for name, _ in harness.logs]


def test_a_closed_vm_of_an_older_golden_is_no_fallback_for_a_new_task(harness: Harness) -> None:
    """Without a slot for a VM of the newest golden a running VM of an older golden with room takes a new task
    (ADR-075 addendum 8) - a closed one does not: the task is refused and the hub places the next attempt."""
    with_golden(harness)
    first = new_session(harness)
    old = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=first))
    set_state(harness, first, "working")
    harness.add_golden("g2", minute=5)
    harness.physical_mib = 32768 + 8400  # one slot, held by the old VM
    cordon(harness, old.id)

    async def body(manager: VmManager) -> str:
        measured(manager, {})
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))
        return caught.value.code

    assert harness.run(body) == "capacity_exhausted"
    line = placements(harness)[-1]
    assert (line["reason"], line["passed_over"], line["code"]) == (
        "refused", f"{old.id}:cordoned", "capacity_exhausted",
    )  # fmt: skip


# -- sessions that prefer a closed VM -------------------------------------------------------------------------------


def test_a_resume_with_a_complete_checkpoint_leaves_a_closed_vm_and_one_without_stays(harness: Harness) -> None:
    """(a) A resume whose own VM is closed moves like a session leaving a full preferred VM (HOT-48): only with a
    complete checkpoint to continue from. One whose checkpoint is still due stays and the placement says why."""
    with_golden(harness)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        closed, other = await two_vms(harness, rooms)(manager)
        rooms.clear()  # both VMs have room now: only the cordon decides
        cordon(harness, closed)
        StoreHook().install(manager)
        leaving = paused(harness, closed)
        complete(harness, leaving)
        moved = await manager.ensure_vm(ORG, WG_A, prefer=[closed], bond=resume_bond(harness, leaving))
        staying = paused(harness, closed)
        accept(harness, staying)
        context_row(harness, staying, due_at=NOW)
        kept = await manager.ensure_vm(ORG, WG_A, prefer=[closed], bond=resume_bond(harness, staying))
        return closed, other, moved.id, kept.id, dict(manager.env.room_checks), leaving

    closed, other, moved, kept, checks, leaving = harness.run(body)
    assert (moved, kept) == (other, closed)
    left, stayed = placements(harness)[-2:]
    assert left == {
        "wg_id": WG_A,
        "vm_id": other,
        "reason": "moved",
        "cpus": 4,
        "memory_mib": 8192,
        **ROOM.fields(),
        "passed_over": f"{closed}:cordoned",
        "from": closed,
        "via": "room",
        "session_id": leaving,
    }
    assert (stayed["reason"], stayed["vm_id"], stayed["stay"], stayed["cordoned"], stayed["fits"]) == (
        "preferred", closed, "checkpoint_due", "cordon", "yes",
    )  # fmt: skip
    assert stayed["passed_over"] == "none"
    assert checks["cordoned"] == 1
    assert alerts(harness) == []  # it has room: no `vm_placed_full`


def test_a_new_subagent_leaves_a_closed_vm_and_a_resumed_one_stays(harness: Harness) -> None:
    """(b) A subagent follows the rule of every other session (`VmManager._stays`, ADR-075 addendum 9): a new one
    leaves its parent's closed VM like a new task; a resumed child keeps its own VM (`stay=subagent_resume`) - the
    placement names the closed VM. A new main session of a task whose session works there leaves it as well: a new
    session has nothing on the VM (ADR-364 addendum 1), and a closed VM takes no new session."""
    with_golden(harness)
    parent = new_session(harness)
    closed = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    task = str(harness.sql("SELECT task_id FROM runner.session WHERE id = %s", (parent,))[0]["task_id"])
    cordon(harness, closed.id)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        child = await manager.ensure_vm(ORG, WG_A, prefer=[closed.id], bond=Bond(str(uuid.uuid4()), task, 1))
        resumed = await manager.ensure_vm(
            ORG, WG_A, prefer=[closed.id], bond=Bond(str(uuid.uuid4()), task, 1, closed.id)
        )
        sibling = await manager.ensure_vm(ORG, WG_A, prefer=[closed.id], bond=Bond(str(uuid.uuid4()), task))
        return child.id, resumed.id, sibling.id

    child, resumed, sibling = harness.run(body)
    assert (child != closed.id, resumed, sibling != closed.id) == (True, closed.id, True)
    moved, stayed, left = placements(harness)[-3:]
    assert (moved["reason"], moved["from"], moved["passed_over"]) == ("moved", closed.id, f"{closed.id}:cordoned")
    assert (stayed["stay"], stayed["cordoned"]) == ("subagent_resume", "cordon")
    assert (left["reason"], left["from"], left["passed_over"]) == ("moved", closed.id, f"{closed.id}:cordoned")


def test_a_closed_parent_vm_of_an_older_golden_is_passed_over_as_closed_and_no_fallback(
    harness: Harness,
) -> None:
    """The closed check comes before the new-task rule of a new subagent (ADR-075 addenda 9 and 10): its closed parent
    VM of an older golden is passed over as `cordoned`, not `golden`, so it is no `capacity_exhausted` fallback; when no
    other VM can be had the new subagent is refused like a new task (ADR-364 addendum 1), also though the VM has
    room."""
    with_golden(harness)
    parent = new_session(harness)
    closed = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    task = str(harness.sql("SELECT task_id FROM runner.session WHERE id = %s", (parent,))[0]["task_id"])
    harness.add_golden("g2", minute=5)
    harness.physical_mib = 32768 + 8400  # one slot, held by the closed VM: no VM of the newest golden can be made
    cordon(harness, closed.id)

    async def body(manager: VmManager) -> Any:
        measured(manager, {})
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, prefer=[closed.id], bond=Bond(str(uuid.uuid4()), task, 1))
        return caught.value.code, dict(manager.env.room_checks)

    code, checks = harness.run(body)
    assert code == "capacity_exhausted"
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["passed_over"]) == (
        "refused", "capacity_exhausted", f"{closed.id}:cordoned",
    )  # fmt: skip
    assert "stay" not in line
    assert "golden" not in checks


def test_a_new_session_that_finds_no_other_vm_is_refused_also_by_a_closed_vm_with_room(harness: Harness) -> None:
    """A new session that may leave the closed VM but finds no other one (no ready golden: `capacity_exhausted`) is
    refused like a new task (ADR-364 addendum 1): it has nothing on the closed VM, and the hub places the next
    attempt."""

    async def body(manager: VmManager) -> Any:
        await add_row(manager, "vm-00000001")
        cordon(harness, "vm-00000001")
        measured(manager, {})
        bond = Bond(str(uuid.uuid4()), str(uuid.uuid4()))
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, prefer=["vm-00000001", "vm-00000001"], bond=bond)
        return caught.value.code, dict(manager.env.placements)

    code, counted = harness.run(rows_only(body), reconcile=False)
    assert code == "capacity_exhausted"
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["passed_over"]) == (
        "refused", "capacity_exhausted", "vm-00000001:cordoned",
    )  # fmt: skip
    assert "stay" not in line
    assert counted == {"refused": 1}


ITSELF = Room(False, 3584, 3584, 0.25, 0.5, 0, 2048)  # no room for a new task, room for a resume: 3584 - 512 >= 2048


def resume_on_closed(harness: Harness, closed_room: Room, *, due: bool, other_room: Room = ROOM) -> Any:
    """A resume on its own closed VM measured as `closed_room` (the other VM as `other_room`): its checkpoint is still
    due (`due`, tied to the VM) or complete (it may leave). Returns the closed VM, the other one and the chosen VM's ID
    or the refusal's code and detail."""

    async def body(manager: VmManager) -> Any:
        rooms: dict[str, Room] = {}
        closed, other = await two_vms(harness, rooms)(manager)
        rooms.clear()
        rooms |= {closed: closed_room, other: other_room}
        cordon(harness, closed)
        StoreHook().install(manager)
        session = paused(harness, closed)
        if due:
            accept(harness, session)
            context_row(harness, session, due_at=NOW)
        else:
            complete(harness, session)
            harness.sql("UPDATE runner.golden SET state = 'retired'")  # no new VM either
        try:
            chosen = await manager.ensure_vm(ORG, WG_A, prefer=[closed], bond=resume_bond(harness, session))
        except RunnerError as exc:
            return closed, other, (exc.code, exc.name)
        return closed, other, chosen.id

    return body


def test_a_tied_resume_stays_on_its_closed_vm_with_room_for_itself(harness: Harness) -> None:
    """A resume whose checkpoint is still due needs room for itself only on its closed VM (`Room.takes_resume`), not
    room for a new task: its task is there already."""
    with_golden(harness)
    closed, _, chosen = harness.run(resume_on_closed(harness, ITSELF, due=True))
    assert chosen == closed
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["cordoned"], line["fits"]) == (
        "preferred", "checkpoint_due", "cordon", "no",
    )  # fmt: skip
    assert alerts(harness) == []


def test_a_tied_resume_waits_for_room_on_its_closed_vm(harness: Harness) -> None:
    """Without room for itself the tied resume waits (`vm_full`): no start on a VM below its reserve, closed or not;
    the refusal and its alert name the closed VM."""
    with_golden(harness)
    closed, _, refused = harness.run(resume_on_closed(harness, FULL, due=True))
    assert refused == ("vm_full", "checkpoint_due")
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["stay"], line["cordoned"]) == (
        "refused", "vm_full", "checkpoint_due", "cordon",
    )  # fmt: skip
    assert [(alert["vm_id"], alert["stay"]) for alert in alerts(harness)] == [(closed, "checkpoint_due")]


def test_a_resume_that_finds_no_other_vm_takes_back_its_closed_vm_with_room_for_itself(harness: Harness) -> None:
    """A resume with a complete checkpoint leaves its closed VM; when the other VM is full and no new VM can be made
    it takes its own VM back as the last resort - with room for itself, like the resume whose checkpoint is due."""
    with_golden(harness)
    closed, _, chosen = harness.run(resume_on_closed(harness, ITSELF, due=False, other_room=FULL))
    assert chosen == closed
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["cordoned"], str(line["passed_over"]).split(",")[0]) == (
        "preferred", "capacity_exhausted", "cordon", f"{closed}:cordoned",
    )  # fmt: skip


def test_a_resume_that_finds_no_other_vm_waits_when_its_closed_vm_has_no_room(harness: Harness) -> None:
    with_golden(harness)
    closed, _, refused = harness.run(resume_on_closed(harness, FULL, due=False, other_room=FULL))
    assert refused == ("vm_full", "capacity_exhausted")
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["cordoned"]) == ("refused", "vm_full", "cordon")
    assert [alert["vm_id"] for alert in alerts(harness)] == [closed]


def test_a_new_session_never_restarts_a_closed_stopped_vm_as_the_last_resort(harness: Harness) -> None:
    """A new session that prefers a closed stopped VM and finds no other one (no ready golden) is refused; the VM stays
    stopped, so it cannot hold up a requested replacement."""
    with_golden(harness)
    stopped = stop_vm_of(harness)
    cordon(harness, stopped.id)
    harness.sql("UPDATE runner.golden SET state = 'retired'")

    async def body(manager: VmManager) -> str:
        measured(manager, {})
        bond = Bond(str(uuid.uuid4()), str(uuid.uuid4()))
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness), prefer=[stopped.id], bond=bond)
        return caught.value.code

    assert harness.run(body) == "capacity_exhausted"
    assert {row["id"]: row["state"] for row in harness.live()} == {stopped.id: "stopped"}
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["passed_over"]) == (
        "refused", "capacity_exhausted", f"{stopped.id}:cordoned",
    )  # fmt: skip


def test_a_resume_leaves_a_closed_stopped_vm_without_restarting_it(harness: Harness) -> None:
    with_golden(harness)
    stopped = stop_vm_of(harness)
    cordon(harness, stopped.id)

    async def body(manager: VmManager) -> Any:
        StoreHook().install(manager)
        session = paused(harness, stopped.id)
        complete(harness, session)
        return await manager.ensure_vm(ORG, WG_A, prefer=[stopped.id], bond=resume_bond(harness, session))

    chosen = harness.run(body)
    assert chosen.id != stopped.id
    assert {row["id"]: row["state"] for row in harness.live()} == {stopped.id: "stopped", chosen.id: "running"}
    line = placements(harness)[-1]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == (
        "moved", stopped.id, "new_vm", f"{stopped.id}:cordoned",
    )  # fmt: skip


def test_a_closed_stopped_vm_is_restarted_for_a_tied_session_and_as_the_last_resort(harness: Harness) -> None:
    """A resume whose checkpoint is still due restarts its closed stopped VM (`stay=checkpoint_due`); one that may
    leave but finds no other VM (no ready golden) restarts it as the last resort (`stay=capacity_exhausted`)."""
    with_golden(harness)
    stopped = stop_vm_of(harness)
    cordon(harness, stopped.id)

    async def tied(manager: VmManager) -> Any:
        StoreHook().install(manager)
        session = paused(harness, stopped.id)
        accept(harness, session)
        context_row(harness, session, due_at=NOW)
        return await manager.ensure_vm(ORG, WG_A, prefer=[stopped.id], bond=resume_bond(harness, session))

    assert harness.run(tied).id == stopped.id
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["cordoned"], line["passed_over"]) == (
        "preferred", "checkpoint_due", "cordon", "none",
    )  # fmt: skip

    async def stop(manager: VmManager) -> Any:
        return await manager.stop_vm(stopped.id)

    harness.run(stop)
    harness.sql("UPDATE runner.golden SET state = 'retired'")

    async def last_resort(manager: VmManager) -> Any:
        StoreHook().install(manager)
        session = paused(harness, stopped.id)
        complete(harness, session)
        return await manager.ensure_vm(ORG, WG_A, prefer=[stopped.id], bond=resume_bond(harness, session))

    assert harness.run(last_resort).id == stopped.id
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["cordoned"], line["passed_over"]) == (
        "preferred", "capacity_exhausted", "cordon", f"{stopped.id}:cordoned",
    )  # fmt: skip
    assert "fits" not in line  # a stopped VM is not measured


def test_a_last_resort_vm_whose_instance_is_gone_is_left_out_and_the_choice_starts_over(harness: Harness) -> None:
    """The last-resort restart of a closed stopped VM finds its instance gone (HOT-38): the VM is deleted and the
    choice starts over without it, ending with the code of the missing VM (`capacity_exhausted`), not
    `vm_start_failed`, and the refusal names no stay."""
    with_golden(harness)
    stopped = stop_vm_of(harness)
    cordon(harness, stopped.id)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    lose(harness, stopped)

    async def body(manager: VmManager) -> str:
        manager._reconciled.set()  # a daemon that runs: the reconciliation was before the instance went
        StoreHook().install(manager)
        session = paused(harness, stopped.id)
        complete(harness, session)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, prefer=[stopped.id], bond=resume_bond(harness, session))
        return caught.value.code

    assert harness.run(body, reconcile=False) == "capacity_exhausted"
    assert harness.sql("SELECT state FROM runner.vm WHERE id = %s", (stopped.id,)) == [{"state": "deleted"}]
    line = placements(harness)[-1]
    assert (line["reason"], line["code"]) == ("refused", "capacity_exhausted")
    assert "stay" not in line
    assert ("vm.instance_missing", {"vm_id": stopped.id, "lima_name": stopped.lima_name}) in harness.logs


# -- `vm replace`, restarts, the end of the state ------------------------------------------------------------------


def test_a_requested_replacement_closes_the_vm_until_it_is_carried_out(harness: Harness) -> None:
    """`vm replace` waits while a session works; new placements could keep the VM busy for ever (the finding). From the
    request on it is closed like a cordon; the replacement ends both."""
    old = running_vm(harness)
    working = harness.session(old.id, WG_A, "working")
    task = str(harness.sql("SELECT task_id FROM runner.session WHERE id = %s", (working,))[0]["task_id"])
    request(harness, old.id)

    async def placed(manager: VmManager) -> Any:
        measured(manager, {})
        new = await manager.ensure_vm(ORG, WG_A)
        # a new session of the task whose session works there leaves it too: it has nothing on the VM (ADR-364
        # addendum 1)
        sibling = await manager.ensure_vm(ORG, WG_A, prefer=[old.id], bond=Bond(str(uuid.uuid4()), task))
        return new.id, sibling.id, await records.cordoned(manager.env.db)

    new, sibling, closed = harness.run(placed)
    assert (new != old.id, sibling != old.id) == (True, True)
    assert closed == {old.id: "replace"}
    first, second = placements(harness)[-2:]
    assert first["passed_over"] == second["passed_over"] == f"{old.id}:cordoned"
    assert (second["reason"], second["from"]) == ("moved", old.id)

    cordon(harness, old.id)  # closed by hand as well
    assert harness.run(lambda manager: records.cordoned(manager.env.db)) == {old.id: "cordon,replace"}
    set_state(harness, working, "suspended")
    assert replace(harness, Checkpoints(harness)) == [old.id]
    assert harness.sql("SELECT * FROM runner.vm_cordon") == []
    assert harness.sql("SELECT * FROM runner.vm_replace_request") == []
    assert ("vm.cordon_ended", {"vm_id": old.id}) in harness.logs
    assert harness.run(lambda manager: records.cordoned(manager.env.db)) == {}


def test_the_cordon_survives_a_restart_of_the_runner_and_ends_with_the_vm(harness: Harness) -> None:
    with_golden(harness)
    closed = harness.run(ensure())
    cordon(harness, closed.id)

    async def place(manager: VmManager) -> str:
        measured(manager, {row["id"]: Room(False) for row in harness.live() if row["id"] != closed.id})
        return (await manager.ensure_vm(ORG, WG_A)).id

    for _ in range(2):  # each run is a new VmManager over the same store: the daemon after a restart
        assert harness.run(place) != closed.id
        assert f"{closed.id}:cordoned" in str(placements(harness)[-1]["passed_over"]).split(",")

    harness.sql("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (closed.id,))

    async def gone(manager: VmManager) -> Any:
        return await records.cordoned(manager.env.db), await manager.replace_pass()

    assert harness.run(gone) == ({}, [])
    assert harness.sql("SELECT * FROM runner.vm_cordon") == []
    assert ("vm.cordon_ended", {"vm_id": closed.id}) in harness.logs


def test_only_live_shared_workgroup_vms_count_as_closed(harness: Harness) -> None:
    """`records.cordoned` and `prune_cordons`: a row of a deleted VM, of a VM made for one task, of a pool VM or of no
    VM at all counts no more and goes at the next pass; a live workgroup VM keeps its cordon."""

    async def body(manager: VmManager) -> Any:
        for vm_id, state in (("vm-00000001", "running"), ("vm-00000002", "deleted"), ("vm-00000003", "stopped")):
            await add_row(manager, vm_id, state=state)
        await records.update(manager.env.db, "vm-00000003", dedicated_task_id=TASK)
        await add_row(manager, "vm-00000004", state="pool")
        await records.update(manager.env.db, "vm-00000004", wg_id=None, org_id=None)
        for vm_id in ("vm-00000001", "vm-00000002", "vm-00000003", "vm-00000004", "vm-0000ffff"):
            cordon(harness, vm_id)
        before = await records.cordoned(manager.env.db)
        return before, await records.prune_cordons(manager.env.db), await records.cordoned(manager.env.db)

    before, pruned, after = harness.run(rows_only(body), reconcile=False)
    assert before == after == {"vm-00000001": "cordon"}
    assert pruned == ["vm-00000002", "vm-00000003", "vm-00000004", "vm-0000ffff"]
    assert harness.sql("SELECT vm_id FROM runner.vm_cordon") == [{"vm_id": "vm-00000001"}]


# -- the command ----------------------------------------------------------------------------------------------------


@pytest.fixture
def command(
    make_host: Callable[..., Any], store_dsn: str, runner_home: Path, tmp_path: Path
) -> Callable[..., tuple[int, str, str]]:
    fake = FakeLimactl(lima_dir=tmp_path / "lima")
    state = tmp_path / "limactl.json"
    install_binary(tmp_path / "bin")

    def call(*argv: str, exists: bool = True) -> tuple[int, str, str]:
        fake.save(state)
        tools = ClusterTools(
            ensure=lambda path: "postgresql://unused",
            stop=lambda path: None,
            create_database=lambda admin, name: store_dsn,
            exists=lambda path: exists,
        )
        values = {
            "AGENT_RUNNER_HOME": str(runner_home),
            "AGENT_RUNNER_VM_PREFIX": "wp-cli-",
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            STATE_ENV: str(state),
        }
        captured = make_host(values, cluster=tools)
        code = run_cli(["vm", *argv], captured.host)
        return code, captured.stdout.getvalue(), captured.stderr.getvalue()

    return call


def test_the_commands_close_and_open_a_vm_and_say_what_lives_there(command: Any, store_dsn: str) -> None:
    def sql(query: str, *params: object) -> list[tuple[Any, ...]]:
        with psycopg.connect(store_dsn, autocommit=True) as conn:
            cursor = conn.execute(query, params or None)
            return list(cursor.fetchall()) if cursor.description else []

    sql(
        "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
        " memory_mib, created_at, dedicated_task_id) VALUES"
        " ('vm-0000000a', 'wp-cli-arp-0000000a', 'g1', %s, %s, 'running', 'x', 4, 8192, now(), NULL),"
        " ('vm-0000000b', 'wp-cli-arp-0000000b', 'g1', NULL, NULL, 'pool', 'x', 4, 8192, now(), NULL),"
        " ('vm-0000000c', 'wp-cli-arp-0000000c', 'g1', %s, %s, 'running', 'x', 4, 8192, now(), %s),"
        " ('vm-0000000d', 'wp-cli-arp-0000000d', 'g1', %s, %s, 'deleted', 'x', 4, 8192, now(), NULL)",
        WG_A, ORG, WG_A, ORG, TASK, WG_A, ORG,
    )  # fmt: skip
    for state, depth in (("working", 0), ("idle", 0), ("suspended", 1), ("working", 1), ("stopped", 1)):
        sql(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, depth, state, created_at)"
            " VALUES (gen_random_uuid(), gen_random_uuid(), %s, %s, 'vm-0000000a', %s, %s, now())",
            ORG, WG_A, depth, state,
        )  # fmt: skip
    counts = "working=2 resting=2 children=2"
    assert command("cordon", "vm-0000000a") == (
        0, f"runner.vm.cordon vm_id=vm-0000000a state=cordoned {counts}\n", ""
    )  # fmt: skip
    [(first,)] = sql("SELECT cordoned_at FROM runner.vm_cordon WHERE vm_id = 'vm-0000000a'")
    assert command("cordon", "vm-0000000a")[0] == 0  # asked again: still closed since the first time
    assert sql("SELECT cordoned_at FROM runner.vm_cordon") == [(first,)]
    assert command("uncordon", "vm-0000000a") == (
        0, f"runner.vm.uncordon vm_id=vm-0000000a state=open {counts}\n", ""
    )  # fmt: skip
    assert sql("SELECT * FROM runner.vm_cordon") == []
    assert command("uncordon", "vm-0000000a")[1].startswith("runner.vm.uncordon vm_id=vm-0000000a state=open ")
    # a requested replacement keeps the VM closed after `uncordon`
    sql("INSERT INTO runner.vm_replace_request (vm_id, requested_at) VALUES ('vm-0000000a', %s)", datetime.now(UTC))
    assert command("uncordon", "vm-0000000a")[1] == f"runner.vm.uncordon vm_id=vm-0000000a state=replace {counts}\n"
    # refused like `vm replace`: a pool VM, a VM made for one task, a deleted VM, an unknown VM
    for action in ("cordon", "uncordon"):
        for vm_id in ("vm-0000000b", "vm-0000000c", "vm-0000000d", "vm-0000ffff"):
            assert command(action, vm_id) == (1, "", f"runner.error code=vm_not_replaceable name={vm_id}\n")
        assert command(action, "nope")[2] == "runner.error code=vm_id_invalid\n"
        assert command(action, "vm-0000000a", exists=False)[2] == "runner.error code=store_unavailable\n"
    assert sql("SELECT * FROM runner.vm_cordon") == []

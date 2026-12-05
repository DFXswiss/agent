"""U-RUN-vm HOT-48 (05-runner.md section 3.3.1 "Preferred VMs"): a preferred VM gets the room check of new tasks. A
session leaves a preferred VM without room for a running VM with room, a stopped VM or a new VM when nothing live ties
it there - a main session, no other session of its task working there, and a resume that leaves its own VM has a
complete checkpoint (judged by the real `contexts.store` rows); a new subagent leaves it like a new task (ADR-075
addendum 9, `test_subagent_placement.py`). A resumed child, a task still working there, an incomplete checkpoint or a
move that finds no VM keep the VM; the placement says why and writes an alert line.

Lima is the fake of `guests.py`, the store a real PostgreSQL database; the room of a VM is set per test (`vm.room`
itself is covered in `test_room.py`).
"""

from __future__ import annotations

import uuid
from typing import Any

from agent_runner.vm.lifecycle import Bond, VmManager
from agent_runner.vm.room import Room

from .guests import NOW, ORG, WG_A, Harness
from .test_choice import add_row, rows_only
from .test_golden_switch_store import StoreHook, accept, context_row
from .test_placement import FULL, ROOM, measured, new_session, placements, settings


def task_of(harness: Harness, session_id: str) -> str:
    return str(harness.sql("SELECT task_id FROM runner.session WHERE id = %s", (session_id,))[0]["task_id"])


def vm_of(harness: Harness, session_id: str) -> str | None:
    found = harness.sql("SELECT vm_id FROM runner.session WHERE id = %s", (session_id,))[0]["vm_id"]
    return None if found is None else str(found)


def paused(harness: Harness, vm_id: str) -> str:
    """A main session on the VM whose resume began (`resuming`; its row still names the VM)."""
    return harness.session(vm_id, WG_A, "resuming")


def complete(harness: Harness, session_id: str) -> None:
    """The session worked and its newest checkpoint is complete: workspace `full`, not due, its object cached."""
    accept(harness, session_id)
    context_row(harness, session_id, checkpoint_state="full", archive_sha256="0" * 64)
    harness.sql(
        "INSERT INTO runner.context_object (object_id, task_id, session_id, org_id, wg_id, source, state, manifest,"
        " sig, bytes, created_at, kind) SELECT %s, task_id, id, org_id, wg_id, 'local', 'sealed', '{}'::jsonb, 'sig',"
        " 1, %s, 'context' FROM runner.session WHERE id = %s",
        (str(uuid.uuid4()), NOW, session_id),
    )


def resume_bond(harness: Harness, session_id: str) -> Bond:
    """The bond `prompts.resume` passes: the session, its task and depth, its own VM."""
    row = harness.sql("SELECT task_id::text AS task, depth, vm_id FROM runner.session WHERE id = %s", (session_id,))[0]
    return Bond(session_id, row["task"], row["depth"], row["vm_id"])


def alerts(harness: Harness) -> list[dict[str, str | int]]:
    return [fields for name, fields in harness.logs if name == "alert vm_placed_full"]


def two_vms(harness: Harness, rooms: dict[str, Room]) -> Any:
    """A full VM and a second one with room (the first one was full when the second task came)."""

    async def body(manager: VmManager) -> tuple[str, str]:
        measured(manager, rooms)
        full = await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))
        rooms[full.id] = FULL
        other = await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))
        return full.id, other.id

    return body


def test_a_resume_leaves_its_full_vm_for_a_vm_with_room_with_its_complete_checkpoint(harness: Harness) -> None:
    """The finding of 2026-12-01: a main session resumes after its suspension while its VM runs full; it moves to the
    VM with room and continues from its checkpoint there - the old code took the full VM (`reason=preferred
    fits=no`)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        StoreHook().install(manager)
        session = paused(harness, full)
        complete(harness, session)
        before = dict(manager.env.room_checks)
        chosen = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=resume_bond(harness, session))
        return full, other, session, chosen, before, dict(manager.env.room_checks), dict(manager.env.placements)

    full, other, session, chosen, before, checks, counted = harness.run(body)
    assert chosen.id == other != full
    assert placements(harness)[-1] == {
        "wg_id": WG_A,
        "vm_id": other,
        "reason": "moved",
        "cpus": 4,
        "memory_mib": 8192,
        **ROOM.fields(),
        "passed_over": f"{full}:full",
        "from": full,
        "via": "room",
    }
    assert checks == before | {"full": before["full"] + 1, "room": 1}  # the full VM is measured once
    assert counted["moved"] == 1
    assert alerts(harness) == []
    # the session row keeps its VM until the guest took the resume there (`prompts.resume`), its checkpoint is complete
    assert vm_of(harness, session) == full
    assert harness.sql("SELECT checkpoint_state FROM runner.context_session WHERE session_id = %s", (session,)) == [
        {"checkpoint_state": "full"}
    ]


def test_a_new_vm_takes_the_session_when_no_running_vm_has_room(harness: Harness) -> None:
    """A new main session of a task whose previous session (`resume_from`) ran on a full VM: a new VM takes it; the
    context restore of every main-session start carries the task's state (`contexts.restore`)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        first = new_session(harness)
        full = await manager.ensure_vm(ORG, WG_A, session_id=first)
        rooms[full.id] = FULL
        harness.sql("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (first,))
        follower = new_session(harness)
        harness.sql("UPDATE runner.session SET task_id = %s WHERE id = %s", (task_of(harness, first), follower))
        bond = Bond(follower, task_of(harness, first))
        chosen = await manager.ensure_vm(ORG, WG_A, session_id=follower, prefer=[full.id, full.id], bond=bond)
        return full.id, follower, chosen.id

    full, follower, chosen = harness.run(body)
    assert chosen != full
    assert vm_of(harness, follower) == chosen
    line = placements(harness)[-1]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == ("moved", full, "new_vm", f"{full}:full")
    assert "fits" not in line
    assert alerts(harness) == []


def test_a_second_preferred_vm_with_room_takes_the_session(harness: Harness) -> None:
    """The session's own VM is full (unmeasured: no answer in 2 s), the user's VM (`vm_id_pref`) has room."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        rooms[full] = Room(False)
        StoreHook().install(manager)
        session = paused(harness, full)
        complete(harness, session)
        chosen = await manager.ensure_vm(ORG, WG_A, prefer=[full, other], bond=resume_bond(harness, session))
        return full, other, chosen.id

    full, other, chosen = harness.run(body)
    assert chosen == other
    line = placements(harness)[-1]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == (
        "moved", full, "preferred", f"{full}:unmeasured",
    )  # fmt: skip


def test_an_incomplete_checkpoint_keeps_the_vm_and_the_alert_says_why(harness: Harness) -> None:
    """A resume whose newest checkpoint is still due would lose work on another VM: it stays, logged and alerted."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, _other = await two_vms(harness, rooms)(manager)
        StoreHook().install(manager)
        session = paused(harness, full)
        accept(harness, session)
        context_row(harness, session, due_at=NOW)
        booked = new_session(harness)  # the booking is the start's; the session ID is only for the log
        chosen = await manager.ensure_vm(
            ORG, WG_A, session_id=booked, prefer=[full], bond=resume_bond(harness, session)
        )
        return full, booked, chosen.id

    full, booked, chosen = harness.run(body)
    assert chosen == full
    line = placements(harness)[-1]
    assert (line["reason"], line["fits"], line["stay"]) == ("preferred", "no", "checkpoint_due")
    assert alerts(harness) == [
        {"vm_id": full, "wg_id": WG_A, "stay": "checkpoint_due", "session_id": booked, **FULL.fields()}
    ]


def test_a_resumed_child_and_a_working_task_keep_the_full_vm_a_new_child_does_not(harness: Harness) -> None:
    """A resumed child keeps its own full VM (a child has no checkpoint, ADR-075 addendum 9); a new main session of a
    task whose other session works on the full VM stays with it; a new child leaves it although its parent works
    there (`test_subagent_placement.py`). A suspended session of the task holds nothing."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        parent = paused(harness, full)
        task = task_of(harness, parent)
        harness.sql("UPDATE runner.session SET state = 'working' WHERE id = %s", (parent,))
        child = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 1, full))
        new_child = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 1))
        sibling = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task))
        harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (parent,))
        later = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task))
        return full, other, child.id, new_child.id, sibling.id, later.id

    full, other, child, new_child, sibling, later = harness.run(body)
    assert child == sibling == full
    assert new_child == other
    assert later != full
    assert [line.get("stay") for line in placements(harness)[-4:]] == ["subagent", None, "task_active", None]
    assert placements(harness)[-3]["reason"] == "moved"
    assert [alert["stay"] for alert in alerts(harness)] == ["subagent", "task_active"]


def test_on_a_vm_short_of_disk_only_what_lives_there_alone_stays(harness: Harness) -> None:
    """ADR-539: a VM below `VM_DISK_FREE_MIN_MIB` would fail every new sandbox at once (`sandbox_failed`, 2026-12-03).
    A new main session of a task that works there leaves it (on a VM that is only full it would stay, above); a
    resumed child keeps it (its sandbox and conversation exist there only) and is alerted."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}
    short = Room(False, 4096, 480, 0.35, 0.4, disk_free_mib=100, disk_low=True)

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        rooms[full] = short
        parent = paused(harness, full)
        task = task_of(harness, parent)
        harness.sql("UPDATE runner.session SET state = 'working' WHERE id = %s", (parent,))
        sibling = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task))
        child = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 1, full))
        return full, other, sibling.id, child.id

    full, other, sibling, child = harness.run(body)
    assert (sibling, child) == (other, full)
    moved, stayed = placements(harness)[-2:]
    assert (moved["reason"], moved["passed_over"], moved["from"]) == ("moved", f"{full}:disk", full)
    assert (stayed["reason"], stayed["stay"], stayed["disk"]) == ("preferred", "subagent", "low")
    assert [alert["stay"] for alert in alerts(harness)] == ["subagent"]


def test_a_session_whose_move_finds_no_vm_stays_and_is_never_refused(harness: Harness) -> None:
    """No other VM with room and no ready golden for a new one (`capacity_exhausted`): the session stays on the full
    VM, as before HOT-48, instead of failing; the code is the reason."""

    async def body(manager: VmManager) -> Any:
        await add_row(manager, "vm-00000001")
        measured(manager, {"vm-00000001": FULL})
        chosen = await manager.ensure_vm(
            ORG, WG_A, prefer=["vm-00000001"], bond=Bond(str(uuid.uuid4()), str(uuid.uuid4()))
        )
        return chosen.id, dict(manager.env.placements)

    chosen, counted = harness.run(rows_only(body), reconcile=False)
    assert chosen == "vm-00000001"
    line = placements(harness)[-1]
    assert (line["reason"], line["stay"], line["fits"], line["passed_over"]) == (
        "preferred", "capacity_exhausted", "no", "vm-00000001:full",
    )  # fmt: skip
    assert "from" not in line
    assert counted == {"preferred": 1}
    assert alerts(harness) == [{"vm_id": "vm-00000001", "wg_id": WG_A, "stay": "capacity_exhausted", **FULL.fields()}]

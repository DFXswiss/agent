"""U-RUN-vm HOT-48 (05-runner.md section 3.3.1 "Preferred VMs"): a preferred VM gets the room check of new tasks. A
session leaves a preferred VM without room for a running VM with room, a stopped VM or a new VM when nothing live ties
it there - a main session, no other session of its task working there, and a resume that leaves its own VM has a
complete checkpoint (judged by the real `contexts.store` rows); a new subagent leaves it as well (ADR-364 addendum 1).
A resumed subagent, a task still working there, an incomplete checkpoint or a move that finds no VM keep the VM; the
placement says why and writes an alert line.

Lima is the fake of `guests.py`, the store a real PostgreSQL database; the room of a VM is set per test (`vm.room`
itself is covered in `test_room.py`).
"""

from __future__ import annotations

import uuid
from typing import Any

from agent_runner.vm import room
from agent_runner.vm.lifecycle import Bond, VmManager
from agent_runner.vm.room import Room

from .guests import NOW, ORG, WG_A, Harness
from .test_choice import add_row, rows_only
from .test_golden_switch_store import StoreHook, accept, context_row
from .test_placement import FULL, ROOM, measured, new_session, placements, settings
from .test_room import MIB
from .test_room import measured as guest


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


def test_a_new_subagent_leaves_a_full_vm_a_resumed_one_and_a_working_task_keep_it(harness: Harness) -> None:
    """ADR-364 addendum 1: a VM below its reserve is filled no further, also not by subagents (the finding of
    2026-12-01: `fits=no ... stay=subagent`). A new subagent has its own empty workspace and nothing on its parent's
    VM: it goes to the VM with room. A resumed subagent has its conversation only on its VM and no checkpoint
    (`subagent_resume`); a new session of a task whose other session works on the full VM stays with it. A suspended
    session of the task holds nothing."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        parent = paused(harness, full)
        task = task_of(harness, parent)
        harness.sql("UPDATE runner.session SET state = 'working' WHERE id = %s", (parent,))
        child = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 1))
        resumed = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 1, full))
        sibling = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task))
        harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (parent,))
        later = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task))
        return full, other, child.id, resumed.id, sibling.id, later.id

    full, other, child, resumed, sibling, later = harness.run(body)
    assert child == other != full
    assert resumed == sibling == full
    assert later != full
    lines = placements(harness)[-4:]
    assert [(line["reason"], line.get("stay")) for line in lines] == [
        ("moved", None),
        ("preferred", "subagent_resume"),
        ("preferred", "task_active"),
        ("moved", None),
    ]
    assert (lines[0]["from"], lines[0]["via"]) == (full, "room")
    assert [alert["stay"] for alert in alerts(harness)] == ["subagent_resume", "task_active"]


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


def test_a_restart_after_an_agent_ended_on_a_full_vm_lands_in_a_vm_that_keeps_its_reserve(harness: Harness) -> None:
    """The incident of 2026-12-01 21:40 local (ADR-364 addendum 1, point 6): on `vm-54eeaeb1` (12 vCPUs, 7.7 GiB
    usable) the agents of six sessions ended at once with 1.0 GiB available and memory pressure. Their restart is a new
    main session of the same task that prefers the VM of the ended one; it goes through the same placement and lands
    on the VM that still keeps its reserve after it, never back into the full one. Both rooms are judged by `vm.room`
    from guest answers with the measured values."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    # 21:22: 1.0 of 7.7 GiB available, `some avg60` 0.13 %, the largest task 986 MiB; the VM beside it: 63 % available
    crowded = room.judge(guest(6.7, 3.0, [986 * MIB] * 6, total_gib=7.7, pressure=(0.13, 0.0)), 12, 0.85)
    spare = room.judge(guest(2.9, 0.8, [986 * MIB, 700 * MIB], total_gib=7.7, pressure=(0.0, 0.0)), 12, 0.85)
    assert (crowded.fits, crowded.reserve_mib, spare.fits) == (False, 2048, True)
    assert spare.available_mib is not None
    assert spare.need_mib is not None
    assert spare.reserve_mib is not None
    assert spare.available_mib - spare.need_mib >= spare.reserve_mib
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        measured(manager, rooms)
        ended = new_session(harness)
        full = await manager.ensure_vm(ORG, WG_A, session_id=ended)
        rooms[full.id] = crowded
        other = await manager.ensure_vm(ORG, WG_A, session_id=new_session(harness))
        rooms[other.id] = spare
        # the agent of `ended` is gone; the platform ends the session and starts the task again (HOT-51)
        harness.sql("UPDATE runner.session SET state = 'failed' WHERE id = %s", (ended,))
        restart = new_session(harness)
        harness.sql("UPDATE runner.session SET task_id = %s WHERE id = %s", (task_of(harness, ended), restart))
        bond = Bond(restart, task_of(harness, ended))
        chosen = await manager.ensure_vm(ORG, WG_A, session_id=restart, prefer=[full.id], bond=bond)
        return full.id, other.id, restart, chosen.id

    full, other, restart, chosen = harness.run(body)
    assert chosen == other != full
    assert vm_of(harness, restart) == other
    line = placements(harness)[-1]
    assert (line["reason"], line["from"], line["via"], line["passed_over"]) == ("moved", full, "room", f"{full}:full")
    assert {key: line[key] for key in spare.fields()} == spare.fields()
    assert alerts(harness) == []

"""U-RUN-vm HOT-48 (05-runner.md section 3.3.1 "Preferred VMs"): a preferred VM gets the room check of new tasks, and
no session starts or resumes on a VM without room (ADR-364 addendum 1). A new session - a new main session, also of a
task working there, a new subagent - leaves it for a running VM with room, a stopped VM or a new VM, and is refused
with the code when there is none; a resume leaves its own VM with a complete checkpoint (judged by the real
`contexts.store` rows). A resume tied to its VM - a resumed subagent, a task still working there, an incomplete
checkpoint - and a resume whose move finds no VM wait (`vm_full`); the placement says why and writes an alert line.

Lima is the fake of `guests.py`, the store a real PostgreSQL database; the room of a VM is set per test (`vm.room`
itself is covered in `test_room.py`).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import room
from agent_runner.vm.lifecycle import Bond, VmManager
from agent_runner.vm.room import UNMEASURED, Room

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
    return [fields for name, fields in harness.logs if name == "alert vm_full_wait"]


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
        "session_id": session,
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


def test_an_incomplete_checkpoint_waits_for_room_and_the_alert_says_why(harness: Harness) -> None:
    """A resume whose newest checkpoint is still due would lose work on another VM, and its own VM has no room: it is
    not started there (ADR-364 addendum 1, point 7) - refused with `vm_full`, nothing booked, logged and alerted."""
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
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=booked, prefer=[full], bond=resume_bond(harness, session))
        return full, booked, caught.value.code, caught.value.name, dict(manager.env.placements)

    full, booked, code, name, counted = harness.run(body)
    assert (code, name) == ("vm_full", "checkpoint_due")
    assert vm_of(harness, booked) is None
    line = placements(harness)[-1]
    assert (line["reason"], line["vm_id"], line["code"], line["stay"], line["fits"], line["passed_over"]) == (
        "refused", "none", "vm_full", "checkpoint_due", "no", f"{full}:full",
    )  # fmt: skip
    assert counted["refused"] == 1
    assert alerts(harness) == [
        {"vm_id": full, "wg_id": WG_A, "stay": "checkpoint_due", "session_id": booked, **FULL.fields()}
    ]


def test_new_sessions_leave_a_full_vm_and_resumes_tied_to_it_wait(harness: Harness) -> None:
    """ADR-364 addendum 1: a VM below its reserve gets no start at all (the finding of 2026-12-01, `fits=no ...
    stay=subagent`, and of 2026-12-02 02:45, `fits=unknown ... stay=subagent`). A new subagent and a new main session
    of a task whose other session works on the full VM have nothing there: both go to the VM with room. A resumed
    subagent (`subagent_resume`, no checkpoint) and a resumed main session of that working task (`task_active`) are tied
    to the VM: they wait (`vm_full`). An unmeasured VM (`fits=unknown`) counts the same."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        rooms[full] = UNMEASURED
        parent = paused(harness, full)
        task = task_of(harness, parent)
        harness.sql("UPDATE runner.session SET state = 'working' WHERE id = %s", (parent,))
        child = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 1))
        waits = []
        for bond in (Bond(str(uuid.uuid4()), task, 1, full), Bond(str(uuid.uuid4()), task, 0, full)):
            with pytest.raises(RunnerError) as caught:
                await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=bond)
            waits.append((caught.value.code, caught.value.name))
        sibling = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task))
        return full, other, child.id, waits, sibling.id

    full, other, child, waits, sibling = harness.run(body)
    assert child == sibling == other != full
    assert waits == [("vm_full", "subagent_resume"), ("vm_full", "task_active")]
    lines = placements(harness)[-4:]
    assert [(line["reason"], line.get("stay"), line.get("fits")) for line in lines] == [
        ("moved", None, "yes"),
        ("refused", "subagent_resume", "unknown"),
        ("refused", "task_active", "unknown"),
        ("moved", None, "yes"),
    ]
    assert (lines[0]["from"], lines[0]["via"]) == (full, "room")
    assert [(alert["vm_id"], alert["stay"]) for alert in alerts(harness)] == [
        (full, "subagent_resume"),
        (full, "task_active"),
    ]


def test_a_resume_tied_to_its_vm_takes_it_with_room_for_itself(harness: Harness) -> None:
    """Review of ADR-364 addendum 1 point 7: the VM has no room for one more task as large as the working task there,
    but room for the resume itself (`Room.takes_resume`) - a resumed subagent and a resumed main session of that task
    take it (`fits=no` with the reason why they are tied), no alert."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}
    itself = Room(False, 3584, 3584, 0.25, 0.5, 0, 2048)  # 3.5 GiB left, the largest task 3.5 GiB, reserve 2 GiB

    async def body(manager: VmManager) -> Any:
        full, _other = await two_vms(harness, rooms)(manager)
        rooms[full] = itself
        parent = paused(harness, full)
        task = task_of(harness, parent)
        harness.sql("UPDATE runner.session SET state = 'working' WHERE id = %s", (parent,))
        child = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 1, full))
        main = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 0, full))
        return full, child.id, main.id

    full, child, main = harness.run(body)
    assert child == main == full
    lines = placements(harness)[-2:]
    assert [(line["reason"], line["stay"], line["fits"]) for line in lines] == [
        ("preferred", "subagent_resume", "no"),
        ("preferred", "task_active", "no"),
    ]
    assert alerts(harness) == []


def test_a_resume_with_a_complete_checkpoint_stays_where_it_has_room_for_itself(harness: Harness) -> None:
    """Second review of ADR-364 addendum 1: a resume with a complete checkpoint could leave its own VM, but that VM has
    room for the session itself (`Room.takes_resume`) - it resumes there, no move, no restore, no new VM."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, _other = await two_vms(harness, rooms)(manager)
        rooms[full] = Room(False, 3584, 3584, 0.25, 0.5, 0, 2048)
        StoreHook().install(manager)
        session = paused(harness, full)
        complete(harness, session)
        chosen = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=resume_bond(harness, session))
        return full, chosen.id

    full, chosen = harness.run(body)
    assert chosen == full
    line = placements(harness)[-1]
    assert (line["reason"], line["fits"], line["passed_over"], line.get("stay")) == ("preferred", "no", "none", None)


def test_a_resume_with_a_complete_checkpoint_moves_away_from_its_working_task_and_holds_its_room(
    harness: Harness,
) -> None:
    """Fourth review of ADR-364 addendum 1: a main session with a complete checkpoint whose subagents work on its full
    VM moves (its children reach it through the runner) instead of waiting; the VM it is placed on holds room for it
    (`VmEnv.held`) until its guest runs it, and the placement names the session."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        StoreHook().install(manager)
        session = paused(harness, full)
        complete(harness, session)
        child = harness.session(full, WG_A, "working")
        harness.sql("UPDATE runner.session SET task_id = %s WHERE id = %s", (task_of(harness, session), child))
        chosen = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=resume_bond(harness, session))
        return other, session, chosen.id, {vm: set(found) for vm, found in manager.env.held.items()}

    other, session, chosen, held = harness.run(body)
    assert chosen == other
    assert held == {other: {session}}
    line = placements(harness)[-1]
    assert (line["reason"], line["session_id"]) == ("moved", session)


def test_a_resume_drops_its_own_earlier_hold_and_old_holds_expire(harness: Harness) -> None:
    """Fifth review of ADR-364 addendum 1: a hold of an earlier attempt of the same resume never counts against it,
    and holds older than `HOLD_S` go at the next placement, also on VMs no longer measured."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        rooms[full] = Room(False, 3584, 3584, 0.25, 0.5, 0, 2048)  # room for the resume itself
        session = paused(harness, full)
        now = manager.env.clock()
        manager.env.held = {
            full: {session: now},  # its own earlier attempt
            "vm-0000dead": {"old": now - room.HOLD_S},  # a VM no longer measured
            other: {"fresh": now},
        }
        await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=resume_bond(harness, session))
        return full, other, session, {vm: set(found) for vm, found in manager.env.held.items()}

    full, other, session, held = harness.run(body)
    assert held == {full: {session}, other: {"fresh"}}
    line = placements(harness)[-1]
    assert (line["reason"], line["vm_id"], line["session_id"]) == ("preferred", full, session)


def test_only_a_lack_of_room_makes_a_resume_that_left_its_vm_wait(harness: Harness) -> None:
    """Review of ADR-364 addendum 1 point 7: a resume that left its own VM waits (`vm_full`) only when no VM has room
    (`capacity_exhausted`); a real failure on the way (a clone that failed) fails it as before, never an endless
    wait."""

    async def body(manager: VmManager) -> Any:
        found = []
        for code in ("capacity_exhausted", "vm_start_failed"):

            async def choose_once(*args: Any, error: str = code, **kwargs: Any) -> Any:
                placement = args[3]
                placement.moved_from, placement.rooms["vm-00000001"] = "vm-00000001", FULL
                raise RunnerError(error, "clone")

            manager._choose_once = choose_once  # type: ignore[method-assign]
            bond = Bond(str(uuid.uuid4()), "t", 0, "vm-00000001")
            with pytest.raises(RunnerError) as caught:
                await manager.ensure_vm(ORG, WG_A, prefer=["vm-00000001"], bond=bond)
            found.append((caught.value.code, caught.value.name))
        return found

    assert harness.run(rows_only(body), reconcile=False) == [
        ("vm_full", "capacity_exhausted"),
        ("vm_start_failed", "clone"),
    ]


def test_on_a_vm_short_of_disk_a_resume_tied_to_it_waits_and_a_new_session_leaves(harness: Harness) -> None:
    """ADR-539 with ADR-364 addendum 1: a VM below `VM_DISK_FREE_MIN_MIB` would fail every new sandbox at once
    (`sandbox_failed`, 2026-12-03). A new main session of a task that works there leaves it (passed over as `disk`); a
    resumed child is tied to it (its conversation exists there only) but does not start there although the RAM has room
    for it (`Room.takes_resume`): it waits for the disk (`vm_full`) and is alerted."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}
    short = Room(False, 4096, 480, 0.35, 0.4, 0, 2048, disk_free_mib=100, disk_low=True)

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        rooms[full] = short
        parent = paused(harness, full)
        task = task_of(harness, parent)
        harness.sql("UPDATE runner.session SET state = 'working' WHERE id = %s", (parent,))
        sibling = await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task))
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=Bond(str(uuid.uuid4()), task, 1, full))
        return full, other, sibling.id, (caught.value.code, caught.value.name)

    full, other, sibling, waits = harness.run(body)
    assert sibling == other
    assert waits == ("vm_full", "subagent_resume")
    moved, refused = placements(harness)[-2:]
    assert (moved["reason"], moved["passed_over"], moved["from"]) == ("moved", f"{full}:disk", full)
    assert (refused["reason"], refused["stay"], refused["disk"]) == ("refused", "subagent_resume", "low")
    assert [(alert["vm_id"], alert["stay"]) for alert in alerts(harness)] == [(full, "subagent_resume")]


def test_a_new_session_whose_move_finds_no_vm_is_refused(harness: Harness) -> None:
    """No other VM with room and no ready golden for a new one: a new session is refused with the code
    (`capacity_exhausted`, the hub places the next attempt) - it never goes back to the full VM."""

    async def body(manager: VmManager) -> Any:
        await add_row(manager, "vm-00000001")
        measured(manager, {"vm-00000001": FULL})
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, prefer=["vm-00000001"], bond=Bond(str(uuid.uuid4()), str(uuid.uuid4())))
        return caught.value.code, caught.value.name, dict(manager.env.placements)

    code, name, counted = harness.run(rows_only(body), reconcile=False)
    assert (code, name) == ("capacity_exhausted", "golden")
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["passed_over"]) == ("refused", "capacity_exhausted", "vm-00000001:full")
    assert "stay" not in line
    assert counted == {"refused": 1}
    assert alerts(harness) == []


def test_a_resume_that_left_its_full_vm_and_found_none_waits(harness: Harness) -> None:
    """A resume with a complete checkpoint leaves its full VM; when no other VM can take it (the other one full, no
    ready golden) it waits for room (`vm_full` with the code as its reason) instead of starting on the full VM."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, other = await two_vms(harness, rooms)(manager)
        rooms[other] = FULL
        harness.sql("UPDATE runner.golden SET state = 'retired'")
        StoreHook().install(manager)
        session = paused(harness, full)
        complete(harness, session)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=resume_bond(harness, session))
        return full, other, caught.value.code, caught.value.name

    full, other, code, name = harness.run(body)
    assert (code, name) == ("vm_full", "capacity_exhausted")
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["stay"], line["passed_over"]) == (
        "refused", "vm_full", "capacity_exhausted", f"{full}:full,{other}:full",
    )  # fmt: skip
    assert "from" not in line
    assert [(alert["vm_id"], alert["stay"]) for alert in alerts(harness)] == [(full, "capacity_exhausted")]


def test_a_resume_without_a_size_whose_own_vm_is_full_waits(harness: Harness) -> None:
    """Review 1 of #1226: a resume whose size the hub named nowhere (`size_named` False) leaves its full VM with a
    complete checkpoint like any resume; with no size for another VM it waits for room (`vm_full`), never fails with
    `vm_size_invalid`."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, _other = await two_vms(harness, rooms)(manager)
        StoreHook().install(manager)
        session = paused(harness, full)
        complete(harness, session)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=resume_bond(harness, session), size_named=False)
        return full, caught.value.code, caught.value.name

    full, code, name = harness.run(body)
    assert (code, name) == ("vm_full", "capacity_exhausted")
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["stay"]) == ("refused", "vm_full", "capacity_exhausted")
    assert [alert["vm_id"] for alert in alerts(harness)] == [full]


def test_a_new_child_without_a_size_whose_parents_vm_is_full_is_placed_again(harness: Harness) -> None:
    """Review 1 of #1226: a new subagent whose size the hub named nowhere leaves its parent's full VM; without a size
    for another VM it is refused `capacity_exhausted` (the start is set up again), never `vm_size_invalid`."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    rooms: dict[str, Room] = {}

    async def body(manager: VmManager) -> Any:
        full, _other = await two_vms(harness, rooms)(manager)
        bond = Bond(str(uuid.uuid4()), str(uuid.uuid4()), 1)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, prefer=[full], bond=bond, size_named=False)
        return full, caught.value.code, caught.value.name

    full, code, name = harness.run(body)
    assert (code, name) == ("capacity_exhausted", "room")
    line = placements(harness)[-1]
    assert (line["reason"], line["code"], line["passed_over"]) == ("refused", "capacity_exhausted", f"{full}:full")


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

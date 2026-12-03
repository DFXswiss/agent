"""U-RUN-vm disk room (ADR-541, 05-runner.md section 3.3): a workgroup VM whose disk is short takes no new session.

The finding of 2026-12-03: a VM at 100 % disk (`/srv/sessions` 16 GB of ended and moved sessions) kept taking sessions
because the placement looked at memory and load only (`fits=yes available_mib=4973`), and every start failed with
`sandbox_failed`. Now a running VM with a short disk is passed over as `disk` like a full one; the disk last measured is
noted (`note_disk`), so a VM stopped with a short disk is neither restarted for a new task nor kept by a session that
may leave it: it is replaced once its sessions may move, else left for them.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database.
"""

from __future__ import annotations

import uuid
from typing import Any

from agent_runner.vm.lifecycle import Bond, VmManager
from agent_runner.vm.room import DiskRoom, Room

from .guests import ORG, WG_A, Harness
from .test_golden_switch_store import StoreHook
from .test_lifecycle import stop_vm_of
from .test_placement import measured, new_session, placements, sessions, set_state, settings
from .test_preferred_room import complete, resume_bond
from .test_vm_cordon import with_golden

SHORT = DiskRoom(free_mib=0, need_mib=3021)
"""vm-293647c4 on 2026-12-03: 19 GiB, 100 % used."""
ROOMY = DiskRoom(free_mib=11 * 1024, need_mib=3021)
DISK_FULL = Room(False, 4973, 466, 0.01, 0.02, disk=SHORT)
"""The placement of 2026-12-03 13:35 (`available_mib=4973 need_mib=466 load_pct=1`) with the disk it did not see."""


def test_a_running_vm_whose_disk_is_short_is_passed_over_as_disk(harness: Harness) -> None:
    with_golden(harness)
    first = new_session(harness)
    full = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=first))
    set_state(harness, first, "working")
    second = new_session(harness)

    async def body(manager: VmManager) -> Any:
        measured(manager, {full.id: DISK_FULL})
        new = await manager.ensure_vm(ORG, WG_A, session_id=second)
        return new, dict(manager.env.room_checks), manager.short_disk(full.id)

    new, checks, noted = harness.run(body)
    assert new.id != full.id
    assert checks == {"disk": 1}
    assert noted == SHORT  # noted for the stopped VM it may become
    line = placements(harness)[-1]
    assert (line["reason"], line["passed_over"]) == ("new_vm", f"{full.id}:disk")
    assert sessions(harness)[first] == (full.id, "working")  # its working session is not touched


def test_a_new_subagent_leaves_its_parents_vm_whose_disk_is_short(harness: Harness) -> None:
    """A new subagent follows the rule of a new task (ADR-075 addendum 9): its parent's VM is only a preference, and a
    short disk is no room."""
    with_golden(harness)
    parent = new_session(harness)
    full = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    task = str(harness.sql("SELECT task_id FROM runner.session WHERE id = %s", (parent,))[0]["task_id"])

    async def body(manager: VmManager) -> str:
        measured(manager, {full.id: DISK_FULL})
        child = await manager.ensure_vm(ORG, WG_A, prefer=[full.id], bond=Bond(str(uuid.uuid4()), task, 1))
        return child.id

    assert harness.run(body) != full.id
    line = placements(harness)[-1]
    assert (line["reason"], line["from"], line["passed_over"]) == ("moved", full.id, f"{full.id}:disk")


def test_the_noted_disk_follows_the_last_measurement(harness: Harness) -> None:
    """`note_disk`: a short disk is noted, one with room clears it, an unmeasured one (None) keeps what was noted."""

    async def body(manager: VmManager) -> list[DiskRoom | None]:
        manager.note_disk("vm-00000001", SHORT)
        manager.note_disk("vm-00000001", None)
        found = [manager.short_disk("vm-00000001")]
        manager.note_disk("vm-00000001", ROOMY)
        manager.note_disk("vm-00000002", ROOMY)
        return [*found, manager.short_disk("vm-00000001"), manager.short_disk("vm-00000002")]

    assert harness.run(body) == [SHORT, None, None]


def test_a_stopped_vm_with_a_short_disk_is_replaced_for_a_new_task_when_its_sessions_may_move(
    harness: Harness,
) -> None:
    """A full VM the runner cannot clean (vm-1e878d4a): it stopped when idle; the next new task does not restart it but
    gets a new VM in its place, and the old one is deleted."""
    with_golden(harness)
    stopped = stop_vm_of(harness)

    async def body(manager: VmManager) -> Any:
        manager.note_disk(stopped.id, SHORT)
        row = await manager.ensure_vm(ORG, WG_A)
        return row, manager.short_disk(stopped.id)

    new, noted = harness.run(body)
    assert new.id != stopped.id
    assert noted is None  # forgotten with the VM
    assert {row["id"]: row["state"] for row in harness.live()} == {new.id: "running"}
    assert ("vm.disk_replaced", {"vm_id": stopped.id, **SHORT.fields()}) in harness.logs
    assert placements(harness)[-1]["reason"] == "replaced"


def test_a_stopped_vm_with_a_short_disk_whose_sessions_may_not_move_is_left_for_them(harness: Harness) -> None:
    """A resting main session without a complete checkpoint holds the VM (its workspace is the only copy): the VM is
    neither restarted nor replaced for a new task, which gets a new VM."""
    with_golden(harness)
    stopped = stop_vm_of(harness)
    harness.session(stopped.id, WG_A, "suspended")

    async def body(manager: VmManager) -> Any:
        manager.note_disk(stopped.id, SHORT)
        return await manager.ensure_vm(ORG, WG_A), dict(manager.env.room_checks)

    new, checks = harness.run(body)
    assert new.id != stopped.id
    assert checks == {"disk": 1}
    assert {row["id"]: row["state"] for row in harness.live()} == {stopped.id: "stopped", new.id: "running"}
    assert placements(harness)[-1]["passed_over"] == f"{stopped.id}:disk"


def test_a_resume_leaves_its_stopped_vm_with_a_short_disk_and_a_resumed_subagent_stays(harness: Harness) -> None:
    """A preferred stopped VM whose disk was short is left like a closed one: a resume with a complete checkpoint moves
    to another VM; a resumed subagent keeps its own VM (it has no checkpoint, ADR-072) and restarts it."""
    with_golden(harness)
    stopped = stop_vm_of(harness)
    leaving = harness.session(stopped.id, WG_A, "resuming")
    complete(harness, leaving)
    child = harness.session(stopped.id, WG_A, "resuming")
    harness.sql("UPDATE runner.session SET depth = 1 WHERE id = %s", (child,))

    async def body(manager: VmManager) -> Any:
        StoreHook().install(manager)
        manager.note_disk(stopped.id, SHORT)
        measured(manager, {})
        moved = await manager.ensure_vm(ORG, WG_A, prefer=[stopped.id], bond=resume_bond(harness, leaving))
        kept = await manager.ensure_vm(ORG, WG_A, prefer=[stopped.id], bond=resume_bond(harness, child))
        return moved.id, kept.id

    moved, kept = harness.run(body)
    assert moved != stopped.id
    assert kept == stopped.id
    left, stayed = placements(harness)[-2:]
    assert (left["reason"], left["from"], left["passed_over"]) == ("moved", stopped.id, f"{stopped.id}:disk")
    assert (stayed["reason"], stayed["vm_id"], stayed["stay"]) == ("preferred", stopped.id, "subagent")

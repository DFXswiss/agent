"""U-RUN-vm lifecycle: `ensure_vm` order, serialisation per workgroup, restart, golden replacement, capacity, idle
stop, health failures, deletion and startup reconciliation (05-runner.md sections 3.2-3.5, 6.1 step 1; ADR-009).

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import admission as admission_module
from agent_runner import vm_size
from agent_runner.errors import RunnerError
from agent_runner.guestlink import cursor
from agent_runner.vm import capacity, diskfit, lifecycle, records
from agent_runner.vm.capacity import Usage
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import VmSettings
from agent_runner.vm.records import GoldenRef

from .guests import GOLDEN, NOW, ORG, PREFIX, SETTINGS, WG_A, WG_B, WG_C, Harness

GOLDEN_REF = GoldenRef(version=GOLDEN, lima_name=f"{PREFIX}golden-{GOLDEN}")
TASK_OF_START = "0193000a-0000-7000-8000-0000000000f1"


def settings(**changes: Any) -> VmSettings:
    return VmSettings(**{**SETTINGS.__dict__, **changes})


def ensure(org: str = ORG, wg: str = WG_A) -> Any:
    async def body(manager: VmManager) -> Any:
        return await manager.ensure_vm(org, wg)

    return body


# -- ensure_vm order --------------------------------------------------------------------------------------------


def test_pool_path_then_running_vm(harness: Harness) -> None:
    harness.add_golden()

    async def body(manager: VmManager) -> Any:
        await manager.refill()
        first = await manager.ensure_vm(ORG, WG_A)
        again = await manager.ensure_vm(ORG, WG_A)
        return first, again

    first, again = harness.run(body)
    assert first.id == again.id
    assert first.state == "running"
    # One clone for the pool of 1; the second call found the running VM: no further clone or assignment.
    assert [argv[0] for argv, _ in harness.fake.calls].count("clone") == 1
    assert harness.sql("SELECT last_session_at FROM runner.vm WHERE id = %s", (first.id,))[0]["last_session_at"]


def test_clone_path_when_the_pool_is_empty(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        await manager.wait_reconciled()
        before = len(harness.fake.calls)
        row = await manager.ensure_vm(ORG, WG_A)
        calls = harness.fake.calls[before:]
        async with await manager.client(row) as client:
            return row, await client.health(), manager._refill_wanted.is_set(), calls

    row, health, woken, calls = harness.run(body)
    assert (row.state, row.wg_id, row.org_id) == ("running", WG_A, ORG)
    assert (health.state, health.wg_id) == ("assigned", WG_A)
    clone = next(argv for argv, _ in harness.fake.calls if argv[0] == "clone")
    # A hot-path clone never carries the self-test.
    assert not any(".provision" in value for value in clone)
    assert [event["state"] for event in harness.events] == ["assigning", "running"]
    assert woken is True
    # KOR-15: every lookup on the clone path names its instance; a full `limactl list --json` inspects every instance
    # of the device (0.17-0.20 s with 67 instances against 0.03 s by name).
    # The golden is read by its name too, before the clone (`pool.clone_disk_gib`: its real disk, never assumed).
    listed = [argv for argv, _ in calls if argv[0] == "list"]
    assert ["list", "--json", row.lima_name] in listed
    golden = f"{PREFIX}golden-{GOLDEN}"
    assert all(argv in (["list", "--json", row.lima_name], ["list", "--json", golden]) for argv in listed)


def test_no_golden_yet_is_capacity_exhausted(harness: Harness) -> None:
    """A device that still builds its golden refuses for now; the hub places the next attempt (KOR-67)."""

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code, caught.value.name

    assert harness.run(body) == ("capacity_exhausted", "golden")


def test_clone_path_failure_marks_the_row_deleted(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    def broken(argv: list[str]) -> None:
        if argv[0] == "start":
            harness.fake.fail["start"] = (1, "", "boom\n")

    harness.fake.hook = broken

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code

    assert harness.run(body) == "vm_start_failed"
    assert [row["state"] for row in harness.vms()] == ["deleted"]
    assert [event["state"] for event in harness.events] == ["assigning", "deleted"]
    assert ("vm.clone_failed", {"vm_id": harness.vms()[0]["id"], "code": "vm_start_failed"}) in harness.logs
    assert list(harness.tokens_dir.glob("*.token")) == []


def test_clone_path_assignment_refused(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        original = manager.provisioner.create

        async def create(*args: Any, **kwargs: Any) -> str:
            name = await original(*args, **kwargs)
            # Somebody else assigned the fresh guest first.
            service = harness.fake.farm.services[name]  # type: ignore[union-attr]
            assert service.context is not None
            service.context.state.assign("vm-ffffffff", ORG, WG_B)
            return name

        manager.provisioner.create = create  # type: ignore[method-assign]
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code

    assert harness.run(body) == "vm_start_failed"
    assert [row["state"] for row in harness.vms()] == ["deleted"]
    assert any(
        name == "vm.clone_failed" and fields["code"] == "guest_refused" and fields["error"] == "already_assigned"
        for name, fields in harness.logs
    )


def test_two_sessions_of_one_workgroup_get_one_vm(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        return await asyncio.gather(*(manager.ensure_vm(ORG, WG_A) for _ in range(3)), manager.ensure_vm(ORG, WG_B))

    rows = harness.run(body)
    assert rows[0].id == rows[1].id == rows[2].id
    assert rows[3].id != rows[0].id
    assert len(harness.live()) == 2
    assert [argv[0] for argv, _ in harness.fake.calls].count("clone") == 2


def test_a_workgroup_may_have_several_live_vms(harness: Harness) -> None:
    """ADR-075 section 4 (migration 0018): no unique index on the workgroup; an ID or name twice is refused."""

    async def body(manager: VmManager) -> Any:
        kwargs: dict[str, Any] = {"golden_version": GOLDEN, "state": "running", "token_sha256": "x", "cpus": 1,
                                  "memory_mib": 1, "created_at": NOW, "org_id": ORG, "wg_id": WG_A}  # fmt: skip
        await records.insert(manager.env.db, vm_id="vm-00000002", lima_name="a", **kwargs)
        await records.insert(manager.env.db, vm_id="vm-00000001", lima_name="b", **kwargs)
        with pytest.raises(RunnerError) as caught:
            await records.insert(manager.env.db, vm_id="vm-00000003", lima_name="b", **kwargs)
        with pytest.raises(RunnerError) as unknown:
            await records.update(manager.env.db, "vm-0000000f", state="deleted")
        found = [row.id for row in await records.of_workgroup(manager.env.db, WG_A)]
        return caught.value.code, unknown.value.code, found

    assert harness.run(body, reconcile=False) == ("vm_exists", "vm_unknown", ["vm-00000001", "vm-00000002"])


# -- restart and golden replacement -----------------------------------------------------------------------------


def stop_vm_of(harness: Harness, wg: str = WG_A) -> Any:
    async def body(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, wg)
        return await manager.stop_vm(row.id)

    return harness.run(body)


def test_stopped_vm_is_restarted(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    assert stopped.state == "stopped"

    async def body(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, WG_A)
        async with await manager.client(row) as client:
            return row, await client.health()

    row, health = harness.run(body)
    assert row.id == stopped.id
    assert row.state == "running"
    assert (health.state, health.wg_id) == ("assigned", WG_A)
    starts = [argv for argv, _ in harness.fake.calls if argv[0] == "start"]
    # The restart passes no token parameter: the guest keeps its installed token.
    assert starts[-1] == ["start", "-y", row.lima_name]
    assert [e["state"] for e in harness.events if e["vm_id"] == row.id][-3:] == ["stopping", "stopped", "running"]


def test_restart_assigns_again_when_the_guest_forgot(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    # The guest lost its state (journal and assignment) while stopped.
    shutil.rmtree(harness.fake.farm.homes[stopped.lima_name] / "state")  # type: ignore[union-attr]

    async def body(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, WG_A)
        async with await manager.client(row) as client:
            return await client.health()

    assert harness.run(body).wg_id == WG_A


def test_restart_retries_start_once(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.fake.fail["start"] = (1, "", "FATA[0000] boom\n")

    async def body(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, WG_A)
        return row, manager.env.start_failures

    row, failures = harness.run(body)
    assert row.id == stopped.id
    assert failures == 1


def test_restart_failure_leaves_the_vm_stopped(harness: Harness) -> None:
    """The VM whose restart failed stays stopped and is set aside (HOT-34); here its replacement fails as well."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)

    def broken(argv: list[str]) -> None:
        if argv[0] == "start":
            harness.fake.fail["start"] = (1, "", "boom\n")

    harness.fake.hook = broken

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code, manager.reserved

    assert harness.run(body) == ("vm_set_aside", 0)
    assert [(row["id"], row["state"]) for row in harness.live()] == [(stopped.id, "stopped")]
    assert ("vm.restart_failed", {"vm_id": stopped.id, "code": "lima_failed"}) in harness.logs
    assert harness.sql("SELECT vm_id, code FROM runner.vm_broken") == [{"vm_id": stopped.id, "code": "lima_failed"}]


def test_restart_of_an_unhealthy_guest_fails(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.fake.dead.add(stopped.lima_name)
    # A `stopping` row (interrupted stop) is restarted like a stopped one and ends `stopped` on failure.
    harness.sql("UPDATE runner.vm SET state = 'stopping' WHERE id = %s", (stopped.id,))

    async def body(manager: VmManager) -> Any:
        manager._reconciled.set()
        return await manager.ensure_vm(ORG, WG_A)

    # the VM is set aside (HOT-34) and the session gets a new one
    row = harness.run(body, reconcile=False)
    assert row.id != stopped.id
    assert {r["id"]: r["state"] for r in harness.live()} == {stopped.id: "stopped", row.id: "running"}
    assert ("vm.restart_failed", {"vm_id": stopped.id, "code": "vm_health_timeout"}) in harness.logs
    assert harness.sql("SELECT code FROM runner.vm_broken") == [{"code": "vm_health_timeout"}]


def test_newer_golden_replaces_a_stopped_vm(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    harness.add_golden("g2", minute=5)

    row = harness.run(ensure())
    assert row.id != stopped.id
    assert row.golden_version == "g2"
    assert {r["id"]: r["state"] for r in harness.vms()} == {stopped.id: "deleted", row.id: "running"}
    assert ("vm.golden_replaced", {"vm_id": stopped.id, "golden_version": "g2"}) in harness.logs


def golden_just_ready(harness: Harness) -> tuple[Any, Any]:
    """Release 44 (2026-12-02 02:02 UTC): a new golden just became ready, the pool is empty, stopped VMs of two
    workgroups still have the old golden."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first = stop_vm_of(harness)
    other = stop_vm_of(harness, wg=WG_B)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    harness.add_golden("g2", minute=5)
    return first, other


def short_disk(manager: VmManager, short: int | None) -> list[float]:
    """The host's disk is too full for a new VM for the first `short` waits (None: for all of them), as while a
    golden build still holds its files; `sleep` records the waits instead of sleeping."""
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    manager.env.disk_free_mib = lambda: 0 if short is None or len(slept) < short else None
    manager.env.sleep = sleep
    return slept


def test_a_start_after_a_golden_build_waits_for_a_passing_refusal(harness: Harness) -> None:
    """Release 44: in the 30 s after the golden build three starts were refused `capacity_exhausted` ("Devices fully
    used") for a peak that passed on its own. The start replacing a stopped VM of the old golden checks again for up to
    `SLOT_WAIT_S` while the refusal is one that passes (`PASSING`: the disk, the turn of another kind); it starts once
    the room is there, and every refusal on the way names its numbers. The first refusal deletes the stopped VM, whose
    sessions may all move, and asks once more in the room that gives back (PR-5895). The CPU is no such refusal any
    more: a session the hub placed is never sent back for it (ADR-819 section 8)."""
    first, other = golden_just_ready(harness)

    async def body(manager: VmManager) -> Any:
        slept = short_disk(manager, 3)
        # what a start takes of the clone's disk of 60 GiB (ADR-2928), never the pool's size
        need = diskfit.start_gib(vm_size.disk_gib(SETTINGS.cpus)) * 1024
        return await manager.ensure_vm(ORG, WG_A), slept, need

    row, slept, need = harness.run(body)
    assert (row.golden_version, slept) == ("g2", [lifecycle.SLOT_WAIT_STEP_S] * 3)
    states = {r["id"]: r["state"] for r in harness.vms()}
    assert (states[first.id], states[other.id], states[row.id]) == ("deleted", "stopped", "running")
    refused = [fields for name, fields in harness.logs if name == "vm.slot_refused"]
    assert refused == [{"wg_id": WG_A, "reason": "disk", "disk_free_mib": 0, "need_mib": need}] * 4
    assert [fields["waited_s"] for name, fields in harness.logs if name == "vm.slot_wait"] == [0, 2, 4]
    failed = [fields["reason"] for name, fields in harness.logs if name == "vm.golden_replace_failed"]
    assert failed == ["disk"]  # the VM is gone at the next check; it is never restarted
    assert not [fields for name, fields in harness.logs if name == "vm.golden_replaced"]  # never said before it is so
    assert not [fields for name, fields in harness.logs if name == "vm.placement" and "code" in fields]  # no refusal
    assert "cpu" not in lifecycle.PASSING


def test_the_wait_for_a_passing_refusal_leaves_the_workgroup_lock_free(harness: Harness) -> None:
    """Review of Release 44: a start waiting for a passing refusal must not hold its workgroup's lock - the
    workgroup's resumes and starts on a VM with room would wait behind it for up to `SLOT_WAIT_S` each."""
    golden_just_ready(harness)

    async def body(manager: VmManager) -> Any:
        locked: list[bool] = []

        async def sleep(seconds: float) -> None:
            locked.append(manager.lock(WG_A).locked())

        manager.env.disk_free_mib = lambda: 0 if len(locked) < 2 else None
        manager.env.sleep = sleep
        row = await manager.ensure_vm(ORG, WG_A)
        return row, locked

    row, locked = harness.run(body)
    assert (row.golden_version, locked) == ("g2", [False, False])


def test_a_lasting_refusal_refuses_the_start_once_with_its_reason(harness: Harness) -> None:
    """The disk stays too full past `SLOT_WAIT_S`, also without the stopped VM: the replacement is refused with the
    reason, the restart of the old golden is not tried against the same refusal (it needs the same slot), and the
    placement names the reason (`detail=disk`). The stopped VM is gone, since its sessions may move and its disk is
    the room a later start needs (PR-5895); the other workgroup's stays."""
    first, other = golden_just_ready(harness)

    async def body(manager: VmManager) -> Any:
        slept = short_disk(manager, None)
        harness.fake.calls.clear()  # the starts of the setup are not the subject
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value, slept

    error, slept = harness.run(body)
    assert (error.code, error.name) == ("capacity_exhausted", "disk")
    assert sum(slept) == lifecycle.SLOT_WAIT_S
    assert ("vm.golden_replace_failed", {"vm_id": first.id, "code": "capacity_exhausted", "reason": "disk"}) in (
        harness.logs
    )
    assert not [argv for argv, _ in harness.fake.calls if argv[0] == "start" and argv[-1] == first.lima_name]
    placement = [fields for name, fields in harness.logs if name == "vm.placement"][-1]
    assert (placement["reason"], placement["code"], placement["detail"]) == ("refused", "capacity_exhausted", "disk")
    assert {r["id"]: r["state"] for r in harness.vms()} == {first.id: "deleted", other.id: "stopped"}


def free_gib(manager: VmManager, gib: int) -> None:
    """The measured free space of the VM storage (`VmEnv.disk_free_mib`, #1855)."""
    manager.env.disk_free_mib = lambda: gib * 1024


def test_a_new_vm_whose_disk_the_device_cannot_hold_is_refused(harness: Harness) -> None:
    """#1855, ADR-2928: a clone is refused `disk` with its numbers while the measured free space does not hold what a
    start takes (16 GiB, whatever its disk could grow to) beside the reserve and the VMs being started; with the room
    for it the same start goes through."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stop_vm_of(harness)

    async def body(manager: VmManager) -> Any:
        short_disk(manager, 0)  # `sleep` records the waits
        # the reserve of 20 GiB and one start fit, but 1 GiB is in flight elsewhere: a lasting refusal, at once
        free_gib(manager, 20 + 16)
        manager.pool.disk_reserved = 1
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_B)
        manager.pool.disk_reserved = 0
        row = await manager.ensure_vm(ORG, WG_B)
        return caught.value, row, await manager.pool.disk_room_mib(), manager.pool.disk_reserved

    error, row, room, reserved = harness.run(body)
    assert (error.code, error.name) == ("capacity_exhausted", "disk")
    refused = [fields for name, fields in harness.logs if name == "vm.slot_refused"]
    assert {"wg_id": WG_B, "reason": "disk", "disk_room_mib": 15 * 1024, "need_mib": 16 * 1024} in refused
    assert row.state == "running"
    assert (room, reserved) == (16 * 1024, 0)  # what the VM writes shows in the free space; nothing stays reserved


@pytest.mark.parametrize("vm_class", ["M6", "M5"])
def test_every_class_is_held_to_the_measured_disk(harness: Harness, vm_class: str) -> None:
    """#1855: no class exception and no volume total of the device's own - an M5 device, which refused no clone
    before, is held to its measured free disk like an M6."""
    harness.add_golden()
    harness.settings = settings(pool_size=0, vm_class=vm_class)

    async def body(manager: VmManager) -> Any:
        short_disk(manager, 0)
        free_gib(manager, 1)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_B)
        manager.env.disk_free_mib = lambda: None  # not measured: the hub's judgement stands
        return caught.value, await manager.ensure_vm(ORG, WG_B)

    error, row = harness.run(body)
    assert (error.code, error.name) == ("capacity_exhausted", "disk")
    assert row.state == "running"


def test_a_workgroup_vm_from_before_the_packages_counts_with_its_former_disk(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stop_vm_of(harness)
    harness.sql("UPDATE runner.vm SET disk_gib = NULL")  # a row written before the column

    async def body(manager: VmManager) -> list[int]:
        return [int(row["gib"]) for row in await records.disks(manager.env.db)]

    assert harness.run(body) == [capacity.LEGACY_VM_DISK_GIB]


MINI_FREE_GIB = 119
"""What the platform's Mac mini M6 really had free on 2026-12-15 when every new VM was refused `disk`."""


def test_a_stopped_vm_of_an_old_guest_does_not_block_the_disk(harness: Harness) -> None:
    """Production of 2026-12-15: stopped VMs of an unsupported guest held 180 GiB of nominal disk and blocked every
    new VM on a Mac mini with 119 GiB really free. A stopped VM takes nothing more while it is stopped, so the start
    goes through on the measured free space, and no running VM counts with what it could still take (ADR-2928)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stop_vm_of(harness)
    harness.sql("UPDATE runner.vm SET disk_gib = 180")

    async def body(manager: VmManager) -> Any:
        short_disk(manager, 0)
        free_gib(manager, MINI_FREE_GIB)
        before = await manager.pool.disk_room_mib()
        row = await manager.ensure_vm(ORG, WG_B)
        return before, row, await manager.pool.disk_room_mib()

    before, row, after = harness.run(body)
    assert row.state == "running"
    assert before == after == (MINI_FREE_GIB - 20) * 1024


def test_the_restart_of_a_stopped_vm_is_charged_like_every_start(harness: Harness) -> None:
    """A restart is charged 16 GiB of its 180 against the measured room (ADR-2928), refused `disk` one GiB short, and
    nothing stays reserved after."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.sql("UPDATE runner.vm SET disk_gib = 180")

    async def body(manager: VmManager) -> Any:
        short_disk(manager, 0)
        free_gib(manager, 20 + 16)  # the reserve and one start; 1 GiB in flight elsewhere leaves it 1 GiB short
        manager.pool.disk_reserved = 1
        with pytest.raises(RunnerError) as caught:
            await manager._restart(stopped)
        manager.pool.disk_reserved = 0
        running = await manager._restart(stopped)
        return caught.value, running, manager.pool.disk_reserved, await manager.pool.disk_room_mib()

    error, running, reserved, room = harness.run(body)
    assert (error.code, error.name) == ("capacity_exhausted", "disk")
    refused = [fields for name, fields in harness.logs if name == "vm.slot_refused"]
    assert {"wg_id": WG_A, "reason": "disk", "disk_room_mib": 15 * 1024, "need_mib": 16 * 1024} in refused
    assert running.state == "running"
    assert (reserved, room) == (0, 16 * 1024)


def test_a_restart_of_a_stopping_row_is_charged_as_well(harness: Harness) -> None:
    """The store's row is `stopping` when the restart takes the slot lock: it is charged like a stopped one (its stop
    may end before the VM runs again); refused one GiB short."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.sql("UPDATE runner.vm SET disk_gib = 180, state = 'stopping'")

    async def body(manager: VmManager) -> Any:
        short_disk(manager, 0)
        free_gib(manager, 20 + 15)
        with pytest.raises(RunnerError) as caught:
            await manager._restart(stopped)
        return caught.value, manager.pool.disk_reserved

    error, reserved = harness.run(body, reconcile=False)
    assert (error.code, error.name) == ("capacity_exhausted", "disk")
    refused = [fields for name, fields in harness.logs if name == "vm.slot_refused"]
    assert {"wg_id": WG_A, "reason": "disk", "disk_room_mib": 15 * 1024, "need_mib": 16 * 1024} in refused
    assert reserved == 0


@pytest.mark.parametrize("state", ["running", "deleted"])
def test_a_restart_of_a_row_that_is_no_longer_stopped_books_nothing(harness: Harness, state: str) -> None:
    """The store's row runs again or is gone when the restart takes the slot lock: no growth is booked, so no disk room
    refuses it (the restart then fails for the changed row, as before)."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.sql(f"UPDATE runner.vm SET disk_gib = 180, state = '{state}'")

    async def body(manager: VmManager) -> Any:
        short_disk(manager, 0)
        free_gib(manager, manager.env.settings.disk_gib)  # the passing check holds, no room for any growth
        try:
            await manager._restart(stopped)
            outcome = "restarted"
        except RunnerError as exc:  # the changed row, not the disk
            outcome = exc.code
        return outcome, manager.pool.disk_reserved

    outcome, reserved = harness.run(body, reconcile=False)
    assert outcome != "capacity_exhausted"
    assert not [fields for name, fields in harness.logs if name == "vm.slot_refused" and fields.get("need_mib")]
    assert reserved == 0


def test_a_work_vm_sees_the_growth_a_restart_holds(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #1306, measured (#1855): while a stopped workgroup VM restarts, its row stays `stopped` through the
    boot and the health wait; the disk its restart reserved counts for a work VM requested meanwhile
    (`Admission.disk_in_flight` in `workvm.service.disk_measured_of`), and nothing stays counted after the restart."""
    from agent_runner.workvm import service  # noqa: PLC0415 - the work VM area's measured figures

    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.sql("UPDATE runner.vm SET disk_gib = 180")
    free = 240  # 140 GiB beside the reserve of a container of 1000 GiB

    def usage(_path: str) -> Any:
        return SimpleNamespace(total=1000 * 1024**3, free=free * 1024**3)

    async def body(manager: VmManager) -> Any:
        short_disk(manager, 0)
        free_gib(manager, free)
        wired = manager.env.admission.pending_disk
        manager.env.admission.pending_disk = lambda: 0
        measured = service.disk_measured_of(
            manager.env.db,
            lambda: "/lima",
            lambda _slot: None,
            usage=usage,
            mounted=lambda _path: False,
            allocated=lambda _home, _name: None,
            in_flight=manager.env.admission.disk_in_flight,
        )
        manager.env.admission.pending_disk = wired
        seen: list[tuple[int, int]] = []
        start = manager._start_assigned

        async def room() -> int:
            found = await measured(0)
            assert found is not None
            return found.room_mib() // 1024

        async def booting(row: Any) -> None:
            seen.append((manager.env.admission.pending_disk(), await room()))
            await start(row)

        manager._start_assigned = booting  # type: ignore[method-assign]
        await manager._restart(stopped)
        return seen, manager.env.admission.pending_disk(), await room()

    seen, after, room_after = harness.run(body)
    assert seen == [(16, 124)]  # during the boot the restart is charged as in flight
    assert (after, room_after) == (0, 140)


def test_the_pool_fills_only_what_the_disk_holds(harness: Harness) -> None:
    """ADR-2928: a warm VM is charged like every start (16 GiB), and it is made only where one more start fits beside
    it and the reserve (20 GiB), so what the space pass gives back is never filled again at once."""
    harness.add_golden()
    harness.settings = settings(pool_size=2)

    async def body(manager: VmManager) -> tuple[int, int, int]:
        free_gib(manager, 20 + 31)
        none = await manager.refill()
        golden = len(harness.fake.instances)
        # every clone made is measured from then on: it wrote its 16 GiB
        manager.env.disk_free_mib = lambda: (20 + 32 - 16 * (len(harness.fake.instances) - golden)) * 1024
        added = await manager.refill()
        return none, added, len(await records.live(manager.env.db, "pool"))

    assert harness.run(body) == (0, 1, 1)


def test_suspended_session_keeps_the_old_golden(harness: Harness) -> None:
    """A stopped VM of an older golden whose session may not move (suspended without a checkpoint) stays for that
    session: a new task gets a VM of the newest golden, the session's own preference restarts the old VM."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.session(stopped.id, WG_A, "suspended")
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    harness.add_golden("g2", minute=5)

    new_task = harness.run(ensure())
    assert new_task.id != stopped.id
    assert new_task.golden_version == "g2"
    assert {r["id"]: r["state"] for r in harness.live()} == {stopped.id: "stopped", new_task.id: "running"}
    assert [f["passed_over"] for n, f in harness.logs if n == "vm.placement"][-1] == f"{stopped.id}:golden"

    async def resume(manager: VmManager) -> Any:
        return await manager.ensure_vm(ORG, WG_A, prefer=[stopped.id])

    row = harness.run(resume)
    assert row.id == stopped.id
    assert row.golden_version == GOLDEN


def test_stopped_vm_restarts_without_any_ready_golden(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    assert harness.run(ensure()).id == stopped.id


# -- capacity ---------------------------------------------------------------------------------------------------


def test_clone_gives_up_a_pool_vm_when_no_slot_is_free(harness: Harness) -> None:
    harness.add_golden()
    harness.physical_mib = 32768 + 8400  # one slot, held by the one pool VM of the fixed pool size

    async def body(manager: VmManager) -> Any:
        return await manager.refill()

    assert harness.run(body) == 1
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    harness.add_golden("g2", minute=5)

    row = harness.run(ensure())
    assert row.golden_version == "g2"
    assert any(name == "vm.slot_from_pool" for name, _ in harness.logs)


def test_lru_stop_frees_a_slot(harness: Harness) -> None:
    harness.add_golden()
    harness.physical_mib = 32768 + 2 * 8400
    harness.settings = settings(pool_size=0)
    a = harness.run(ensure(wg=WG_A))
    harness.now = NOW + timedelta(minutes=1)
    b = harness.run(ensure(wg=WG_B))
    harness.session(b.id, WG_B, "working", at=harness.now)
    harness.now = NOW + timedelta(hours=1)

    c = harness.run(ensure(wg=WG_C))
    states = {row["id"]: row["state"] for row in harness.vms()}
    assert states == {a.id: "stopped", b.id: "running", c.id: "running"}
    assert ("vm.lru_stop", {"vm_id": a.id}) in harness.logs


def test_work_vms_give_way_to_a_workgroup_vm(harness: Harness) -> None:
    """ADR-059 addendum 4: the only slot's RAM is held by a work VM that yields; the workgroup VM gets it."""
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=1)
    harness.other = Usage(vms=1, memory_mib=8192, yielding_vms=1, yielding_mib=8192)

    async def body(manager: VmManager) -> Any:
        filled = await manager.refill()  # a warm VM is no reason to make work VMs give way
        return filled, await manager.ensure_vm(ORG, WG_A)

    filled, row = harness.run(body)
    assert filled == 0
    assert row.state == "running"
    assert harness.reclaimed == [8192]
    assert ("vm.slot_from_work_vms", {"released_mib": 8192}) in harness.logs


def test_a_cloned_and_a_restarted_workgroup_vm_settle_under_their_id(harness: Harness) -> None:
    """Review of DFXswiss/agent#1313: a clone settles under its id once its row exists (`_clone`) and a restart settles
    again (`_restart`); a stopped VM no longer counts, because only VMs that hold memory (`SLOT_STATES`) are alive."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> tuple[int, int, int, int]:
        settling = manager.env.admission.settling_mib

        async def alive() -> set[str]:
            return {row.id for row in await records.live(manager.env.db, *capacity.SLOT_STATES)}

        cloned = await manager.ensure_vm(ORG, WG_A)
        after_clone = settling(await alive())
        await manager.stop_vm(cloned.id)
        after_stop = settling(await alive())
        restarted = await manager.ensure_vm(ORG, WG_A)
        assert restarted.id == cloned.id
        after_restart = settling(await alive())
        return after_clone, after_stop, after_restart, cloned.memory_mib

    after_clone, after_stop, after_restart, memory_mib = harness.run(body)
    footprint = capacity.vm_footprint_mib(memory_mib)
    assert (after_clone, after_stop, after_restart) == (footprint, 0, footprint)


def test_a_measured_host_reads_the_room_again_after_work_vms_gave_way(harness: Harness) -> None:
    """Review of DFXswiss/agent#1313: on a measured host an idle work VM counts as room by its configured size, but
    stopping it frees only what it really used. The workgroup VM's start reads the room again afterwards and is refused
    with `memory` when it is still short - here the reading does not fall, as if the work VM had used nothing."""
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=0)
    harness.other = Usage(vms=1, memory_mib=8192, yielding_vms=1, yielding_mib=8192)
    harness.measured = 8400  # all of the room above the reserve is really used

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code, caught.value.name

    assert harness.run(body) == ("capacity_exhausted", "memory")
    assert harness.reclaimed[0] == 8192  # the idle work VM gave way first
    assert harness.live() == []


def test_idle_work_vms_give_way_before_another_workgroup_is_stopped(harness: Harness) -> None:
    """Sessions rank before work VMs (05 section 3.8): the only slot is held by work VMs that give way; no LRU stop."""
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=0)
    harness.other = Usage(vms=1, memory_mib=8192)  # held, not yielding (a work VM that is not pooled)

    row = harness.run(ensure(wg=WG_A))
    assert row.state == "running"
    assert harness.reclaimed == [8192]
    assert not any(name == "vm.lru_stop" for name, _ in harness.logs)


@pytest.mark.parametrize("yielding", [False, True])
def test_room_is_given_back_outside_the_devices_lock(harness: Harness, yielding: bool) -> None:
    """Owner, 2026-12-03: the device's one admission lock is shared with every work VM start, so what gives room back
    to a workgroup VM - idle work VMs stopped, a pool VM deleted, another workgroup's VM stopped - runs outside it; a
    work VM start never waits for a `limactl stop` of another VM. Red before: the stops ran under the lock. The slot is
    reserved meanwhile (`admission.pending`), so a work VM woken by the freed room does not take it, and its boot core
    is booked already (review 2 of c789f2e0): a start judged meanwhile counts it, and it is booked once."""
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=0)
    harness.other = Usage(vms=1, memory_mib=8192, yielding_vms=int(yielding), yielding_mib=8192 * yielding)

    async def body(manager: VmManager) -> list[Any]:
        seen: list[tuple[bool, bool, int, int]] = []
        reclaim = manager.env.reclaim
        admission = manager.env.admission

        async def watched(need_mib: int) -> int:
            locks = (admission.lock.locked(), manager.room_lock.locked())
            seen.append((*locks, admission.pending(), len(admission.starts)))
            return await reclaim(need_mib)

        manager.env.reclaim = watched
        row = await manager.ensure_vm(ORG, WG_A)
        return [row.state, seen, await admission.waiting(), manager.reserved, len(admission.starts)]

    # not under the device's lock, under the workgroup VMs' own `room_lock` (two never pick the same victim)
    assert harness.run(body) == ["running", [(False, True, 8192 + 208, 1)], {}, 0, 1]
    assert ("vm.slot_from_work_vms", {"released_mib": 8192}) in harness.logs


def test_a_cancelled_claim_gives_its_reservation_back(harness: Harness) -> None:
    """Second review: a claim cancelled after its slot was reserved (here while the admission ends its hold) gives the
    reservation back; before, one workgroup VM of room stayed reserved until the restart."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> tuple[int, list[float]]:
        async def cancelled(_kind: str, **_options: Any) -> None:
            raise asyncio.CancelledError

        manager.env.admission.started = cancelled  # type: ignore[method-assign,assignment]
        with pytest.raises(asyncio.CancelledError):
            await manager.ensure_vm(ORG, WG_A)
        return manager.reserved, manager.env.admission.starts

    # the boot core booked with the slot goes back with it (review 2 of c789f2e0)
    assert harness.run(body) == (0, [])


def test_a_claim_cancelled_while_its_start_ends_the_hold_leaves_no_core_and_no_admission(harness: Harness) -> None:
    """Review 2 of 70b85912: a start cancelled while `Admission.started` ends the task's hold (its mirror write) gives
    back the core booked at the boot, not only the claim's, and is not counted as admitted for the estimate."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> tuple[int, list[float], int]:
        admission = manager.env.admission
        admitted = len(admission.admitted)

        async def cancelled(_kind: str) -> None:
            raise asyncio.CancelledError

        admission.placed = cancelled  # type: ignore[method-assign,assignment]
        with pytest.raises(asyncio.CancelledError):
            await manager.ensure_vm(ORG, WG_A)
        return manager.reserved, admission.starts, len(admission.admitted) - admitted

    assert harness.run(body) == (0, [], 0)


def test_the_boot_core_counts_from_the_boot_also_after_a_long_give_back(harness: Harness) -> None:
    """Review 1 of 733aaeb3: giving room back (a `limactl stop`, the wait for `room_lock`) can take longer than
    `START_S`. The core booked at the claim counts while room is given back, and the boot books it anew, so it still
    counts while the VM boots - exactly once."""
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=0)
    harness.other = Usage(vms=1, memory_mib=8192, yielding_vms=1, yielding_mib=8192)

    async def body(manager: VmManager) -> list[Any]:
        admission = manager.env.admission
        clock, late = admission.clock, [0.0]
        admission.clock = lambda: clock() + late[0]
        reclaim = manager.env.reclaim
        during: list[float] = []

        async def slow(need_mib: int) -> int:
            during.append(admission.starting())
            late[0] = admission_module.START_S + 1  # the give-back outlasts the booking of the claim
            return await reclaim(need_mib)

        manager.env.reclaim = slow
        await manager.ensure_vm(ORG, WG_A)
        return [during, admission.starting(), len(admission.starts)]

    assert harness.run(body) == [[admission_module.START_CORES], admission_module.START_CORES, 1]


def test_a_workgroup_vm_nothing_gives_way_for_is_refused_after_the_look_outside_the_lock(harness: Harness) -> None:
    """Nothing idle gives room back (a busy work VM, no other workgroup): `capacity_exhausted` `memory`, and the session
    keeps its place in the admission (a hold), as when the check refused it under the lock."""
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=0)
    harness.other = Usage(vms=1, memory_mib=8192)

    async def body(manager: VmManager) -> list[Any]:
        async def busy(_need_mib: int) -> int:
            return 0

        manager.env.reclaim = busy
        with pytest.raises(RunnerError) as refused:
            await manager.ensure_vm(ORG, WG_A)
        return [refused.value.code, refused.value.name, await manager.env.admission.waiting(), manager.reserved]

    assert harness.run(body) == ["capacity_exhausted", "memory", {"session": 1}, 0]  # the reservation is given back


def test_refused_task_returns_to_hub_without_a_device_hold(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> None:
        slept = short_disk(manager, None)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, task_id=TASK_OF_START)
        assert caught.value.name == "disk"
        assert slept == []
        assert manager.env.admission.report()["entries"] == []
        assert not await manager.env.admission.waiting()

    harness.run(body)


def test_a_busy_cpu_never_refuses_the_vm_of_a_session_the_hub_placed(harness: Harness) -> None:
    """ADR-819 section 8: the runner measures and reports its CPU use; it does not send a session back because it finds
    itself busy. With the CPU far over the bound of the work VM queue - by the load average and by the idle cores - the
    session's VM starts, nothing waits and nothing is refused."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        async def load() -> float:
            return 1.67  # the finding of 2026-12-02: load 60 on 36 cores

        async def never(kind: str = "session") -> bool:
            return False

        manager.env.admission.cpu_load = load
        manager.env.admission.cpu_load_max = 0.85
        manager.env.admission.cpu_ok = never  # type: ignore[method-assign]
        row = await manager.ensure_vm(ORG, WG_A, task_id=TASK_OF_START)
        return row.state, dict(await manager.env.admission.waiting())

    assert harness.run(body) == ("running", {})
    assert not [fields for name, fields in harness.logs if name in ("vm.slot_refused", "vm.slot_wait")]


def test_a_waiting_work_vm_with_fewer_active_keeps_its_room_from_a_new_session(harness: Harness) -> None:
    """Fewest active first (05 section 3.8): one workgroup VM runs and no work VM does; a work VM that waits keeps the
    one place left from a new session (`turn`, the hub places it again); once it is gone the session starts. Nothing
    running is stopped for it."""
    from agent_runner.admission import WORK  # noqa: PLC0415

    harness.add_golden()
    harness.physical_mib = 32768 + 2 * 8400  # room for two VMs
    harness.settings = settings(pool_size=0)
    first = harness.run(ensure(wg=WG_A))
    harness.session(first.id, WG_A, "working")

    async def body(manager: VmManager) -> Any:
        async with manager.env.admission.waits(WORK, 8192):
            with pytest.raises(RunnerError) as caught:
                await manager.ensure_vm(ORG, WG_B)
        second = await manager.ensure_vm(ORG, WG_B)
        running = await records.get(manager.env.db, first.id)
        return (
            caught.value.name,
            second.wg_id,
            running.state if running else None,
            await manager.env.admission.waiting(),
        )

    assert harness.run(body) == ("turn", WG_B, "running", {})


def test_capacity_exhausted(harness: Harness) -> None:
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=0)
    a = harness.run(ensure(wg=WG_A))
    harness.session(a.id, WG_A, "working")

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_B)
        return caught.value.code

    assert harness.run(body) == "capacity_exhausted"
    assert len(harness.live()) == 1


def test_slots_taken_at_low_real_use_still_admit_a_workgroup_vm(harness: Harness) -> None:
    """HOT-50 (ADR-364): every VM was given its memory, but the host really uses little of it. The old count of slots
    refused (all four taken, `capacity_exhausted`); the real host admits the fifth VM and stops nothing."""
    harness.add_golden()
    harness.physical_mib = 32768 + 4 * 8400  # four "slots" of 8 GiB
    harness.settings = settings(pool_size=0)
    for wg in (WG_A, WG_B, WG_C):
        harness.session(harness.run(ensure(wg=wg)).id, wg, "working")
    harness.other = Usage(vms=1, memory_mib=8192)  # a busy work VM: four of four slots are taken
    harness.measured = 2 * 8400  # the four VMs really use the memory of two

    async def body(manager: VmManager) -> Any:
        return await manager.ensure_vm(ORG, "01930002-0000-7000-8000-00000000000d")

    row = harness.run(body)
    assert row.state == "running"
    assert harness.reclaimed == []  # the work VM keeps running
    assert not any(name == "vm.lru_stop" for name, _ in harness.logs)


def test_a_really_full_host_refuses_with_a_clear_code(harness: Harness) -> None:
    """ADR-364: one VM is promised, but the host really uses all its memory; nothing idle can give room back, so the
    session is refused with `capacity_exhausted` and the reason `memory`, and the busy VM keeps running."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    a = harness.run(ensure(wg=WG_A))
    harness.session(a.id, WG_A, "working")
    harness.measured = harness.physical_mib - 32768 + 1  # less than the reserve is really free

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_B)
        report = await manager.report()
        return caught.value.code, caught.value.name, report["memory_free_mib"]

    assert harness.run(body) == ("capacity_exhausted", "memory", 0)
    assert len(harness.live()) == 1


def test_lru_victim_whose_lock_is_held_is_skipped(harness: Harness) -> None:
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=0)
    harness.run(ensure(wg=WG_A))
    harness.now = NOW + timedelta(hours=1)

    async def body(manager: VmManager) -> Any:
        async with manager.lock(WG_A):
            with pytest.raises(RunnerError) as caught:
                await manager.ensure_vm(ORG, WG_B)
        return caught.value.code

    assert harness.run(body) == "capacity_exhausted"


def test_lru_victim_that_stopped_meanwhile(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.add_golden()
    harness.physical_mib = 32768 + 8400
    harness.settings = settings(pool_size=0)
    a = harness.run(ensure(wg=WG_A))
    harness.now = NOW + timedelta(hours=1)
    original = records.get

    async def get(db: Any, vm_id: str) -> Any:
        row = await original(db, vm_id)
        return None if vm_id == a.id else row

    monkeypatch.setattr(records, "get", get)

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_B)
        return caught.value.code

    assert harness.run(body) == "capacity_exhausted"


# -- stop, delete, idle -----------------------------------------------------------------------------------------


def test_stop_vm_and_failures(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row = harness.run(ensure())

    async def body(manager: VmManager) -> Any:
        unknown = await manager.stop_vm("vm-ffffffff")
        harness.fake.fail["stop"] = (1, "", "boom\n")
        with pytest.raises(RunnerError):
            await manager.stop_vm(row.id)
        still = await records.get(manager.env.db, row.id)
        stopped = await manager.stop_vm(row.id)
        again = await manager.stop_vm(row.id)
        return unknown, still, stopped, again

    unknown, still, stopped, again = harness.run(body)
    assert unknown is None
    assert still.state == "running"
    assert stopped.state == "stopped"
    assert again is None
    assert [e["state"] for e in harness.events if e["vm_id"] == row.id][-4:] == [
        "stopping",
        "running",
        "stopping",
        "stopped",
    ]


def test_stop_vm_that_changed_while_waiting_for_the_lock(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row = harness.run(ensure())

    async def body(manager: VmManager) -> Any:
        async with manager.lock(WG_A):
            waiting = asyncio.ensure_future(manager.stop_vm(row.id))
            await asyncio.sleep(0)
            await records.update(manager.env.db, row.id, state="stopped")
        return await waiting

    assert harness.run(body) is None


def test_delete_workgroup(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row = harness.run(ensure())

    async def body(manager: VmManager) -> Any:
        await cursor.save_cursor(manager.env.db, row.id, 7)
        deleted = await manager.delete_workgroup(WG_A)
        none = await manager.delete_workgroup(WG_A)
        return deleted, none, await cursor.load_cursor(manager.env.db, row.id)

    deleted, none, position = harness.run(body)
    assert [item.state for item in deleted] == ["deleted"]
    assert none == []
    assert position == 0
    assert row.lima_name not in harness.fake.instances
    assert not harness.tokens_dir.joinpath(f"{row.id}.token").exists()
    assert harness.events[-1]["state"] == "deleted"


def test_idle_pass(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0, vm_idle_seconds=600)
    a = harness.run(ensure(wg=WG_A))
    b = harness.run(ensure(wg=WG_B))
    c = harness.run(ensure(wg=WG_C))
    harness.session(b.id, WG_B, "idle")
    harness.session(c.id, WG_C, "suspended")

    async def idle(manager: VmManager) -> Any:
        return await manager.idle_pass()

    harness.now = NOW + timedelta(seconds=599)
    assert harness.run(idle) == []
    harness.now = NOW + timedelta(seconds=601)
    # The sessions were created at NOW; VMs touched at NOW: A (no session) and C (suspended only) are idle.
    assert sorted(harness.run(idle)) == sorted([a.id, c.id])
    assert ("vm.idle_stopped", {"vm_id": a.id}) in harness.logs
    assert {row["id"]: row["state"] for row in harness.vms()}[b.id] == "running"


def test_idle_pass_rechecks_under_the_lock_and_survives_stop_failures(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0, vm_idle_seconds=60)
    a = harness.run(ensure(wg=WG_A))
    b = harness.run(ensure(wg=WG_B))
    harness.now = NOW + timedelta(hours=1)
    original = records.usage
    calls = {"n": 0}

    async def usage(db: Any) -> Any:
        calls["n"] += 1
        found = await original(db)
        if calls["n"] >= 2:
            # Between the first scan and the re-check, A got a new session.
            return [item for item in found if item.vm_id != a.id]
        return found

    monkeypatch.setattr(records, "usage", usage)

    def fail_stop(argv: list[str]) -> None:
        if argv[0] == "stop" and argv[-1] == b.lima_name:
            harness.fake.fail["stop"] = (1, "", "boom\n")

    harness.fake.hook = fail_stop

    async def idle(manager: VmManager) -> Any:
        return await manager.idle_pass()

    assert harness.run(idle) == []
    assert ("vm.idle_stop_failed", {"vm_id": b.id, "code": "lima_failed"}) in harness.logs


# -- health -----------------------------------------------------------------------------------------------------


def test_health_failures_restart_once_then_stop(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row = harness.run(ensure())

    async def body(manager: VmManager) -> Any:
        farm = harness.fake.farm
        assert farm is not None
        await manager.health_pass()
        farm.halt(row.lima_name)
        for _ in range(2):
            await manager.health_pass()
        after_two = dict(manager._failures)
        await manager.health_pass()
        restarted = await records.get(manager.env.db, row.id)
        # Unhealthy again after the restart: stopped and reported.
        farm.halt(row.lima_name)
        for _ in range(3):
            await manager.health_pass()
        final = await records.get(manager.env.db, row.id)
        return after_two, restarted, final

    after_two, restarted, final = harness.run(body)
    assert after_two == {row.id: 2}
    assert restarted.state == "running"
    assert final.state == "stopped"
    assert harness.unreachable == [row.id] * 3  # once for the restart, twice for the VM that stays stopped
    names = [name for name, _ in harness.logs]
    assert names.count("vm.unhealthy_restart") == 1
    assert ("vm.unhealthy_stopped", {"vm_id": row.id}) in harness.logs


def test_health_restart_failure_stops_the_vm(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row = harness.run(ensure())

    async def body(manager: VmManager) -> Any:
        farm = harness.fake.farm
        assert farm is not None
        farm.halt(row.lima_name)
        harness.fake.dead.add(row.lima_name)
        for _ in range(3):
            await manager.health_pass()
        return await records.get(manager.env.db, row.id), row.id in manager._recovered

    final, recovered = harness.run(body)
    assert final.state == "stopped"
    assert recovered is False
    assert ("vm.unhealthy_stopped", {"vm_id": row.id, "code": "vm_start_failed"}) in harness.logs


def test_health_of_a_guest_assigned_elsewhere_and_vanished_rows(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row = harness.run(ensure())

    async def body(manager: VmManager) -> Any:
        # The token file disappeared: the probe fails without reaching the guest.
        manager.env.tokens.remove(row.id)
        assert await manager._probe(row) is False
        # The row is no longer running when the failure is handled.
        await records.update(manager.env.db, row.id, state="stopped")
        await manager._unhealthy(row)

    harness.run(body)
    assert harness.unreachable == [row.id, row.id]  # it does not run: reported once more
    assert not any(name.startswith("vm.unhealthy") for name, _ in harness.logs)


@pytest.mark.parametrize(
    ("case", "state"),
    [
        ("restarted", "running"),
        ("second failure", "stopped"),
        ("no room", "stopped"),
        ("set aside", "stopped"),
        ("unexpected error", "stopped"),
        ("cancelled", "stopped"),
        ("not stopped", "running"),
        ("instance lost", "deleted"),
    ],
)
def test_a_vm_that_does_not_run_after_its_handling_is_reported_once_more(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, case: str, state: str
) -> None:
    """Every way the handling of an unhealthy VM ends: only a VM that is stopped then is reported a second time, after
    the stop and while it is still held, so nobody has started it again; an error of that second report never hides
    the failure the handling ended with."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row = harness.run(ensure())
    raised = {"unexpected error": ValueError, "cancelled": asyncio.CancelledError}.get(case)

    async def body(manager: VmManager) -> Any:
        reports: list[tuple[str, bool]] = []
        handled: list[bool] = []

        async def on_unreachable(reported: Any) -> None:
            current = await records.get(manager.env.db, reported.id)
            assert current is not None
            reports.append((current.state, manager.claims.holder(row.id) is not None))
            handled.append(manager.handles_unhealthy(row.id))
            if case == "instance lost":
                harness.fake.instances.pop(row.lima_name)
            if raised is not None and len(reports) == 2:
                raise RuntimeError("the second report")

        async def restart(_: Any) -> None:
            assert raised is not None
            raise raised("the restart")

        manager.on_unreachable = on_unreachable
        if case == "second failure":
            manager._recovered.add(row.id)
        elif case == "no room":
            harness.measured = harness.physical_mib - 32768 + 1  # less than the reserve is really free
        elif case == "set aside":
            harness.fake.dead.add(row.lima_name)
        elif case == "not stopped":
            harness.fake.fail["stop"] = (1, "", "boom\n")
        elif raised is not None:
            monkeypatch.setattr(manager, "_restart", restart)
        if raised is None:
            await manager._unhealthy(row)
        else:
            with pytest.raises(raised, match="the restart"):
                await manager._unhealthy(row)
        final = await records.get(manager.env.db, row.id)
        assert final is not None
        assert all(handled)  # the session area is told that the handling runs, and that it ended
        assert manager.handles_unhealthy(row.id) is False
        return reports, final.state

    reports, final = harness.run(body)
    assert final == state
    assert reports == [("running", False)] + [("stopped", True)] * (state == "stopped")
    code = {"no room": "capacity_exhausted", "set aside": "vm_start_failed"}.get(case)
    if code is not None:
        assert ("vm.unhealthy_stopped", {"vm_id": row.id, "code": code}) in harness.logs


# -- reconciliation ---------------------------------------------------------------------------------------------


def test_reconcile(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=3)  # several pool VMs (more than the runner's 1) for every kind of leftover
    harness.physical_mib = 32768 + 8 * 8400

    async def setup(manager: VmManager) -> Any:
        await manager.refill()
        a = await manager.ensure_vm(ORG, WG_A)
        b = await manager.ensure_vm(ORG, WG_B)
        c = await manager.ensure_vm(ORG, WG_C)
        await manager.refill()
        return a, b, c

    a, b, c = harness.run(setup)
    pool = [row for row in harness.live() if row["state"] == "pool"]
    # Crash leftovers: A's instance is gone, B stopped behind the runner's back, C is half-assigned, the pool VM
    # stopped, an unknown pool clone and a stray token file exist; a VM marked stopped runs.
    harness.fake.instances.pop(a.lima_name)
    harness.fake.instances[b.lima_name]["status"] = "Stopped"
    harness.sql("UPDATE runner.vm SET state = 'assigning' WHERE id = %s", (c.id,))
    harness.fake.instances[pool[0]["lima_name"]]["status"] = "Stopped"
    harness.fake.add(f"{PREFIX}arp-0000abcd", status="Running")
    harness.fake.add(f"{PREFIX}golden-other")
    harness.tokens_dir.joinpath("vm-0000abcd.token").write_text("x", encoding="ascii")
    harness.sql("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (pool[1]["id"],))

    async def body(manager: VmManager) -> Any:
        return await manager.reconcile()

    counts = harness.run(body, reconcile=False)
    assert counts == {"deleted": 2, "missing": 1, "state": 2, "unknown": 1, "tokens": 1}
    states = {row["id"]: row["state"] for row in harness.vms()}
    assert states[a.id] == "deleted"
    assert states[b.id] == "stopped"
    assert states[c.id] == "deleted"
    assert states[pool[0]["id"]] == "deleted"
    assert states[pool[1]["id"]] == "running"
    assert f"{PREFIX}arp-0000abcd" not in harness.fake.instances
    assert f"{PREFIX}golden-other" in harness.fake.instances
    assert not harness.tokens_dir.joinpath("vm-0000abcd.token").exists()
    assert not harness.tokens_dir.joinpath(f"{a.id}.token").exists()
    assert ("vm.unknown_deleted", {"lima_name": f"{PREFIX}arp-0000abcd"}) in harness.logs
    # A second reconciliation finds nothing to do.
    assert harness.run(body, reconcile=False) == dict.fromkeys(counts, 0)


def test_reconcile_removes_an_interrupted_clone_and_survives_an_undeletable_one(harness: Harness) -> None:
    # A stop signal to the runner's process group killed `limactl clone` early: Lima lists an empty directory as
    # Broken and refuses `delete -f` on it (KOR-03). The next start removes it before any other VM work.
    harness.add_golden()
    leftover = harness.fake.add_broken(f"{PREFIX}arp-0000abcd")

    async def body(manager: VmManager) -> Any:
        return await manager.reconcile()

    assert harness.run(body, reconcile=False)["unknown"] == 1
    assert not leftover.exists()
    assert f"{PREFIX}arp-0000abcd" not in harness.fake.instances
    # One Lima cannot delete at all is logged and does not stop the reconciliation (the VM area keeps working).
    harness.fake.add(f"{PREFIX}arp-0000abce", status="Running")
    harness.fake.fail["delete"] = (1, "", "FATA[0000] boom\n")
    harness.fake.add(f"{PREFIX}arp-0000abcf", status="Running")
    counts = harness.run(body, reconcile=False)
    assert counts["unknown"] == 1
    assert ("vm.unknown_delete_failed", {"lima_name": f"{PREFIX}arp-0000abce", "code": "lima_failed"}) in harness.logs
    assert f"{PREFIX}arp-0000abcf" not in harness.fake.instances


def test_ensure_vm_waits_for_the_reconciliation(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        waiting = asyncio.ensure_future(manager.ensure_vm(ORG, WG_A))
        await asyncio.sleep(0.05)
        early = waiting.done()
        await manager.reconcile()
        await manager.wait_reconciled()
        return early, await waiting

    early, row = harness.run(body, reconcile=False)
    assert early is False
    assert row.state == "running"


def test_wait_refill(harness: Harness) -> None:
    async def body(manager: VmManager) -> Any:
        manager.wake_refill()
        await manager.wait_refill(60)
        before = len(harness.clock.sleeps)
        await manager.wait_refill(60)
        slept = harness.clock.sleeps[before:]
        manager.env.sleep = asyncio.sleep  # a real sleep that the wake-up interrupts
        waiter = asyncio.ensure_future(manager.wait_refill(30))
        await asyncio.sleep(0)
        manager.wake_refill()
        await asyncio.wait_for(waiter, 5)
        return slept, manager._refill_wanted.is_set()

    slept, flag = harness.run(body, reconcile=False)
    assert slept == [60]
    assert flag is False


def test_touch_and_capacity(harness: Harness) -> None:
    harness.add_golden()

    async def body(manager: VmManager) -> Any:
        await manager.refill()
        capacity = await manager.capacity()
        row = (await records.live(manager.env.db, "pool"))[0]
        await manager.touch(row.id)
        return capacity, await records.get(manager.env.db, row.id)

    capacity, row = harness.run(body)
    assert (capacity.budget_mib, capacity.room_mib, capacity.pool_ready) == (4 * 8400, 3 * 8400, 1)
    assert row.last_session_at is not None


# -- races and interruptions (review of VM-02) ------------------------------------------------------------------


def test_reconcile_wait_has_a_limit(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, "RECONCILE_WAIT_S", 0.01)

    async def body(manager: VmManager) -> Any:
        assert manager.reconciled is False
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code, caught.value.name

    assert harness.run(body, reconcile=False) == ("vm_start_failed", "reconcile")


def test_cancelled_clone_leaves_no_row_instance_or_token(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        original = manager.provisioner._provision

        async def provision(*args: Any, **kwargs: Any) -> None:
            await original(*args, **kwargs)
            raise asyncio.CancelledError

        manager.provisioner._provision = provision  # type: ignore[method-assign]
        with pytest.raises(asyncio.CancelledError):
            await manager.ensure_vm(ORG, WG_A)
        return manager.reserved

    assert harness.run(body) == 0
    assert [row["state"] for row in harness.vms()] == ["deleted"]
    assert sorted(harness.fake.instances) == [GOLDEN_REF.lima_name]
    assert list(harness.tokens_dir.glob("*.token")) == []


def test_clone_row_names_the_instance_of_the_retry(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    harness.fake.fail["start"] = (1, "", "boom\n")
    row = harness.run(ensure())
    clones = [argv[-1] for argv, _ in harness.fake.calls if argv[0] == "clone"]
    assert row.lima_name == clones[-1]
    assert len(clones) == 2


def test_clone_whose_row_vanished(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def get(_db: Any, _vm_id: str) -> Any:
        raise OSError("store gone")

    async def body(manager: VmManager) -> Any:
        async def boom(*_a: Any, **_k: Any) -> str:
            monkeypatch.setattr(records, "get", get)
            raise RunnerError("vm_start_failed")

        manager.provisioner.create = boom  # type: ignore[method-assign]
        with pytest.raises(RunnerError):
            await manager.ensure_vm(ORG, WG_A)

    harness.run(body)
    # The row could not be read back: nothing was deleted, the reconciliation of the next start removes it.
    assert [row["state"] for row in harness.vms()] == ["assigning"]


def test_restart_of_a_vanished_instance_frees_the_workgroup(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.fake.instances.pop(stopped.lima_name)

    async def body(manager: VmManager) -> Any:
        manager._reconciled.set()
        # HOT-38: the start does not fail; the choice goes on to a fresh VM in the same call
        fresh = await manager.ensure_vm(ORG, WG_A)
        return fresh, await manager.rebuild_pass()

    fresh, rebuilt = harness.run(body, reconcile=False)
    assert fresh.id != stopped.id
    assert {row["id"]: row["state"] for row in harness.vms()}[stopped.id] == "deleted"
    assert harness.sql("SELECT vm_id FROM runner.vm_broken") == []  # gone, not set aside (HOT-34)
    assert rebuilt == []  # the workgroup has a VM again: no second one
    assert ("vm.rebuild_unneeded", {"vm_id": stopped.id}) in harness.logs


def test_restart_whose_row_changed_meanwhile(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)

    async def body(manager: VmManager) -> Any:
        original = manager._start_assigned

        async def start(row: Any) -> None:
            await original(row)
            await records.update(manager.env.db, row.id, state="deleted")

        manager._start_assigned = start  # type: ignore[method-assign]
        return await manager.ensure_vm(ORG, WG_A)

    # the row went away meanwhile: the request goes on with a new VM; the VM itself is not set aside (HOT-34)
    assert harness.run(body).id != stopped.id
    assert ("vm.restart_failed", {"vm_id": stopped.id, "code": "vm_state_changed"}) in harness.logs
    assert harness.sql("SELECT vm_id FROM runner.vm_broken") == []


def test_a_restart_refused_for_another_reason_is_no_set_aside(harness: Harness) -> None:
    """A restart that changed state meanwhile (here: `running` again) raises as before and sets nothing aside."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)

    async def body(manager: VmManager) -> Any:
        original = manager._start_assigned

        async def start(row: Any) -> None:
            await original(row)
            await records.update(manager.env.db, row.id, state="running")

        manager._start_assigned = start  # type: ignore[method-assign]
        with pytest.raises(RunnerError) as preferred:
            await manager.ensure_vm(ORG, WG_A, prefer=[stopped.id])
        await records.update(manager.env.db, stopped.id, state="stopped")
        with pytest.raises(RunnerError) as plain:
            await manager.ensure_vm(ORG, WG_A)
        return preferred.value.code, plain.value.code

    assert harness.run(body) == ("vm_start_failed", "vm_start_failed")
    assert harness.sql("SELECT vm_id FROM runner.vm_broken") == []


def test_slot_from_a_pool_vm_that_was_taken_meanwhile(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.add_golden()
    harness.physical_mib = 32768 + 2 * 8400
    harness.settings = settings(pool_size=2)  # two pool VMs (more than the runner's 1) to see the second one taken

    async def fill(manager: VmManager) -> Any:
        return await manager.refill()

    harness.run(fill)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    harness.add_golden("g2", minute=5)
    first, second = (row["id"] for row in harness.live())
    original = records.transition

    async def transition(db: Any, vm_id: str, expect: Any, **fields: Any) -> Any:
        if vm_id == first and fields.get("state") == "deleted":
            return None  # another workgroup took it between the read and the claim
        return await original(db, vm_id, expect, **fields)

    monkeypatch.setattr(records, "transition", transition)
    row = harness.run(ensure())
    assert row.golden_version == "g2"
    assert [f["vm_id"] for n, f in harness.logs if n == "vm.slot_from_pool"] == [second]


def test_refill_counts_reserved_slots(harness: Harness) -> None:
    harness.add_golden()
    harness.physical_mib = 32768 + 8400

    async def body(manager: VmManager) -> Any:
        manager.reserved = 1
        return await manager.refill()

    assert harness.run(body) == 0


def test_a_workgroup_vm_is_admitted_with_the_ram_of_its_own_size(harness: Harness) -> None:
    """Review 1 of 817a5f5 (ADR-1085 D5): the admission of a workgroup VM, the room it asks back and its refusal count
    the RAM of the placed size (`VmSettings.memory_of`), never the warm pool's: room for one VM of the pool's 4 cores
    (8 GiB) is no room for one of 12 cores (24 GiB); a refusal names the need of 12 cores, and nothing stays
    reserved."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    harness.physical_mib = 32768 + 8400  # room for one VM of 8 GiB

    async def body(manager: VmManager) -> Any:
        small = (4, manager.env.settings.memory_of(4))
        large = (12, manager.env.settings.memory_of(12))
        fits = await manager._free_slot(WG_A, small)
        short = await manager._free_slot(WG_A, large)
        with pytest.raises(RunnerError) as refused:
            await manager._give_room(short or lifecycle.SHORT, WG_A, large, evict=False)
        return fits, short, refused.value.name, manager.reserved, manager.reserved_mib, large

    fits, short, reason, reserved, reserved_mib, large = harness.run(body)
    assert (fits, short, reason, reserved, reserved_mib) == (None, lifecycle.SHORT, "memory", 0, 0)
    assert large == (12, 24576)
    [logged] = [fields for name, fields in harness.logs if name == "vm.slot_refused"]
    assert logged["need_mib"] == capacity.vm_footprint_mib(24576)


def test_tokens_never_appear_in_logs_or_events(harness: Harness) -> None:
    harness.add_golden()
    harness.fake.fail["start"] = (1, "", "boom\n")

    async def body(manager: VmManager) -> Any:
        await manager.refill()
        return await manager.ensure_vm(ORG, WG_A)

    harness.run(body)
    tokens = [path.read_text(encoding="ascii") for path in harness.tokens_dir.glob("*.token")]
    assert tokens
    text = repr(harness.logs) + repr(harness.events)
    assert not any(token in text for token in tokens)


def test_a_hot_path_clone_takes_its_ram_once(harness: Harness) -> None:
    # PFM-01 (PERF-05): the reservation of a clone ends when its `assigning` row exists; counting both made 28
    # parallel clones on a device with 60 slots fail one session with `capacity_exhausted`.
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        original = manager.provisioner._provision
        during: list[int] = []

        async def provision(*args: Any, **kwargs: Any) -> None:
            during.append((await manager.capacity()).room_mib)
            await original(*args, **kwargs)

        manager.provisioner._provision = provision  # type: ignore[method-assign]
        before = (await manager.capacity()).room_mib
        await manager.ensure_vm(ORG, WG_A)
        return before, during, (await manager.capacity()).room_mib, manager.reserved

    before, during, after, reserved = harness.run(body)
    assert during == [before - 8400]
    assert after == before - 8400
    assert reserved == 0


def test_two_clones_never_share_the_last_room(harness: Harness) -> None:
    # Review of PFM-01: the capacity check awaits the store; without one lock around check and claim two clones of
    # different workgroups both saw the last free room and both cloned (overbooking the VM memory budget).
    harness.add_golden()
    harness.physical_mib = 32768 + 2 * 8400
    harness.settings = settings(pool_size=0)
    a = harness.run(ensure(wg=WG_A))
    harness.session(a.id, WG_A, "working")

    async def body(manager: VmManager) -> Any:
        original = manager.env.capacity
        arrived: list[int] = []
        both = asyncio.Event()

        async def capacity(in_flight: int = 0) -> Any:
            # Both checks start before either finishes (the store query is the await between check and claim).
            arrived.append(in_flight)
            if len(arrived) == 2:
                both.set()
            if len(arrived) <= 2:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(both.wait(), 0.5)
            return await original(in_flight)

        manager.env.capacity = capacity  # type: ignore[method-assign]
        results = await asyncio.gather(
            manager.ensure_vm(ORG, WG_B), manager.ensure_vm(ORG, WG_C), return_exceptions=True
        )
        codes = sorted(result.code if isinstance(result, RunnerError) else "ok" for result in results)
        return codes, manager.reserved, (await manager.capacity()).room_mib

    assert harness.run(body) == (["capacity_exhausted", "ok"], 0, 0)
    assert len(harness.live()) == 2


GIB = 1024**3


@pytest.mark.parametrize(
    ("golden_gib", "cpus", "booked"),
    [
        (15, 1, 15),  # a golden of the 15 GiB images: exactly 15 GiB per core
        (15, 4, 60),
        (50, 1, 50),  # a golden of an older build (mixed upgrade): Lima cannot shrink it, its clone holds 50 GiB
        (50, 4, 60),  # larger cores than the old golden: the cores' disk
    ],
)
def test_a_cold_clone_books_the_disk_it_really_gets(harness: Harness, golden_gib: int, cpus: int, booked: int) -> None:
    """15 GiB per vCPU (owner decision of 2026-12-19): a fresh clone gets exactly the disk of its cores, but a golden
    built before the 15 GiB images (larger) gives its clone its own disk - the row and the booking hold that disk,
    never the cores' smaller one, and Lima is never asked to shrink (`pool.clone_disk_gib`)."""
    name = harness.add_golden()
    harness.fake.instances[name]["disk"] = golden_gib * GIB
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        await manager.wait_reconciled()
        row = await manager.ensure_vm(ORG, WG_A, cpus=cpus)
        return row, await records.disk_of(manager.env.db, row.id)

    row, disk = harness.run(body)
    clone = next(argv for argv, _ in harness.fake.calls if argv[0] == "clone")
    assert f'.disk = "{booked}GiB"' in clone
    assert (row.cpus, disk) == (cpus, booked)
    assert (row.memory_mib, row.state) == (vm_size.memory_mib(cpus, SETTINGS.vm_class), "running")  # RAM unchanged


def _shared_golden(harness: Harness, disk_gib: int) -> str:
    """A ready golden that is a shared cache (`cache-golden-<tag>`, `image adopt`): outside the runner's prefix."""
    name = "cache-golden-0123456789ab"
    harness.fake.add(name)
    harness.fake.instances[name]["disk"] = disk_gib * GIB
    harness.sql(
        "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at, state)"
        " VALUES ('0123456789ab', %s, '2.1.330', '0.1.0', 'sha256:x', %s, 'ready')",
        (name, NOW),
    )
    return name


@pytest.mark.parametrize(("golden_gib", "booked"), [(15, 15), (50, 50)])
def test_a_shared_golden_cache_is_read_by_its_own_lookup_on_every_path(
    harness: Harness, golden_gib: int, booked: int
) -> None:
    """Review 2 of #1858: a ready golden may be a shared cache outside the runner's prefix, which `Lima.get` refuses
    (`lima_foreign_instance`). The disk of its clones (`pool.clone_disk_gib`) is read with `Lima.shared`: the pool
    fills, its purge keeps the warm VM, a session takes it, and a cold clone books the disk it really gets."""
    golden = _shared_golden(harness, golden_gib)
    harness.settings = settings(pool_size=1)

    async def body(manager: VmManager) -> Any:
        await manager.wait_reconciled()
        added = await manager.refill()
        ref = await records.ready_golden(manager.env.db)
        assert ref is not None
        purged = await manager.pool.purge(ref)
        pooled = await records.live(manager.env.db, "pool")
        taken = await manager.ensure_vm(ORG, WG_A)
        cold = await manager.ensure_vm(ORG, WG_B, cpus=2)
        return added, purged, [row.id for row in pooled], taken, cold, await records.disk_of(manager.env.db, cold.id)

    added, purged, pooled, taken, cold, cold_disk = harness.run(body)
    assert (added, purged) == (1, 0)
    assert taken.id in pooled  # the warm VM of the shared golden was handed out
    assert cold_disk == max(booked, 30)
    clones = [argv for argv, _ in harness.fake.calls if argv[0] == "clone"]
    assert all(argv[-2] == golden for argv in clones)
    assert not any(argv == ["list", "--json", golden] for argv, _ in harness.fake.calls)  # never `get` by name
    assert cold.state == "running"


def test_the_vm_state_item_names_the_row_s_own_disk(harness: Harness) -> None:
    """Review 1 of #1855: the hub reserves a new session VM's disk by `hub.vm.disk_gib` until the device measured it,
    so the `vm_state` item names the row's own disk - a VM of other cores than the pool's included -, never the pool
    size's."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)

    async def body(manager: VmManager) -> Any:
        await manager.wait_reconciled()
        row = await manager.ensure_vm(ORG, WG_A, cpus=2)
        return await records.disk_of(manager.env.db, row.id)

    disk = harness.run(body)
    assert disk != SETTINGS.disk_gib
    assert {event["disk_gib"] for event in harness.events} == {disk}


def test_the_pool_reads_the_container_figures_the_work_vm_area_measured(harness: Harness) -> None:
    """Review 1 of #1855, ADR-2928: a device with work VMs reports the container's figures itself, and the session
    pool's last check reads exactly those, as the hub does: the free space less the reserve of the container's size -
    never what its disks may still take - less the work VMs being started (`Usage.disk_starting_gib`)."""
    harness.add_golden()

    async def body(manager: VmManager) -> Any:
        async def measured() -> dict[str, int]:
            return {
                "disk_container_free_mib": 100 * 1024 + 1,
                "disk_container_growth_mib": 900 * 1024,
                "disk_container_size_mib": 500 * 1024,
            }

        manager.env.figures = measured
        return await manager.pool.disk_room_mib()

    harness.other = Usage(vms=1, memory_mib=8192, disk_starting_gib=16)
    assert harness.run(body) == 34 * 1024 + 1

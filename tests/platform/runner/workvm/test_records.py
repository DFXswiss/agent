"""Work VM rows (migration 0012, docs/platform/spec/13-work-vm.md section 8)."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_runner.errors import RunnerError
from agent_runner.store.pool import open_pool
from agent_runner.workvm import records
from agent_runner.workvm.records import WorkVm

from .kit import ORG, SESSION, START, TASK, TASK_B, WG

ROW = WorkVm(
    id="wvm-0000000a",
    lima_name="wp-t-wvm-0000000a",
    slot=0,
    scope="task",
    task_id=TASK,
    session_id=None,
    requested_by=TASK,
    implicit=False,
    org_id=ORG,
    wg_id=WG,
    owner_id=None,
    size=None,
    cpus=4,
    memory_mib=8192,
    disk_gib=50,
    image="img",
    state="running",
    created_at=START,
    last_used_at=START,
    stopped_at=None,
)


def run(dsn: str, body: Any) -> Any:
    async def main() -> Any:
        db = await open_pool(dsn)
        try:
            return await body(db)
        finally:
            await db.close()

    return asyncio.run(main())


@pytest.fixture
def dsn(migrated_dsn: str) -> str:
    return migrated_dsn


def test_one_live_vm_per_task_scope_and_slot(dsn: str) -> None:
    async def body(db: Any) -> list[str]:
        await records.insert(db, ROW)
        codes = []
        for duplicate in (
            dataclasses.replace(ROW, id="wvm-0000000b", lima_name="b", slot=1),
            dataclasses.replace(ROW, id="wvm-0000000c", lima_name="c", task_id=TASK_B),
        ):
            try:
                await records.insert(db, duplicate)
            except RunnerError as error:
                codes.append(error.code)
        return codes

    assert run(dsn, body) == ["workvm_exists", "workvm_exists"]


def test_memory_in_use_counts_only_vms_that_hold_ram(dsn: str) -> None:
    async def body(db: Any) -> list[int]:
        found = [await records.memory_in_use(db)]
        await records.insert(db, ROW)
        found.append(await records.memory_in_use(db))
        await records.update(db, ROW.id, state="stopped")
        found.append(await records.memory_in_use(db))
        missing = await records.update(db, "wvm-ffffffff", state="stopped")
        assert missing is None
        assert await records.update(db, ROW.id, expect=("running",), state="deleted") is None
        return found

    assert run(dsn, body) == [0, 8192, 0]


PLACED = dataclasses.replace(
    ROW,
    slot=records.NO_SLOT,
    image="",
    remote_placement="0193002d-0000-7000-8000-0000000000d1",
    remote_target="0193002d-0000-7000-8000-0000000000b1",
    remote_ticket="a" * 16,
    remote_resumed_at="2026-12-27T12:00:00.123Z",
)
"""A work VM the hub placed on another device (ML-18)."""


def test_a_placed_vm_is_found_for_its_session_and_holds_nothing_of_this_device(dsn: str) -> None:
    async def body(db: Any) -> None:
        assert await records.insert(db, PLACED, remote_key=b"sealed") == PLACED
        here = dataclasses.replace(ROW, id="wvm-0000000b", lima_name="b", task_id=TASK_B, slot=1)
        await records.insert(db, here)
        assert await records.for_session(db, task_id=TASK, session_id=TASK) == PLACED
        assert [vm.id for vm in await records.live(db)] == ["wvm-0000000b"]
        assert await records.placed(db) == [PLACED]
        assert await records.placed(db, "starting") == []
        assert [vm.id for vm in await records.every(db, "running")] == ["wvm-0000000a", "wvm-0000000b"]
        assert (await records.used_slots(db), await records.vm_slots(db)) == ({1}, {1})
        assert (await records.memory_in_use(db), await records.disk_in_use(db, 0)) == (8192, 50)
        assert [row["lima_name"] for row in await records.disks(db)] == ["b"]
        assert await records.remote_key(db, PLACED.id) == b"sealed"
        assert await records.remote_key(db, "wvm-0000000b") is None
        await records.update(db, PLACED.id, state="stopped")
        assert await records.parked(db) == {}
        await records.update(db, PLACED.id, state="deleted", deleted_at=START.replace(hour=11), remote_key=None)
        assert await records.ended_since(db, START) == ([], None)
        assert await records.remote_key(db, PLACED.id) is None

    run(dsn, body)


def test_only_a_placed_vm_that_never_started_is_forgotten(dsn: str) -> None:
    async def body(db: Any) -> None:
        await records.insert(db, ROW)
        await records.forget_placed(db, ROW.id)  # a VM of this device stays
        await records.update(db, ROW.id, state="deleted")
        await records.insert(db, dataclasses.replace(PLACED, id="wvm-0000000b", lima_name="b"))
        await records.forget_placed(db, "wvm-0000000b")  # it runs
        assert await records.get(db, "wvm-0000000b") is not None
        await records.update(db, "wvm-0000000b", state="starting")
        await records.forget_placed(db, "wvm-0000000b")
        assert await records.get(db, "wvm-0000000b") is None
        assert await records.get(db, ROW.id) is not None
        # one whose start ended there first, its caller asks for this device under the same ID
        await records.forget_placed(db, ROW.id, "deleted")
        assert await records.get(db, ROW.id) is not None
        await records.insert(db, dataclasses.replace(PLACED, id="wvm-0000000c", lima_name="c", state="deleted"))
        await records.forget_placed(db, "wvm-0000000c")
        assert await records.get(db, "wvm-0000000c") is not None
        await records.forget_placed(db, "wvm-0000000c", "deleted")
        assert await records.get(db, "wvm-0000000c") is None

    run(dsn, body)


def test_the_vm_of_a_placement_made_here_is_found_by_it_until_it_is_deleted(dsn: str) -> None:
    """Scope `placed` alone names one (`WorkVm.placement`), the newest first."""
    placement = "0193002d-0000-7000-8000-0000000000d3"

    async def body(db: Any) -> None:
        await records.insert(db, ROW)
        with pytest.raises(psycopg.errors.CheckViolation):
            await records.update(db, ROW.id, placement=placement)
        here = dataclasses.replace(ROW, id="wvm-0000000d", lima_name="d", slot=1, scope="placed", session_id=SESSION)
        await records.insert(db, here)
        assert await records.at_placement(db, placement) is None
        await records.update(db, here.id, placement=placement)
        found = await records.at_placement(db, placement)
        assert found is not None
        assert (found.id, found.placement) == (here.id, placement)
        await records.update(db, here.id, state="deleted")
        assert await records.at_placement(db, placement) is None

    run(dsn, body)


@pytest.mark.parametrize(
    "change",
    ["slot = 1", "remote_target = NULL", "remote_ticket = NULL", "remote_placement = NULL, slot = 1"],
)
def test_the_store_refuses_a_half_placed_vm(dsn: str, change: str) -> None:
    async def body(db: Any) -> None:
        await records.insert(db, PLACED, remote_key=b"sealed")
        async with db.connection() as conn:
            with pytest.raises(psycopg.errors.CheckViolation):
                await conn.execute(f"UPDATE runner.workvm SET {change}")
            await conn.rollback()

    run(dsn, body)


def test_only_a_vm_on_another_device_names_a_resume(dsn: str) -> None:
    async def body(db: Any) -> None:
        await records.insert(db, ROW)
        with pytest.raises(psycopg.errors.CheckViolation):
            await records.update(db, ROW.id, remote_resumed_at=PLACED.remote_resumed_at)

    run(dsn, body)


def test_images_newest_ready_wins(dsn: str) -> None:
    async def body(db: Any) -> list[str | None]:
        found = [await records.ready_image(db)]
        await records.set_image(db, "old", "ready", START)
        await records.set_image(db, "new", "building", START.replace(hour=11))
        found.append(await records.ready_image(db))
        await records.set_image(db, "new", "ready", START.replace(hour=11))
        found.append(await records.ready_image(db))
        return found

    assert run(dsn, body) == [None, "old", "new"]


def test_active_sessions_of_a_task(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        for sid, state in (
            ("0193000a-0000-7000-8000-0000000000c1", "working"),
            ("0193000a-0000-7000-8000-0000000000c2", "stopped"),
            ("0193000a-0000-7000-8000-0000000000c3", "idle"),
        ):
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
                " VALUES (%s, %s, %s, %s, %s, 0, %s)",
                (sid, TASK, ORG, WG, state, START),
            )

    async def body(db: Any) -> list[int]:
        return [
            await records.active_sessions(db, TASK),
            await records.active_sessions(db, TASK, except_id="0193000a-0000-7000-8000-0000000000c1"),
            await records.active_sessions(db, TASK_B),
        ]

    assert run(dsn, body) == [2, 1, 0]


def test_the_session_that_stays_is_locked_and_the_wait_for_one_holds_no_other(dsn: str) -> None:
    first, second = "0193000a-0000-7000-8000-0000000000c1", "0193000a-0000-7000-8000-0000000000c2"
    with psycopg.connect(dsn, autocommit=True) as conn:
        for sid in (first, second):
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
                " VALUES (%s, %s, %s, %s, 'idle', 0, %s)",
                (sid, TASK, ORG, WG, START),
            )

    def free(session_id: str) -> bool:
        """Another transaction could change the session's state now."""
        with psycopg.connect(dsn, autocommit=True) as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM runner.session WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED", (session_id,)
                ).fetchone()
                is not None
            )

    async def body(db: Any) -> None:
        entered, leave = asyncio.Event(), asyncio.Event()

        async def ask() -> bool:
            async with records.staying(db, TASK) as (_conn, found):
                entered.set()
                await leave.wait()
            return bool(found)

        with psycopg.connect(dsn) as conn:
            conn.execute("UPDATE runner.session SET state = 'stopping' WHERE id = %s", (first,))
            asking = asyncio.ensure_future(ask())
            await asyncio.sleep(0.3)
            assert not entered.is_set()  # it waits for the first one
            assert free(second)
        await asyncio.wait_for(entered.wait(), 5)
        assert (free(first), free(second)) == (True, False)  # the one that left is given back, the one that stays held
        leave.set()
        assert await asking is True
        assert free(second)
        assert await records.stays(db, TASK, without=[second]) is False
        assert await records.stays(db, TASK, without=[second], ending=True) is True
        assert await records.stays(db, TASK, session_id=first) is False
        assert await records.stays(db, TASK_B) is False
        assert await records.stays(db, TASK, working=True) is True
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (second,))
        assert await records.stays(db, TASK, working=True) is False  # a suspended one stays, but does not work
        assert await records.stays(db, TASK) is True

    run(dsn, body)


def test_the_newest_own_vm_that_ran_says_whether_its_session_keeps_its_own_scope(dsn: str) -> None:
    """Not one that only failed to start, and none the session gave back or left for the task VM."""
    own = dataclasses.replace(ROW, scope="session", session_id=SESSION, last_used_at=START + timedelta(seconds=9))

    async def body(db: Any) -> None:
        async def kept() -> bool:
            return await records.keeps_own_scope(db, SESSION)

        await records.insert(db, dataclasses.replace(ROW, id="wvm-0000000b", lima_name="b", slot=1))
        assert await kept() is False  # the task VM is none of its own
        await records.insert(db, own)
        assert await kept() is True
        await records.leave_own_scope(db, SESSION)
        assert await records.delete_reason(db, own.id) is None  # a live one is not changed
        await records.update(db, own.id, state="deleted", delete_reason="idle")
        assert await kept() is True

        async def unused(name: str, minutes: int, reason: str) -> None:
            at = START + timedelta(minutes=minutes)
            vm = dataclasses.replace(
                own, id=f"wvm-0000000{name}", lima_name=name, state="deleted", created_at=at, last_used_at=at
            )
            await records.insert(db, vm)
            await records.update(db, vm.id, delete_reason=reason)

        await records.leave_own_scope(db, SESSION)
        assert await records.delete_reason(db, own.id) == "released"
        assert await kept() is False
        await unused("c", 1, "failed")
        await unused("d", 2, "restart")
        assert await kept() is False  # starts that never ran say nothing: the one before them was given back
        await unused("e", 3, "idle")
        assert await kept() is True  # of the warm pool, and never used
        assert await records.delete_reason(db, "wvm-0000000b") is None

    run(dsn, body)


def test_pool_entries_hold_slots_and_ram_and_turn_into_rows(dsn: str) -> None:
    entry = records.Pooled("wp-t-wvm-0000000b", 1, "img", 8192, "starting", START, 60)

    async def body(db: Any) -> None:
        await records.pool_add(db, entry)
        with pytest.raises(RunnerError, match="workvm_exists"):
            await records.pool_add(db, dataclasses.replace(entry, lima_name="wp-t-wvm-0000000c"))
        assert await records.used_slots(db) == {1}
        assert await records.memory_in_use(db) == 8192

        def build(lima_name: str, slot: int) -> WorkVm:
            return dataclasses.replace(ROW, lima_name=lima_name, slot=slot)

        assert await records.pool_assign(db, "img", 8192, 60, build) is None  # still starting
        assert await records.pool_ready(db, entry.lima_name, START, 60) is True
        assert await records.pool_ready(db, "wp-t-wvm-00000099", START, 60) is False
        assert await records.pool_assign(db, "other", 8192, 60, build) is None
        assert await records.pool_assign(db, "img", 16384, 60, build) is None
        assert await records.pool_assign(db, "img", 8192, 100, build) is None  # another disk: never this entry
        vm = await records.pool_assign(db, "img", 8192, 60, build)
        assert vm is not None
        assert (vm.lima_name, vm.slot, vm.state) == (entry.lima_name, 1, "running")
        assert await records.pool(db) == []

        await records.pool_add(db, dataclasses.replace(entry, lima_name="wp-t-wvm-0000000d", slot=2, state="ready"))
        with pytest.raises(RunnerError, match="workvm_exists"):  # the task already has its live task VM
            await records.pool_assign(
                db, "img", 8192, 60, lambda name, slot: dataclasses.replace(build(name, slot), id="wvm-0000000e")
            )
        [kept] = await records.pool(db)
        assert kept.lima_name == "wp-t-wvm-0000000d"
        assert await records.pool_remove(db, kept.lima_name) is True
        assert await records.pool_remove(db, kept.lima_name) is False
        assert await records.pool(db) == []

    run(dsn, body)


def test_two_concurrent_assignments_never_take_the_same_entry(dsn: str) -> None:
    async def body(db: Any) -> list[str | None]:
        for index, name in enumerate(("wp-t-wvm-000000a1", "wp-t-wvm-000000a2")):
            await records.pool_add(db, records.Pooled(name, index, "img", 8192, "ready", START, 60))

        def build_for(task: str, vm_id: str) -> Any:
            return lambda name, slot: dataclasses.replace(ROW, id=vm_id, task_id=task, lima_name=name, slot=slot)

        first, second, third = await asyncio.gather(
            records.pool_assign(db, "img", 8192, 60, build_for(TASK, "wvm-000000b1")),
            records.pool_assign(db, "img", 8192, 60, build_for(TASK_B, "wvm-000000b2")),
            records.pool_assign(db, "img", 8192, 60, build_for(ORG, "wvm-000000b3")),
        )
        return [None if vm is None else vm.lima_name for vm in (first, second, third)]

    names = run(dsn, body)
    taken = [name for name in names if name is not None]
    assert sorted(taken) == ["wp-t-wvm-000000a1", "wp-t-wvm-000000a2"]
    assert names.count(None) == 1


def test_disk_in_use_counts_live_vms_and_pool_entries(dsn: str) -> None:
    async def body(db: Any) -> tuple[int, int]:
        empty = await records.disk_in_use(db, 50)
        await records.insert(db, ROW)
        await records.insert(
            db, dataclasses.replace(ROW, id="wvm-0000000b", lima_name="x-b", slot=1, task_id=TASK_B, state="deleted")
        )
        await records.pool_add(db, records.Pooled("wp-t-wvm-000000c1", 2, "img", 8192, "ready", START))
        return empty, await records.disk_in_use(db, 50)

    assert run(dsn, body) == (0, 50 + 50)


def test_a_pool_entry_is_assigned_only_with_the_disk_its_clone_got(dsn: str) -> None:
    """15 GiB per vCPU (2026-12-19): an entry made before the runner recorded its disk (an upgrade, also with the same
    image) is never assigned, and an entry of less disk than a clone gets now neither; the row an entry becomes holds
    exactly its recorded disk, also a larger one, and the disk in use counts each entry with its own disk (a legacy one
    with the fallback given)."""

    def build(lima_name: str, slot: int) -> WorkVm:
        return dataclasses.replace(ROW, lima_name=lima_name, slot=slot, disk_gib=60)

    async def body(db: Any) -> None:
        legacy = records.Pooled("wp-t-wvm-000000c1", 1, "img", 8192, "ready", START)  # no disk recorded
        await records.pool_add(db, legacy)
        assert await records.disk_in_use(db, 100) == 100  # the legacy entry with the fallback
        assert await records.pool_assign(db, "img", 8192, 60, build) is None
        await records.pool_add(db, records.Pooled("wp-t-wvm-000000c2", 2, "img", 8192, "ready", START, 50))
        assert await records.pool_assign(db, "img", 8192, 60, build) is None
        assert await records.disk_in_use(db, 100) == 150
        await records.pool_add(db, records.Pooled("wp-t-wvm-000000c3", 3, "img", 8192, "ready", START, 60))
        vm = await records.pool_assign(db, "img", 8192, 60, build)
        assert vm is not None
        assert (vm.lima_name, vm.disk_gib) == ("wp-t-wvm-000000c3", 60)
        assert {entry.lima_name for entry in await records.pool(db)} == {"wp-t-wvm-000000c1", "wp-t-wvm-000000c2"}
        # an entry cloned from a larger base records its larger disk and is booked with exactly that, never less
        await records.pool_add(db, records.Pooled("wp-t-wvm-000000c4", 4, "img", 8192, "ready", START, 70))
        other_task = lambda name, slot: dataclasses.replace(  # noqa: E731 - a second scope: one live VM per scope
            build(name, slot), id="wvm-000000c4", task_id=TASK_B
        )
        larger = await records.pool_assign(db, "img", 8192, 60, other_task)
        assert larger is not None
        assert (larger.lima_name, larger.disk_gib) == ("wp-t-wvm-000000c4", 70)

    run(dsn, body)

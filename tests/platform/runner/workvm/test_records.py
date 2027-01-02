"""Work VM rows (migration 0012, docs/platform/spec/13-work-vm.md section 8)."""

from __future__ import annotations

import asyncio
import dataclasses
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
        assert (await records.memory_in_use(db), await records.disk_in_use(db)) == (8192, 50)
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


@pytest.mark.parametrize(("state", "reason"), [("idle", None), ("stopping", "session_ended")])
def test_a_mark_taken_back_restores_the_reason_only_while_no_session_stays(
    dsn: str, state: str, reason: str | None
) -> None:
    """`unmark` took the reason off right before the mark, because a session that stays may use the VM: the way back
    does not bring it again. A VM that is not `deleting` any more is left alone."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
            " VALUES (%s, %s, %s, %s, %s, 0, %s)",
            (SESSION, TASK, ORG, WG, state, START),
        )

    async def body(db: Any) -> None:
        await records.insert(db, ROW)
        await records.update(db, ROW.id, state="deleting", delete_reason="idle")
        await records.restore(db, ROW, "session_ended")
        assert await records.get(db, ROW.id) == ROW
        assert await records.delete_reason(db, ROW.id) == reason
        await records.update(db, ROW.id, state="deleted", delete_reason="idle")
        await records.restore(db, ROW, "session_ended")
        assert await records.delete_reason(db, ROW.id) == "idle"
        assert await records.live(db) == []

    run(dsn, body)


async def leftover(db: Any, name: str, slot: int) -> None:
    """The entry of a reserve VM an earlier daemon left (no code of this version writes one)."""
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.workvm_pool (lima_name, slot, image, memory_mib, state, created_at, disk_gib)"
            " VALUES (%s, %s, 'img', 8192, 'ready', %s, 60)",
            (name, slot, START),
        )


def test_a_leftover_reserve_vm_holds_its_slot_and_ram_until_it_is_removed(dsn: str) -> None:
    async def body(db: Any) -> None:
        await leftover(db, "wp-t-wvm-0000000b", 1)
        assert await records.used_slots(db) == {1}
        assert await records.memory_in_use(db) == 8192
        [entry] = await records.pool(db)
        assert (entry.lima_name, entry.slot, entry.memory_mib, entry.disk_gib) == ("wp-t-wvm-0000000b", 1, 8192, 60)
        assert await records.pool_remove(db, entry.lima_name) is True
        assert await records.pool_remove(db, entry.lima_name) is False
        assert await records.pool(db) == []
        assert (await records.used_slots(db), await records.memory_in_use(db)) == (set(), 0)

    run(dsn, body)


def test_disk_in_use_counts_the_live_work_vms_only(dsn: str) -> None:
    async def body(db: Any) -> tuple[int, int]:
        empty = await records.disk_in_use(db)
        await records.insert(db, ROW)
        await records.insert(
            db, dataclasses.replace(ROW, id="wvm-0000000b", lima_name="x-b", slot=1, task_id=TASK_B, state="deleted")
        )
        await leftover(db, "wp-t-wvm-000000c1", 2)
        return empty, await records.disk_in_use(db)

    assert run(dsn, body) == (0, 50)

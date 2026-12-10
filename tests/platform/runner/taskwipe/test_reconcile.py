"""U-RUN-taskwipe-step (ADR-776): the reconcile step `task_wipe` records the tasks the desired state names closed,
drops the wipe of a task listed open again, lets a task whose sessions are still listed wait, and wipes it once the
desired state no longer lists it (`taskwipe.reconcile`)."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.store.pool import open_pool
from agent_runner.sync import outbox
from agent_runner.sync.http import HubRefusal
from agent_runner.taskwipe import guest, reconcile
from agent_runner.taskwipe.wipe import ACTION, Wiper

KEY = bytes(range(32))
WALL = 1_795_000_000.0


def as_run(**fields: Any) -> Any:
    """A reconcile run with the fields the step reads."""
    return SimpleNamespace(**fields)


def session(task_id: str, *, closed: bool) -> dict[str, Any]:
    item: dict[str, Any] = {"session_id": uuid7(), "task_id": task_id}
    if closed:
        item["task_closed"] = True
    return item


def test_the_step_records_waits_and_wipes(store_dsn: str, tmp_path: Path) -> None:
    closed, reopened, untouched, held = uuid7(), uuid7(), uuid7(), uuid7()

    async def main() -> None:
        pool = await open_pool(store_dsn, max_size=2)
        try:
            context = SimpleNamespace(
                pool=pool,
                config=SimpleNamespace(tmp_dir=tmp_path / "tmp", contexts_dir=tmp_path / "contexts"),
                log=io.StringIO(),
                identity=None,  # no session service: no guest can be asked
            )

            async def enqueue(conn: Any, kind: str, body: Any) -> int:
                return await outbox.enqueue(conn, KEY, kind, body)

            asked: list[str] = []

            class Client:
                async def request(self, method: str, target: str) -> Any:
                    asked.append(target)
                    raise HubRefusal(404, "not_found")  # the device no longer serves the task's workgroup

            clock = [WALL]
            sync = SimpleNamespace(enqueue=enqueue, wall=lambda: clock[0], client=Client())
            await reconcile.step(as_run(desired=None, context=context, sync=sync))  # no desired state
            assert reconcile.ATTRIBUTE not in vars(context)

            async with pool.connection() as conn, conn.transaction():
                await conn.execute(
                    "INSERT INTO runner.task_wipe (task_id, closed_at, next_at) VALUES (%s, now(), now())", (reopened,)
                )
                await conn.execute(
                    "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state)"
                    " VALUES (%s, %s, %s, %s, 'vm-0000b001', 'stopped')",
                    (uuid7(), closed, uuid7(), uuid7()),
                )
                await conn.execute(  # a task whose session ended without the desired state ever naming it closed
                    "INSERT INTO runner.session (id, task_id, org_id, wg_id, state) VALUES (%s, %s, %s, %s, 'failed')",
                    (uuid7(), held, uuid7(), uuid7()),
                )
            desired = {
                "sessions": [
                    session(closed, closed=True),
                    session(closed, closed=True),
                    session(reopened, closed=False),
                    {"task_id": "not-a-uuid", "task_closed": True},
                    "not an entry",
                ]
            }
            run = as_run(desired=desired, context=context, sync=sync)
            await reconcile.step(run)
            wiper = vars(context)[reconcile.ATTRIBUTE]
            assert isinstance(wiper, Wiper)
            assert reconcile.wiper_for(run) is wiper  # built once
            async with pool.connection() as conn:
                cursor = await conn.execute("SELECT task_id::text, state, reason FROM runner.task_wipe")
                assert await cursor.fetchall() == [(closed, "waiting", "listed")]
                cursor = await conn.execute("SELECT count(*) FROM runner.session WHERE task_id = %s", (held,))
                assert await cursor.fetchone() == (0,)  # learned from the hub and wiped in the same run
            assert asked == [f"/v1/device/tasks/{held}"]  # the listed task is not asked about

            clock[0] += 30  # the next check of a waiting wipe
            await reconcile.step(as_run(desired={"sessions": []}, context=context, sync=sync))
            async with pool.connection() as conn:
                cursor = await conn.execute("SELECT count(*) FROM runner.task_wipe")
                assert await cursor.fetchone() == (0,)
                cursor = await conn.execute("SELECT count(*) FROM runner.session WHERE task_id = %s", (closed,))
                assert await cursor.fetchone() == (0,)
                cursor = await conn.execute("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY 1")
                items = [outbox.open_item(KEY, seq, kind, bytes(blob)) for seq, kind, blob in await cursor.fetchall()]
            # a task learned `gone` is named only as the target: the hub no longer lets the device name it as its task -
            # also the closed task, which the desired state no longer names and the hub answers `not_found` for now
            assert [(item["action"], item.get("task_id"), item["target_id"]) for item in items] == [
                (ACTION, None, held),
                (ACTION, None, closed),
            ]
            assert asked == [f"/v1/device/tasks/{held}", f"/v1/device/tasks/{closed}"]
            assert items[1]["detail"]["guest_left"] == 0  # its VM is gone: it took the session with its disk
            assert untouched not in context.log.getvalue()
        finally:
            await pool.close()

    asyncio.run(main())


def test_the_wiper_asks_the_guests_through_the_session_service(monkeypatch: Any) -> None:
    env = SimpleNamespace(db="pool")
    asked: list[tuple[Any, Any, str]] = []

    async def purge(found: Any, vms: Any, task_id: str) -> tuple[int, int]:
        asked.append((found, vms, task_id))
        return 1, 0

    monkeypatch.setattr(reconcile, "service_for", lambda context: SimpleNamespace(env=env))
    monkeypatch.setattr(guest, "purge", purge)
    context = SimpleNamespace(pool=None, config=SimpleNamespace(tmp_dir="t", contexts_dir="c"), log=io.StringIO())
    wiper = reconcile.wiper_for(as_run(context=context, sync=SimpleNamespace(enqueue=None, wall=lambda: WALL)))

    async def ask() -> tuple[int, int]:
        return await wiper.purge([("s", "vm-00000001")], "t")

    assert asyncio.run(ask()) == (1, 0)
    assert asked == [(env, [("s", "vm-00000001")], "t")]


def test_the_desired_state_lists_tasks() -> None:
    task = uuid7()
    assert reconcile.listed_tasks({"sessions": [session(task, closed=False), {"task_id": 5}, []]}) == {task}
    assert reconcile.listed_tasks({"sessions": "none"}) == frozenset()
    assert reconcile.listed_tasks({}) == frozenset()


def test_the_area_registers_the_step() -> None:
    assert [(step.order, step.name, step.run) for step in reconcile.STEPS] == [(90, "task_wipe", reconcile.step)]

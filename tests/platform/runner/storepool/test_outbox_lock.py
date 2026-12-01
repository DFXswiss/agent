"""HOT-40: no transaction holds the outbox lock while it works or waits.

Every outbox writer holds the outbox lock until its commit. On the device a transaction held it 27 s while it was idle
in the transaction (its last statement the outbox insert), and 18 others waited for it with pooled connections. A
transaction of the session area therefore collects its items and writes them right before its commit
(`sync.outbox.deferred`): whatever it awaits meanwhile - the network, a second connection, a slow event loop - holds
nobody up. These tests fail on the code before HOT-40: the second writer waits for the first one's commit.
"""

from __future__ import annotations

import asyncio
import random
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any

import pytest
from psycopg import AsyncConnection

from agent_runner.guestlink.client import JournalRecord
from agent_runner.sessions import records
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.journal import HANDLERS
from agent_runner.sync import outbox

from ..reconcile.rig import Env, Rig
from ..sessions.kit import ORG, OWNER, TASK, WG, kit, session_id

AT = "2026-11-21T12:00:02.000Z"
QUICK_S = 2.0
"""A writer that is not held up by another transaction's work ends far within this time."""


LABELS: dict[str, str] = {}
"""The audit items' `target_id` -> the label a test gave the item."""


def audit(label: str) -> dict[str, Any]:
    """A valid audit item the hub takes; `label` travels as its target ID (`written` reads it back)."""
    target = str(uuid.uuid5(uuid.NAMESPACE_URL, f"hot40/{label}"))
    LABELS[target] = label
    return {
        "action": "session.prompt_refused",
        "result": "rejected",
        "task_id": TASK,
        "session_id": session_id(),
        "target_kind": "session",
        "target_id": target,
        "detail": {"reason": "unregistered"},
    }


async def holders(env: Env) -> list[int]:
    """Backends that hold the outbox lock."""
    rows = await env.rows(
        "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted AND objid = %s", outbox.LOCK_ID
    )
    return [int(row[0]) for row in rows]


async def written(env: Env) -> list[tuple[int, str]]:
    """`(origin_seq, label)` of the audit items, in their order."""
    rows = await env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
    found = []
    for seq, kind, blob in rows:
        body = outbox.open_item(env.sync.storage_key, seq, kind, bytes(blob))
        found.append((int(seq), LABELS[str(body["target_id"])]))
    return found


async def add_session(env: Env, vm_id: str) -> str:
    sid = session_id()
    async with env.pool.connection() as conn, conn.transaction():
        await records.insert(
            conn,
            session_id=sid,
            task_id=TASK,
            org_id=ORG,
            wg_id=WG,
            parent_id=None,
            depth=0,
            owner_id=OWNER,
            created_at=datetime(2026, 11, 21, 12, 0, tzinfo=UTC),
        )
        await records.update(conn, sid, state="working", vm_id=vm_id)
    return sid


async def failing(found: Any, env: Env) -> None:
    async with found.session_env.transaction() as conn:
        await env.sync.enqueue(conn, "audit", audit("failed"))
        raise LookupError


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env() as env:
            await body(env)

    asyncio.run(main())


def test_a_transaction_that_waits_holds_nobody_up(rig: Rig) -> None:
    """The first transaction wrote an item and then waits (for anything); a second writer ends at once, and the items
    are numbered in the order the transactions committed."""

    async def body(env: Env) -> None:
        found = await kit(env)
        sessions = found.session_env
        entered, release = asyncio.Event(), asyncio.Event()

        async def waiting() -> None:
            async with sessions.transaction() as conn:
                await env.sync.enqueue(conn, "audit", audit("waiting"))
                entered.set()
                await release.wait()  # the network, a second connection, the event loop: anything

        async def quick() -> None:
            async with sessions.transaction() as conn:
                await env.sync.enqueue(conn, "audit", audit("quick"))

        first = asyncio.ensure_future(waiting())
        await entered.wait()
        assert await holders(env) == []
        await asyncio.wait_for(quick(), QUICK_S)
        release.set()
        await first
        assert await written(env) == [(1, "quick"), (2, "waiting")]
        assert await holders(env) == []

    run(rig, body)


def test_a_journal_page_whose_handler_waits_holds_nobody_up(rig: Rig) -> None:
    """A page wrote a session event and its next record's handler waits; another writer ends at once."""

    async def body(env: Env) -> None:
        found = await kit(env)
        vm = await found.vms.ensure_vm(ORG, WG)
        sid = await add_session(env, vm.id)
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
            entered.set()
            await release.wait()

        reader = VmJournal(found.session_env, vm, handlers={**HANDLERS, "slow": slow})
        page = [
            JournalRecord(1, AT, sid, "session.output", {"role": "assistant", "text": "hello"}),
            JournalRecord(2, AT, sid, "slow", {}),
        ]
        handling = asyncio.ensure_future(reader.handle(page))
        await entered.wait()
        assert await holders(env) == []

        async def quick() -> None:
            async with found.session_env.transaction() as conn:
                await env.sync.enqueue(conn, "audit", audit("quick"))

        await asyncio.wait_for(quick(), QUICK_S)
        release.set()
        await handling
        kinds = [kind for kind, _body in await found.outbox()]
        assert kinds == ["audit", "event"]  # the page committed after the quick writer
        assert reader.handled == 2

    run(rig, body)


def test_the_items_of_a_refused_record_are_not_written(rig: Rig) -> None:
    async def body(env: Env) -> None:
        found = await kit(env)
        vm = await found.vms.ensure_vm(ORG, WG)
        sid = await add_session(env, vm.id)

        async def refused(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
            await journal.env.outbox.enqueue(conn, "audit", audit("refused"))
            raise ValueError("refused")

        async def kept(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
            await journal.env.outbox.enqueue(conn, "audit", audit("kept"))

        reader = VmJournal(found.session_env, vm, handlers={"refused": refused, "kept": kept})
        page = [JournalRecord(1, AT, sid, "kept", {}), JournalRecord(2, AT, sid, "refused", {})]
        await reader.handle([*page, JournalRecord(3, AT, sid, "kept", {})])
        assert await written(env) == [(1, "kept"), (2, "kept")]
        assert (reader.handled, reader.skipped) == (2, 1)

    run(rig, body)


def test_concurrent_collecting_writers_number_without_gaps(rig: Rig) -> None:
    """Eight writers, every third transaction rolled back; items of one transaction stay together and in order."""
    writers, per_writer = 8, 12

    async def body(env: Env) -> None:
        found = await kit(env)
        sessions = found.session_env

        async def writer(number: int) -> None:
            rng = random.Random(number)
            for step in range(per_writer):
                with pytest.raises(LookupError) if step % 3 == 2 else nullcontext():
                    async with sessions.transaction() as conn:
                        for part in range(3):
                            await env.sync.enqueue(conn, "audit", audit(f"{number}-{step}-{part}"))
                            await asyncio.sleep(rng.random() / 500)
                        if step % 3 == 2:
                            raise LookupError

        await asyncio.gather(*(writer(number) for number in range(writers)))
        found_items = await written(env)
        expected = writers * (per_writer - per_writer // 3) * 3
        assert [seq for seq, _reason in found_items] == list(range(1, expected + 1))
        for index in range(0, expected, 3):  # each transaction's three items consecutive and in order
            labels = [reason for _seq, reason in found_items[index : index + 3]]
            assert [label.rsplit("-", 1)[1] for label in labels] == ["0", "1", "2"]
            assert len({label.rsplit("-", 1)[0] for label in labels}) == 1

    run(rig, body)


def test_an_item_of_a_waiting_scope_joins_its_queue(rig: Rig) -> None:
    """While a scope queue exists the collected items go the way of `enqueue`: an event of that scope joins it."""

    async def body(env: Env) -> None:
        found = await kit(env)
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.outbox_held (scope, scope_id, item_kind, event_id, body_ct, created_at)"
                " VALUES ('wg', %s, 'event', gen_random_uuid(), 'x'::bytea, now())",
                (WG,),
            )
        draft = outbox.event_draft(
            id="01930099-0000-7000-8000-000000000001",
            org=ORG,
            scope="wg",
            scope_id=WG,
            kind="session.output",
            ts=AT,
            body={"role": "assistant", "text": "held"},
            wg=WG,
            task=TASK,
            session=session_id(),
        )
        async with found.session_env.transaction() as conn:
            await env.sync.enqueue(conn, "event", draft)
            await env.sync.enqueue(conn, "audit", audit("numbered"))
        assert await written(env) == [(1, "numbered")]
        assert (await env.rows("SELECT count(*) FROM runner.outbox_held"))[0][0] == 2

    run(rig, body)


def test_the_lock_order_outside_and_inside_the_session_area(rig: Rig) -> None:
    """`order_lock` takes the outbox lock at once in a transaction that writes its items at once, and not in one of the
    session area (it takes it last); a failed transaction of the session area writes nothing."""

    async def body(env: Env) -> None:
        found = await kit(env)
        async with env.pool.connection() as conn, conn.transaction():
            await outbox.order_lock(conn)
            assert await holders(env) == [conn.info.backend_pid]
            assert outbox.mark(conn) == 0
            outbox.forget(conn, 0)  # nothing collected: nothing to drop
        async with found.session_env.transaction() as conn:
            await outbox.order_lock(conn)
            async with outbox.deferred(conn, env.sync.storage_key):  # already collecting: passes
                await env.sync.enqueue(conn, "audit", audit("inner"))
            assert outbox.mark(conn) == 1
            assert await holders(env) == []
        with pytest.raises(LookupError):
            await failing(found, env)
        assert await written(env) == [(1, "inner")]

    run(rig, body)

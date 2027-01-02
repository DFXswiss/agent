"""U-RUN-model (KOR-35, ADR-086 section 3): the usage deltas of a session are merged over 10 s into one outbox item
`usage`; the totals the hub counts stay the same, and the platform budget sees the pending cost."""

from __future__ import annotations

import asyncio
import io
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_runner.model import merge, uncounted, usage
from agent_runner.model.tasks import TASKS
from agent_runner.sync import outbox

from ..sessions.kit import desired, session_id
from .kit import FLASH, OPUS, Env, attach
from .test_usage import TOKENS, consume, record, run, started

START = 1_790_000_000.0


class Wall:
    def __init__(self) -> None:
        self.value = START

    def __call__(self) -> float:
        return self.value


def test_merged_adds_the_deltas_and_keeps_the_newest_fields() -> None:
    old = {"session_id": "s", "delta": {"requests": 2, "input_tokens": 5}, "last_provider": "A", "cost_basis": "x"}
    new = {"session_id": "s", "delta": {"requests": 1, "input_tokens": 2**53 - 3}, "last_provider": None}
    assert merge.merged(old, new) == {
        "session_id": "s",
        "delta": {"requests": 3, "input_tokens": 2**53 - 1},  # capped at the largest contract count
        "last_provider": None,
    }


def _part(at: str, tokens: int) -> dict[str, Any]:
    return {"at": at, "delta": {"requests": 1, "input_tokens": tokens}}


def _named(at: str, tokens: int) -> dict[str, Any]:
    return {**_part(at, tokens), "session_id": "s", "subscription_id": "r", "parts": [_part(at, tokens)]}


def test_a_merged_item_names_each_request_the_hub_judges_on_its_own() -> None:
    first, second = "2026-12-29T18:00:01.000Z", "2026-12-29T18:00:04.000Z"
    old, new = _named(first, 5), _named(second, 7)
    assert merge.mergeable(old, new)
    found = merge.merged(old, new)
    assert (found["at"], found["delta"]) == (second, {"requests": 2, "input_tokens": 12})
    assert found["parts"] == [_part(first, 5), _part(second, 7)]
    plain = {name: value for name, value in found.items() if name != "parts"}
    for state, written in (
        (None, found),  # before the first device state
        ({"subscriptions": {"usage_parts": True}}, found),
        ({"subscriptions": {}}, plain),  # a hub from before them, for example after its way back
    ):
        env = SimpleNamespace(desired=state)
        assert merge._written(env, found) == written
        assert merge._written(env, old) == {**_part(first, 5), "session_id": "s", "subscription_id": "r"}  # one request


def test_an_item_with_parts_merges_only_with_its_like_and_has_a_bound() -> None:
    at = "2026-12-29T18:00:01.000Z"
    named, plain = _named(at, 5), {**_part(at, 5), "session_id": "s", "subscription_id": "r"}
    assert not merge.mergeable(plain, named)  # a pending item from before the hub took parts
    assert not merge.mergeable(named, plain)
    full = {**named, "parts": [_part(at, 1)] * merge.MAX_PARTS}
    assert not merge.mergeable(full, named)
    assert merge.mergeable({**full, "parts": full["parts"][1:]}, named)


def _row(gap: str, changed: bool | None, lifetime: str, **counts: int) -> dict[str, Any]:
    return {"gap": gap, "subscription_changed": changed, "cache_ttl": lifetime, "requests": 1, **counts}


def test_the_cache_rows_of_merged_items_add_up_by_their_key() -> None:
    """The prompt cache measurement merges with the deltas: rows of equal gap, change and lifetime are added up
    (capped as the deltas), every other row is kept, in the order they first occurred; a side without rows adds none,
    and the measurement holds no merge back. A hub that says it does not take the rows gets none."""
    counts = {"cache_read_tokens": 10, "cache_write_tokens": 4, "cache_write_5m_tokens": 3, "cache_write_1h_tokens": 1}
    short, long = _row("lt5m", False, "5m", **counts), _row("gt60m", None, "5m", **counts)
    large = {**short, "cache_read_tokens": 2**53 - 5}
    other = _row("lt5m", True, "5m", **counts)
    plain = {"session_id": "s", "delta": {"requests": 1}}
    old, new = {**plain, "cache": [short, long]}, {**plain, "cache": [large, other]}
    found = merge.merged(old, new)
    added = {"cache_read_tokens": 2**53 - 1, "cache_write_tokens": 8, "cache_write_5m_tokens": 6}
    assert found["cache"] == [{**short, "requests": 2, **added, "cache_write_1h_tokens": 2}, long, other]
    assert (old["cache"], new["cache"]) == ([short, long], [large, other])  # the merged sides stay as they were
    assert short["requests"] == 1
    assert merge.merged(plain, new)["cache"] == [large, other]
    assert merge.merged(old, plain)["cache"] == [short, long]
    assert "cache" not in merge.merged(plain, plain)
    assert merge.mergeable(old, plain)
    assert merge.mergeable(plain, old)
    without = {name: value for name, value in found.items() if name != "cache"}
    for state, written in (
        (None, found),  # before the first device state
        ({"subscriptions": {"usage_cache": True}}, found),
        ({"subscriptions": {"usage_parts": True}}, without),  # a hub from before them, for example after its way back
    ):
        assert merge._written(SimpleNamespace(desired=state), found) == written


async def pending(env: Env) -> list[tuple[str, dict[str, Any], float]]:
    async with env.pool.connection() as conn:
        cur = await conn.execute("SELECT session_id::text, item, first_wall FROM runner.usage_pending")
        return [(str(sid), item, float(first)) for sid, item, first in await cur.fetchall()]


async def flush(found: Any, every: bool = False) -> int:
    async with found.session_env.transaction() as conn:
        return await merge.flush(conn, found.session_env, every)


def test_requests_within_10_s_become_one_item_with_the_same_totals(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "api_key")
        wall = Wall()
        found.session_env.wall = wall
        sid = session_id()
        records = [
            record(OPUS, **TOKENS),
            record(OPUS, input_tokens=40_000, output_tokens=7, status=429, context_window_tokens=0),
            record(OPUS, input_tokens=60_000, thinking_tokens=9),
        ]
        for value in records[:2]:
            found.guest.emit(sid, "usage", value)
        await consume(found, reader)
        assert await found.of_kind("usage") == []
        ((row_sid, item, first),) = await pending(env)
        assert (row_sid, item["delta"]["requests"], first) == (sid, 2, START)
        wall.value += 9.5
        found.guest.emit(sid, "usage", records[2])
        await consume(found, reader)
        assert await found.of_kind("usage") == []
        wall.value += 0.5  # the first delta is 10 s old: the next one writes the item
        found.guest.emit(sid, "usage", record(OPUS))
        await consume(found, reader)
        (written,) = await found.of_kind("usage")
        assert await pending(env) == []
        session = SimpleNamespace(id=sid, model_access="api_key")
        catalog = found.session_env.catalog
        single = [usage.usage_item(session, value, catalog, None) for value in [*records, record(OPUS)]]  # type: ignore[arg-type]
        assert written["delta"] == {
            name: sum(one["delta"][name] for one in single) for name in written["delta"]
        }  # the hub's totals are unchanged
        assert written["delta"]["requests"] == 4
        assert (written["context_used_tokens"], written["context_window_tokens"]) == (60_000, 1_000_000)
        await env.sync.pusher.drain()  # the hub checks the merged item against contracts/outbox/usage.json
        assert [i["item_kind"] for i in env.hub.items()].count("usage") == 1

    run(store_dsn, body)


def test_due_and_ended_sessions_are_flushed(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        wall = Wall()
        found.session_env.wall = wall
        sid = session_id()
        found.guest.emit(sid, "usage", record(FLASH, cost_usd=0.25))
        await consume(found, reader)
        assert await flush(found) == 0
        wall.value += 10
        assert await flush(found) == 1
        found.guest.emit(sid, "usage", record(FLASH, cost_usd=0.5))
        await consume(found, reader)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))
        assert await flush(found) == 1  # the session ended: at once
        found.guest.emit(sid, "usage", record(FLASH, cost_usd=1.0))
        await consume(found, reader)
        assert await flush(found, every=True) == 1
        assert [item["delta"]["cost_micro_usd"] for item in await found.of_kind("usage")] == [
            250_000,
            500_000,
            1_000_000,
        ]
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (sid,))
            await conn.execute(
                "INSERT INTO runner.usage_pending (session_id, item, first_wall) VALUES (%s, %s, %s)",
                (str(uuid.uuid4()), Jsonb({"session_id": "x"}), wall.value),
            )
        assert len(await pending(env)) == 1
        found.session_env.outbox = SimpleNamespace(enqueue=fake_enqueue)
        assert await flush(found) == 1  # a row of a session the store no longer knows is written too
        assert await pending(env) == []

    run(store_dsn, body)


async def fake_enqueue(conn: Any, item_kind: str, body: Any) -> int:
    assert (item_kind, body) == ("usage", {"session_id": "x"})
    return 1


def test_the_platform_budget_counts_the_pending_cost(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        found.session_env.wall = Wall()
        sid = session_id()
        found.guest.emit(sid, "usage", record(FLASH, cost_usd=0.002))
        found.guest.emit(sid, "usage", record(FLASH, cost_usd=0.001))
        await consume(found, reader)
        assert await found.of_kind("usage") == []
        async with env.pool.connection() as conn:
            assert await uncounted.uncounted_micro(conn, env.sync.storage_key, desired().org_id, 0) == 3000
        await flush(found, every=True)
        async with env.pool.connection() as conn:
            assert await uncounted.uncounted_micro(conn, env.sync.storage_key, desired().org_id, 0) == 3000

    run(store_dsn, body)


def test_the_daemon_task_flushes_every_second(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert [task.name for task in TASKS] == ["operator_subscriptions", "model_fallback", "usage_merge"]

    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        wall = Wall()
        found.session_env.wall = wall
        found.guest.emit(session_id(), "usage", record(FLASH))
        await consume(found, reader)
        await merge.tick(env.context)  # no session service yet: nothing
        attach(found)
        await merge.tick(env.context)
        assert await found.of_kind("usage") == []
        wall.value += 10
        await merge.tick(env.context)
        assert len(await found.of_kind("usage")) == 1

    run(store_dsn, body)

    calls: list[float] = []
    stopping = asyncio.Event()

    async def sleep(seconds: float) -> None:
        calls.append(seconds)
        if len(calls) == 2:
            stopping.set()

    async def failing(context: Any) -> None:
        if not calls:
            raise RuntimeError("store gone")

    monkeypatch.setattr(merge, "tick", failing)
    log = io.StringIO()
    context = SimpleNamespace(stopping=stopping, host=SimpleNamespace(sleep=sleep), log=log)
    asyncio.run(merge.run(context))
    assert calls == [merge.TICK_S, merge.TICK_S]
    assert log.getvalue() == "runner.model usage_merge_failed error=RuntimeError\n"


def test_only_deltas_of_the_same_model_and_access_merge(store_dsn: str) -> None:
    """KOR-31 bills an item under its `model` and `access_origin`: a delta of another model or access writes the
    pending item out first; `at` is the newest merged request's time."""

    async def body(env: Env) -> None:
        written: list[dict[str, Any]] = []

        async def enqueue(conn: Any, item_kind: str, item: Any) -> int:
            assert item_kind == "usage"
            written.append(dict(item))
            return len(written)

        wall = Wall()
        fake = SimpleNamespace(wall=wall, outbox=SimpleNamespace(enqueue=enqueue))
        sid = session_id()

        def delta(model: str, origin: str, at: str, cost: int) -> dict[str, Any]:
            return {
                "session_id": sid,
                "delta": {"requests": 1, "cost_micro_usd": cost},
                "model": model,
                "access_origin": origin,
                "at": at,
            }

        async def add(item: dict[str, Any]) -> None:
            async with env.pool.connection() as conn, conn.transaction():
                await merge.add(conn, fake, item)

        await add(delta(OPUS, "platform", "2026-11-24T10:00:00Z", 1))
        wall.value += 2
        await add(delta(OPUS, "platform", "2026-11-24T10:00:02Z", 2))
        wall.value += 2
        await add(delta(FLASH, "platform", "2026-11-24T10:00:04Z", 4))  # another model
        assert written == [
            {**delta(OPUS, "platform", "2026-11-24T10:00:02Z", 3), "delta": {"requests": 2, "cost_micro_usd": 3}}
        ]
        ((_, item, first),) = await pending(env)
        assert (item["model"], item["delta"]["cost_micro_usd"], first) == (FLASH, 4, START + 4)  # a new window
        wall.value += 1
        await add(delta(FLASH, "operator", "2026-11-24T10:00:05Z", 8))  # another access
        assert [one["delta"]["cost_micro_usd"] for one in written] == [3, 4]
        assert written[1]["access_origin"] == "platform"
        ((_, item, first),) = await pending(env)
        assert (item["access_origin"], first) == ("operator", START + 5)

    run(store_dsn, body)


def test_a_journal_page_and_the_flush_never_deadlock(store_dsn: str) -> None:
    """2026-12-03 (`DeadlockDetected` of the journal reader and of `usage_merge`): both run in transactions that write
    their outbox items at their end, so the outbox lock no longer orders their row locks. A journal page of a VM with
    many sessions locks their pending rows in the order of its records; the flush locked the due rows in the order of
    their first delta. Here the page holds the row of `first`; the flush runs beside it and, ordered by first delta,
    takes `second` first. Once the flush ended or waits for a lock, the page asks for `second`. With the old flush
    (`FOR UPDATE OF p`) the flush holds `second` and waits for `first` while the page waits for `second`: PostgreSQL
    ends one of them with `DeadlockDetected`, and this test fails. The flush passes over a row a page holds and writes
    it at its next tick, so both end."""

    async def body(env: Env) -> None:
        written: list[str] = []

        async def enqueue(conn: Any, item_kind: str, item: Any) -> int:
            written.append(item["session_id"])
            return len(written)

        wall = Wall()
        fake = SimpleNamespace(wall=wall, outbox=SimpleNamespace(enqueue=enqueue))
        first, second = session_id(1), session_id(2)
        async with env.pool.connection() as conn:
            for sid, at in ((first, START - 5), (second, START - 9)):  # both due, `second` older
                await conn.execute(
                    "INSERT INTO runner.usage_pending (session_id, item, first_wall) VALUES (%s, %s, %s)",
                    (sid, Jsonb({"session_id": sid, "delta": {"requests": 1}}), at),
                )
        wall.value = START + merge.WINDOW_S
        delta = {"delta": {"requests": 1}, "model": OPUS, "access_origin": "platform"}
        key = env.sync.storage_key
        backends: list[int] = []

        async def flush_now() -> int:
            async with env.pool.connection() as conn, conn.transaction(), outbox.deferred(conn, key):
                backends.append(conn.info.backend_pid)
                return await merge.flush(conn, fake)

        async def waits_for_a_lock() -> bool:
            async with env.pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = %s", (backends[0],)
                )
                row = await cur.fetchone()
            return bool(row and row[0])

        async with env.pool.connection() as page, page.transaction(), outbox.deferred(page, key):
            await merge.add(page, fake, {**delta, "session_id": first})  # the page holds `first`
            flushing = asyncio.ensure_future(flush_now())
            for _ in range(500):  # until the flush ended or waits for the page (the old query)
                await asyncio.sleep(0.01)
                if flushing.done() or (backends and await waits_for_a_lock()):
                    break
            await merge.add(page, fake, {**delta, "session_id": second})  # the page goes on
        assert await asyncio.wait_for(flushing, 10) == 1  # `second` written, `first` passed over
        # the page wrote the old row of `first` (another model) before it started a new window; the flush wrote `second`
        assert written == [first, second]
        async with env.pool.connection() as conn, conn.transaction():
            assert await merge.flush(conn, fake) == 2  # the next tick: the page let go (sessions this store lacks)
        assert written == [first, second, first, second]

    run(store_dsn, body)


def test_mergeable_needs_the_same_billing_key_and_utc_day() -> None:
    row = {"model": OPUS, "access_origin": "platform", "at": "2026-11-24T23:59:58.000Z"}
    assert merge.mergeable(row, {**row, "at": "2026-11-24T23:59:59.999Z"})
    assert not merge.mergeable(row, {**row, "at": "2026-11-25T00:00:00.000Z"})
    assert not merge.mergeable(row, {**row, "model": FLASH})
    # KOR-46: consumption is booked to the person whose instruction caused it
    assert not merge.mergeable({**row, "triggered_by": "a"}, {**row, "triggered_by": "b"})
    # ADR-103: the tokens are kept per subscription that served them
    assert not merge.mergeable({**row, "subscription_id": "a"}, {**row, "subscription_id": None})
    # ADR-103: an item whose subscription is not known never mixes with one of an access without a record
    nameless = {**row, "subscription_id": None}
    assert not merge.mergeable({**nameless, "subscription_unknown": True}, nameless)
    # a delta (or a pending row) without a valid time has no day: it merges and keeps the known time
    assert merge.mergeable(row, {"model": OPUS, "access_origin": "platform"})
    assert merge.mergeable({"model": OPUS, "access_origin": "platform"}, row)


def test_deltas_of_another_utc_day_do_not_merge(store_dsn: str) -> None:
    """Review (KOR-35): the hub prices and books an item at its `at`; a merged item never spans midnight UTC."""

    async def body(env: Env) -> None:
        written: list[dict[str, Any]] = []

        async def enqueue(conn: Any, item_kind: str, item: Any) -> int:
            written.append(dict(item))
            return len(written)

        wall = Wall()
        fake = SimpleNamespace(wall=wall, outbox=SimpleNamespace(enqueue=enqueue))
        sid = session_id()

        def delta(at: str | None, cost: int) -> dict[str, Any]:
            item: dict[str, Any] = {
                "session_id": sid,
                "delta": {"requests": 1, "cost_micro_usd": cost},
                "model": OPUS,
                "access_origin": "platform",
            }
            return item if at is None else {**item, "at": at}

        async def add(item: dict[str, Any]) -> None:
            async with env.pool.connection() as conn, conn.transaction():
                await merge.add(conn, fake, item)

        await add(delta("2026-11-24T23:59:57.000Z", 1))
        wall.value += 1
        await add(delta(None, 2))  # no time: merges, the known time stays
        wall.value += 2
        await add(delta("2026-11-25T00:00:00.500Z", 4))  # the next UTC day, 3.5 s later
        assert written == [{**delta("2026-11-24T23:59:57.000Z", 3), "delta": {"requests": 2, "cost_micro_usd": 3}}]
        ((_, item, first),) = await pending(env)
        assert (item["at"], item["delta"]["cost_micro_usd"], first) == ("2026-11-25T00:00:00.500Z", 4, START + 3)

    run(store_dsn, body)

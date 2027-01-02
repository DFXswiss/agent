"""A combined `runtime` item and a hub that goes back to one from before `ticks` (ADR-062 section 3), and a `usage` item
with `cache` and a hub that goes back to one from before that (ADR-5789 section 2).

Such a hub answers a resent item `replayed`, whether it refused it or a newer hub charged it. So it must never refuse
a combined item alone: a push that holds one names what it needs, and the older hub refuses that push as a whole,
without a receipt. Every test ends with the same sum: each measurement reached a hub that charges it exactly once,
whichever answer was lost on the way.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_runner.sync import outbox, resync
from agent_runner.sync.codes import ITEM_KINDS
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.push import NEVER, PushOutcome, SyncFatal, awake_or_not

from .conftest import Env, Harness, run, uuid
from .test_outbox import recording
from .test_push import METRICS, Scope, adopt
from .test_push_conflict import power_cut, restart, state
from .test_resync import combined_runtime, measured_usage, without
from .test_scope_queue import operation_result
from .test_start_ahead import step

LOST = "unsigned"
"""An answer that does not verify: the hub worked on the push, the runner learns nothing (`FakeHub.tamper`)."""


Ticks = list[tuple[str, str, int]]


def expected(*sent: dict[str, Any]) -> Ticks:
    """The measurements of these items in the order of time."""
    return sorted((part["from"], part["to"], part["runtime_ms"]) for body in sent for part in resync.per_tick(body))


def book(env: Env) -> Callable[[], Ticks]:
    """Watch the hub's own results, which also a lost answer had: what it returns gives the measurements charged so far.
    An item refused alone charges nothing, although the hub holds a receipt of it."""
    accepted: list[dict[str, Any]] = []
    push = env.hub.outbox

    def watched(body: Any) -> tuple[int, dict[str, Any]]:
        status, found = push(body)
        sent = {item["origin_seq"]: item for item in body["items"]}
        for result in found.get("results", ()):
            item = sent[result["origin_seq"]]
            if result["status"] == "ok" and item["item_kind"] == "runtime":
                accepted.append(item["body"])
        return status, found

    env.hub.outbox = watched  # type: ignore[method-assign]
    return lambda: expected(*accepted)


PRUNED = pytest.mark.parametrize("pruned", [False, True], ids=["at-once", "after-an-hour"])
"""Whether the runner goes on at once, or only after the hub deleted the receipts below its position."""


async def drain_losing(env: Env, nth: int | None, pruned: bool) -> None:
    """Push until nothing is left, while the `nth` answer of the hub from now on gets lost."""
    if nth is not None:
        env.hub.tamper = [""] * nth + [LOST]
        with pytest.raises(HubTransportError):
            await env.sync.pusher.drain()
    if pruned:
        env.hub.prune()
    await env.sync.pusher.drain()


@PRUNED
@pytest.mark.parametrize(
    "nth",
    [None, 0, 1, 2, 3, 4],
    ids=["none-lost", "refusal-lost", "position-lost", "first-lost", "second-lost", "rest-lost"],
)
def test_an_older_hub_charges_every_tick_once_whatever_answer_is_lost(
    harness: Harness, nth: int | None, pruned: bool
) -> None:
    """The finding of Review 2 of #4858: with the item refused alone and that answer lost, nothing was ever charged.
    The answer that gets lost: that of the push the older hub refuses, its position, that of the first tick of either
    item, or that of the others, which follow."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            env.hub.takes_ticks = False
            first, second = combined_runtime(session_id=uuid()), combined_runtime(bearer_kind="workgroup", wg_id=uuid())
            for kind, sent in (("runtime", first), ("metrics", METRICS), ("runtime", second)):
                await env.enqueue(kind, sent)
            await drain_losing(env, nth, pruned)
            assert charged() == expected(first, second)
            kinds = [item["item_kind"] for item in env.hub.items()]
            assert kinds == ["runtime", "metrics", *["runtime"] * 5]  # no other item changed its number
            assert all("ticks" not in item["body"] for item in env.hub.items())
            assert env.sync.pusher.rejected == 0
            assert "runner.sync runtime_divided hub=0 items=2\n" in env.log()

    run(body)


@PRUNED
@pytest.mark.parametrize(
    "nth",
    [None, 0, 1, 2, 3, 4],
    ids=["none-lost", "refusal-lost", "position-lost", "comparison-lost", "first-lost", "rest-lost"],
)
def test_an_item_the_newer_hub_charged_is_not_charged_again_by_the_older_one(
    harness: Harness, nth: int | None, pruned: bool
) -> None:
    """The newer hub took the first item and its answer got lost; then the hub went back. Its position says so."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            first, second = combined_runtime(session_id=uuid()), combined_runtime(session_id=uuid())
            await env.enqueue("runtime", first)
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            assert env.hub.last == 1
            env.hub.takes_ticks = False
            await env.enqueue("runtime", second)
            restart(env)  # nothing of this is kept in memory
            await drain_losing(env, nth, pruned)
            assert charged() == expected(first, second)
            assert env.hub.items()[0]["body"] == first
            assert "runner.sync runtime_divided hub=1 items=1\n" in env.log()
            assert await state(env) == (4, None)

    run(body)


def test_only_a_push_with_a_combined_item_names_what_it_needs(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            await env.enqueue("metrics", METRICS)
            await env.enqueue("runtime", resync.per_tick(combined_runtime(session_id=uuid()))[0])
            await env.sync.pusher.drain()
            await env.enqueue("runtime", combined_runtime(session_id=uuid()))
            await env.sync.pusher.drain()
            pushes = [request.body for request in env.hub.requests if request.method == "POST"]
            assert [push.get("needs") for push in pushes] == [None, ["ticks"]]

    run(body)


def test_nothing_is_divided_before_the_hub_named_its_position(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            env.hub.takes_ticks = False
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            env.hub.scripted = [(400, {"error": "request_invalid"}, {}), (200, {"state": "active"}, {})]
            with pytest.raises(HubTransportError, match="position_unconfirmed"):
                await env.sync.pusher.push_once()
            async with env.pool.connection() as conn:
                assert [item.body for item in await outbox.load_batch(conn, env.sync.storage_key, 0, 9)] == [sent]
            await env.sync.pusher.drain()
            assert charged() == expected(sent)

    run(body)


@PRUNED
@pytest.mark.parametrize("late", [1, 2, 3], ids=lambda count: f"{count}-stored")
@pytest.mark.parametrize("process", ["new", "answered-before", "restarted"])
def test_an_item_stored_behind_the_named_position_is_charged_once(
    harness: Harness, process: str, late: int, pruned: bool
) -> None:
    """Both hubs run while they change places: a push that was under way is stored by the newer one after the older one
    named its position. The first tick then meets another body under its number, or after an hour no receipt but a
    position beyond it. The runner sends no other tick of it, also in a later process and in one where no conflict may
    be taken for a lost tail, and also when a further combined item makes it divide a second time first."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            if process == "answered-before":
                await env.enqueue("metrics", METRICS)
                await env.sync.pusher.drain()
            begin = env.hub.last
            first, second, third = (combined_runtime(session_id=uuid()) for _ in range(3))
            bodies = [("runtime", first), ("metrics", METRICS), ("runtime", second)]
            for kind, sent in bodies:
                await env.enqueue(kind, sent)
            env.hub.takes_ticks = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)
            under_way = [
                {"origin_seq": seq, "item_kind": kind, "body": sent}
                for seq, (kind, sent) in enumerate(bodies[:late], start=begin + 1)
            ]
            env.hub.takes_ticks = True
            assert env.hub.outbox({"items": under_way, "needs": ["ticks"]})[0] == 200
            env.hub.takes_ticks = False
            if pruned:
                env.hub.prune()
            if process == "restarted":
                restart(env)
            await env.enqueue("runtime", third)
            await env.sync.pusher.drain()
            assert charged() == expected(first, second, third)
            log = env.log()
            assert f"runner.sync runtime_undivided origin_seq={begin + 1}\n" in log
            assert log.count("runner.sync runtime_undivided ") == (2 if late == 3 else 1)
            assert "conflict_recovered" not in log
            assert await state(env) == (env.hub.last, None)

    run(body)


@pytest.mark.parametrize("behind", [0, 2], ids=["alone", "with-others"])
@pytest.mark.parametrize("answered", [False, True], ids=["new", "answered-before"])
def test_a_division_lost_in_a_power_cut_charges_nothing_twice(harness: Harness, answered: bool, behind: int) -> None:
    """The hub has the first tick, the store lost the commit that divided the item: the combined item meets a conflict,
    which is no lost tail of other items."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            env.hub.takes_ticks = False
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            for _ in range(behind):
                await env.enqueue("metrics", METRICS)
            env.hub.tamper = ["", "", LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.drain()
            assert charged() == expected(sent)[:1]
            async with env.pool.connection() as conn:
                await outbox.undivide(conn, env.sync.storage_key, 1)  # what the store had before that commit
            restart(env)
            if answered:
                env.sync.pusher.conflict_repairable = False  # the store lost nothing since: another device pushes
                with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                    await env.sync.pusher.drain()
                assert charged() == expected(sent)[:1]
                return
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            log = env.log()
            assert log.count("runner.sync runtime_asked origin_seq=1 question=first\n") == 1
            assert "conflict_recovered" not in log
            assert await state(env) == (env.hub.last, None)

    run(body)


def test_a_combined_item_behind_a_lost_tail_is_still_repaired(harness: Harness) -> None:
    """The number of the combined item holds another item of the hub: its first tick meets the conflict as well."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            for _ in range(2):
                await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            await power_cut(env, keep=1)
            restart(env)
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert sent in [item["body"] for item in env.hub.items()]  # combined, as it was written
            assert "runner.alert outbox_conflict_recovered pushed=1 hub=2 lost=1\n" in env.log()
            assert (await state(env))[1] is None

    run(body)


def prune_at_a_conflict(env: Env) -> None:
    """The hub deletes the receipts below its position right after it answered a conflict."""
    push = env.hub.outbox

    def pruning(body: Any) -> tuple[int, dict[str, Any]]:
        status, found = push(body)
        if status == 409:
            env.hub.prune()
        return status, found

    env.hub.outbox = pruning  # type: ignore[method-assign]


async def stopped(env: Env, *, moved: bool = False) -> None:
    """The conflict of item 2 stopped the outbox for an operator, and the alert says why. Without its receipt item 2 is
    done, and everything up to the hub's position is settled; item 3 `moved` when the hub has a foreign one there."""
    assert env.log().count("runner.sync conflict_fatal reason=unproven\n") == 1
    assert env.log().count("runner.sync item_moved origin_seq=3 to=") == env.log().count("item_moved") == int(moved)
    assert "conflict_recovered" not in env.log()
    assert await state(env) == (env.hub.last, "origin_seq_conflict")
    async with env.pool.connection() as conn:
        assert await outbox.stored(conn, 2)


async def written_ago(env: Env, seconds: int) -> None:
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.outbox SET created_at = now() - make_interval(secs => %s)", (seconds,))


async def behind_two_lost(env: Env) -> dict[str, Any]:
    """The hub has the items 1 to 3, the store lost 2 and 3 and gives number 2 to a new combined item: returns it."""
    await adopt(env)
    for _ in range(3):
        await env.enqueue("metrics", METRICS)
    await env.sync.pusher.drain()
    await power_cut(env, keep=1)
    restart(env)
    sent = combined_runtime(session_id=uuid())
    await env.enqueue("runtime", sent)
    return sent


async def in_front_of_a_lost_one(env: Env) -> list[dict[str, Any]]:
    """The hub has the combined item 2 and an item 3 the store lost with the acknowledgements; the store gives number 3
    to a new combined item: returns both."""
    await adopt(env)
    kept, new = combined_runtime(session_id=uuid()), combined_runtime(session_id=uuid())
    for kind, sent in (("metrics", METRICS), ("runtime", kept), ("metrics", METRICS)):
        await env.enqueue(kind, sent)
    await env.sync.pusher.drain()
    await power_cut(env, keep=2, acked=1)
    restart(env)
    await env.enqueue("runtime", new)
    return [kept, new]


@pytest.mark.parametrize(
    "nth", [None, 1, 2, 3, 4, 5], ids=lambda nth: "none-lost" if nth is None else f"answer-{nth}-lost"
)
@pytest.mark.parametrize("behind", [0, 1], ids=["alone", "with-another"])
def test_a_receipt_deleted_while_the_runner_asks_stops_the_outbox(
    harness: Harness, behind: int, nth: int | None
) -> None:
    """The hub compared the combined item and said conflict, then deleted the receipt and answers `replayed` without
    comparing: to the first tick, or, when the conflict was that of several items, to the combined item alone. That
    proves neither that it has the item nor that it has not."""

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            await behind_two_lost(env)
            for _ in range(behind):
                await env.enqueue("metrics", METRICS)
            prune_at_a_conflict(env)
            if nth is not None:
                env.hub.tamper = [""] * nth + [LOST]
            with contextlib.suppress(HubTransportError, SyncFatal):
                await env.sync.pusher.drain()
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert charged() == []
            await stopped(env)

    run(body)


ASKING = pytest.mark.parametrize(
    ("behind", "pushes", "question"),
    [(0, 1, "first"), (0, 2, "combined"), (0, 3, "first"), (1, 2, "first"), (1, 3, "combined")],
    ids=["first", "combined", "first-again", "narrowed-first", "narrowed-combined"],
)
"""How many items wait behind the combined one, and after how many pushes the runner has the question open."""


async def until_asked(env: Env, behind: int, pushes: int, question: str) -> dict[str, Any]:
    """`behind_two_lost` with the receipt deleted at the conflict, up to the open question: returns the item."""
    sent = await behind_two_lost(env)
    for _ in range(behind):
        await env.enqueue("metrics", METRICS)
    prune_at_a_conflict(env)
    for _ in range(pushes):
        await env.sync.pusher.push_once()
    assert env.log().endswith(f"runner.sync runtime_asked origin_seq=2 question={question}\n")
    return sent


@ASKING
def test_a_later_process_goes_on_with_the_question(harness: Harness, behind: int, pushes: int, question: str) -> None:
    """The runner ended after the conflict, and the receipt is gone: the combined item would be `replayed` at once and
    stay uncharged unseen. The later process stops instead."""

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            await until_asked(env, behind, pushes, question)
            restart(env)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert charged() == []
            await stopped(env)
            async with env.pool.connection() as conn:
                await outbox.clear_fatal(conn)
            restart(env)
            await env.sync.pusher.drain()
            assert (env.sync.pusher._asked, (await state(env))[1]) == (None, None)  # settled for good

    run(body)


@ASKING
def test_a_question_to_a_restored_hub_stores_nothing(harness: Harness, behind: int, pushes: int, question: str) -> None:
    """The hub was restored to the item before, and the answer that says so got lost."""

    async def body() -> None:
        async with harness.env() as env:
            sent = await until_asked(env, behind, pushes, question)
            charged = book(env)
            env.hub.stored = {1: env.hub.stored[1]}
            env.hub.pruned.clear()
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            assert env.hub.last == 1
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert "conflict_recovered" not in env.log()
            assert (await state(env))[1] is None

    run(body)


@pytest.mark.parametrize("fresh", [False, True], ids=["nothing-new", "a-new-item"])
@pytest.mark.parametrize("more", [0, 2], ids=["at-the-last", "beyond-all"])
@pytest.mark.parametrize("kept", [False, True], ids=["lost-tail", "kept-item"])
def test_a_later_process_stops_at_a_conflict_it_did_not_see(
    harness: Harness, kept: bool, more: int, fresh: bool
) -> None:
    """The finding of Review 2 of #5263: the runner ended right after a conflict of several items, and the receipts
    are gone although the items are young, because the hub's clock was set forward for a while. Whether the store lost
    the combined item 2, or kept it and the hub charged it, every answer is the same `replayed`: it gets no other
    number, which would charge it twice in the second case."""

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            had = (await in_front_of_a_lost_one(env))[:1] if kept else []
            if not kept:
                await behind_two_lost(env)
                await env.enqueue("metrics", METRICS)
            items = [{"origin_seq": 4 + n, "item_kind": "metrics", "body": METRICS} for n in range(more)]
            if items:
                env.hub.outbox({"items": items})
            prune_at_a_conflict(env)
            await env.sync.pusher.push_once()
            assert env.log().endswith("runner.sync conflict_probe pushed=1 items=2\n")
            restart(env)
            if fresh:
                await env.enqueue("metrics", METRICS)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert charged() == expected(*had)
            await stopped(env, moved=kept and not more)  # the receipt at the hub's position is there: item 3 is foreign
            async with env.pool.connection() as conn:
                assert await outbox.get_state(conn, outbox.NARROWED) is None

    run(body)


def fail_once(monkeypatch: pytest.MonkeyPatch, name: str, committed: bool) -> None:
    """The next call of this function of the outbox fails, before its work or after its commit."""
    real, waiting = getattr(outbox, name), [name]

    async def failing(conn: Any, *args: Any, **named: Any) -> Any:
        if not waiting:
            return await real(conn, *args, **named)
        waiting.clear()
        if committed:
            await real(conn, *args, **named)
            await conn.commit()
        raise psycopg.OperationalError

    monkeypatch.setattr(outbox, name, failing)


@pytest.mark.parametrize("committed", [False, True], ids=["nothing-stored", "confirmation-lost"])
@pytest.mark.parametrize(
    ("name", "behind"),
    [("set_narrowed", 1), ("set_asked", 0), ("set_asked", 1), ("narrowed", 1), ("adopt_after_loss", 1)],
)
def test_a_failure_of_the_store_leaves_no_item_uncharged_and_none_charged_twice(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, name: str, behind: int, committed: bool
) -> None:
    """The push loop goes on in the same process. Where the hub has deleted the receipts since, the conflict is not
    forgotten: it stops the outbox."""

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            items = [await behind_two_lost(env)]
            if name == "narrowed":
                await env.enqueue("metrics", METRICS)  # as the hub has it, so nothing meets another conflict
            elif behind:
                items.append(combined_runtime(session_id=uuid()))
                await env.enqueue("runtime", items[-1])
            if name != "adopt_after_loss":
                prune_at_a_conflict(env)
            if name == "narrowed":
                await env.sync.pusher.push_once()
                restart(env)
            fail_once(monkeypatch, name, committed)
            with pytest.raises(psycopg.OperationalError):
                await env.sync.pusher.drain()
            if name == "adopt_after_loss":
                await env.sync.pusher.drain()
                assert charged() == expected(*items)
                assert (await state(env))[1] is None
                return
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert charged() == []
            await stopped(env, moved=len(items) > 1)  # item 3, which the hub compared

    run(body)


@pytest.mark.parametrize("restored", [False, True], ids=["same-hub", "restored-hub"])
@pytest.mark.parametrize("committed", [False, True], ids=["nothing-stored", "confirmation-lost"])
def test_a_failed_division_of_an_item_asked_for_charges_nothing_twice(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, committed: bool, restored: bool
) -> None:
    """The finding of Review 1 of #5263: the hub has the first tick, and the commit that divides the item is not
    confirmed. Then the hub is restored to before the item and takes the combined one from a push still under way: the
    row may be divided already, so its body is no longer the combined one the runner asked for."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            first = resync.per_tick(sent)[0]
            assert env.hub.outbox({"items": [{"origin_seq": 1, "item_kind": "runtime", "body": first}]})[0] == 200
            await env.sync.pusher.push_once()
            assert env.log().endswith("runner.sync runtime_asked origin_seq=1 question=first\n")
            fail_once(monkeypatch, "divide", committed)
            with pytest.raises(psycopg.OperationalError):
                await env.sync.pusher.push_once()
            if restored:
                env.hub.stored.clear()
                pass_time(env, RESTORE_S)
            charged = book(env)
            if restored:
                under_way = [{"origin_seq": 1, "item_kind": "runtime", "body": sent}]
                assert env.hub.outbox({"items": under_way, "needs": ["ticks"]})[0] == 200
            await env.sync.pusher.drain()
            assert charged() == expected(sent)[0 if restored else 1 :]
            assert "conflict_recovered" not in env.log()
            assert await state(env) == (env.hub.last, None)

    run(body)


@pytest.mark.parametrize("name", ["set_asked", "set_narrowed"])
def test_a_conflict_the_store_failed_to_keep_is_kept_with_the_next_push(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The finding of Review 1 of #5263: the write failed once, the same process met the conflict again, and only then
    the runner restarted and the receipts went. The later process knows of the conflict all the same."""
    key, value = (outbox.ASKED, "2 first") if name == "set_asked" else (outbox.NARROWED, "3")

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            await behind_two_lost(env)
            if name == "set_narrowed":
                await env.enqueue("metrics", METRICS)
            fail_once(monkeypatch, name, committed=False)
            with pytest.raises(psycopg.OperationalError):
                await env.sync.pusher.push_once()
            env.hub.tamper = [LOST]  # kept before the push, not by its answer
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            async with env.pool.connection() as conn:
                assert await outbox.get_state(conn, key) == value
            await env.sync.pusher.push_once()
            restart(env)
            env.hub.prune()
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert charged() == []
            await stopped(env)

    run(body)


def test_a_conflict_of_several_items_is_settled_once_the_hub_stored_something(harness: Harness) -> None:
    """Every item is too old for its receipt, so none of them says which one it was: the next conflict is another."""

    async def body() -> None:
        async with harness.env() as env:
            await behind_two_lost(env)
            await env.enqueue("metrics", METRICS)
            await written_ago(env, 4000)
            prune_at_a_conflict(env)
            await env.sync.pusher.push_once()
            await env.enqueue("metrics", METRICS)
            async with env.pool.connection() as conn:
                assert (await outbox.narrowed(conn, 2), await outbox.narrowed(conn, 3)) == (3, None)
                await env.sync.pusher.drain()
                assert await outbox.get_state(conn, outbox.NARROWED) is None
            assert "runtime_asked" not in env.log()
            assert await state(env) == (4, None)

    run(body)


RESTORE_S = 11.0
"""A hub is away longer than `push.SERIES_S` when it is restored."""


def pass_time(env: Env, seconds: float) -> None:
    """Time passes that the monotonic clock of the push loop may not show, because the host slept."""
    before = env.sync.pusher.elapsed
    env.sync.pusher.elapsed = lambda: before() + seconds


@pytest.mark.parametrize("restarted", [False, True], ids=["same-process", "restarted"])
@pytest.mark.parametrize("age", [300, 4000], ids=["hub-clock-set-forward-and-back", "offline-for-an-hour"])
def test_an_item_that_met_no_conflict_is_done_without_its_receipt(harness: Harness, age: int, restarted: bool) -> None:
    """The finding of Review 2 of #5263: only the answer got lost, and the receipt is gone, also for a young item when
    the hub's clock was wrong for a while. Nothing ever met a conflict, so `replayed` is the acknowledgement."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            await env.enqueue("metrics", METRICS)
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            await written_ago(env, age)
            env.hub.prune()
            if restarted:
                restart(env)
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert "runtime_asked" not in env.log()
            assert await state(env) == (2, None)

    run(body)


@pytest.mark.parametrize("age", [300, 4000], ids=["hub-clock-set-forward-and-back", "offline-for-an-hour"])
@pytest.mark.parametrize("foreign", [False, True], ids=["late-push", "foreign"])
@pytest.mark.parametrize("restarted", [False, True], ids=["same-process", "restarted"])
def test_an_undivided_item_whose_receipt_goes_while_it_is_asked_for_is_done(
    harness: Harness, restarted: bool, foreign: bool, age: int
) -> None:
    """The first tick met the combined item of a late push. That is no conflict of the combined item either. A foreign
    item there cannot be told from it any more: the documents name this runtime as uncharged."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            sent = combined_runtime(session_id=uuid())
            bodies = [("runtime", sent), ("metrics", METRICS)]
            for kind, one in bodies:
                await env.enqueue(kind, one)
            env.hub.takes_ticks = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)  # refused and divided
            env.hub.takes_ticks = True
            had = [bodies[1]] * 2 if foreign else bodies
            items = [{"origin_seq": n, "item_kind": kind, "body": of} for n, (kind, of) in enumerate(had, 1)]
            assert env.hub.outbox({"items": items, "needs": ["ticks"]})[0] == 200
            env.hub.takes_ticks = False
            await env.sync.pusher.push_once()
            assert env.log().endswith("runner.sync runtime_asked origin_seq=1 question=combined\n")
            pass_time(env, age)
            await written_ago(env, age)
            env.hub.prune()
            if restarted:
                restart(env)
            await env.sync.pusher.drain()
            assert charged() == ([] if foreign else expected(sent))
            assert "runner.sync runtime_taken origin_seq=1 as=unproven\n" in env.log()
            assert await state(env) == (2, None)

    run(body)


def answers_take(env: Env, seconds: float) -> None:
    """Every answer of the hub, also the one with its position, takes this long."""
    route = env.hub.route

    def slow(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
        pass_time(env, seconds)
        return route(method, target, body)

    env.hub.route = slow  # type: ignore[method-assign]


@pytest.mark.parametrize("foreign", [True, False], ids=["foreign", "the-hub-has-it"])
def test_answers_of_up_to_half_the_time_decide(harness: Harness, foreign: bool) -> None:
    """Up to half of the 10 s per answer three of them decide. When the hub has item 2, the new item 3 met the conflict
    of both, and is asked for after it."""

    async def body() -> None:
        async with harness.env() as env:
            if foreign:
                items = [await behind_two_lost(env)]
                charged = book(env)
            else:
                charged = book(env)
                items = await in_front_of_a_lost_one(env)
            answers_take(env, 4.0)
            for _ in range(7 * len(items)):
                await env.sync.pusher.push_once()
            assert charged() == expected(*items)
            # the last answer needs no further question; a hub that has the item is asked until one is `replayed`
            assert env.log().count("runner.sync runtime_asked origin_seq=2 ") in ((2,) if foreign else (2, 3))
            assert (await state(env))[1] is None
            assert "conflict_recovered" in env.log()

    run(body)


@pytest.mark.parametrize(
    ("seconds", "position", "pause", "lost"),
    [(6.0, 6.0, 0.0, False), (30.0, 30.0, 0.0, False), (9.95, 9.95, 0.1, False), (6.0, 6.0, 0.0, True), (0, 12, 0, 0)],
    ids=["6-s", "30-s", "with-pauses", "every-second-lost", "position"],
)
def test_no_number_of_slow_answers_decides(
    harness: Harness, seconds: float, position: float, pause: float, lost: bool
) -> None:
    """The finding of Review 2 of #5531: how many answers agree is no proof, since the hub may have been restored
    between any two of them that lie too far apart. The runner goes on asking and neither gives the item another number
    nor stops; once three answers and the position come in time, they decide."""

    async def body() -> None:
        async with harness.env() as env:
            sent = await behind_two_lost(env)
            charged = book(env)
            route = env.hub.route

            def slow(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
                pass_time(env, position if method == "GET" else seconds)
                return route(method, target, body)

            env.hub.route = slow  # type: ignore[method-assign]
            env.hub.tamper = ["", LOST] * 30 if lost else []
            for _ in range(60):
                pass_time(env, pause)
                with contextlib.suppress(HubTransportError):
                    await env.sync.pusher.push_once()
            assert charged() == []
            assert "conflict_recovered" not in env.log()
            assert ("position_late" in env.log()) == (seconds == 0)
            assert await state(env) == (1, None)
            env.hub.tamper.clear()
            env.hub.route = route  # type: ignore[method-assign]
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert "runner.alert outbox_conflict_recovered pushed=1 hub=3 lost=2\n" in env.log()
            assert (await state(env))[1] is None

    run(body)


@pytest.mark.parametrize("age", [0, 4000], ids=["young", "old-when-cleared"])
@pytest.mark.parametrize("second", ["stored", "after-the-stop", "hub-far-ahead"])
@pytest.mark.parametrize("restarted", [False, True], ids=["same-process", "restarted"])
def test_an_unproven_stop_names_every_item_and_loses_none_written_later(
    harness: Harness, restarted: bool, second: str, age: int
) -> None:
    """The finding of Review 1 of #5531: the hub is at 5, the store gave the numbers from 2 on to new items, and the
    receipts are gone. The range that begins at item 2 names each item stored by then. They are done and named one by
    one before the stop; what was written after it got a number behind the hub's position and is charged, also when the
    store is from an old backup and the hub is more than 500 items ahead."""
    hub = 701 if second == "hub-far-ahead" else 5

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            for _ in range(5):
                await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            for start in range(6, hub + 1, 100):
                numbers = range(start, min(start + 100, hub + 1))
                items = [{"origin_seq": n, "item_kind": "metrics", "body": METRICS} for n in numbers]
                assert env.hub.outbox({"items": items})[0] == 200
            await power_cut(env, keep=1)
            restart(env)
            charged = book(env)
            stored = ["runtime", "runtime"] if second == "stored" else ["runtime"]
            for kind in stored:
                await env.enqueue(kind, combined_runtime(session_id=uuid()))
            prune_at_a_conflict(env)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            await stopped(env)
            last = 1 + len(stored)
            named = f"runner.sync conflict_range from=2 to={last} hub={hub} items=runtime:{len(stored)}\n"
            assert named in env.log()
            await written_ago(env, age)
            later = [combined_runtime(session_id=uuid()) for _ in range(2)]
            for item in later:
                await env.enqueue("runtime", item)
            async with env.pool.connection() as conn:
                await outbox.clear_fatal(conn)
            if restarted:
                restart(env)
            await env.sync.pusher.drain()
            assert charged() == expected(*later)
            log = env.log()
            for number in range(2, 7):
                done = f"runner.sync item_unproven origin_seq={number} item_kind=runtime\n"
                assert log.count(done) == (1 if number <= last else 0)
            assert log.count("runner.sync conflict_fatal ") == 1
            assert await state(env) == (env.hub.last, None)
            async with env.pool.connection() as conn:
                assert await outbox.get_state(conn, outbox.UNPROVEN) is None

    run(body)


async def clear_and_drain(env: Env) -> Ticks:
    """Two items are written after the stop, then an operator clears the marker: returns what these two measured."""
    later = [combined_runtime(session_id=uuid()) for _ in range(2)]
    for item in later:
        await env.enqueue("runtime", item)
    async with env.pool.connection() as conn:
        await outbox.clear_fatal(conn)
    await env.sync.pusher.drain()
    assert await state(env) == (env.hub.last, None)
    return expected(*later)


@pytest.mark.parametrize("restarted", [False, True], ids=["same-process", "restarted"])
@pytest.mark.parametrize("front", ["one-tick", "metrics"])
def test_an_item_in_front_of_an_unproven_stop_is_named_as_well(harness: Harness, front: str, restarted: bool) -> None:
    """The finding of Review 1 of #5531: items 2 and 3 met one conflict and the receipts are gone. Item 2 is no
    combined one and counts as acknowledged, item 3 stops the outbox: the log names both."""

    async def body() -> None:
        async with harness.env() as env:
            await behind_two_lost(env)
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.outbox WHERE origin_seq = 2")
            one = resync.per_tick(combined_runtime(session_id=uuid()))[0]
            await env.enqueue(*(("runtime", one) if front == "one-tick" else ("metrics", METRICS)))
            await env.enqueue("runtime", combined_runtime(session_id=uuid()))
            items = [{"origin_seq": n, "item_kind": "metrics", "body": METRICS} for n in (4, 5)]
            assert env.hub.outbox({"items": items})[0] == 200
            charged = book(env)
            prune_at_a_conflict(env)
            await env.sync.pusher.push_once()
            if restarted:
                restart(env)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            log = env.log()
            kind = "runtime" if front == "one-tick" else "metrics"
            assert log.count(f"runner.sync item_unproven origin_seq=2 item_kind={kind}\n") == 1
            assert "runner.sync conflict_range from=3 to=3 hub=5 items=runtime:1\n" in log
            assert await state(env) == (5, "origin_seq_conflict")
            assert charged() == []
            later = await clear_and_drain(env)
            assert charged() == later

    run(body)


@pytest.mark.parametrize("committed", [False, True], ids=["nothing-stored", "confirmation-lost"])
@pytest.mark.parametrize("name", ["set_unproven", "step_range"])
def test_an_unproven_stop_whose_commit_fails_is_named_and_loses_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, name: str, committed: bool
) -> None:
    """The finding of Review 1 of #5531: with the confirmation lost, the same process stopped twice, and the second
    stop took in what was written after the first one. Both commits are meant: the one that opens the range and the one
    that closes it."""

    async def body() -> None:
        async with harness.env() as env:
            await behind_two_lost(env)
            items = [{"origin_seq": n, "item_kind": "metrics", "body": METRICS} for n in (4, 5)]
            assert env.hub.outbox({"items": items})[0] == 200
            charged = book(env)
            prune_at_a_conflict(env)
            fail_once(monkeypatch, name, committed)
            with pytest.raises(psycopg.OperationalError):
                await env.sync.pusher.drain()
            line = "runner.sync conflict_range from=2 to=2 hub=5 items=runtime:1\n"
            assert env.log().count(line) == 1
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert await state(env) == (5, "origin_seq_conflict")
            later = await clear_and_drain(env)
            assert charged() == later
            times = 2 if name == "set_unproven" and not committed else 1
            assert env.log().count(line) == env.log().count("runner.sync conflict_range ") == times

    run(body)


def test_an_item_written_after_a_stop_is_charged_also_in_a_process_that_was_answered(harness: Harness) -> None:
    """The finding of Review 1 of #5531: the outbox stopped at an item that was divided before, in a process whose
    pushes were answered. The item written later set the marker once more."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            await env.enqueue("runtime", combined_runtime(session_id=uuid()))
            env.hub.takes_ticks = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)  # refused and divided
            env.hub.takes_ticks = True
            items = [{"origin_seq": n, "item_kind": "metrics", "body": METRICS} for n in range(2, 6)]
            assert env.hub.outbox({"items": items})[0] == 200
            charged = book(env)
            for _ in range(2):  # the first tick meets the conflict, then the combined item
                await env.sync.pusher.push_once()
            env.hub.prune()
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            await stopped(env)
            later = await clear_and_drain(env)
            assert charged() == later
            assert env.log().count("runner.sync conflict_fatal ") == 1

    run(body)


@pytest.mark.parametrize("position", [1, 2], ids=["before-the-stopped-item", "behind-it"])
def test_an_item_written_after_a_stop_is_charged_once_when_the_hub_is_restored(harness: Harness, position: int) -> None:
    """The finding of Review 1 of #5531: the first push of that item hangs, and the hub, restored to below the item's
    number meanwhile, gets it late. It had taken the number of an item the hub lost and was charged twice."""

    async def body() -> None:
        async with harness.env() as env:
            stopped_at = await behind_two_lost(env)
            charged = book(env)
            prune_at_a_conflict(env)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            later = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", later)
            async with env.pool.connection() as conn:
                await outbox.clear_fatal(conn)
            env.hub.scripted = [(503, {"error": "unavailable"}, {})]
            with pytest.raises(HubRefusal):
                await env.sync.pusher.push_once()
            for number in [number for number in env.hub.stored if number > position]:
                del env.hub.stored[number]
            pass_time(env, RESTORE_S)
            under_way = {"items": [{"origin_seq": 4, "item_kind": "runtime", "body": later}], "needs": ["ticks"]}
            assert env.hub.outbox(under_way)[0] == 409
            await env.sync.pusher.drain()
            assert charged() == expected(*([stopped_at] if position == 1 else []), later)
            assert await state(env) == (env.hub.last, None)

    run(body)


@dataclass(frozen=True)
class Step:
    """What the store and the hub had right after a commit of the runner, and how long its log was."""

    items: str
    state: str
    stored: dict[int, bytes]
    pruned: set[int]
    logged: int


class Steps:
    """The pool of a push loop that keeps a `Step` after every commit."""

    def __init__(self, env: Env) -> None:
        self.env = env
        self.kept: list[Step] = []

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        async with self.env.pool.connection() as conn:
            yield conn
        await self.keep()

    async def keep(self) -> None:
        async with self.env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT (SELECT COALESCE(jsonb_agg(to_jsonb(o)), '[]')::text FROM runner.outbox o),"
                " (SELECT COALESCE(jsonb_agg(to_jsonb(s)), '[]')::text FROM runner.sync_state s)"
            )
            [(items, kept)] = await cur.fetchall()
        hub = self.env.hub
        step = Step(items, kept, dict(hub.stored), set(hub.pruned), len(self.env.log()))
        if not self.kept or (items, kept) != (self.kept[-1].items, self.kept[-1].state):
            self.kept.append(step)


async def put_back(env: Env, store: Step, hub: Step) -> None:
    """The store is the one of `store` again, while the hub is the one of `hub`; the runner starts anew."""
    async with env.pool.connection() as conn, conn.transaction():
        for table, rows in (("outbox", store.items), ("sync_state", store.state)):
            await conn.execute(f"DELETE FROM runner.{table}")
            await conn.execute(
                f"INSERT INTO runner.{table} SELECT * FROM jsonb_populate_recordset(NULL::runner.{table}, %s::jsonb)",
                (rows,),
            )
    env.hub.stored, env.hub.pruned = dict(hub.stored), set(hub.pruned)
    env.sync.pusher.pool = env.pool
    restart(env)


def on_day(session: str, day: int) -> dict[str, Any]:
    """Three measurements of this session at the end of a day."""
    span = {"from": f"2026-12-{day:02}T23:59:40.000Z", "to": f"2026-12-{day:02}T23:59:55.007Z"}
    return combined_runtime(session_id=session) | span


def ticks_of(*sent: dict[str, Any]) -> list[str]:
    return [json.dumps(part, sort_keys=True) for body in sent for part in resync.per_tick(body)]


def per_day(ticks: list[str]) -> Counter[tuple[str, str]]:
    """The running time of each session and UTC day."""
    sums: Counter[tuple[str, str]] = Counter()
    for tick in map(json.loads, ticks):
        sums[tick["session_id"], tick["from"][:10]] += tick["runtime_ms"]
    return sums


def runtimes(env: Env) -> list[str]:
    """The measurements the hub charged, combined or one by one."""
    return ticks_of(*(one["body"] for one in env.hub.items() if one["item_kind"] == "runtime"))


async def in_store(env: Env) -> dict[str, int]:
    """The measurements in the store, with the numbers of their items."""
    async with env.pool.connection() as conn:
        items = await outbox.load_batch(conn, env.sync.storage_key, 0, 999)
    runtime = [one for one in items if one.item_kind == "runtime"]
    return {tick: one.origin_seq for one in runtime for tick in ticks_of(one.sealed or one.body)}


async def uncharged(env: Env) -> dict[str, int]:
    """Those of the store the hub never charged."""
    return {tick: number for tick, number in (await in_store(env)).items() if tick not in runtimes(env)}


def named(log: str) -> set[int]:
    """The numbers of the items the log names as not proven, or as taken with their first measurement only."""
    numbers = {int(number) for number in re.findall(r"(?:item_unproven|runtime_undivided) origin_seq=(\d+)\b", log)}
    numbers |= {int(number) for number in re.findall(r"runtime_taken origin_seq=(\d+) as=first\b", log)}
    for first, last in re.findall(r"conflict_range from=(\d+) to=(\d+) ", log):
        numbers |= set(range(int(first), int(last) + 1))
    return numbers


async def until_done(env: Env) -> None:
    """Push until nothing is left; an operator clears every stop, and the daemon starts again."""
    for _ in range(9):
        try:
            await env.sync.pusher.drain()
        except SyncFatal:
            async with env.pool.connection() as conn:
                await outbox.clear_fatal(conn)
            restart(env)
        else:
            return
    raise AssertionError("the outbox never goes on")


def prune_once(env: Env, kept: set[int]) -> None:
    """The hub deletes the receipts below its position, but for the `kept` ones, when it first answers a conflict."""
    push = env.hub.outbox

    def pruning(body: Any) -> tuple[int, dict[str, Any]]:
        status, found = push(body)
        if status == 409 and not env.hub.pruned:
            env.hub.prune()
            env.hub.pruned -= kept
        return status, found

    env.hub.outbox = pruning  # type: ignore[method-assign]


def restore(env: Env, position: int) -> None:
    """The hub is restored to this position, where it still has the receipt."""
    env.hub.stored = {number: one for number, one in env.hub.stored.items() if number <= position}
    env.hub.pruned = {number for number in env.hub.pruned if number < position}


async def life_of_a_range(
    env: Env, hub: int, foreign: bool, restored: int | None, older: bool
) -> tuple[list[Step], set[str], list[dict[str, Any]]]:
    """The hub is at `hub`, and the store gave number 2 and 3 to new items. Both met a conflict, and the receipt of
    item 2 is gone; that of item 3 is there when it is to be proven `foreign`. One more item is written while the range
    is open and one after the stop, of the same session on other days; in between the hub may be `restored`, and give
    way to an `older` one that takes only one measurement per item. The hub stores one item per push. Returns every
    step, which measurements it never charges, and the items written."""
    session = uuid()
    sent = [await behind_two_lost(env), *(on_day(session, day) for day in (2, 3, 4))]
    for start in range(4, hub + 1, 100):
        numbers = range(start, min(start + 100, hub + 1))
        items = [{"origin_seq": n, "item_kind": "metrics", "body": METRICS} for n in numbers]
        assert env.hub.outbox({"items": items})[0] == 200
    await env.enqueue("runtime", sent[1])
    steps = Steps(env)
    env.sync.pusher.pool = steps
    env.hub.stores = 1
    push = env.hub.outbox
    prune_once(env, {3} if foreign else set())
    await steps.keep()
    written = ended = False
    while not ended:
        try:
            await env.sync.pusher.push_once()
        except SyncFatal:
            ended = True
        if not written and outbox.UNPROVEN in steps.kept[-1].state:
            written = True
            await env.enqueue("runtime", sent[2])
            await steps.keep()
            env.hub.takes_ticks = not older
            if restored is not None:
                restore(env, restored)
    assert written
    env.hub.outbox = push  # type: ignore[method-assign]
    await env.enqueue("runtime", sent[3])
    await steps.keep()
    async with env.pool.connection() as conn:
        await outbox.clear_fatal(conn)
    await steps.keep()
    restart(env)
    await env.sync.pusher.drain()
    assert await state(env) == (env.hub.last, None)
    left = await uncharged(env)
    assert len(left) == 3 * (0 if restored == 1 else 1 if foreign else 2)
    return steps.kept, set(left), sent


@pytest.mark.parametrize("receipts", ["as-they-were", "range-deleted", "all-deleted"])
@pytest.mark.parametrize("written", [False, True], ids=["nothing-new", "written-since"])
@pytest.mark.parametrize(
    ("hub", "foreign", "restored", "older"),
    [
        *((hub, True, None, False) for hub in (3, 5, 501)),
        (5, False, None, False),
        *((5, True, at, False) for at in (4, 3, 2, 1)),
        *((5, True, at, True) for at in (None, 4, 2)),
    ],
    ids=[
        *("at-3", "foreign", "far", "unproven"),
        *("restored-to-4", "restored-to-3", "restored-to-2", "restored-to-1"),
        *("older-hub", "older-hub-restored-to-4", "older-hub-restored-to-2"),
    ],
)
def test_every_state_of_a_range_charges_no_item_twice(
    harness: Harness, *, hub: int, foreign: bool, restored: int | None, older: bool, written: bool, receipts: str
) -> None:
    """The table of 05-runner.md section 2.3: after every commit from the conflict to the last acknowledgement the
    runner ends, and the store has that commit or only an earlier one, while the hub goes on with all it got. No
    measurement is ever charged twice, the log names the item of each one that is not charged while the hub has its
    receipts, and both together are the running time of each session and day."""

    async def body() -> None:
        async with harness.env() as env:
            steps, never, sent = await life_of_a_range(env, hub, foreign, restored, older)
            is_open = [outbox.UNPROVEN in step.state for step in steps]
            found = is_open.index(True)
            closed = is_open.index(False, found)
            # the items behind the range went one by one: two, and the foreign one
            assert restored or older or len({len(step.stored) for step in steps}) == (4 if foreign else 3)
            for at, store in enumerate(steps):
                for later, had in enumerate(steps[at:], start=at):
                    if later > at and had.stored == steps[later - 1].stored:
                        continue
                    if at < found and had.stored != store.stored:
                        break  # a repair lost before the range was found: the document names it
                    await put_back(env, store, had)
                    if receipts == "range-deleted":
                        env.hub.pruned = {n for n in env.hub.stored if n <= hub and n < env.hub.last}
                    elif receipts == "all-deleted":
                        env.hub.prune()
                    before, new = len(env.log()), on_day(uuid(), 5)
                    if written:
                        await env.enqueue("runtime", new)
                    # an older hub may have a part of an item the power cut took from the store with all that was left
                    known = per_day([*(await in_store(env)), *([] if older else runtimes(env))])
                    await until_done(env)
                    case = f"store {at}, hub {later} of {len(steps)}, found {found}, closed {closed}"
                    charged = runtimes(env)
                    assert len(charged) == len(set(charged)), case
                    async with env.pool.connection() as conn:
                        assert await outbox.unproven(conn) == 0, case
                    if at < found:
                        continue
                    left = await uncharged(env)
                    sums, whole = per_day([*charged, *left]), per_day(ticks_of(*sent, new))
                    assert {key: sums[key] for key in known} == {key: whole[key] for key in known}, case
                    if receipts == "all-deleted":  # an hour passed: a number the hub gave to another item says nothing
                        for tick in ticks_of(new):
                            left.pop(tick, None)
                        if older and later > at:  # nor of an item it has the start of, whose division the store lost
                            begun = {number for tick, number in (await in_store(env)).items() if tick in charged}
                            divided = {row["origin_seq"] for row in json.loads(store.items) if row["sealed"]}
                            left = {tick: n for tick, n in left.items() if n not in begun - divided}
                    log = env.log()[: had.logged] + env.log()[before:]
                    assert set(left.values()) <= named(log), case
                    proven = at == later or (at >= closed and not older)  # else which ticks followed may be lost
                    if not restored and receipts == "as-they-were" and proven:
                        assert set(left) <= never, case

    run(body)


@pytest.mark.parametrize("code", ["outbox_corrupt", "origin_seq_conflict"], ids=["corrupt-tail", "not-contiguous"])
def test_a_lost_tail_that_cannot_be_repaired_stops_and_charges_nothing(harness: Harness, code: str) -> None:
    """The hub has foreign items 2 and 3. Item 3 of the store does not open once the conflict was narrowed to item 2,
    or the store has no item 2: the outbox stops, and no item gets another number."""

    async def body() -> None:
        async with harness.env() as env:
            await behind_two_lost(env)
            await env.enqueue("runtime", combined_runtime(session_id=uuid()))
            charged, corrupt = book(env), code == "outbox_corrupt"
            if corrupt:
                await env.sync.pusher.push_once()
                assert "runner.sync conflict_probe pushed=1 items=2\n" in env.log()
            async with env.pool.connection() as conn:
                await conn.execute(
                    "UPDATE runner.outbox SET body_ct = (SELECT body_ct FROM runner.outbox WHERE origin_seq = 2)"
                    " WHERE origin_seq = 3"
                    if corrupt
                    else "DELETE FROM runner.outbox WHERE origin_seq = 2"
                )
            with pytest.raises(SyncFatal, match=code):
                await env.sync.pusher.drain()
            assert await state(env) == (1, code)
            assert ("conflict_fatal reason=not_contiguous\n" in env.log()) is not corrupt
            async with env.pool.connection() as conn:
                assert await outbox.kinds(conn, 2, 9) == [("runtime", 2 if corrupt else 1, 3)]
            assert charged() == []

    run(body)


@pytest.mark.parametrize(
    "lost", ["the-wait", "the-sealed-bytes", "the-sealed-bytes-and-the-key", "the-sealed-bytes-and-the-receipt"]
)
def test_an_event_that_lost_its_seal_may_have_the_running_time_behind_it_charged_twice(
    harness: Harness, lost: str
) -> None:
    """Two cases 05-runner.md section 2.3 names. An event without its key left its number to the running time behind it,
    and a power cut takes that commit once the hub has the latter; or the store lost the sealed bytes of an event the
    hub has. Either way the event, or the item that took its number, meets a conflict like a lost tail. Without the
    receipt there is no conflict, and the running time is charged once."""

    async def body() -> None:
        async with harness.env() as env:
            scope, waits = Scope(), lost == "the-wait"
            if not waits:
                await scope.install(env)
            await adopt(env)
            charged, sent = book(env), combined_runtime(session_id=uuid())
            await env.enqueue("event", scope.draft())
            await env.enqueue("runtime", sent)
            steps = Steps(env)
            await steps.keep()
            await env.sync.pusher.drain()
            await steps.keep()
            assert charged() == expected(sent)
            assert env.hub.last == (1 if waits else 2)
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.outbox_held")
                if lost == "the-sealed-bytes-and-the-key":
                    await conn.execute("DELETE FROM runner.scope_key")
            if waits:
                await scope.install(env)
            await put_back(env, steps.kept[0], steps.kept[-1])
            pruned = lost == "the-sealed-bytes-and-the-receipt"
            if pruned:
                env.hub.prune()
            await env.sync.pusher.drain()
            assert charged() == expected(*[sent] * (1 if pruned else 2))
            assert ("runner.alert outbox_conflict_recovered pushed=0 " in env.log()) is not pruned

    run(body)


def test_an_event_of_an_open_range_that_lost_its_sealed_bytes_moves_alone(harness: Harness) -> None:
    """The same loss with a range open: the event gets a number behind the range, and the running time around it, which
    the hub has, keeps its numbers and is charged once."""

    async def body() -> None:
        async with harness.env() as env:
            scope = Scope()
            await scope.install(env)
            await adopt(env)
            charged = book(env)
            sent = [combined_runtime(session_id=uuid()) for _ in range(2)]
            await env.enqueue("runtime", sent[0])
            await env.enqueue("event", scope.draft())
            await env.enqueue("runtime", sent[1])
            steps = Steps(env)
            await steps.keep()
            await env.sync.pusher.drain()
            await steps.keep()
            await put_back(env, steps.kept[0], steps.kept[-1])
            async with env.pool.connection() as conn:
                await outbox.set_unproven(conn, 3)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert env.log().count("runner.sync item_moved ") == 1
            assert "runner.sync item_moved origin_seq=2 to=4" in env.log()
            async with env.pool.connection() as conn:
                await outbox.clear_fatal(conn)
            await env.sync.pusher.drain()
            assert charged() == expected(*sent)

    run(body)


@pytest.mark.parametrize("new", [False, True], ids=["the-event", "a-later-item"])
def test_an_item_gets_lost_when_the_hub_gave_its_number_to_another_one(harness: Harness, new: bool) -> None:
    """Two cases 05-runner.md section 2.3 names, once the receipts are gone: an event whose wait the store lost goes
    under the number the hub gave to the item behind it; or two events lost their sealed bytes and the key, the running
    time takes their numbers, and an item written later gets one the hub has given already."""

    async def body() -> None:
        async with harness.env() as env:
            scope = Scope()
            if new:
                await scope.install(env)
            await adopt(env)
            charged = book(env)
            sent = [combined_runtime(session_id=uuid()) for _ in range(2)] if new else []
            for _ in range(2 if new else 1):
                await env.enqueue("event", scope.draft())
            for kind, item in [("runtime", one) for one in sent] or [("metrics", METRICS)] * 2:
                await env.enqueue(kind, item)
            steps = Steps(env)
            await steps.keep()
            await env.sync.pusher.drain()
            await steps.keep()
            assert env.hub.last == (4 if new else 2)
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.outbox_held")
                if new:
                    await conn.execute("DELETE FROM runner.scope_key")
            await put_back(env, steps.kept[0], steps.kept[-1])
            env.hub.prune()
            if new:
                await env.enqueue("runtime", combined_runtime(session_id=uuid()))
            else:
                await scope.install(env)
            before = len(env.log())
            await env.sync.pusher.drain()
            assert charged() == expected(*sent)
            assert [one["item_kind"] for one in env.hub.items()].count("event") == (2 if new else 0)
            assert not re.search("item_unproven|runtime_|conflict", env.log()[before:])

    run(body)


@pytest.mark.parametrize("key", [True, False], ids=["with-the-key", "without-the-key"])
def test_of_the_running_time_behind_a_range_and_a_waiting_event_the_last_is_charged_twice(
    harness: Harness, key: bool
) -> None:
    """The case 05-runner.md section 2.3 names: behind the range an event without its key left its number to two items
    of running time, and a power cut takes that commit and the close once the hub has both. The hub's position covers
    the former number of the first one, not that of the second. Still without the key, the event leaves its number again
    before the range is closed, and nothing is charged twice."""

    async def body() -> None:
        async with harness.env() as env:
            scope, sent = Scope(), [combined_runtime(session_id=uuid()) for _ in range(2)]
            await behind_two_lost(env)
            charged = book(env)
            prune_at_a_conflict(env)
            while "conflict_range" not in env.log():
                await env.sync.pusher.push_once()
            assert await env.enqueue("event", scope.draft()) == 4
            assert [await env.enqueue("runtime", item) for item in sent] == [5, 6]
            steps = Steps(env)
            await steps.keep()
            for lost, again in ((False, []), (True, sent[1:] if key else [])):
                with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                    await env.sync.pusher.drain()
                async with env.pool.connection() as conn:
                    await outbox.clear_fatal(conn)
                await env.sync.pusher.drain()
                assert charged() == expected(*sent, *again)
                assert env.hub.last == 5 + len(again)
                if not lost:
                    await steps.keep()
                    async with env.pool.connection() as conn:
                        await conn.execute("DELETE FROM runner.outbox_held")
                    if key:
                        await scope.install(env)
                    await put_back(env, steps.kept[0], steps.kept[-1])
            assert "conflict_recovered" not in env.log()

    run(body)


def test_a_range_closed_by_a_conflict_before_the_event_waits_again_charges_the_last_twice(harness: Harness) -> None:
    """The same loss without the key: the foreign item 3 meets its conflict again before the runner comes to the two
    events, and the hub is beyond the range, which closes with the running time under its former numbers."""

    async def body() -> None:
        async with harness.env() as env:
            scope, sent = Scope(), [combined_runtime(session_id=uuid()) for _ in range(3)]
            await behind_two_lost(env)
            await env.enqueue("runtime", sent[0])
            charged = book(env)
            prune_once(env, {3})
            while "conflict_range" not in env.log():
                await env.sync.pusher.push_once()
            for kind, item in (("event", scope.draft()), ("event", scope.draft()), *(("runtime", r) for r in sent[1:])):
                await env.enqueue(kind, item)
            steps = Steps(env)
            await steps.keep()
            for again in ([], sent[2:]):
                with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                    await env.sync.pusher.drain()
                async with env.pool.connection() as conn:
                    await outbox.clear_fatal(conn)
                await env.sync.pusher.drain()
                assert charged() == expected(*sent, *again)
                assert env.hub.last == (7 if again else 6)
                if not again:
                    await steps.keep()
                    async with env.pool.connection() as conn:
                        await conn.execute("DELETE FROM runner.outbox_held")
                    await put_back(env, steps.kept[0], steps.kept[-1])

    run(body)


@pytest.mark.parametrize("updated", [False, True], ids=["older-runner", "updated-again"])
def test_an_item_an_older_runner_numbers_inside_an_open_range_stays_uncharged(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, updated: bool
) -> None:
    """The way back runner-installation.md section 5 warns of: the release before the open range gives a new item a
    number the hub has, and without its receipt the answer is `replayed`. That release says nothing of it; updated
    again before the item was sent, the runner names it."""

    async def body() -> None:
        async with harness.env() as env:
            await behind_two_lost(env)
            items = [{"origin_seq": n, "item_kind": "metrics", "body": METRICS} for n in (4, 5)]
            assert env.hub.outbox({"items": items})[0] == 200
            charged = book(env)
            prune_at_a_conflict(env)
            while "runner.sync runtime_taken origin_seq=2 " not in env.log():
                await env.sync.pusher.push_once()
            async with env.pool.connection() as conn:
                assert await outbox.unproven(conn) == 5
                if not updated:  # that release does not know the key
                    await outbox.delete_state(conn, outbox.UNPROVEN)
            with monkeypatch.context() as patch:
                patch.setattr(outbox, "FLOOR", [outbox.PUSHED])
                assert await env.enqueue("runtime", resync.per_tick(combined_runtime(session_id=uuid()))[0]) == 3
            restart(env)
            if updated:
                with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                    await env.sync.pusher.drain()
            else:
                await env.sync.pusher.drain()
            assert charged() == []
            assert ("runner.sync item_unproven origin_seq=3 item_kind=runtime\n" in env.log()) is updated

    run(body)


async def numbers(env: Env, conn: Any) -> list[int]:
    return [item.origin_seq for item in await outbox.load_batch(conn, env.sync.storage_key, 0, 99)]


def test_an_item_behind_an_open_range_stays_behind_it_when_others_leave(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            await env.enqueue("event", recording())
            await env.enqueue("metrics", METRICS)
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 4)
            for _ in range(2):
                await env.enqueue("metrics", METRICS)
            async with env.pool.connection() as conn, conn.transaction():
                assert await numbers(env, conn) == [1, 2, 5, 6]
                await outbox.hold(conn, env.sync.storage_key, 1)
                assert await numbers(env, conn) == [2, 5, 6]  # the hub may have item 2 under its number
                assert (await outbox.range_done(conn, 0), await outbox.range_done(conn, 2)) == (False, True)
                assert await outbox.skip_hole(conn, 0) == await outbox.pushed_origin_seq(conn) == 1
                await outbox.acknowledge(conn, 2)
                assert await outbox.step_range(conn, env.sync.storage_key, 4) == (True, 0)
                assert await outbox.unproven(conn) == 0
                assert await numbers(env, conn) == [2, 5, 6]
            assert await state(env) == (4, "origin_seq_conflict")

    run(body)


def test_a_foreign_item_moves_behind_the_range_and_a_restored_hub_gets_every_number(harness: Harness) -> None:
    """The finding of Review 2 of #5531: moved to a number the hub reaches only within the range, an item was charged
    there and, once the store lost the commit, moved and charged again. The order of the moved items stays."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            sent = [combined_runtime(session_id=uuid()) for _ in range(4)]
            for item in sent[:2]:
                await env.enqueue("runtime", item)
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 4)
            for item in sent[2:]:
                await env.enqueue("runtime", item)
            key = env.sync.storage_key
            async with env.pool.connection() as conn, conn.transaction():
                assert await outbox.step_range(conn, key, 3, foreign=True) == (False, 5)
                assert await numbers(env, conn) == [2, 5, 6, 7]
                assert await outbox.step_range(conn, key, 3, foreign=True) == (False, 6)
                items = await outbox.load_batch(conn, key, 0, 99)
                assert [(item.origin_seq, item.body) for item in items] == list(enumerate(sent, start=5))
                assert await outbox.pushed_origin_seq(conn) == 2
                assert await outbox.step_range(conn, key, 1) == (False, 3)
                items = await outbox.load_batch(conn, key, 0, 99)
                assert [item.origin_seq for item in items] == list(range(2, 9))
                assert {json.dumps(item.body) for item in items[:3]} == {json.dumps(items[0].body)}
                assert [item.body for item in items[3:]] == sent
                assert await outbox.step_range(conn, key, 0) == (False, 1)
                assert await outbox.step_range(conn, key, 0) == (False, 0)
                assert (await outbox.pushed_origin_seq(conn), await outbox.unproven(conn)) == (0, 4)

    run(body)


def test_a_range_stays_as_it_is_when_an_item_behind_it_does_not_open(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await behind_two_lost(env)
            await env.enqueue("runtime", combined_runtime(session_id=uuid()))
            charged = book(env)
            prune_once(env, {3})
            while "conflict_range" not in env.log():
                await env.sync.pusher.push_once()
            await env.enqueue("runtime", combined_runtime(session_id=uuid()))
            async with env.pool.connection() as conn:
                await conn.execute(
                    "UPDATE runner.outbox SET body_ct = (SELECT body_ct FROM runner.outbox WHERE origin_seq = 3)"
                    " WHERE origin_seq = 4"
                )
            with pytest.raises(SyncFatal, match="outbox_corrupt"):
                await env.sync.pusher.drain()
            assert await state(env) == (2, "outbox_corrupt")
            async with env.pool.connection() as conn:
                assert await outbox.unproven(conn) == 3
                assert await outbox.kinds(conn, 2, 9) == [("runtime", 3, 4)]
            assert charged() == []

    run(body)


@pytest.mark.parametrize("older", [False, True], ids=["same-hub", "older-hub"])
def test_an_item_of_the_range_the_hub_has_keeps_its_number(harness: Harness, older: bool) -> None:
    """Item 2 lost its receipt, the hub has a foreign item 3, and it has item 4, whose acknowledgement the store lost:
    only item 3 gets another number. An older hub gets it and the later ones tick by tick, each once."""

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            await behind_two_lost(env)
            foreign, had = combined_runtime(session_id=uuid()), combined_runtime(session_id=uuid())
            for item in (foreign, had):
                await env.enqueue("runtime", item)
            under_way = {"items": [{"origin_seq": 4, "item_kind": "runtime", "body": had}], "needs": ["ticks"]}
            assert env.hub.outbox(under_way)[0] == 200
            env.hub.takes_ticks = not older
            prune_once(env, {3})
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            await stopped(env, moved=True)
            assert "runner.sync item_moved origin_seq=3 to=5\n" in env.log()
            later = await clear_and_drain(env)
            assert charged() == sorted(expected(foreign, had) + later)

    run(body)


@pytest.mark.parametrize("hub", [2, 3, 9])
def test_a_repaired_conflict_closes_the_hole_of_a_range(harness: Harness, hub: int) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            sent = [combined_runtime(session_id=uuid()) for _ in range(4)]
            for item in sent[:2]:
                await env.enqueue("runtime", item)
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 5)
            for item in sent[2:]:
                await env.enqueue("runtime", item)
            async with env.pool.connection() as conn, conn.transaction():
                assert await numbers(env, conn) == [1, 2, 6, 7]
                assert await outbox.adopt_after_loss(conn, env.sync.storage_key, hub) == hub
                items = await outbox.load_batch(conn, env.sync.storage_key, 0, 99)
                assert [item.origin_seq for item in items] == list(range(hub + 1, hub + 6))  # with the alert
                assert [item.body for item in items[:4]] == sent

    run(body)


def test_a_missing_position_never_stops_the_outbox(harness: Harness) -> None:
    """Every push agrees on a foreign item and only the request for the hub's position fails: once the position comes,
    the conflict is repaired."""

    async def body() -> None:
        async with harness.env() as env:
            sent = await behind_two_lost(env)
            charged = book(env)
            route, down = env.hub.route, [True]

            def failing(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
                if method == "GET" and down:
                    return 200, {"state": "pending"}  # no position in it: `conflict_unconfirmed`
                return route(method, target, body)

            env.hub.route = failing  # type: ignore[method-assign]
            for _ in range(150):
                with contextlib.suppress(HubTransportError):
                    await env.sync.pusher.push_once()
            assert env.log().count("runner.sync conflict_unconfirmed\n") > 5
            assert charged() == []
            down.clear()
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert (await state(env))[1] is None

    run(body)


@pytest.mark.parametrize("late", [True, False], ids=["late-push", "no-late-push"])
def test_a_hub_restored_while_it_is_asked_for_its_position_charges_the_item_once(harness: Harness, late: bool) -> None:
    """Three conflicts said that the hub has a foreign item. Its position comes late: the hub was restored since to the
    item before, and took the item itself from a push that was still under way, or has nothing there."""

    async def body() -> None:
        async with harness.env() as env:
            sent = await behind_two_lost(env)
            charged = book(env)
            route, restored = env.hub.route, list[int]()

            def restoring(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
                if method != "GET" or restored:
                    return route(method, target, body)
                restored.append(env.hub.last)
                before = route(method, target, body)
                env.hub.stored = {1: env.hub.stored[1]}
                pass_time(env, RESTORE_S)
                if not late:
                    return route(method, target, body)
                under_way = [{"origin_seq": 2, "item_kind": "runtime", "body": sent}]
                assert env.hub.outbox({"items": under_way, "needs": ["ticks"]})[0] == 200
                return before

            env.hub.route = restoring  # type: ignore[method-assign]
            await env.sync.pusher.drain()
            assert restored == [3]
            assert charged() == expected(sent)
            assert "runner.sync position_late origin_seq=2\n" in env.log()
            assert "conflict_recovered" not in env.log()
            assert await state(env) == (2, None)

    run(body)


@pytest.mark.parametrize("ranged", [True, False], ids=["open-range", "no-range"])
def test_a_single_tick_in_conflict_is_charged_once_when_the_hub_is_restored_before_its_position(
    harness: Harness, ranged: bool
) -> None:
    """The finding of Review 2 of #5531: one conflict says that the hub has a foreign item 3. While it is asked for its
    position it is restored to 2, and a push still under way brings item 3. The position, 3 again, comes late: the item
    keeps its number, also with a range open that ends there, and after the stop it is not charged again."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            for _ in range(3):
                await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            await power_cut(env, keep=2)
            restart(env)
            sent = resync.per_tick(combined_runtime(session_id=uuid()))[0]
            await env.enqueue("runtime", sent)
            if ranged:
                async with env.pool.connection() as conn, conn.transaction():
                    await outbox.set_unproven(conn, 3)
            charged = book(env)
            route, restored = env.hub.route, list[int]()

            def restoring(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
                if method == "GET" and not restored:
                    restored.append(env.hub.last)
                    env.hub.stored = {seq: env.hub.stored[seq] for seq in (1, 2)}
                    pass_time(env, RESTORE_S)
                    under_way = [{"origin_seq": 3, "item_kind": "runtime", "body": sent}]
                    assert env.hub.outbox({"items": under_way})[0] == 200
                return route(method, target, body)

            env.hub.route = restoring  # type: ignore[method-assign]
            if ranged:
                with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                    await env.sync.pusher.drain()
                later = await clear_and_drain(env)
            else:
                await env.sync.pusher.drain()
                later = []
            assert restored == [3]
            assert charged() == sorted(expected(sent) + later)
            assert env.log().count("runner.sync position_late origin_seq=3\n") == 1
            assert "item_moved" not in env.log()
            assert "conflict_recovered" not in env.log()

    run(body)


def test_a_foreign_item_takes_along_every_later_one_the_hub_does_not_add_up(harness: Harness) -> None:
    """One item of each kind, and a hub that has none but the first number: those the hub adds up stay, the others
    follow in their order, in front of what was written behind the range. A foreign one of those that stay moves alone,
    to its place among them."""
    alert = {"alert": "outbox_items_lost", "value": 2}
    written = {"action": "runner.alert", "result": "failed", "target_kind": "outbox", "target_id": "x", "detail": alert}

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            kinds = ["metrics", *sorted(set(ITEM_KINDS) - {"metrics"})]
            for kind in kinds:
                await env.enqueue(kind, {"event": recording(), "audit": written}.get(kind, {"at": kind}))
            end, key = len(kinds), env.sync.storage_key
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, end)
            await env.enqueue("quota", {"at": "later"})

            async def stored(conn: Any) -> list[tuple[int, str]]:
                return [(item.origin_seq, item.item_kind) for item in await outbox.load_batch(conn, key, 0, 99)]

            stay = [(seq, kind) for seq, kind in enumerate(kinds, start=1) if kind in ("run_usage", "runtime", "usage")]
            move = [kind for kind in kinds if kind not in ("run_usage", "runtime", "usage")]
            async with env.pool.connection() as conn, conn.transaction():
                assert await outbox.step_range(conn, key, 1, foreign=True) == (False, end + 1)
                assert await stored(conn) == stay + list(enumerate([*move, "quota"], start=end + 1))
                number, kind = stay[0]
                await outbox.acknowledge(conn, number - 1)
                assert await outbox.step_range(conn, key, number, foreign=True) == (False, end + number)
                behind = [*move[: number - 1], kind, *move[number - 1 :], "quota"]
                assert await stored(conn) == stay[1:] + list(enumerate(behind, start=end + 1))

    run(body)


async def nine_numbers(env: Env, bodies: list[tuple[str, dict[str, Any]]]) -> None:
    """The items of an open range that ends with the last of them."""
    await adopt(env)
    for kind, item in bodies:
        await env.enqueue(kind, item)
    async with env.pool.connection() as conn, conn.transaction():
        await outbox.set_unproven(conn, len(bodies))


def test_a_usage_item_goes_before_an_older_one_of_its_session_that_moved(harness: Harness) -> None:
    """The decision 05-runner.md section 2.3 names: the newer item keeps its number, so nothing is charged twice, and
    the hub gets the older one last, whose context fill it then shows until the session's next item."""

    async def body() -> None:
        async with harness.env() as env:
            session = uuid()
            await nine_numbers(env, [("usage", {"session_id": session, "at": at}) for at in ("older", "newer")])
            key = env.sync.storage_key
            async with env.pool.connection() as conn, conn.transaction():
                assert await outbox.step_range(conn, key, 1, foreign=True) == (False, 3)
                found = await outbox.load_batch(conn, key, 0, 99)
                assert [(item.origin_seq, item.body["at"]) for item in found] == [(2, "newer"), (3, "older")]

    run(body)


def test_only_what_the_hub_does_not_have_moves_along_also_after_a_restore(harness: Harness) -> None:
    """The findings of Review 2 of #5531: an item the hub had was sent again under another number, and was counted or
    written down twice. Restored, the hub gets every item behind the foreign one after it, in the order of the range."""

    async def body() -> None:
        async with harness.env() as env:
            await nine_numbers(env, [("quota", {"at": str(number)}) for number in range(1, 10)])
            key = env.sync.storage_key

            async def reports(conn: Any) -> list[tuple[int, str]]:
                found = await outbox.load_batch(conn, key, 0, 99)
                return [(item.origin_seq, item.body["at"]) for item in found if item.item_kind == "quota"]

            async with env.pool.connection() as conn, conn.transaction():
                await outbox.acknowledge(conn, 3)
                assert await outbox.step_range(conn, key, 6, foreign=True) == (False, 10)
                own = [(number, str(number)) for number in (1, 2, 3, 5, 6)]
                assert await reports(conn) == [*own, (10, "4"), (11, "7"), (12, "8"), (13, "9")]
                assert await outbox.step_range(conn, key, 2) == (False, 6)
                moved = [(number + 6, str(number)) for number in range(4, 10)]
                assert await reports(conn) == own[:3] + moved
                assert await outbox.aside(conn) == [4, 5, 6, 7, 8, 9]
                assert await outbox.step_range(conn, key, 1) == (False, 0)  # what was filled stays
                assert await reports(conn) == own[:3] + moved

    run(body)


def test_the_first_runtime_of_a_mac_stays_the_first(harness: Harness) -> None:
    """The finding of Review 2 of #5531: it starts a booking or the minimum time of the Mac, at its own time."""

    async def body() -> None:
        async with harness.env() as env:
            kinds = ["mac", "session", "mac", "session", "mac"]
            await nine_numbers(env, [("runtime", {"vm_kind": kind}) for kind in kinds])
            key = env.sync.storage_key
            async with env.pool.connection() as conn, conn.transaction():
                assert await outbox.step_range(conn, key, 1, foreign=True) == (False, 6)
                found = await outbox.load_batch(conn, key, 0, 99)
                assert [item.origin_seq for item in found] == [2, 4, 6, 7, 8]
                assert [item.body["vm_kind"] for item in found] == ["session"] * 2 + ["mac"] * 3
                await outbox.acknowledge(conn, 1)
                assert await outbox.step_range(conn, key, 2, foreign=True) == (False, 7)
                assert await outbox.aside(conn) == [1, 2, 3, 5]
                assert await numbers(env, conn) == [4, 6, 7, 8, 9]

    run(body)


@pytest.mark.parametrize("kind", ["runtime", "session_transition"])
@pytest.mark.parametrize("restored", [True, False], ids=["restored-to-right-before-it", "the-hub-has-it"])
def test_what_follows_a_moved_item_is_only_compared(harness: Harness, kind: str, restored: bool) -> None:
    """The finding of Review 2 of #5531: item 3 is foreign and moved, item 4 stayed, since the hub may have it. Restored
    to item 3 before the next push, the hub expected just item 4 and stored it, before the one it has to follow."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            for _ in range(5 if restored else 3):
                await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            await power_cut(env, keep=2)
            restart(env)
            session = uuid()
            sent = resync.per_tick(combined_runtime(wg_id=uuid()) | {"vm_kind": "mac"})
            if kind != "runtime":
                sent = [step(session, state, at) for at, state in enumerate(["working", "idle", "working"])]
            for item in sent:
                await env.enqueue(kind, item)
            if not restored:
                under_way = [{"origin_seq": number, "item_kind": kind, "body": sent[number - 3]} for number in (4, 5)]
                assert env.hub.outbox({"items": under_way})[0] == 200
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 5)
            await env.sync.pusher.push_once()
            assert "runner.sync item_moved origin_seq=3 to=6\n" in env.log()
            push, ends = env.hub.outbox, list[dict[str, Any]]()

            def watching(body: Any) -> tuple[int, dict[str, Any]]:
                ends.extend(item for item in body["items"] if item["origin_seq"] == NEVER)
                return push(body)

            env.hub.outbox = watching  # type: ignore[method-assign]
            if restored:
                restore(env, 3)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert ("runner.sync range_again from=4 filled=2 others=2\n" in env.log()) is restored
            # the hub answers a push without a wait for its audit lock only when no item may need it
            assert len(ends) == (1 if restored else 2)
            assert {item["item_kind"] for item in ends} == {"metrics"}
            await clear_and_drain(env)
            stored = [item["body"] for item in env.hub.items() if item["item_kind"] == kind][:3]
            assert stored == (sent if restored else [*sent[1:], sent[0]])
            number = [item["origin_seq"] for item in env.hub.items() if item["body"] in sent]
            assert number == ([6, 7, 8] if restored else [4, 5, 6])

    run(body)


@pytest.mark.parametrize("leaving", ["hold", "purge_recordings"])
def test_a_moved_item_that_leaves_the_outbox_is_forgotten(harness: Harness, leaving: str) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await nine_numbers(env, [("event", recording()), ("quota", {}), ("quota", {})])
            key = env.sync.storage_key
            async with env.pool.connection() as conn, conn.transaction():
                assert await outbox.step_range(conn, key, 2, foreign=True) == (False, 4)
                assert (await outbox.aside(conn), await numbers(env, conn)) == ([1, 3], [2, 4, 5])
                if leaving == "hold":
                    await outbox.hold(conn, key, 4)
                else:
                    assert await outbox.purge_recordings(conn, key, 2) == 1
                assert (await outbox.aside(conn), await numbers(env, conn)) == ([3], [2, 4])
                assert await outbox.step_range(conn, key, 2, foreign=True) == (False, 4)
                assert (await outbox.aside(conn), await numbers(env, conn)) == ([2, 3], [4, 5])

    run(body)


def test_a_late_position_does_not_close_a_range(harness: Harness) -> None:
    """The finding of Review 2 of #5531: the hub named its position and was restored to before the end of the range
    before the answer came. Closed by it, the range would leave the runtime behind it to a number within it."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            for _ in range(3):
                await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            restart(env)
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 3)
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            charged = book(env)
            route, restored = env.hub.route, list[int]()

            def restoring(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
                answer = route(method, target, body)
                if method == "GET" and not restored:
                    restored.append(env.hub.last)
                    restore(env, 2)
                    pass_time(env, RESTORE_S)
                return answer

            env.hub.route = restoring  # type: ignore[method-assign]
            with pytest.raises(HubTransportError, match="position_late"):
                await env.sync.pusher.drain()
            async with env.pool.connection() as conn:
                assert await outbox.unproven(conn) == 3
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert (restored, env.hub.last) == ([3], 3)
            later = await clear_and_drain(env)
            assert charged() == sorted(expected(sent) + later)
            assert env.hub.items()[3]["item_kind"] == "runtime"

    run(body)


@pytest.mark.parametrize("first", ["event", "session_transition"])
@pytest.mark.parametrize("hub", [3, 6, 9], ids=["restored-to-the-item", "restored-behind-it", "at-the-end"])
def test_the_order_of_what_moves_with_a_foreign_item_stays(harness: Harness, hub: int, first: str) -> None:
    """The findings of Review 2 of #5531: what an item behind the foreign one needs, or what it replaces, moved behind
    it or stayed in front of it. So the hub refused the end of an operation, or its `executing`, and a session whose
    turn was over stood at work. Runtime moves only when it is foreign itself."""

    async def body() -> None:
        async with harness.env() as env:
            scope, operation, session = Scope(), uuid(), uuid()
            await scope.install(env)
            await adopt(env)
            for _ in range(hub):
                await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            await power_cut(env, keep=2)
            restart(env)
            result = operation_result(scope, operation)
            at = {"operation_id": operation, "at": "2026-11-21T12:00:01.000Z"}
            sent = combined_runtime(session_id=uuid())
            items: list[tuple[str, dict[str, Any]]] = [
                ("event", result),
                ("session_transition", step(session, "working")),
                ("runtime", sent),
                ("operation_transition", at | {"state": "executing"}),
                ("operation_transition", at | {"state": "succeeded", "result_event_id": result["header"]["id"]}),
                ("event", scope.draft()),
                ("session_transition", step(session, "idle", 2)),
            ]
            if first != "event":
                items[:2] = reversed(items[:2])
            for kind, item in items:
                await env.enqueue(kind, item)
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 9)
            charged, seen = book(env), set[str]()

            def refusing(item: dict[str, Any]) -> str | None:
                if item["item_kind"] == "event":
                    seen.add(item["body"]["event"]["header"]["id"])
                if item["item_kind"] != "operation_transition":
                    return None
                if item["body"]["state"] == "executing":
                    return "request_invalid" if "ended" in seen else None
                seen.add("ended")
                return None if item["body"]["result_event_id"] in seen else "request_invalid"

            env.hub.reject = refusing
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            others = {3: " others=5", 6: " others=3", 9: ""}[hub]
            assert f"runner.sync item_moved origin_seq=3 to=10{others}\n" in env.log()
            later = await clear_and_drain(env)
            moved = [(kind, item.get("state")) for kind, item in items]
            runtime, filled = ("runtime", None), ("audit", None)
            behind = [filled] * (9 - hub) + moved
            if hub == 3:
                moved.remove(runtime)
                behind = [filled, runtime, *[filled] * 4, *moved]
            stored = [(item["item_kind"], item["body"].get("state")) for item in env.hub.items()]
            assert stored == [("metrics", None)] * hub + behind + [runtime] * 2
            assert env.sync.pusher.rejected == 0
            assert charged() == sorted(expected(sent) + later)

    run(body)


def test_a_restored_hub_gets_a_range_far_ahead_in_bounded_parts(harness: Harness) -> None:
    """The finding of Review 2 of #5531: all free numbers of a range were written in one commit, however many. The
    numbers of the items stay."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            await env.enqueue("metrics", METRICS)
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 10_000_000)
            await env.enqueue("metrics", METRICS)
            async with env.pool.connection() as conn, conn.transaction():
                key, part = env.sync.storage_key, outbox.REFILL_BATCH
                assert await outbox.step_range(conn, key, 0) == (False, part - 1)
                assert await outbox.kinds(conn, 1, 10_000_000) == [("audit", part - 1, part), ("metrics", 1, 1)]
                assert await outbox.step_range(conn, key, part) == (False, part)
                assert await outbox.pushed_origin_seq(conn) == part
                assert await outbox.kinds(conn, part + 1, 10_000_001) == [
                    ("audit", part, 2 * part),
                    ("metrics", 1, 10_000_001),
                ]

    run(body)


@pytest.mark.parametrize("place", [5, 8, 9], ids=["in-a-later-part", "first-of-a-part", "last-of-the-range"])
def test_a_range_filled_in_parts_reaches_the_hub_complete(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, place: int
) -> None:
    """Each part follows by itself, from a number the hub asks for or from its position once no item of the range is
    left. Every number of the range is sent once, the items under their own, and nothing behind it before the stop."""
    monkeypatch.setattr(outbox, "REFILL_BATCH", 3)

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, place - 1)
            inside = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", inside)  # gets the number `place`
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 9)
            restart(env)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            kinds = ["runtime" if seq == place else "audit" for seq in range(2, 10)]
            assert [item["item_kind"] for item in env.hub.items()] == ["metrics", *kinds]
            assert await state(env) == (9, "origin_seq_conflict")
            assert env.log().count("runner.sync range_again ") > 1
            later = await clear_and_drain(env)
            assert charged() == sorted(expected(inside) + later)

    run(body)


@pytest.mark.parametrize(
    ("held", "late", "slept"),
    [
        (3, "first", 0),
        (4, "combined", RESTORE_S),
        (None, "combined", 0),
        (None, "first", 0),
        (None, "combined", 5.0),
    ],
    ids=["third-push", "third-push-after-a-sleep", "position", "position-first-tick", "position-after-a-pause"],
)
def test_a_request_held_while_a_slow_hub_is_restored_charges_the_item_once(
    harness: Harness, held: int | None, late: str, slept: float
) -> None:
    """The last answer the decision needs does not fail: it is given after the restore, when the hub took the item from
    a push that was still under way, and agrees with the two before. After a sleep of the host the first of three
    answers is the one that follows it."""

    async def body() -> None:
        async with harness.env() as env:
            sent = await behind_two_lost(env)
            charged = book(env)
            answers_take(env, 4.0)
            route, asked, restored = env.hub.route, list[str](), list[int]()

            def holding(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
                asked.append(method)
                if not restored and (method == "GET" if held is None else len(asked) == held):
                    restored.append(env.hub.last)
                    env.hub.stored = {1: env.hub.stored[1]}
                    pass_time(env, RESTORE_S)
                    had = sent if late == "combined" else resync.per_tick(sent)[0]
                    under_way = [{"origin_seq": 2, "item_kind": "runtime", "body": had}]
                    assert env.hub.outbox({"items": under_way, "needs": ["ticks"]})[0] == 200
                return route(method, target, body)

            env.hub.route = holding  # type: ignore[method-assign]
            if slept:
                await env.sync.pusher.push_once()
                pass_time(env, slept)
            await env.sync.pusher.drain()
            assert restored == [3]
            assert charged() == expected(sent)
            assert ("runner.sync position_late origin_seq=2\n" in env.log()) == (held is None)
            assert "conflict_recovered" not in env.log()
            assert await state(env) == (env.hub.last, None)

    run(body)


def test_the_time_between_two_answers_counts_the_sleep_of_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux has `CLOCK_BOOTTIME`; on macOS `CLOCK_MONOTONIC` goes on, and `time.monotonic` reads another clock."""
    asked: list[int] = []

    def reading(clock: int) -> float:
        asked.append(clock)
        return 0.0

    monkeypatch.setattr(time, "clock_gettime", reading)
    monkeypatch.setattr(time, "CLOCK_BOOTTIME", 7, raising=False)
    awake_or_not()
    monkeypatch.delattr(time, "CLOCK_BOOTTIME")
    awake_or_not()
    assert asked == [7, time.CLOCK_MONOTONIC]


@pytest.mark.parametrize("beyond", [False, True], ids=["at-the-item", "beyond-it"])
@pytest.mark.parametrize("late", ["combined", "first"])
@ASKING
def test_an_item_a_restored_hub_takes_from_a_late_push_is_not_charged_again(
    harness: Harness, *, behind: int, pushes: int, question: str, late: str, beyond: bool
) -> None:
    """The finding of Review 2 of #5215: the hub was restored to the item before while the runner asked, and then took
    a push that was still under way. Its item in conflict is another one than before, so the answers from before the
    restore say nothing about it and never let the item move behind the hub's position."""

    async def body() -> None:
        async with harness.env() as env:
            sent = await until_asked(env, behind, pushes, question)
            env.hub.stored = {1: env.hub.stored[1]}
            env.hub.pruned.clear()
            pass_time(env, RESTORE_S)
            had = sent if late == "combined" else resync.per_tick(sent)[0]
            under_way = [("runtime", had), ("metrics", METRICS)][: 1 + beyond]
            vars(env.hub).pop("outbox")  # no longer `prune_at_a_conflict`
            charged = book(env)
            items = [{"origin_seq": n, "item_kind": kind, "body": of} for n, (kind, of) in enumerate(under_way, 2)]
            assert env.hub.outbox({"items": items, "needs": ["ticks"]})[0] == 200
            if not behind and beyond:
                await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            # with an item behind the first tick nobody knows which of the others the hub has: none follows
            assert charged() == (expected(sent)[:1] if late == "first" and beyond else expected(sent))
            assert "conflict_recovered" not in env.log()
            assert await state(env) == (env.hub.last, None)

    run(body)


@pytest.mark.parametrize("beyond", [False, True], ids=["at-the-item", "beyond-it"])
def test_a_first_tick_a_restored_hub_takes_from_a_late_push_is_not_charged_again(
    harness: Harness, beyond: bool
) -> None:
    """The same while the runner asks for the combined item, because the first tick of a divided one met a conflict."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            await env.enqueue("metrics", METRICS)
            env.hub.takes_ticks = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)  # refused and divided
            env.hub.takes_ticks = True
            env.hub.outbox({"items": [{"origin_seq": 1, "item_kind": "runtime", "body": sent}], "needs": ["ticks"]})
            env.hub.takes_ticks = False
            await env.sync.pusher.push_once()
            assert env.log().endswith("runner.sync runtime_asked origin_seq=1 question=combined\n")
            env.hub.stored.clear()
            pass_time(env, RESTORE_S)
            charged = book(env)
            under_way = [("runtime", resync.per_tick(sent)[0]), ("metrics", METRICS)][: 1 + beyond]
            items = [{"origin_seq": n, "item_kind": kind, "body": of} for n, (kind, of) in enumerate(under_way, 1)]
            assert env.hub.outbox({"items": items})[0] == 200
            await env.sync.pusher.drain()
            assert charged() == (expected(sent)[:1] if beyond else expected(sent))
            assert "conflict_recovered" not in env.log()
            assert await state(env) == (env.hub.last, None)

    run(body)


def test_a_receipt_a_restored_hub_has_again_does_not_settle_the_item(harness: Harness) -> None:
    """The receipt of a foreign item was deleted before the first tick was asked for, and a restored hub has it again:
    the conflict of the combined item then is no proof that the first tick was compared."""

    async def body() -> None:
        async with harness.env() as env:
            sent = await until_asked(env, 0, 2, "combined")
            vars(env.hub).pop("outbox")  # no longer `prune_at_a_conflict`
            env.hub.pruned.clear()
            charged = book(env)
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert "runner.alert outbox_conflict_recovered pushed=1 hub=3 lost=2\n" in env.log()
            assert "runtime_taken" not in env.log()

    run(body)


def test_the_item_asked_for_is_the_first_after_the_position(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env, env.pool.connection() as conn:
            # the version before stored more words, and splits what it reads into a number and one of them
            for word, met in (("first", "first"), ("again", "first"), ("check", "check"), ("back", "back")):
                await outbox.set_state(conn, outbox.ASKED, f"2 {word}")
                assert (await outbox.asked(conn, 1), await outbox.asked(conn, 2)) == ((2, met), None)
                await outbox.set_asked(conn, 2, met)
                assert await outbox.get_state(conn, outbox.ASKED) == f"2 {met}"

    run(body)


def test_an_item_whose_receipt_went_long_ago_is_no_conflict(harness: Harness) -> None:
    """The store kept the combined item 2 without its acknowledgement and lost item 3, and the device comes back after
    more than an hour. Only the receipt of item 3, at the hub's position, is left: item 2 is done, the new item 3
    moves."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            kept, new = combined_runtime(session_id=uuid()), combined_runtime(session_id=uuid())
            for kind, sent in (("metrics", METRICS), ("runtime", kept), ("metrics", METRICS)):
                await env.enqueue(kind, sent)
            await env.sync.pusher.drain()
            await power_cut(env, keep=2, acked=1)
            await written_ago(env, 4000)
            env.hub.prune()
            restart(env)
            await env.enqueue("runtime", new)
            await env.sync.pusher.drain()
            assert charged() == expected(kept, new)
            assert "runner.alert outbox_conflict_recovered pushed=2 hub=3 lost=1\n" in env.log()
            assert (await state(env))[1] is None

    run(body)


@pytest.mark.parametrize("newer", ["before-the-flush", "after-the-restart"])
@pytest.mark.parametrize("flushed", [True, False], ids=["flushed", "not-flushed"])
@pytest.mark.parametrize("age", [0, 3000], ids=["young", "old"])
def test_an_unproven_conflict_ends_when_an_operator_clears_it(
    harness: Harness, age: int, flushed: bool, newer: str
) -> None:
    """The runbook: once the marker is cleared, pushing goes on, and a new item gets a number behind the hub's position.
    The daemon that set the marker still runs then, and pushes once
    more when the restart ends it (`agent_runner.shutdown`)."""

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            await behind_two_lost(env)
            await written_ago(env, age)
            prune_at_a_conflict(env)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            new = combined_runtime(session_id=uuid())
            if newer == "before-the-flush":
                await env.enqueue("runtime", new)
            async with env.pool.connection() as conn:
                await outbox.clear_fatal(conn)
            if flushed:
                await env.sync.pusher.drain()
                assert (await state(env))[1] is None
            restart(env)
            if newer == "after-the-restart":
                await env.enqueue("runtime", new)
            await env.sync.pusher.drain()
            assert charged() == expected(new)
            assert env.log().count("runner.sync conflict_fatal ") == 1
            assert (await state(env))[1] is None

    run(body)


def test_a_combined_item_the_hub_has_in_front_of_a_lost_one_is_not_moved(harness: Harness) -> None:
    """The store kept the combined item 2 and lost item 3 and the acknowledgements. Alone, item 2 is `replayed` by a hub
    beyond it, and the conflict of its first tick proves that it was compared: only the new item 3 moves."""

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            items = await in_front_of_a_lost_one(env)
            for _ in range(2):
                await env.sync.pusher.push_once()
            async with env.pool.connection() as conn:
                # not `first`: the version before would move the item, the conflict of its first tick being foreign then
                assert await outbox.get_state(conn, outbox.ASKED) == "2 check"
            await env.sync.pusher.drain()
            assert charged() == expected(*items)
            log = env.log()
            assert "runner.sync runtime_taken origin_seq=2 as=combined\n" in log
            assert "runner.alert outbox_conflict_recovered pushed=2 hub=3 lost=1\n" in log
            assert (await state(env))[1] is None

    run(body)


@pytest.mark.parametrize(
    ("answered", "age", "reason"),
    [(True, 0, "after_answer"), (False, 0, "unproven"), (False, 3000, "unproven"), (False, -600, "unproven")],
    ids=["answered-before", "young", "old", "clock-set"],
)
def test_a_conflict_whose_receipt_is_gone_stays_fatal_when_nothing_settles_it(
    harness: Harness, answered: bool, age: int, reason: str
) -> None:
    """Two devices with one identity, or an item that may be the one the deleted receipt belonged to, at any age."""

    async def body() -> None:
        async with harness.env() as env:
            charged = book(env)
            await behind_two_lost(env)
            env.sync.pusher.conflict_repairable = not answered
            await written_ago(env, age)
            prune_at_a_conflict(env)
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert f"runner.sync conflict_fatal reason={reason}\n" in env.log()
            assert charged() == []
            assert await state(env) == (1 if answered else 3, "origin_seq_conflict")  # without a receipt it is done

    run(body)


@pytest.mark.parametrize("behind", [0, 1], ids=["alone", "with-another"])
@pytest.mark.parametrize("pruned", [False, True], ids=["receipt-there", "receipt-deleted"])
def test_a_first_tick_with_items_behind_it_is_never_charged_again(harness: Harness, pruned: bool, behind: int) -> None:
    """The store lost the division, the other ticks and the acknowledgements, and the hub has an item behind the first
    tick. While the receipt is there a conflict of the combined item proves that the first tick was compared. The item
    is compared alone, so the conflict is its own also with another one behind it."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            sent = combined_runtime(session_id=uuid())
            had = [("runtime", resync.per_tick(sent)[0]), ("metrics", METRICS)]
            env.hub.takes_ticks = False
            env.hub.outbox(
                {"items": [{"origin_seq": n, "item_kind": kind, "body": of} for n, (kind, of) in enumerate(had, 1)]}
            )
            await env.enqueue("runtime", sent)
            for _ in range(behind):
                await env.enqueue("metrics", METRICS)
            if pruned:
                await written_ago(env, 3601)  # before the receipt, which is an hour old
                prune_at_a_conflict(env)
                with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                    await env.sync.pusher.drain()
            else:
                await env.sync.pusher.drain()
                assert "runner.sync runtime_taken origin_seq=1 as=first\n" in env.log()
            assert charged() == expected(sent)[:1]
            assert await state(env) == ((2, "origin_seq_conflict") if pruned else (1 + behind, None))

    run(body)


@pytest.mark.parametrize("lost", [1, 2], ids=["whole-hub", "the-tail"])
@pytest.mark.parametrize("asked", ["first", "combined"])
def test_a_hub_restored_while_the_runner_asks_charges_the_item_once(harness: Harness, asked: str, lost: int) -> None:
    """What the hub held under the number is gone, so the item is new to it, in the form this hub reads."""

    async def body() -> None:
        async with harness.env() as env:
            sent = await behind_two_lost(env)
            prune_at_a_conflict(env)
            await env.sync.pusher.push_once()
            if asked == "combined":
                await env.sync.pusher.push_once()
                env.hub.tamper = [LOST]
                with pytest.raises(HubTransportError):
                    await env.sync.pusher.push_once()
            assert f"runner.sync runtime_asked origin_seq=2 question={asked}\n" in env.log()
            env.hub.stored = {seq: raw for seq, raw in env.hub.stored.items() if seq < lost}
            env.hub.pruned.clear()
            env.hub.takes_ticks = False
            charged = book(env)
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert (env.sync.pusher.rejected, (await state(env))[1]) == (0, None)

    run(body)


def test_ticks_lost_with_their_commit_are_not_charged_twice(harness: Harness) -> None:
    """The store lost the commit that wrote the other ticks after an item behind the first was pushed. Nothing proves
    which of them the hub has, so none is sent: a measured loss, and never a double charge."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            env.hub.takes_ticks = False
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            await env.enqueue("metrics", METRICS)
            for _ in range(2):
                await env.sync.pusher.push_once()  # refused and divided, then the first tick
            env.hub.stores = 1
            await env.sync.pusher.push_once()
            env.hub.stores = None
            assert env.hub.last == 2
            await power_cut(env, keep=2, acked=0)
            async with env.pool.connection() as conn:
                await conn.execute(
                    "UPDATE runner.outbox SET sealed = %s WHERE origin_seq = 1", (Jsonb(sent),)
                )  # divided, its other ticks not written yet
            restart(env)
            await env.sync.pusher.drain()
            assert charged() == expected(sent)[:1]
            assert "runner.sync runtime_undivided origin_seq=1\n" in env.log()
            assert await state(env) == (2, None)

    run(body)


def restore_after(env: Env, status: int, stored: dict[int, bytes]) -> None:
    """The hub is restored to `stored`, every receipt included, right after its next answer with `status`."""
    push, waiting = env.hub.outbox, [stored]

    def restoring(body: Any) -> tuple[int, dict[str, Any]]:
        answer = push(body)
        if answer[0] == status and waiting:
            env.hub.stored = waiting.pop()
            env.hub.pruned.clear()
        return answer

    env.hub.outbox = restoring  # type: ignore[method-assign]


def test_a_hub_restored_to_the_item_after_its_answer_charges_it_once(harness: Harness) -> None:
    """The finding of Review 2 of #5019: the hub has the combined item and one behind it, and answers the first tick
    `replayed` without a receipt. Then it is restored to the combined item. Its position now names the item, although
    the first tick was never compared, so only the position in the answer itself may be used."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            sent = combined_runtime(session_id=uuid())
            bodies = [("runtime", sent), ("metrics", METRICS)]
            for kind, one in bodies:
                await env.enqueue(kind, one)
            env.hub.takes_ticks = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)  # refused and divided
            env.hub.takes_ticks = True
            under_way = [
                {"origin_seq": seq, "item_kind": kind, "body": one} for seq, (kind, one) in enumerate(bodies, 1)
            ]
            assert env.hub.outbox({"items": under_way, "needs": ["ticks"]})[0] == 200
            env.hub.takes_ticks = False
            env.hub.prune()
            restore_after(env, 200, {1: env.hub.stored[1]})
            await env.sync.pusher.drain()
            assert env.hub.last == 2  # the item behind it came again
            assert charged() == expected(sent)
            assert "runner.sync runtime_undivided origin_seq=1\n" in env.log()
            assert await state(env) == (2, None)

    run(body)


@pytest.mark.parametrize("lost", [False, True], ids=["answered", "answer-lost"])
def test_a_hub_restored_after_it_named_its_position_never_stores_the_item(harness: Harness, lost: bool) -> None:
    """The finding of Review 2 of #5019: the older hub named a position at the combined item and was restored to the one
    before it. It must not refuse the item alone, which a lost answer would hide for good."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            env.hub.takes_ticks = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)
            assert "runner.sync runtime_divided hub=2 items=0\n" in env.log()
            del env.hub.stored[2]
            charged = book(env)  # the restored hub forgot what it had charged
            if lost:
                env.hub.tamper = [LOST]
                with pytest.raises(HubTransportError):
                    await env.sync.pusher.push_once()
                assert env.hub.last == 1
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert env.sync.pusher.rejected == 0
            assert all("ticks" not in item["body"] for item in env.hub.items())

    run(body)


def test_items_the_hub_has_are_compared_one_by_one_and_the_others_go_together(harness: Harness) -> None:
    """Only a combined item is compared alone: what stands before it and behind it goes as always."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            sent = [combined_runtime(session_id=uuid()) for _ in range(2)]
            for kind, one in (("metrics", METRICS), ("runtime", sent[0]), ("runtime", sent[1]), ("metrics", METRICS)):
                await env.enqueue(kind, one)
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            env.hub.takes_ticks = False
            await env.enqueue("metrics", METRICS)
            env.hub.requests.clear()
            await env.sync.pusher.drain()
            pushes = [request.body for request in env.hub.requests if request.method == "POST"]
            numbers = [[item["origin_seq"] for item in push["items"]] for push in pushes]
            # once each: nothing met a conflict, so `replayed` is the acknowledgement
            compared = [[number, 2**53 - 1] for number in (2, 3)]
            assert numbers == [[1, 2, 3, 4, 5], [1], *compared, *numbers[4:]]
            assert sorted({number for push in numbers[4:] for number in push}) == [4, 5]
            assert [push.get("needs") for push in pushes] == [["ticks"], *[None] * (len(pushes) - 1)]
            assert charged() == expected(*sent)
            assert await state(env) == (5, None)

    run(body)


async def _hold(conn: Any, key: bytes) -> object:
    return await outbox.hold(conn, key, 1)


async def _realign(conn: Any, key: bytes) -> object:
    await conn.execute("DELETE FROM runner.outbox WHERE origin_seq = 1")
    return await outbox.realign(conn, key, 1)


async def _lost_tail(conn: Any, key: bytes) -> object:
    return await outbox.adopt_after_loss(conn, key, 5)


async def _purge(conn: Any, key: bytes) -> object:
    return await outbox.purge_recordings(conn, key, 0)


async def _position(conn: Any, key: bytes) -> object:
    await outbox.delete_state(conn, outbox.PUSHED)
    return await outbox.adopt_hub_position(conn, key, 10)


@pytest.mark.parametrize(
    ("renumber", "number"),
    [(_hold, 1), (_realign, 1), (_lost_tail, 7), (_purge, 1), (_position, 12)],
    ids=["hold", "realign", "lost-tail", "purge", "position"],
)
def test_a_divided_item_stays_divided_under_another_number(
    harness: Harness, renumber: Callable[[Any, bytes], Awaitable[object]], number: int
) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            key, sent = env.sync.storage_key, combined_runtime(session_id=uuid())
            ticks = resync.per_tick(sent)
            await env.enqueue("event", recording())
            await env.enqueue("runtime", sent)
            await env.enqueue("metrics", METRICS)
            async with env.pool.connection() as conn, conn.transaction():
                assert await outbox.divide(conn, key, "runtime", 0, resync.per_tick) == 1
                assert await renumber(conn, key)
                moved = [item for item in await outbox.load_batch(conn, key, 0, 9) if item.item_kind == "runtime"]
                assert moved == [outbox.StoredItem(number, "runtime", ticks[0], sent)]
                assert await outbox.follow(conn, key, number, resync.per_tick) == len(ticks) - 1
                after = [item for item in await outbox.load_batch(conn, key, 0, 99) if item.item_kind == "runtime"]
            assert [(item.body, item.divided) for item in after] == [(tick, False) for tick in ticks]

    run(body)


def test_the_other_ticks_are_stored_with_the_acknowledgement_or_not_at_all(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            env.hub.takes_ticks = False
            sent, follow, tries = combined_runtime(session_id=uuid()), outbox.follow, list[int]()

            async def failing(*args: Any) -> int:
                tries.append(await follow(*args))
                if len(tries) == 1:
                    raise psycopg.OperationalError("the store is away")
                return tries[-1]

            monkeypatch.setattr(outbox, "follow", failing)
            await env.enqueue("runtime", sent)
            with pytest.raises(psycopg.OperationalError):
                await env.sync.pusher.drain()
            assert await state(env) == (0, None)
            async with env.pool.connection() as conn:
                assert await outbox.last_origin_seq(conn) == 1
            await env.sync.pusher.drain()
            assert (tries, charged()) == ([2, 2], expected(sent))
            async with env.pool.connection() as conn:
                assert await outbox.follow(conn, env.sync.storage_key, 1, resync.per_tick) == 0  # never twice

    run(body)


def test_a_hub_restored_after_a_lost_comparison_charges_the_item_once(harness: Harness) -> None:
    """The hub named its position and compared the item, but that answer got lost; then it was restored to an older
    position. The comparison goes once more and says so."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            env.hub.takes_ticks = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            del env.hub.stored[2]
            charged = book(env)
            await env.sync.pusher.drain()
            assert charged() == expected(sent)
            assert env.sync.pusher.rejected == 0

    run(body)


def test_a_restored_hub_is_asked_again_which_items_it_has(harness: Harness) -> None:
    """`origin_seq_gap` says that the hub lost items: what it had when it refused `needs` proves nothing any more."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            first, second = combined_runtime(session_id=uuid()), combined_runtime(session_id=uuid())
            await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            await env.enqueue("runtime", first)
            await env.enqueue("runtime", second)
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            env.hub.takes_ticks = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)
            assert "runner.sync runtime_divided hub=3 items=0\n" in env.log()
            env.hub.stored.clear()
            charged = book(env)  # the restored hub forgot what it had charged
            await env.sync.pusher.drain()
            assert charged() == expected(first, second)
            assert env.sync.pusher.rejected == 0

    run(body)


def test_a_corrupt_item_met_by_the_division_is_fatal(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.takes_ticks = False
            restart(env, max_items=1)  # the second item is first opened by the division
            for _ in range(2):
                await env.enqueue("runtime", combined_runtime(session_id=uuid()))
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.outbox SET body_ct = 'x'::bytea WHERE origin_seq = 2")
            with pytest.raises(SyncFatal, match="outbox_corrupt"):
                await env.sync.pusher.push_once()
            async with env.pool.connection() as conn:
                kept = await outbox.load_batch(conn, env.sync.storage_key, 0, 1)
                assert ("ticks" in kept[0].body, await outbox.last_origin_seq(conn)) == (True, 2)  # rolled back

    run(body)


# ------------------------------------------------------------------------------ usage with its prompt cache measurement


def counted(env: Env) -> Callable[[], list[dict[str, Any]]]:
    """The `usage` bodies the hub counted, in the order it did, by its own results (`book`)."""
    accepted: list[dict[str, Any]] = []
    push = env.hub.outbox

    def watched(body: Any) -> tuple[int, dict[str, Any]]:
        status, found = push(body)
        sent = {item["origin_seq"]: item for item in body["items"]}
        for result in found.get("results", ()):
            item = sent[result["origin_seq"]]
            if result["status"] == "ok" and item["item_kind"] == "usage":
                accepted.append(item["body"])
        return status, found

    env.hub.outbox = watched  # type: ignore[method-assign]
    return lambda: accepted


@PRUNED
@pytest.mark.parametrize(
    "nth",
    [None, 0, 1, 2, 3],
    ids=["none-lost", "refusal-lost", "position-lost", "first-lost", "second-lost"],
)
def test_a_hub_from_before_the_measurement_counts_usage_once_whatever_answer_is_lost(
    harness: Harness, nth: int | None, pruned: bool
) -> None:
    """The finding of Review 2 of #5789: with the item refused alone and that answer lost, its use was never charged.
    The older hub refuses the push as a whole instead, and gets the item without `cache` and with its `parts`."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            found = counted(env)
            env.hub.takes_cache = False
            first, second = measured_usage(), measured_usage()
            for kind, sent in (("usage", first), ("metrics", METRICS), ("usage", second)):
                await env.enqueue(kind, sent)
            await drain_losing(env, nth, pruned)
            assert found() == [without(first, "cache"), without(second, "cache")]
            assert all("parts" in one for one in found())
            # no other item changed its number, nothing follows, and no item was refused
            assert [item["item_kind"] for item in env.hub.items()] == ["usage", "metrics", "usage"]
            assert env.sync.pusher.rejected == 0
            assert "runner.sync usage_divided hub=0 items=2\n" in env.log()
            assert await state(env) == (3, None)

    run(body)


@PRUNED
@pytest.mark.parametrize(
    "nth",
    [None, 0, 1, 2, 3],
    ids=["none-lost", "refusal-lost", "position-lost", "comparison-lost", "second-lost"],
)
def test_usage_the_newer_hub_counted_is_not_counted_again_by_the_older_one(
    harness: Harness, nth: int | None, pruned: bool
) -> None:
    """The newer hub took the first item and its answer got lost; then the hub went back. Its position says so."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            found = counted(env)
            first, second = measured_usage(), measured_usage()
            await env.enqueue("usage", first)
            env.hub.tamper = [LOST]
            with pytest.raises(HubTransportError):
                await env.sync.pusher.push_once()
            env.hub.takes_cache = False
            await env.enqueue("usage", second)
            restart(env)  # nothing of this is kept in memory
            await drain_losing(env, nth, pruned)
            assert found() == [first, without(second, "cache")]
            assert "runner.sync usage_divided hub=1 items=1\n" in env.log()
            assert await state(env) == (2, None)

    run(body)


@PRUNED
def test_usage_stored_behind_the_named_position_is_counted_once(harness: Harness, pruned: bool) -> None:
    """Both hubs run while they change places: the newer one stores the item as it was written after the older one named
    its position. The item without `cache` then meets another body under its number, or a position beyond it."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            found = counted(env)
            sent = measured_usage()
            bodies = [("usage", sent), ("metrics", METRICS)]
            for kind, one in bodies:
                await env.enqueue(kind, one)
            env.hub.takes_cache = False
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)  # refused and divided
            env.hub.takes_cache = True
            items = [{"origin_seq": n, "item_kind": kind, "body": one} for n, (kind, one) in enumerate(bodies, 1)]
            assert env.hub.outbox({"items": items, "needs": ["cache"]})[0] == 200
            env.hub.takes_cache = False
            if pruned:
                env.hub.prune()
            await env.sync.pusher.drain()
            assert found() == [sent]
            assert "runner.sync usage_undivided origin_seq=1\n" in env.log()
            assert await state(env) == (2, None)

    run(body)


def test_a_push_names_each_need_of_its_items_once_and_the_newest_first(harness: Harness) -> None:
    """A hub with the change takes every item as it was written."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            plain, usage = without(measured_usage(), "cache"), measured_usage()
            runtime = combined_runtime(session_id=uuid())
            batches = [
                [("usage", plain)],
                [("usage", usage), ("usage", usage)],
                [("runtime", runtime), ("usage", usage), ("metrics", METRICS)],
            ]
            for batch in batches:
                for kind, sent in batch:
                    await env.enqueue(kind, sent)
                await env.sync.pusher.drain()
            pushes = [request.body for request in env.hub.requests if request.method == "POST"]
            assert [push.get("needs") for push in pushes] == [None, ["cache"], ["cache", "ticks"]]
            assert [item["body"] for item in env.hub.items()] == [sent for batch in batches for _kind, sent in batch]
            assert env.sync.pusher.rejected == 0

    run(body)


@PRUNED
@pytest.mark.parametrize("nth", [None, 0, 1, 2, 3, 4, 5, 6], ids=lambda nth: "none-lost" if nth is None else f"{nth}")
@pytest.mark.parametrize("ticks", [True, False], ids=["before-cache", "before-ticks"])
def test_a_push_that_needs_both_loses_only_what_the_hub_does_not_take(
    harness: Harness, ticks: bool, nth: int | None, pruned: bool
) -> None:
    """A hub from before `cache` still gets the combined `runtime` item as it is; an older one gets neither, one need
    per refusal. Whichever answer gets lost, each use and each measurement is charged once."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            used, charged = counted(env), book(env)
            env.hub.takes_cache, env.hub.takes_ticks = False, ticks
            usage, runtime = measured_usage(), combined_runtime(session_id=uuid())
            await env.enqueue("usage", usage)
            await env.enqueue("runtime", runtime)
            if nth is not None:
                env.hub.tamper = [""] * nth + [LOST]
                with suppress(HubTransportError):  # the shorter way has fewer answers than the longer one
                    await env.sync.pusher.drain()
                env.hub.tamper = []
            if pruned:
                env.hub.prune()
            await env.sync.pusher.drain()
            assert used() == [without(usage, "cache")]
            assert charged() == expected(runtime)
            assert ("ticks" in env.hub.items()[1]["body"]) == ticks
            log = env.log()
            assert "runner.sync usage_divided hub=0 items=1\n" in log
            assert ("runner.sync runtime_divided " in log) == (not ticks)
            assert env.sync.pusher.rejected == 0
            assert (await state(env))[1] is None

    run(body)


def test_a_hub_from_before_the_parts_gets_them_taken_away_as_well(harness: Harness) -> None:
    """The hub before refuses `needs` as a whole and then the item with `parts` alone: that refusal is delivered, so
    the item follows once more in the oldest form (`resync.as_before`) and is counted once."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            found = counted(env)
            env.hub.takes_ticks = False
            env.hub.reject = lambda item: "request_invalid" if "parts" in item["body"] else None
            sent = measured_usage()
            await env.enqueue("usage", sent)
            await env.enqueue("metrics", METRICS)
            await env.sync.pusher.drain()
            assert found() == [without(sent, "cache", "parts")]
            bodies = [item["body"] for item in env.hub.items() if item["item_kind"] == "usage"]
            assert bodies == [without(sent, "cache"), without(sent, "cache", "parts")]
            assert env.sync.pusher.rejected == 1
            assert await state(env) == (3, None)

    run(body)


def test_what_a_hub_from_before_a_need_gets_in_place_of_an_item() -> None:
    usage, runtime = measured_usage(), combined_runtime(session_id=uuid())
    assert (resync.need("usage", usage), resync.need("runtime", runtime)) == ("cache", "ticks")
    assert resync.parts(usage) == [without(usage, "cache")]
    assert resync.parts(runtime) == resync.per_tick(runtime)
    for kind, sent in (("usage", without(usage, "cache")), ("runtime", without(runtime, "ticks")), ("metrics", usage)):
        assert resync.need(kind, sent) is None
    assert resync.parts(METRICS) == [METRICS]  # what needs nothing stays as it is


def test_the_ticks_of_the_expected_sum_are_the_item() -> None:
    """The comparison above is worth something: the ticks join without a gap and add up to the item."""
    sent = combined_runtime(session_id=uuid())
    ticks = expected(sent)
    assert [begin for begin, _end, _share in ticks][1:] == [end for _begin, end, _share in ticks][:-1]
    assert (ticks[0][0], ticks[-1][1]) == (sent["from"], sent["to"])
    assert sum(share for *_span, share in ticks) == sent["runtime_ms"]
    assert all(datetime.fromisoformat(begin) < datetime.fromisoformat(end) for begin, end, _share in ticks)

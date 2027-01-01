"""A combined `runtime` item and a hub that goes back to one from before `ticks` (ADR-062 section 3).

Such a hub answers a resent item `replayed`, whether it refused it or a newer hub charged it. So it must never refuse
a combined item alone: a push that holds one names what it needs, and the older hub refuses that push as a whole,
without a receipt. Every test ends with the same sum: each measurement reached a hub that charges it exactly once,
whichever answer was lost on the way.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from agent_runner.sync import outbox, resync
from agent_runner.sync.http import HubTransportError
from agent_runner.sync.push import PushOutcome, SyncFatal

from .conftest import Env, Harness, run, uuid
from .fakehub import canonical
from .test_push import METRICS, adopt
from .test_push_conflict import restart, state
from .test_resync import combined_runtime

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


NTH = pytest.mark.parametrize(
    "nth", [None, 0, 1, 2], ids=["none-lost", "refusal-lost", "position-lost", "receipt-lost"]
)
"""The answer that gets lost: that of the push the older hub refuses, its position, or that of the divided items."""


async def drain_losing(env: Env, nth: int | None) -> None:
    """Push until nothing is left, while the `nth` answer of the hub from now on gets lost."""
    if nth is not None:
        env.hub.tamper = [""] * nth + [LOST]
        with pytest.raises(HubTransportError):
            await env.sync.pusher.drain()
    await env.sync.pusher.drain()


@NTH
def test_an_older_hub_charges_every_tick_once_whatever_answer_is_lost(harness: Harness, nth: int | None) -> None:
    """The finding of Review 2 of #4858: with the item refused alone and that answer lost, nothing was ever charged."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            charged = book(env)
            env.hub.takes_ticks = False
            first, second = combined_runtime(session_id=uuid()), combined_runtime(bearer_kind="workgroup", wg_id=uuid())
            for kind, sent in (("runtime", first), ("metrics", METRICS), ("runtime", second)):
                await env.enqueue(kind, sent)
            await drain_losing(env, nth)
            assert charged() == expected(first, second)
            kinds = [item["item_kind"] for item in env.hub.items()]
            assert kinds == ["runtime", "metrics", *["runtime"] * 5]  # no other item changed its number
            assert all("ticks" not in item["body"] for item in env.hub.items())
            assert env.sync.pusher.rejected == 0
            assert "runner.sync runtime_divided hub=0 items=2\n" in env.log()

    run(body)


@NTH
def test_an_item_the_newer_hub_charged_is_not_charged_again_by_the_older_one(harness: Harness, nth: int | None) -> None:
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
            await drain_losing(env, nth)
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


def test_an_item_stored_behind_the_named_position_stops_the_push_and_is_never_charged_twice(harness: Harness) -> None:
    """A push that overtook nothing and arrived last: the newer hub stores the item after the older one named its
    position. The divided item meets another body under its number, and the repair of a lost tail, which would send
    the ticks behind it, must not run."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.hub.takes_ticks = False
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            assert await env.sync.pusher.push_once() == PushOutcome(more=True)
            env.hub.stored[1] = canonical({"origin_seq": 1, "item_kind": "runtime", "body": sent})
            with pytest.raises(SyncFatal, match="origin_seq_conflict"):
                await env.sync.pusher.drain()
            assert "runner.sync conflict_fatal reason=divided\n" in env.log()
            assert [item["body"] for item in env.hub.items()] == [sent]
            assert await state(env) == (0, "origin_seq_conflict")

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


def test_the_ticks_of_the_expected_sum_are_the_item() -> None:
    """The comparison above is worth something: the ticks join without a gap and add up to the item."""
    sent = combined_runtime(session_id=uuid())
    ticks = expected(sent)
    assert [begin for begin, _end, _share in ticks][1:] == [end for _begin, end, _share in ticks][:-1]
    assert (ticks[0][0], ticks[-1][1]) == (sent["from"], sent["to"])
    assert sum(share for *_span, share in ticks) == sent["runtime_ms"]
    assert all(datetime.fromisoformat(begin) < datetime.fromisoformat(end) for begin, end, _share in ticks)

"""U-RUN-outbox (ADR-048, a start passes the backlog): a start waits for the hub's answer to its `vm_ready`, never for
the older items of the device's outbox. The steps of the start go ahead in a request of their own; the outbox, its order
and its acknowledged position stay as they are, and only the hub's answer or its device state confirms a start."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from agent_runner.sync import outbox
from agent_runner.sync.confirm import CONFIRMED, WITHDRAWN

from .conftest import Env, Harness, run, uuid
from .fakehub import CONTRACTS
from .test_outbox import fixture_body
from .test_push import adopt, enqueue_many

BACKLOG = 1200
"""Items in front of the start: more than two full pushes."""


def step(session: str, state: str, second: int = 0, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"session_id": session, "state": state, "reason": None}
    return {**body, "at": f"2027-01-01T12:00:{second:02d}.000Z", **extra}


async def behind(env: Env, session: str, items: int = BACKLOG) -> None:
    """A device whose hub stores one item per push, `items` of them waiting before the start of `session`."""
    await adopt(env)
    env.hub.stores = 1
    env.sync.take({"starts_ahead": True})
    await enqueue_many(env, "metrics", [fixture_body("metrics")] * items)
    env.sync.pusher.confirmations.expect(session)
    await env.enqueue("session_transition", step(session, "vm_assigning"))
    await env.enqueue("session_transition", step(session, "vm_ready", 2, vm_id="vm-0000e001"))


def sent_ahead(env: Env) -> list[list[tuple[int, str]]]:
    return [
        [(item["origin_seq"], item["body"]["state"]) for item in request.body["items"]]
        for request in env.hub.requests
        if request.target == "/v1/device/outbox" and "ahead" in request.body
    ]


def test_a_start_behind_a_large_backlog_is_confirmed_at_once(harness: Harness) -> None:
    """Before, the answer came after every item in front of it: with this hub after 1,202 pushes."""

    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid)
            pusher = env.sync.pusher
            await pusher.push_once()
            async with asyncio.timeout(8):  # less than the first read of the device state (`ASK_S`)
                assert await pusher.confirmations.outcome(sid) == CONFIRMED
            assert sent_ahead(env) == [[(BACKLOG + 1, "vm_assigning"), (BACKLOG + 2, "vm_ready")]]
            assert env.hub.last == 1  # the queue moved by its own push only
            assert await outbox_position(env) == 1
            assert not [r for r in env.hub.requests if r.target == "/v1/device/state"]
            # the steps stay in the queue, every item reaches the hub once and in its order
            env.hub.stores = None
            await pusher.drain()
            assert [item["origin_seq"] for item in env.hub.items()] == list(range(1, BACKLOG + 3))
            assert await outbox_position(env) == BACKLOG + 2
            assert pusher.rejected == 0
            assert "resync" not in env.log()

    run(body)


def test_a_start_behind_an_open_range_is_confirmed_at_once(harness: Harness) -> None:
    """The range is settled one item at a time and may stay open for long; the start does not wait for it, and the range
    stays as it is."""

    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_unproven(conn, 3)
            pusher = env.sync.pusher
            await pusher.push_once()
            async with asyncio.timeout(8):
                assert await pusher.confirmations.outcome(sid) == CONFIRMED
            assert sent_ahead(env) == [[(4, "vm_assigning"), (5, "vm_ready")]]
            assert (env.hub.last, await outbox_position(env)) == (1, 1)
            async with env.pool.connection() as conn:
                assert await outbox.unproven(conn) == 3

    run(body)


async def outbox_position(env: Env) -> int | None:
    async with env.pool.connection() as conn:
        return await outbox.pushed_origin_seq(conn)


def test_an_early_push_runs_beside_a_push_on_its_way(harness: Harness) -> None:
    """The lock of the queue's push is held for the whole test: the start does not wait for it."""

    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            async with env.sync.pusher.lock, asyncio.timeout(8):
                assert await env.sync.pusher.confirmations.outcome(sid) == CONFIRMED

    run(body)


@pytest.mark.parametrize(("hub_state", "outcome"), [("failed", "failed"), ("stopping", "stopping"), (None, WITHDRAWN)])
def test_a_session_the_hub_withdrew_meanwhile_is_not_confirmed(
    harness: Harness, hub_state: str | None, outcome: str
) -> None:
    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            env.hub.reject = lambda item: "request_invalid" if item["item_kind"] == "session_transition" else None
            env.hub.hub_state = lambda _item: hub_state
            async with asyncio.timeout(8):
                assert await env.sync.pusher.confirmations.outcome(sid) == outcome
            assert env.sync.pusher.rejected == 0  # the refusal is counted and followed with the item of the queue

    run(body)


@pytest.mark.parametrize(
    ("sessions", "outcome"),
    [(["vm_ready"], CONFIRMED), (["stopping"], "stopping"), ([], WITHDRAWN)],
)
def test_after_a_lost_answer_the_device_state_decides(harness: Harness, sessions: list[str], outcome: str) -> None:
    """The hub took the steps and its answer was lost: the next request is `replayed`, which confirms nothing, because
    the hub may have ended the session in between. The step is sent again only after a wait without an answer."""

    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            pusher = env.sync.pusher
            pusher.confirmations.ask_s = 0.2
            env.hub.tamper = ["body_changed", "unsigned"]  # the answers to the first request and to the first read
            listed = [{**fixture_session(), "session_id": sid, "state": state} for state in sessions]
            env.hub.device_state = {**env.hub.active_state(), "sessions": listed}
            async with asyncio.timeout(20):
                assert await pusher.confirmations.outcome(sid) == outcome
            assert len(sent_ahead(env)) == 2
            assert f"start_ahead_failed session_id={sid}" in env.log()
            assert f"start_ahead session_id={sid} items=2 status=replayed" in env.log()

    run(body)


def fixture_session() -> dict[str, Any]:
    """A session of the device state as the contract's fixture shows it."""
    found = json.loads((CONTRACTS / "fixtures/api/device-state.response/valid/basic.json").read_text())
    return dict(found["sessions"][0])


def test_nothing_goes_ahead_to_a_hub_that_does_not_name_it(harness: Harness) -> None:
    """A new runner at an old hub: no such request is sent, and the start is confirmed with the queue as before."""

    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            env.hub.knows_ahead = False
            env.hub.stores = None
            env.sync.take({})
            waiting = asyncio.ensure_future(env.sync.pusher.confirmations.outcome(sid))
            await asyncio.sleep(0.05)
            assert not waiting.done()
            assert sent_ahead(env) == []
            await env.sync.pusher.drain()
            assert await waiting == CONFIRMED

    run(body)


def test_a_hub_rolled_back_meanwhile_leaves_the_start_to_the_queue(harness: Harness) -> None:
    """The newest device state still names it: the refusal is logged and costs the start nothing."""

    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            env.hub.knows_ahead = False
            env.hub.stores = None
            waiting = asyncio.ensure_future(env.sync.pusher.confirmations.outcome(sid))
            async with asyncio.timeout(8):
                while "start_ahead_failed" not in env.log():
                    await asyncio.sleep(0.01)
            assert not waiting.done()
            await env.sync.pusher.drain()
            assert await waiting == CONFIRMED
            assert f"start_ahead_failed session_id={sid} error=request_invalid" in env.log()

    run(body)


def test_the_order_within_a_session_is_kept(harness: Harness) -> None:
    """`starting` names the steps of one session in their order, whatever lies between them, and nothing while the
    start is not that far, another transition of the session waits, or the hub acknowledged them."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            sid, other = uuid(), uuid()
            key = env.sync.storage_key

            async def found(session: str, after: int = 0) -> list[tuple[int, str]]:
                async with env.pool.connection() as conn:
                    items = await outbox.starting(conn, key, after, session, batch=1)
                return [(item.origin_seq, item.body["state"]) for item in items]

            await env.enqueue("session_transition", step(other, "vm_assigning"))
            await env.enqueue("session_transition", step(sid, "vm_assigning"))
            assert await found(sid) == []  # no `vm_ready` yet
            await env.enqueue("metrics", fixture_body("metrics"))
            await env.enqueue("session_transition", step(sid, "vm_ready", 2))
            assert await found(sid) == [(2, "vm_assigning"), (4, "vm_ready")]
            assert await found(sid, after=2) == [(4, "vm_ready")]  # the hub has the first step
            assert await found(sid, after=4) == []
            assert await found(other) == []
            await env.enqueue("session_transition", step(other, "suspended"))
            await env.enqueue("session_transition", step(other, "vm_ready", 2))
            assert await found(other) == []  # a transition of the session between the steps
            await env.enqueue("session_transition", step(sid, "failed", 3, reason="stalled"))
            assert await found(sid) == []  # the start ended here meanwhile

    run(body)


def test_steps_the_hub_has_acknowledged_are_not_sent_ahead(harness: Harness) -> None:
    """The position is known and nothing of the start lies behind it."""

    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            env.hub.stores = None
            await env.sync.pusher.drain()
            requests = len(env.hub.requests)
            await env.sync.pusher.start_ahead(sid)
            assert len(env.hub.requests) == requests
            assert "start_ahead" not in env.log()

    run(body)


@pytest.mark.parametrize("fault", ["missing", "number", "status", "reseal", "no list", "no object"])
def test_a_signed_answer_that_does_not_fit_the_steps_confirms_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """The signature holds and the results do not name each step once: the start waits for the queue."""

    def broken(results: list[dict[str, Any]]) -> Any:
        first, second = results
        return {
            "missing": [second],
            "number": [first, {**second, "origin_seq": second["origin_seq"] + 1}],
            "status": [first, {**second, "status": "done"}],
            "reseal": [first, {**second, "status": "reseal"}],
            "no list": {"results": results},
            "no object": [first, "ok"],
        }[fault]

    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            answer = env.hub.ahead

            def ahead(items: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
                status, found = answer(items)
                return status, {**found, "results": broken(found["results"])}

            monkeypatch.setattr(env.hub, "ahead", ahead)
            waiting = asyncio.ensure_future(env.sync.pusher.confirmations.outcome(sid))
            async with asyncio.timeout(8):
                while "start_ahead_failed" not in env.log():
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert not waiting.done()
            assert f"start_ahead_failed session_id={sid} error=HubTransportError" in env.log()
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    run(body)


def test_a_position_not_known_yet_sends_nothing_ahead(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            env.sync.take({"starts_ahead": True})
            await env.enqueue("session_transition", step(sid, "vm_ready"))
            await env.sync.pusher.start_ahead(sid)
            assert env.hub.requests == []
            env.sync.take({"starts_ahead": 1})  # only `true` counts
            assert env.sync.pusher.starts_ahead is False

    run(body)

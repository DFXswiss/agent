"""U-RUN-outbox-steps-ahead (ADR-048, a start passes the backlog): the steps of a start after `vm_ready` go to the hub
ahead of the outbox as well, up to `prompt_delivering` or the `failed` that ends the start
(`agent_runner.sync.starts`). The first turn goes with the outbox, which keeps every step and its order."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from agent_runner.sessions import records
from agent_runner.sync import outbox
from agent_runner.sync.outbox import StoredItem
from agent_runner.sync.starts import Starts

from .conftest import Env, Harness, run, uuid
from .test_outbox import fixture_body
from .test_push import adopt, enqueue_many
from .test_start_ahead import outbox_position, sent_ahead, step

BOTH = {"starts_ahead": True, "start_steps_ahead": True}
LATER = ("sandbox_ready", "agent_starting", "prompt_delivering")
STEPS = ("vm_assigning", "vm_ready", *LATER)
ALL = (*STEPS, "working")
OLDER = 30
"""Items in front of the start."""


async def until(holds: Callable[[], bool]) -> None:
    async with asyncio.timeout(8):
        while not holds():
            await asyncio.sleep(0.01)


async def session_row(env: Env, session: str) -> None:
    async with env.pool.connection() as conn, conn.transaction():
        await records.insert(
            conn,
            session_id=session,
            task_id=uuid(),
            org_id=uuid(),
            wg_id=uuid(),
            parent_id=None,
            depth=0,
            owner_id=uuid(),
            created_at=datetime.now(UTC),
        )


async def advance(env: Env, session: str, *states: str) -> None:
    """The steps as the session area writes them: the row and its transition in one transaction, then the wake."""
    for state in states:
        async with env.pool.connection() as conn, conn.transaction():
            reason = "sandbox_failed" if state == "failed" else None
            at = f"2027-01-01T12:00:{records.START_CHAIN.index(state) if state in records.START_CHAIN else 30:02d}.000Z"
            moved = await records.advance(conn, env.sync, session, state, at=at, reason=reason)
            assert moved is not None
        env.sync.pusher.notify()


@asynccontextmanager
async def following(env: Env, *, older: int = OLDER) -> AsyncIterator[str]:
    """A followed start behind `older` items, without the push of the queue, so only what goes ahead is sent."""
    await adopt(env)
    env.sync.take(BOTH)
    await enqueue_many(env, "metrics", [fixture_body("metrics")] * older)
    sid = uuid()
    await session_row(env, sid)
    env.sync.pusher.confirmations.begin(sid)
    loop = asyncio.ensure_future(env.sync.pusher.starts.run())
    try:
        yield sid
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)


def told(env: Env) -> list[str]:
    """The states that went ahead, each once, in the order the hub got them first."""
    return list(dict.fromkeys(state for push in sent_ahead(env) for _seq, state in push))


def test_the_steps_reach_the_hub_before_the_backlog_and_the_turn_with_it(harness: Harness) -> None:
    """A turn ahead of its end would read as work for as long as the end waits (E-106)."""

    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            await advance(env, sid, "vm_assigning", "vm_ready")
            await asyncio.sleep(0.05)
            assert sent_ahead(env) == []  # these two belong to the wait for the hub (`sync.confirm`)
            for count, state in enumerate(LATER, start=3):
                await advance(env, sid, state)
                await until(lambda expected=STEPS[:count]: tuple(told(env)) == expected)  # type: ignore[misc]
            await advance(env, sid, "working", "idle")
            await until(lambda: sid not in env.sync.pusher.starts._told)
            assert tuple(told(env)) == STEPS
            assert (env.hub.last, await outbox_position(env)) == (0, 0)
            # the queue brings everything once and in its order
            await env.sync.pusher.drain()
            assert [item["origin_seq"] for item in env.hub.items()] == list(range(1, OLDER + len(ALL) + 2))
            assert env.sync.pusher.rejected == 0

    run(body)


def test_a_failed_start_reaches_the_hub_before_the_backlog(harness: Harness) -> None:
    """Also one that fails before its VM is ready: a parent waits for it all the same."""

    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            await advance(env, sid, "vm_assigning", "failed")
            await until(lambda: told(env) == ["vm_assigning", "failed"])

    run(body)


def test_without_older_items_the_queue_alone_brings_the_steps(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env, following(env, older=0) as sid:
            await advance(env, sid, *ALL)
            await asyncio.sleep(0.1)
            assert sent_ahead(env) == []

    run(body)


@pytest.mark.parametrize("first", [0, 2])
def test_items_between_the_steps_hold_none_of_them_back(harness: Harness, first: int) -> None:
    """The queue stands directly before the first step that waits, and the backlog lies behind that step."""

    async def body() -> None:
        async with harness.env() as env, following(env, older=0) as sid:
            env.sync.take({"starts_ahead": True})
            await advance(env, sid, *ALL[:first])
            if first:
                await env.sync.pusher.drain()
            await advance(env, sid, ALL[first])
            await enqueue_many(env, "metrics", [fixture_body("metrics")] * OLDER)
            await advance(env, sid, *ALL[first + 1 :])
            env.sync.take(BOTH)
            await until(lambda: tuple(told(env)) == STEPS[first:])

    run(body)


def prompt_end(action: str, task: str | None, session: str | None) -> dict[str, Any]:
    """The audit item of a prompt the device withdrew or the guest refused (or of a tool it denied)."""
    named = {"task_id": task, "session_id": session}
    result, detail = {
        "session.prompt_withdrawn": ("ok", {}),
        "session.prompt_refused": ("rejected", {"reason": "delivery_failed"}),
        "hook.denied": ("denied", {"tool": "Bash", "rule": 2}),
    }[action]
    body = {"action": action, "result": result, "target_kind": "event", "target_id": uuid(), "detail": detail}
    return {**body, **{key: value for key, value in named.items() if value is not None}}


def refused_instruction(session: str) -> dict[str, Any]:
    at = "2027-01-01T12:00:00.000Z"
    return {"operation_id": uuid(), "session_id": session, "step": "refused", "at": at, "code": "not_found"}


async def task_of(env: Env, session: str) -> str:
    async with env.pool.connection() as conn:
        found = await records.get(conn, session)
    assert found is not None
    return found.task_id


def report(name: str, task: str, session: str) -> tuple[str, dict[str, Any]]:
    """An item the hub needs before the failure of the start."""
    withdrawn = "session.prompt_withdrawn"
    return {
        "withdrawn": ("audit", prompt_end(withdrawn, task, session)),
        "withdrawn of another session": ("audit", prompt_end(withdrawn, task, uuid())),
        "withdrawn of no session": ("audit", prompt_end(withdrawn, None, None)),
        "prompt refused": ("audit", prompt_end("session.prompt_refused", task, session)),
        "instruction refused": ("child_prompt", refused_instruction(session)),
        "access refused": ("access_refused", {"session_id": session, "seq": 1, "reason": "unreadable"}),
    }[name]


async def write(env: Env, session: str, *events: str) -> None:
    for event in events:
        if event in records.STATES:
            await advance(env, session, event)
        else:
            await env.enqueue(*report(event, await task_of(env, session), session))


FOUR = STEPS[:4]
ORDERS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "the start goes on": (STEPS[:3], STEPS[3:], STEPS),
    "its first turn runs": (STEPS, ("working",), STEPS),
    "its first turn is over": (STEPS, ("working", "idle"), STEPS),
    "its second turn runs": (STEPS, ("working", "idle", "working"), STEPS),
    "it fails after its first turn began": (STEPS, ("working", "failed"), STEPS),
    "it is stopped": (FOUR, ("stopping", "stopped"), FOUR),
    "the start fails": (FOUR, ("failed",), (*FOUR, "failed")),
    "a report follows the failure": (FOUR, ("failed", "withdrawn"), (*FOUR, "failed")),
    **{
        f"{name}, then the start fails": (FOUR, (name, "failed"), FOUR)
        for name in (
            "withdrawn",
            "withdrawn of another session",
            "withdrawn of no session",
            "prompt refused",
            "instruction refused",
            "access refused",
        )
    },
}
"""What happened -> the events that wait first, those that come later, and the states that go ahead (ADR-048)."""
MOMENTS = ("waiting", "after the read", "during the request", "answered", "answer lost", "queue caught up", "restarted")
"""When the later events are committed, seen from the request with the first ones."""


@pytest.mark.parametrize("moment", MOMENTS)
@pytest.mark.parametrize("order", ORDERS)
def test_what_goes_ahead_depends_on_the_order_of_the_events_alone(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, order: str, moment: str
) -> None:
    """Every order of events at every moment: never a turn or what follows it, so the hub reads no session as working
    whose end still waits (E-106), and never a failure before what the hub needs for it."""
    first, later, ahead = ORDERS[order]

    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            starts, pusher = env.sync.pusher.starts, env.sync.pusher
            env.sync.take({"starts_ahead": True})
            await write(env, sid, *first)
            left = list(later)

            async def rest() -> None:
                events = tuple(left)
                left.clear()
                await write(env, sid, *events)

            read, send = outbox.start_steps, pusher._send_ahead

            async def read_then(*args: Any) -> list[StoredItem]:
                found = await read(*args)
                await rest()
                return found

            async def send_then(*args: Any) -> None:
                await send(*args)
                await rest()

            if moment == "waiting":
                await rest()
            elif moment == "after the read":
                monkeypatch.setattr(outbox, "start_steps", read_then)
            elif moment == "during the request":
                monkeypatch.setattr(pusher, "_send_ahead", send_then)
            elif moment in ("answer lost", "queue caught up"):
                starts.again_s = 0.5
                env.hub.tamper = ["unsigned"]
            starts.follow(sid)
            env.sync.take(BOTH)
            await until(lambda: bool(sent_ahead(env)))
            if moment in ("answer lost", "queue caught up"):
                await until(lambda: f"start_ahead_failed session_id={sid}" in env.log())
            if moment == "queue caught up":
                await pusher.drain()
                await enqueue_many(env, "metrics", [fixture_body("metrics")] * OLDER)
            if moment == "restarted":
                await until(lambda: not starts._sending)
                starts._told.clear()
                starts._taken_up = False
            await rest()
            if moment == "restarted":
                env.sync.take({**BOTH, "sessions": [{"session_id": sid, "state": first[-1]}]})
            await until(lambda: tuple(told(env)) == ahead)
            await until(lambda: not starts._sending and (sid not in starts._told or later[-1] in STEPS))
            assert not left
            assert tuple(told(env)) == ahead

    run(body)


def test_the_prompts_of_others_and_a_later_report_hold_nothing_back(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            env.sync.take({"starts_ahead": True})
            await env.enqueue("audit", prompt_end("session.prompt_withdrawn", uuid(), uuid()))
            await env.enqueue("audit", prompt_end("hook.denied", await task_of(env, sid), sid))
            await env.enqueue("child_prompt", refused_instruction(uuid()))
            await env.enqueue("access_refused", {"session_id": uuid(), "seq": 1, "reason": "unreadable"})
            await advance(env, sid, *STEPS, "failed")
            await env.enqueue("audit", prompt_end("session.prompt_withdrawn", await task_of(env, sid), sid))
            env.sync.take(BOTH)
            await until(lambda: tuple(told(env)) == (*STEPS, "failed"))

    run(body)


def test_a_lost_answer_sends_the_steps_again(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            env.sync.pusher.starts.again_s = 0.05
            env.hub.tamper = ["unsigned"]
            await advance(env, sid, *ALL[:3])
            await until(lambda: f"start_ahead session_id={sid} items=3 status=replayed" in env.log())
            assert f"start_ahead_failed session_id={sid}" in env.log()
            assert sent_ahead(env)[0] == sent_ahead(env)[1]

    run(body)


def test_an_older_hub_gets_only_the_steps_it_takes(harness: Harness) -> None:
    """The newer field is missing: nothing goes ahead, and a start that is past its first turn is forgotten."""

    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            env.sync.take({"starts_ahead": True})
            await advance(env, sid, *ALL)
            await asyncio.sleep(0.05)
            env.sync.take({**BOTH, "start_steps_ahead": 1})  # only `true` counts
            await asyncio.sleep(0.05)
            assert sent_ahead(env) == []
            assert env.sync.pusher.starts.enabled is False

    run(body)


@pytest.mark.parametrize("since", [(), ("working",), ("working", "idle"), ("working", "failed")])
def test_a_daemon_takes_up_the_starts_an_earlier_one_left(harness: Harness, since: tuple[str, ...]) -> None:
    """Their steps wait in the outbox. What the session did after its start stays there."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            await enqueue_many(env, "metrics", [fixture_body("metrics")] * OLDER)
            sid, resting = uuid(), uuid()
            for session in (sid, resting):
                await session_row(env, session)
            await advance(env, sid, *STEPS, *since)
            await env.enqueue("session_transition", step(resting, "working"))  # a later turn, no start
            loop = asyncio.ensure_future(env.sync.pusher.starts.run())
            env.sync.take(BOTH)
            await until(lambda: bool(sent_ahead(env)))
            await asyncio.sleep(0.05)
            assert sent_ahead(env) == [[(OLDER + place, state) for place, state in enumerate(STEPS, start=1)]]
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)

    run(body)


def test_a_daemon_takes_up_a_start_of_which_only_the_failure_waits(harness: Harness) -> None:
    """The hub has the steps before it and names the session in its start. The failure of a session that is past its
    start stays in the queue."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            sid, later, gone = uuid(), uuid(), uuid()
            for session in (sid, later):
                await session_row(env, session)
            await advance(env, sid, *STEPS)
            await advance(env, later, *ALL, "idle")
            await env.sync.pusher.drain()
            stored = env.hub.last
            await enqueue_many(env, "metrics", [fixture_body("metrics")] * OLDER)
            await advance(env, later, "failed")
            await advance(env, sid, "failed")
            loop = asyncio.ensure_future(env.sync.pusher.starts.run())
            listed = {sid: "prompt_delivering", later: "idle", gone: "vm_ready"}
            sessions = [{"session_id": session, "state": state} for session, state in listed.items()]
            env.sync.take({**BOTH, "sessions": sessions})
            await until(lambda: env.sync.pusher.starts._taken_up and not env.sync.pusher.starts._told)
            assert sent_ahead(env) == [[(stored + OLDER + 2, "failed")]]
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)

    run(body)


def test_the_push_loop_runs_it_and_ends_it(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.sync.take(BOTH)
            env.hub.stores = 0  # the queue stands still
            await enqueue_many(env, "metrics", [fixture_body("metrics")] * OLDER)
            sid = uuid()
            await session_row(env, sid)
            env.sync.pusher.confirmations.begin(sid)
            stopping = asyncio.Event()
            pushing = asyncio.ensure_future(env.sync.pusher.run(stopping))
            await advance(env, sid, *ALL)
            await until(lambda: tuple(told(env)) == STEPS)
            stopping.set()
            env.sync.pusher.notify()
            async with asyncio.timeout(8):
                await pushing

    run(body)


def test_a_position_not_known_yet_and_a_stopped_push_send_nothing(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            pusher = env.sync.pusher
            assert await pusher.steps_ahead(uuid()) is False
            assert await pusher._starts_left() is None
            pusher.fatal = "origin_seq_conflict"
            assert await pusher.steps_ahead(uuid()) is False
            assert env.hub.requests == []

    run(body)


def test_the_order_within_a_session_is_kept() -> None:
    sid = uuid()

    def leading(*states: str, **extra: Any) -> list[object]:
        items = [
            StoredItem(seq, "session_transition", step(sid, state, seq, **extra), None)
            for seq, state in enumerate(states, start=1)
        ]
        return [item.body["state"] for item in outbox.passing(items, sid, None)]

    assert leading(*STEPS) == leading(*ALL) == leading(*ALL, "idle") == leading(*ALL, "failed") == [*STEPS]
    assert leading(*STEPS, "failed") == [*STEPS, "failed"]
    assert leading("working", "failed") == []
    assert leading("prompt_delivering", "failed") == ["prompt_delivering", "failed"]
    assert leading("sandbox_ready", "stopping", "stopped") == ["sandbox_ready"]
    assert leading("idle", "failed") == []
    assert leading("resuming") == leading("resuming", "working", "idle") == []  # a resume keeps its place
    assert leading(*STEPS, "suspended", "resuming") == [*STEPS]
    assert leading("agent_starting", "sandbox_ready", "working") == ["agent_starting"]  # never out of order
    assert leading("sandbox_ready", resync=True) == []


def test_the_end_of_the_loop_ends_a_request_on_its_way() -> None:
    async def body() -> None:
        ended: list[str] = []

        async def states(ids: Collection[str]) -> dict[str, str]:
            return dict.fromkeys(ids, "working")

        async def begun() -> list[str]:
            return ["s"]

        async def send(session: str) -> bool:
            sending.set()
            try:
                await asyncio.Event().wait()
            finally:
                ended.append(session)
            return True

        sending = asyncio.Event()
        starts = Starts(states=states, begun=begun, send=send, line=ended.append)
        loop = asyncio.ensure_future(starts.run())
        starts.take(True)
        async with asyncio.timeout(8):
            await sending.wait()
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        assert ended == ["s"]

    run(body)


def test_a_start_that_begins_during_a_read_is_still_followed() -> None:
    """The answer of that read does not know it, which is no sign that the store lacks it."""

    async def body() -> None:
        reading, go_on = asyncio.Event(), asyncio.Event()
        sent: list[str] = []

        async def states(ids: Collection[str]) -> dict[str, str]:
            answer = dict.fromkeys(ids, "sandbox_ready")
            if not reading.is_set():
                reading.set()
                await go_on.wait()
            return answer

        async def begun() -> list[str]:
            return []

        async def send(session: str) -> bool:
            sent.append(session)
            return True

        starts = Starts(states=states, begun=begun, send=send, line=sent.append)
        starts.follow("a")
        loop = asyncio.ensure_future(starts.run())
        starts.take(True)
        async with asyncio.timeout(8):
            await reading.wait()
        starts.follow("b")
        go_on.set()
        starts.notify()
        await until(lambda: sorted(sent) == ["a", "b"])
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)

    run(body)


def test_a_start_the_hub_named_before_the_store_had_it_is_still_followed() -> None:
    """The device state lists it, the read does not find it, and the start is written and followed meanwhile."""

    async def body() -> None:
        reading, go_on = asyncio.Event(), asyncio.Event()
        sent: list[str] = []

        async def states(ids: Collection[str]) -> dict[str, str]:
            if not reading.is_set():
                reading.set()
                await go_on.wait()
                return {}
            return dict.fromkeys(ids, "sandbox_ready")

        async def begun() -> list[str]:
            return []

        async def send(session: str) -> bool:
            sent.append(session)
            return True

        starts = Starts(states=states, begun=begun, send=send, line=sent.append)
        loop = asyncio.ensure_future(starts.run())
        starts.take(True, ["s"])
        async with asyncio.timeout(8):
            await reading.wait()
        starts.follow("s")
        go_on.set()
        await asyncio.sleep(0.05)
        starts.notify()
        await until(lambda: sent == ["s"])
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)

    run(body)


def test_an_unreadable_store_is_asked_again_and_a_session_it_lacks_is_forgotten() -> None:
    """The loop outlives a failed read."""

    async def body() -> None:
        lines: list[str] = []
        asked: list[list[str]] = []

        async def states(ids: Collection[str]) -> dict[str, str]:
            asked.append(list(ids))
            if len(asked) == 1:
                raise psycopg.OperationalError("gone")
            return {}

        async def begun() -> list[str]:
            return []

        async def send(_session: str) -> bool:
            raise AssertionError("nothing to send")

        starts = Starts(states=states, begun=begun, send=send, line=lines.append, again_s=0.01)
        starts.follow("s")
        loop = asyncio.ensure_future(starts.run())
        starts.take(True)
        await until(lambda: len(asked) == 2)
        starts.notify()
        await asyncio.sleep(0.05)
        assert asked == [["s"], ["s"]]
        assert lines == ["starts_unread error=OperationalError"]
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)

    run(body)

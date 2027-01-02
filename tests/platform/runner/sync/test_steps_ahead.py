"""U-RUN-outbox-steps-ahead (ADR-048, a start passes the backlog): the steps of a start after `vm_ready` go to the hub
ahead of the outbox as well, up to `working` or the `failed` that ends the start (`agent_runner.sync.starts`). The
outbox keeps them and its order."""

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
ALL = ("vm_assigning", "vm_ready", *LATER, "working")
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


def test_the_first_turn_reaches_the_hub_before_the_backlog(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            await advance(env, sid, "vm_assigning", "vm_ready")
            await asyncio.sleep(0.05)
            assert sent_ahead(env) == []  # these two belong to the wait for the hub (`sync.confirm`)
            for count, state in enumerate((*LATER, "working"), start=3):
                await advance(env, sid, state)
                await until(lambda expected=ALL[:count]: tuple(told(env)) == expected)  # type: ignore[misc]
            await advance(env, sid, "idle")
            await asyncio.sleep(0.05)
            assert "idle" not in told(env)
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
            await until(lambda: tuple(told(env)) == ALL[first:])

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


@pytest.mark.parametrize("last", ["working", "failed"])
@pytest.mark.parametrize("report", ["withdrawn", "of another session", "of no session", "refused", "instruction"])
def test_the_first_turn_never_passes_the_end_of_a_prompt(harness: Harness, last: str, report: str) -> None:
    """The hub counts the oldest prompt it knows of as the one the turn began with: it must know first that the prompt
    is gone. The steps before go ahead all the same."""

    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            task = await task_of(env, sid)
            withdrawn = "session.prompt_withdrawn"
            kind, item = {
                "withdrawn": ("audit", prompt_end(withdrawn, task, sid)),
                "of another session": ("audit", prompt_end(withdrawn, task, uuid())),
                "of no session": ("audit", prompt_end(withdrawn, None, None)),
                "refused": ("audit", prompt_end("session.prompt_refused", task, sid)),
                "instruction": ("child_prompt", refused_instruction(sid)),
            }[report]
            await advance(env, sid, "vm_assigning", "vm_ready", "sandbox_ready")
            await env.enqueue(kind, item)
            await advance(env, sid, "agent_starting", "prompt_delivering", last)
            await until(lambda: sid not in env.sync.pusher.starts._told)
            assert tuple(told(env)) == ALL[:5]
            await env.sync.pusher.drain()
            sent = [entry["body"].get("state") for entry in env.hub.items() if entry["item_kind"] != "metrics"]
            assert sent == [*ALL[:3], None, *ALL[3:5], last]

    run(body)


@pytest.mark.parametrize(("last", "ahead"), [("failed", ALL[:3]), ("working", (*ALL[:3], "working"))])
def test_a_failure_never_passes_the_refusal_of_the_model_access(
    harness: Harness, last: str, ahead: tuple[str, ...]
) -> None:
    """By the refusal the hub chooses the device of the next attempt; a turn that began needs it no more."""

    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            await advance(env, sid, *ALL[:3])
            for session in (uuid(), sid):
                await env.enqueue("access_refused", {"session_id": session, "seq": 1, "reason": "unreadable"})
            await advance(env, sid, last)
            await until(lambda: sid not in env.sync.pusher.starts._told)
            assert tuple(told(env)) == ahead

    run(body)


def test_the_prompts_of_others_and_a_later_report_hold_nothing_back(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            env.sync.take({"starts_ahead": True})
            await env.enqueue("audit", prompt_end("session.prompt_withdrawn", uuid(), uuid()))
            await env.enqueue("audit", prompt_end("hook.denied", await task_of(env, sid), sid))
            await env.enqueue("child_prompt", refused_instruction(uuid()))
            await advance(env, sid, *ALL)
            await env.enqueue("audit", prompt_end("session.prompt_withdrawn", await task_of(env, sid), sid))
            env.sync.take(BOTH)
            await until(lambda: tuple(told(env)) == ALL)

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


@pytest.mark.parametrize(("since", "sent"), [((), ALL), (("idle",), ALL[:-1]), (("idle", "working"), ALL[:-1])])
def test_a_daemon_takes_up_the_starts_an_earlier_one_left(
    harness: Harness, since: tuple[str, ...], sent: tuple[str, ...]
) -> None:
    """Their steps wait in the outbox. A first turn that ended since is no work any more: the hub would read a session
    that rests as working until the queue brings the end (E-106)."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            await enqueue_many(env, "metrics", [fixture_body("metrics")] * OLDER)
            sid, resting = uuid(), uuid()
            for session in (sid, resting):
                await session_row(env, session)
            await advance(env, sid, *ALL, *since)
            await env.enqueue("session_transition", step(resting, "working"))  # a later turn, no start
            loop = asyncio.ensure_future(env.sync.pusher.starts.run())
            env.sync.take(BOTH)
            await until(lambda: bool(sent_ahead(env)))
            await asyncio.sleep(0.05)
            assert sent_ahead(env) == [[(OLDER + place, state) for place, state in enumerate(sent, start=1)]]
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)

    run(body)


@pytest.mark.parametrize("last", ["working", "failed"])
def test_a_daemon_takes_up_a_start_of_which_only_the_last_step_waits(harness: Harness, last: str) -> None:
    """The hub has the steps before it and names the session in its start. The same step of a session that is past its
    start stays in the queue."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            sid, later, gone = uuid(), uuid(), uuid()
            for session in (sid, later):
                await session_row(env, session)
            await advance(env, sid, *ALL[:5])
            await advance(env, later, *ALL, "idle")
            await env.sync.pusher.drain()
            stored = env.hub.last
            await enqueue_many(env, "metrics", [fixture_body("metrics")] * OLDER)
            await advance(env, later, last)
            await advance(env, sid, last)
            loop = asyncio.ensure_future(env.sync.pusher.starts.run())
            listed = {sid: "prompt_delivering", later: "idle", gone: "vm_ready"}
            sessions = [{"session_id": session, "state": state} for session, state in listed.items()]
            env.sync.take({**BOTH, "sessions": sessions})
            await until(lambda: env.sync.pusher.starts._taken_up and not env.sync.pusher.starts._told)
            assert sent_ahead(env) == [[(stored + OLDER + 2, last)]]
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)

    run(body)


def test_a_first_turn_that_ends_while_the_outbox_is_read_stays_there(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end is committed after the transitions were read and before the request: the runner knows then that the
    session rests (E-106)."""

    async def body() -> None:
        async with harness.env() as env, following(env) as sid:
            held = outbox._held

            async def ended_meanwhile(*args: Any) -> bool:
                found = await held(*args)
                await advance(env, sid, "idle")
                return found

            monkeypatch.setattr(outbox, "_held", ended_meanwhile)
            env.sync.take({"starts_ahead": True})
            await advance(env, sid, *ALL)
            env.sync.pusher.starts.follow(sid)
            env.sync.take(BOTH)
            await until(lambda: sid not in env.sync.pusher.starts._told)
            assert tuple(told(env)) == ALL[:-1]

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
            await until(lambda: "working" in told(env))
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
            assert await pusher._begun() is None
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
        return [item.body["state"] for item in outbox.leading_steps(items)]

    assert leading(*ALL) == [*ALL]
    assert leading(*ALL, "idle") == leading(*ALL, "idle", "working") == [*ALL[:-1]]  # that turn is over
    assert leading("working", "failed") == []
    assert leading("prompt_delivering", "failed") == ["prompt_delivering", "failed"]
    assert leading("sandbox_ready", "stopping", "stopped") == ["sandbox_ready"]
    assert leading("idle", "failed") == []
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

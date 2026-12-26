"""U-RUN-prompts: an instruction of a person sent to a paused session always arrives, exactly once and before a notice
of the platform (`contexts.obligations.notify`, the branch keeper's way of handing a notice before ADR-1316 P9a) -
also when the platform hands its notice at the same moment.

Red on the state before (measured 2026-12-02, release 45): the keeper resumed the paused session for its conflict
notice, the notice's turn was reported as a plain `working`, the hub counted it as the delivery of the waiting
instruction and listed that in `delivered_prompt_event_ids`, the device adopted it as `accepted` and dropped it without
a log line; the session then answered only the notice ("same four conflict files, I am waiting").
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.contexts import obligations
from agent_runner.github import watch
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.modes import drivers
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import queue, wake
from agent_runner.sessions import journal, records
from agent_runner.sessions.start import StartFailed

from ..reconcile.rig import Rig
from ..sessions.kit import OWNER, TASK, session_id
from .kit import add_prompt, pull, run, setup

AT = "2026-11-21T12:00:02.000Z"
NOTICE = session_id(70)
CONFLICT = "develop moved and no longer merges into the branch feature of pull request #1. Conflicting files (4): a, b."


def test_an_instruction_wakes_a_paused_session_while_the_platform_hands_a_notice(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        event_id = add_prompt(env, 1, "follow", text="Bitte weiter mit dem Review.")
        await pull(env)
        await pk.route(sid, 1, event_id)
        # the hub of the state before counted an earlier notice's turn and lists the instruction as delivered: a row
        # this device never handed over stays pending
        await pk.deliverer.apply_desired({"pending_prompts": [], "delivered_prompt_event_ids": {sid: [event_id]}})
        assert await pk.rows(sid) == {event_id: "pending"}
        # the delivery wakes the session for the instruction while the platform wants to hand over its notice
        delivered, noticed = await asyncio.gather(
            pk.deliverer.advance(sid), obligations.notify(pk.deliverer, sid, NOTICE, CONFLICT)
        )
        assert (delivered, noticed) == (None, False)  # the notice gives way, also for the resume
        assert [name for name in pk.guest.names() if name == "create_session"] == ["create_session"]  # resumed once
        assert pk.guest.sent() == [event_id]  # the instruction arrives, the notice does not overtake it
        for state in ("sandbox_ready", "agent_starting", "prompt_delivering"):
            await pk.journal(sid, state=state, at=AT)
        await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
        assert (await pk.row(event_id)).state == "accepted"
        # while the instruction's turn runs the notice waits; afterwards it follows
        assert not await obligations.notify(pk.deliverer, sid, NOTICE, CONFLICT)
        await pk.journal(sid, state="idle", at=AT)
        assert await obligations.notify(pk.deliverer, sid, NOTICE, CONFLICT)
        assert pk.guest.sent() == [event_id, NOTICE]
        assert pk.guest.speakers()[1] == obligations.LINE
        # the notice's turn is reported as the platform's: the hub never counts it as a delivered instruction
        await pk.journal(sid, state="prompt_accepted", prompt_id=NOTICE, at=AT)
        transitions = await pk.kit.transitions(sid)
        assert [item for item in transitions if item[0] == "working"] == [
            ("working", None),
            ("working", journal.PLATFORM_TURN),
        ]
        # exactly once: a later routing of the instruction changes nothing
        await pk.route(sid, 1, event_id)
        await pk.journal(sid, state="idle", at=AT)
        await pk.deliverer.advance(sid)
        assert pk.guest.sent() == [event_id, NOTICE]

    run(rig, body)


async def told_by_the_obligation(deliverer: Any, sid: str) -> bool:
    return await obligations.notify(deliverer, sid, NOTICE, CONFLICT)


async def told_by_the_watch(deliverer: Any, sid: str) -> bool:
    return await watch._hand(deliverer, sid, NOTICE, CONFLICT, None)


@pytest.mark.parametrize("tell", [told_by_the_obligation, told_by_the_watch])
def test_a_session_resumed_for_a_notice_leaves_resuming_and_takes_it(rig: Rig, tell: Any) -> None:
    """2026-12-26, three sessions that stayed `resuming` for 20 minutes until the hub failed them `stalled`: the notice
    of a conflict or a merge obligation resumed a suspended session without a reason, was held back because the session
    was `resuming`, and no later round took a `resuming` session. Through the real resume and journal: the resume
    carries `platform_wake`, the ready report makes the session `idle`, and the next round hands the notice over once.
    Red before: the session was still `resuming` after the ready report."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        assert not await tell(pk.deliverer, sid)  # resumed; its agent is not ready yet
        assert (await pk.session(sid)).state == "resuming"
        assert not await tell(pk.deliverer, sid)  # a round in between changes nothing and resumes nothing twice
        assert (pk.guest.names().count("create_session"), pk.guest.sent()) == (1, [])
        for state in ("sandbox_ready", "agent_starting", "prompt_delivering"):
            await pk.journal(sid, state=state, at=AT)
        assert (await pk.session(sid)).state == "idle"
        assert await pk.kit.transitions(sid) == [("resuming", records.PLATFORM_WAKE), ("idle", None)]
        assert await tell(pk.deliverer, sid)
        assert pk.guest.sent() == [NOTICE]

    run(rig, body)


@pytest.mark.parametrize("tell", [told_by_the_obligation, told_by_the_watch])
def test_a_notice_whose_resume_reached_no_guest_is_tried_again(rig: Rig, tell: Any) -> None:
    """The resume answers `retry` before its request went to a guest: the session goes back to `suspended`, and the next
    round resumes it again. Red before: it stayed `resuming`, which no later round takes."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        pk.guest.fail["health"] = GuestUnreachable("health")
        assert not await tell(pk.deliverer, sid)
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason) == ("suspended", None)
        del pk.guest.fail["health"]
        assert not await tell(pk.deliverer, sid)
        await pk.journal(sid, state="prompt_delivering", at=AT)
        assert await tell(pk.deliverer, sid)
        assert pk.guest.sent() == [NOTICE]

    run(rig, body)


def test_a_notices_resume_that_reached_no_guest_is_put_back_whoever_holds_the_lock(rig: Rig) -> None:
    """The lock's holder may be a wake that does not resume a `resuming` session: the notice's failed resume puts the
    session back to `suspended` all the same."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        pk.guest.fail["health"] = GuestUnreachable("health")
        async with pk.deliverer.lock(sid):
            assert not await wake.wake_aside(pk.deliverer, await pk.session(sid))
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)


@pytest.mark.parametrize("other", ["terminal", "notice"])
@pytest.mark.parametrize("order", ["succeeds_first", "still_runs"])
def test_a_failed_resume_never_undoes_another_one(rig: Rig, monkeypatch: Any, other: str, order: str) -> None:
    """The notice's resume moved the session to `resuming` and waits for the VM's guest; meanwhile a terminal, or a
    second notice, resumes the same session. The notice's attempt then reaches no guest: a session whose other resume
    succeeded, or still runs, stays `resuming` with a wake reason and is `idle` once its agent is ready. Red before:
    after the other one succeeded, the failed attempt put the live session back to `suspended`."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        resumer = pk.deliverer.resumer
        check = resumer.starter._check_guest
        waiting, fail, held, go = (asyncio.Event() for _ in range(4))
        calls = 0

        async def checked(guest: Any, desired: Any) -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                waiting.set()
                await fail.wait()
                raise StartFailed("guest_unreachable")
            held.set()
            await go.wait()
            await check(guest, desired)

        monkeypatch.setattr(resumer.starter, "_check_guest", checked)
        session = await pk.session(sid)
        first = asyncio.create_task(wake.wake_aside(pk.deliverer, session))
        await asyncio.wait_for(waiting.wait(), 10)
        if other == "terminal":  # its caller read the session before the notice moved it
            second = asyncio.create_task(resumer.wake(session))
        else:
            second = asyncio.create_task(resumer.wake(session, reason=records.PLATFORM_WAKE))
        await asyncio.wait_for(held.wait(), 10)
        if order == "succeeds_first":
            go.set()
            assert await second == "resumed"
        fail.set()
        assert not await first
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason in records.WAKE_REASONS) == ("resuming", True)
        go.set()
        assert await second == "resumed"
        assert pk.guest.names().count("create_session") == 1
        assert [state for state, _reason in await pk.kit.transitions(sid)] == ["resuming"]
        await pk.journal(sid, state="prompt_delivering", at=AT)
        assert (await pk.session(sid)).state == "idle"

    run(rig, body)


def test_the_last_of_two_failed_resumes_puts_the_session_back(rig: Rig, monkeypatch: Any) -> None:
    """Two resumes run and neither reaches a guest: the first to end leaves the session to the other, the last one puts
    it back to `suspended`, although it found the session `resuming` already."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        resumer = pk.deliverer.resumer
        gates = [(asyncio.Event(), asyncio.Event()) for _ in range(2)]
        calls = iter(gates)

        async def checked(_guest: Any, _desired: Any) -> None:
            reached, fail = next(calls)
            reached.set()
            await fail.wait()
            raise StartFailed("guest_unreachable")

        monkeypatch.setattr(resumer.starter, "_check_guest", checked)
        tasks = []
        for reached, _fail in gates:
            tasks.append(asyncio.create_task(wake.wake_aside(pk.deliverer, await pk.session(sid))))
            await asyncio.wait_for(reached.wait(), 10)
        gates[0][1].set()
        assert not await tasks[0]
        assert (await pk.session(sid)).state == "resuming"
        gates[1][1].set()
        assert not await tasks[1]
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason) == ("suspended", None)
        assert (resumer.active, resumer.opened) == ({}, set())

    run(rig, body)


def test_a_notice_gives_way_to_an_instruction_whose_routing_is_on_its_way(rig: Rig) -> None:
    """A prompt of the task is stored on the device, its routing (the hint) has not come yet: the notice waits."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        event_id = add_prompt(env, 1, "follow")
        await pull(env)
        assert not await obligations.notify(pk.deliverer, sid, NOTICE, CONFLICT)
        assert "create_session" not in pk.guest.names()  # never resumed for the notice
        async with env.pool.connection() as conn:
            assert await queue.unrouted_recent(conn, TASK, 60)
            assert not await queue.unrouted_recent(conn, session_id(71), 60)  # another task
        # once it is routed the delivery resumes the session for it
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert pk.guest.sent() == [event_id]
        # a stored prompt older than the period, or a withdrawn one, no longer holds the notice back
        older, withdrawn = add_prompt(env, 2, "old"), add_prompt(env, 3, "taken back")
        await pull(env)
        async with env.pool.connection() as conn:
            assert await queue.unrouted_recent(conn, TASK, 60)
            await conn.execute(
                "UPDATE runner.prompt_event SET received_at = now() - interval '2 minutes' WHERE event_id = %s",
                (older,),
            )
            assert await queue.withdraw(conn, withdrawn) is True
            assert not await queue.unrouted_recent(conn, TASK, 60)

    run(rig, body)


def test_a_notice_gives_way_to_a_delivery_that_holds_the_session(rig: Rig) -> None:
    """Nothing waits when the platform looks, but a delivery holds the session's lock when the notice would be handed
    over: the notice gives way, nothing is sent, and the next round hands the notice over."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="idle")
        lock = pk.deliverer.lock(sid)
        await lock.acquire()
        try:
            assert not await obligations.notify(pk.deliverer, sid, NOTICE, CONFLICT)
        finally:
            lock.release()
        assert pk.guest.sent() == []
        assert await obligations.notify(pk.deliverer, sid, NOTICE, CONFLICT)
        assert pk.guest.sent() == [NOTICE]

    run(rig, body)


def test_a_mode_wake_follows_a_waiting_instruction_and_is_the_platforms_turn(rig: Rig) -> None:
    """The wake of a working mode's driver is a prompt of the platform as well (review of PROMPT-UNDELIVERED): it never
    goes before a waiting instruction - while its routing is on its way the wake waits and never resumes the session
    for itself, and after a resume it follows the instruction - and its turn is reported as the platform's, so the hub
    never takes it for the delivery of the next instruction."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        event_id = add_prompt(env, 1, "follow", text="Bitte weiter.")
        await pull(env)
        ref = session_id(72)
        wake_id = stable_ping_id("mode.wake", ref)
        assert not await drivers.wake(env.context, sid, ref, OWNER)  # the instruction's routing is on its way
        assert pk.guest.sent() == []
        assert "create_session" not in pk.guest.names()  # never resumed for the wake
        assert any(f"wake_deferred session_id={sid}" in line for line in pk.lines)
        await pk.route(sid, 1, event_id)  # routed now: the delivery resumes the session for the instruction
        assert await drivers.wake(env.context, sid, ref, OWNER)
        assert [name for name in pk.guest.names() if name == "create_session"] == ["create_session"]  # resumed once
        assert pk.guest.sent() == [event_id, wake_id]  # the instruction first, the wake behind it
        for state in ("sandbox_ready", "agent_starting", "prompt_delivering"):
            await pk.journal(sid, state=state, at=AT)
        await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
        await pk.journal(sid, state="idle", at=AT)
        await pk.journal(sid, state="prompt_accepted", prompt_id=wake_id, at=AT)
        transitions = await pk.kit.transitions(sid)
        assert [item for item in transitions if item[0] == "working"][-2:] == [
            ("working", None),
            ("working", journal.PLATFORM_TURN),
        ]

    run(rig, body)


def test_a_mode_wake_to_a_working_session_follows_the_waiting_instruction(rig: Rig) -> None:
    """A turn runs and an instruction is routed to the session: the delivery hands it over at the next step, and the
    wake follows it, never before it."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="working")
        event_id = add_prompt(env, 1, "follow", text="Bitte weiter.")
        await pull(env)
        await pk.route(sid, 1, event_id)
        ref = session_id(73)
        assert await drivers.wake(env.context, sid, ref, OWNER)
        assert pk.guest.sent() == [event_id, stable_ping_id("mode.wake", ref)]

    run(rig, body)


def test_only_the_platforms_own_prompts_mark_a_turn(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session()
        async with env.pool.connection() as conn:
            for value in (None, 5, "not-an-id", NOTICE):
                assert not await journal.platform_prompt(conn, sid, value)
            await conn.execute(
                "INSERT INTO runner.platform_prompt (prompt_id, session_id, cause) VALUES (%s, %s, 'branch')",
                (NOTICE, sid),
            )
            assert await journal.platform_prompt(conn, sid, NOTICE)
            assert not await journal.platform_prompt(conn, session_id(2), NOTICE)  # another session's

    run(rig, body)

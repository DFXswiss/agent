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
from agent_runner.credentials import session_state as acting_state
from agent_runner.github import watch
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.modes import drivers
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import queue, session_state, wake
from agent_runner.sessions import journal, records
from agent_runner.sessions.consume import VmJournal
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


def test_each_notice_of_one_turn_is_settled_for_itself(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-5761: the guest accepts two notices in one turn and journals one `prompt_accepted` for each. Each is settled
    by its own record, also when the runner started again in between (every record here meets a new reader), a third
    one stays open, and the hub is told of one turn."""
    other, third = session_id(71), session_id(72)

    async def body(env: Any) -> None:
        pk = await setup(env)
        # the observer that settles a prompt of the platform runs before the delivery's, as in the daemon
        observers = [*acting_state.OBSERVERS, *session_state.OBSERVERS]
        monkeypatch.setattr(
            pk,
            "reader",
            lambda row: VmJournal(pk.kit.session_env, row, handlers=journal.HANDLERS, observers=observers),
        )
        sid = await pk.add_session(state="idle")
        for notice in (NOTICE, other, third):
            assert await watch._hand(pk.deliverer, sid, notice, CONFLICT, None)
        assert pk.guest.sent() == [NOTICE, other, third]

        async def settled() -> dict[str, bool]:
            found = await env.rows("SELECT prompt_id::text, accepted_at IS NOT NULL FROM runner.platform_prompt")
            return {str(prompt_id): bool(done) for prompt_id, done in found}

        await pk.journal(sid, state="prompt_accepted", prompt_id=NOTICE, at=AT)
        assert await settled() == {NOTICE: True, other: False, third: False}
        await pk.journal(sid, state="prompt_accepted", prompt_id=other, at=AT)
        assert await settled() == {NOTICE: True, other: True, third: False}
        working = [item for item in await pk.kit.transitions(sid) if item[0] == "working"]
        assert working == [("working", journal.PLATFORM_TURN)]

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


@pytest.mark.parametrize("first_fails", [False, True])
@pytest.mark.parametrize("second_fails", [False, True])
def test_two_resumes_of_a_session_never_undo_each_other(
    rig: Rig, monkeypatch: Any, first_fails: bool, second_fails: bool
) -> None:
    """A notice resumes the session without its lock, and a terminal that read it `suspended` as well resumes it
    meanwhile: one attempt runs at a time. A success stays, whichever attempt it was, and the guest gets one request;
    when both reach no guest the session is `suspended` again."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        resumer = pk.deliverer.resumer
        check = resumer.starter._check_guest
        waiting, go = asyncio.Event(), asyncio.Event()
        fails = iter([first_fails, second_fails])
        running = 0

        async def checked(guest: Any, desired: Any) -> None:
            nonlocal running
            running += 1
            assert running == 1
            try:
                waiting.set()
                await go.wait()
                if next(fails):
                    raise StartFailed("guest_unreachable")
                await check(guest, desired)
            finally:
                running -= 1

        monkeypatch.setattr(resumer.starter, "_check_guest", checked)
        session = await pk.session(sid)
        notice = asyncio.create_task(wake.wake_aside(pk.deliverer, session))
        await asyncio.wait_for(waiting.wait(), 10)
        terminal = asyncio.create_task(resumer.wake(session))
        await asyncio.sleep(0.05)
        go.set()
        assert await notice is not first_fails
        both = first_fails and second_fails
        assert await terminal == ("retry" if both else "resumed")
        assert pk.guest.names().count("create_session") == (0 if both else 1)
        stored = await pk.session(sid)
        if both:
            assert (stored.state, stored.resume_reason) == ("suspended", None)
            return
        assert (stored.state, stored.resume_reason in records.WAKE_REASONS) == ("resuming", True)
        await pk.journal(sid, state="prompt_delivering", at=AT)
        assert (await pk.session(sid)).state == "idle"

    run(rig, body)


@pytest.mark.parametrize("live", ["idle", "working"])
def test_a_delayed_resume_leaves_a_session_that_came_back_alone(rig: Rig, live: str) -> None:
    """The notice read the session `suspended`; a terminal then resumed it and its agent is ready before the notice's
    attempt goes on. The attempt changes nothing and asks no guest, also when none answers. Red before: it took the live
    session to `resuming` and, reaching no guest, back to `suspended` with its agent running."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        stale = await pk.session(sid)
        assert await pk.deliverer.wake_session(sid) == "resumed"
        await pk.journal(sid, state="prompt_delivering", at=AT)
        if live == "working":
            await pk.journal(sid, state="prompt_accepted", prompt_id=NOTICE, at=AT)
        before = await pk.kit.transitions(sid)
        pk.guest.fail["health"] = GuestUnreachable("health")
        assert await wake.wake_aside(pk.deliverer, stale)
        assert (await pk.session(sid)).state == live
        assert await pk.kit.transitions(sid) == before
        assert pk.guest.names().count("create_session") == 1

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

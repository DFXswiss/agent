"""U-RUN-prompts for the person's terminal on a session's pane (KONZEPT E-52, E-56; ADR-544): a turn of typed text is
reported `working` with the reason `typed_prompt` (the hub never counts it as a delivered instruction), a session a
terminal is attached to is not suspended for idleness, and a suspended main session is woken for a terminal without a
prompt."""

from __future__ import annotations

from typing import Any

from agent_runner.billing import pause
from agent_runner.prompts.resume import RESUMED
from agent_runner.sessions import journal
from agent_runner.terminal import attached

from ..reconcile.rig import Rig
from .kit import add_prompt, pull, run, setup

AT = "2026-11-21T12:00:02.000Z"
TYPED = "0193a000-0000-7000-8000-0000000000c1"


async def takes_a_waiting_terminal(env: Any) -> None:
    """The golden's guest has the change that suspends a session waiting in its terminal (ADR-544)."""
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = array_append(guest_changes, 'ADR-544')")


def test_a_typed_turn_is_reported_as_one_and_a_delivered_prompt_as_before(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="idle")
        child = await pk.add_session(2, state="idle", depth=1)
        event_id = add_prompt(env, 1, "follow")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)  # the delivered instruction
        await pk.journal(sid, state="idle", at=AT)
        await pk.journal(sid, state="prompt_accepted", prompt_id=TYPED, at=AT)  # text typed into the pane
        working = [item for item in await pk.kit.transitions(sid) if item[0] == "working"]
        assert working == [("working", None), ("working", journal.TYPED_TURN)]
        async with env.pool.connection() as conn:  # a prompt ID the guest did not form is no delivered prompt either
            assert await journal.turn_reason(conn, await pk.session(sid), 7) == journal.TYPED_TURN
        # a subagent's turns come from its main agent: never marked
        await pk.journal(child, state="prompt_accepted", prompt_id=TYPED, at=AT)
        assert ("working", None) in await pk.kit.transitions(child)

    run(rig, body)


def test_a_session_with_an_attached_terminal_is_not_suspended(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        await pk.deliverer.suspend_idle()
        env.clock.now += 3600
        with attached.held(sid):
            await pk.deliverer.suspend_idle()
            assert await pk.deliverer.pause([sid]) == {sid: False}
        assert ("control", (sid, "suspend")) not in pk.guest.calls
        assert (await pk.session(sid)).state == "idle"
        await pk.deliverer.suspend_idle()  # the person just left: the idle time counts from now
        assert (await pk.session(sid)).state == "idle"
        env.clock.now += 3600
        await pk.deliverer.suspend_idle()
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)


def test_a_session_waiting_in_its_terminal_is_suspended_like_an_idle_one(rig: Rig) -> None:
    """KONZEPT E-56: a main session that started (or was woken) without a prompt waits in `prompt_delivering`; with no
    open prompt and no terminal attached it is suspended after the idle time, so it holds no VM share for ever, and a
    window opened later wakes it again."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="prompt_delivering")
        await takes_a_waiting_terminal(env)
        await pk.deliverer.suspend_idle()
        env.clock.now += 3600
        with attached.held(sid):
            await pk.deliverer.suspend_idle()
        assert (await pk.session(sid)).state == "prompt_delivering"
        env.clock.now += 3600
        await pk.deliverer.suspend_idle()
        assert ("control", (sid, "suspend")) in pk.guest.calls
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)


def test_a_short_attach_between_two_rounds_restarts_the_idle_time(rig: Rig) -> None:
    """An attach that begins and ends between two rounds of the idle suspension still counts: the idle time restarts
    from that round, and the session is not suspended right after the person left."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        await pk.deliverer.suspend_idle()
        env.clock.now += 3600
        with attached.held(sid):
            pass  # attached and gone before the next round
        await pk.deliverer.suspend_idle()
        assert (await pk.session(sid)).state == "idle"
        env.clock.now += 3600
        await pk.deliverer.suspend_idle()
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)


def test_an_older_guest_keeps_a_session_waiting_in_its_terminal(rig: Rig) -> None:
    """A guest before ADR-544 refuses to suspend a session in `prompt_delivering`: the runner does not ask it (neither
    for idleness nor for a pause), so it is not refused again at every round."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="prompt_delivering")
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_changes = '{}'")
        await pk.deliverer.suspend_idle()
        env.clock.now += 3600
        await pk.deliverer.suspend_idle()
        assert await pk.deliverer.pause([sid]) == {sid: False}
        assert ("control", (sid, "suspend")) not in pk.guest.calls
        assert (await pk.session(sid)).state == "prompt_delivering"

    run(rig, body)


def test_a_pause_leaves_a_session_waiting_in_its_terminal_to_the_idle_time(rig: Rig) -> None:
    """The VM switch pauses `idle` sessions only (`vm/golden_switch.py` passes no other); a session waiting in its
    terminal is suspended by the idle time instead."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="prompt_delivering")
        await takes_a_waiting_terminal(env)
        assert await pk.deliverer.pause([sid]) == {sid: False}
        assert (await pk.session(sid)).state == "prompt_delivering"

    run(rig, body)


def test_a_suspended_main_session_is_woken_for_a_terminal(rig: Rig, monkeypatch: Any) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        suspended = await pk.add_session(state="suspended")
        idle = await pk.add_session(2, state="idle")
        child = await pk.add_session(3, state="suspended", depth=1)
        woken: list[str] = []

        async def resume(session: Any, amend: Any = None) -> str:
            woken.append(session.id)
            return RESUMED

        monkeypatch.setattr(pk.deliverer.resumer, "resume", resume)
        assert await pk.deliverer.wake_session(suspended) == RESUMED
        assert await pk.deliverer.wake_session(idle) is None  # nothing to wake
        assert await pk.deliverer.wake_session(child) is None  # a subagent is woken by its main agent
        assert await pk.deliverer.wake_session("0193a000-0000-7000-8000-0000000000ff") is None
        monkeypatch.setattr(pause, "deferred", lambda _env, _session: True)
        assert await pk.deliverer.wake_session(suspended) is None  # the credit is used up: it stays paused
        assert woken == [suspended]

    run(rig, body)

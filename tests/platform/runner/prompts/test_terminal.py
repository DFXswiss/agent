"""U-RUN-prompts for the person's terminal on a session's pane (KONZEPT E-52, E-56; ADR-544): a turn of typed text is
reported `working` with the reason `typed_prompt` (the hub never counts it as a delivered instruction), on a main
session as on a subagent's (E-56, change of 2026-12-04), a session a terminal is attached to is not suspended for
idleness, and a suspended main session is woken for a terminal without a prompt."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from agent_runner.billing import pause
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.prompts import wake as prompts_wake
from agent_runner.prompts.resume import RESUMED, RETRY, TERMINAL_WAKE
from agent_runner.sessions import journal
from agent_runner.sessions.records import PLATFORM_WAKE, TELEGRAM_WAKE
from agent_runner.subagents import instructions
from agent_runner.terminal import attached

from ..reconcile.rig import Rig
from ..sessions.kit import OTHER_VM, VM_MISSING
from .kit import add_prompt, pull, run, setup

AT = "2026-11-21T12:00:02.000Z"
TYPED = "0193a000-0000-7000-8000-0000000000c1"
INSTRUCTION = "0193a000-0000-7000-8000-0000000000c2"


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
        # a subagent (E-56, change of 2026-12-04): an instruction of its parent is no typed turn, text typed into its
        # pane is one
        async with env.pool.connection() as conn:
            await instructions.add(
                conn,
                operation_id=INSTRUCTION,
                child_id=child,
                parent_id=sid,
                actor_id=None,
                created_at=datetime.now(UTC),
                delivered_at=datetime.now(UTC),
            )
        await pk.journal(child, state="prompt_accepted", prompt_id=INSTRUCTION, at=AT)
        await pk.journal(child, state="idle", at=AT)
        await pk.journal(child, state="prompt_accepted", prompt_id=TYPED, at=AT)
        working = [item for item in await pk.kit.transitions(child) if item[0] == "working"]
        assert working == [("working", None), ("working", journal.TYPED_TURN)]
        async with env.pool.connection() as conn:
            assert await journal.turn_reason(conn, await pk.session(child), None) == journal.TYPED_TURN

    run(rig, body)


def test_a_child_started_before_its_instructions_is_no_typed_turn(rig: Rig) -> None:
    """A child older than the instructions table knows its first prompt only as the ID of the `subagent.request`
    operation that started it: that prompt is its parent's, not text typed into its pane."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="idle")
        child = await pk.add_session(2, state="idle", depth=1)
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, params, state, child_session_id)"
                " SELECT %s, s.id, s.task_id, s.wg_id, 'subagent.request', '{}'::jsonb, 'succeeded', %s"
                " FROM runner.session s WHERE s.id = %s",
                (INSTRUCTION, child, sid),
            )
            assert await journal.turn_reason(conn, await pk.session(child), INSTRUCTION) is None

    run(rig, body)


def test_a_session_woken_for_a_terminal_is_idle_once_its_agent_is_ready(rig: Rig) -> None:
    """A resumed session never enters the start chain again, so its guest's `prompt_delivering` is no transition and it
    stayed `resuming`: the window waited for a pane it never saw, and the hub's watchdog ended the session. A session
    woken for a terminal (`resume_reason` `terminal_wake`) becomes `idle` instead - a resumed agent without a prompt -,
    also when the window that woke it is gone by then; a resume for a prompt keeps the former course."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        woken = await pk.add_session(state="resuming")
        other = await pk.add_session(2, state="resuming")
        texted = await pk.add_session(3, state="resuming")
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET resume_reason = %s WHERE id = %s", (TERMINAL_WAKE, woken))
            # resumed by the Telegram bridge for a text (ADR-706): no prompt of the runner's queue follows either
            await conn.execute("UPDATE runner.session SET resume_reason = %s WHERE id = %s", (TELEGRAM_WAKE, texted))
        assert not attached.sessions()  # nobody is on it any more
        await pk.journal(woken, state="prompt_delivering", at=AT)
        await pk.journal(other, state="prompt_delivering", at=AT)
        await pk.journal(texted, state="prompt_delivering", at=AT)
        assert (await pk.session(woken)).state == "idle"
        assert ("idle", None) in await pk.kit.transitions(woken)
        assert (await pk.session(texted)).state == "idle"
        assert ("idle", None) in await pk.kit.transitions(texted)
        assert (await pk.session(other)).state == "resuming"

    run(rig, body)


def test_a_session_resumed_by_wake_vm_is_idle_once_its_agent_is_ready(rig: Rig) -> None:
    """ADR-1495 section 7 (monitor task #1635, 2026-12-17): `prompts.wake.wake_vm` resumes a suspended main session
    for a monitor run or a platform prompt - never a prompt of the runner's queue. It resumed with no reason, so the
    guest's report that the resumed agent is ready (`prompt_delivering`) was no transition and the session stayed
    `resuming`, while its monitor runs kept reporting, until the hub's watchdog failed it `stalled`. Now the resume
    carries `platform_wake`: the real resume through the guest, then the ready report makes it `idle`, and a platform
    prompt the guest types afterwards begins its turn (`working`)."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        async with pk.deliverer.lock(sid):
            row = await prompts_wake.wake_vm(pk.deliverer, sid)
        assert row is not None  # the VM runs: the monitor's run or the platform prompt goes to it
        assert (await pk.session(sid)).state == "resuming"
        await pk.journal(sid, state="sandbox_ready", at=AT)  # the guest's start steps of the resumed agent
        await pk.journal(sid, state="agent_starting", at=AT)
        assert (await pk.session(sid)).state == "resuming"
        await pk.journal(sid, state="prompt_delivering", at=AT)  # the resumed agent is ready
        assert (await pk.session(sid)).state == "idle"  # before the fix: still `resuming`, until the watchdog
        assert ("resuming", PLATFORM_WAKE) in await pk.kit.transitions(sid)  # the hub learns why it resumed
        await pk.journal(sid, state="prompt_accepted", prompt_id=TYPED, at=AT)  # a platform prompt's turn
        assert (await pk.session(sid)).state == "working"

    run(rig, body)


def test_a_wake_vm_resume_that_reached_no_guest_goes_back_to_suspended(rig: Rig) -> None:
    """Review 2: `wake_vm`'s resume answers `retry` before its request went to a guest (`unsent`) after it moved the
    session from `suspended` to `resuming`. As for a terminal's wake (`Resumer.wake`), the session goes back to
    `suspended`, so the next round of `pings.wake` (whose candidates are `idle` or `suspended`) resumes it again,
    instead of leaving it `resuming` for 1200 s until the hub's watchdog. A resume whose create went out keeps
    `resuming`."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        pk.guest.fail["health"] = GuestUnreachable("health")
        async with pk.deliverer.lock(sid):
            assert await prompts_wake.wake_vm(pk.deliverer, sid) is None
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason) == ("suspended", None)
        assert await pk.kit.transitions(sid) == [("resuming", PLATFORM_WAKE), ("suspended", None)]
        assert pk.deliverer.resumer.unsent == {sid}
        del pk.guest.fail["health"]
        pk.guest.fail["create_session"] = GuestUnreachable("sessions")
        async with pk.deliverer.lock(sid):
            assert await prompts_wake.wake_vm(pk.deliverer, sid) is None
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason) == ("resuming", PLATFORM_WAKE)  # the guest may have taken it
        del pk.guest.fail["create_session"]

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

        async def resume(session: Any, amend: Any = None, reason: Any = None) -> str:
            assert reason == TERMINAL_WAKE  # the hub learns why it resumed
            woken.append(session.id)
            return RESUMED

        monkeypatch.setattr(pk.deliverer.resumer, "resume", resume)
        assert await pk.deliverer.wake_session(suspended) == RESUMED
        assert await pk.deliverer.wake_session(idle) is None  # nothing to wake
        assert await pk.deliverer.wake_session(child) is None  # a subagent: the subagent controller (`wake_child`)
        assert await pk.deliverer.wake_session("0193a000-0000-7000-8000-0000000000ff") is None
        monkeypatch.setattr(pause, "deferred", lambda _env, _session: True)
        assert await pk.deliverer.wake_session(suspended) is None  # the credit is used up: it stays paused
        assert woken == [suspended]

    run(rig, body)


def test_a_terminal_wakes_its_session_on_the_named_vm_and_no_other(rig: Rig) -> None:
    """Rule E-110 at the wake for a person's terminal: the VM the hub names, and without one a refusal."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        pk.name_vm(sid, OTHER_VM)
        assert await pk.deliverer.wake_session(sid) == RESUMED
        assert pk.kit.vms.calls == [{"session_id": sid, "vm": OTHER_VM.id, "book": False}]
        assert (await pk.session(sid)).vm_id == OTHER_VM.id
        unnamed = await pk.add_session(2, state="suspended")
        pk.name_vm(unnamed, None)
        pk.kit.vms.calls.clear()
        assert await pk.deliverer.wake_session(unnamed) == "vm_start_failed"
        assert pk.kit.vms.calls == [{"session_id": unnamed, "vm": None, "book": False}]
        assert (await pk.session(unnamed)).state == "failed"
        assert (await pk.statuses())[-1]["body"]["details"] == VM_MISSING

    run(rig, body)


def test_a_main_session_wake_that_must_be_tried_again(rig: Rig) -> None:
    """As for a subagent (`Resumer.wake`): a wake whose request never went to the guest puts the main session back to
    `suspended`, since only a window drives it and a session left `resuming` would wait for the hub's watchdog. A wake
    whose create went out keeps `resuming` for the guest's ready report, and so does a later wake that reaches no guest
    while the session is `resuming` already."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        pk.guest.fail["health"] = GuestUnreachable("health")
        assert await pk.deliverer.wake_session(sid) == RETRY
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason) == ("suspended", None)
        assert [state for state, _reason in await pk.kit.transitions(sid)][-2:] == ["resuming", "suspended"]
        del pk.guest.fail["health"]
        pk.guest.fail["create_session"] = GuestUnreachable("sessions")
        assert await pk.deliverer.wake_session(sid) == RETRY
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason) == ("resuming", TERMINAL_WAKE)
        pk.guest.fail["health"] = GuestUnreachable("health")
        before = await pk.kit.transitions(sid)
        assert await pk.deliverer.wake_session(sid) == RETRY
        assert pk.deliverer.resumer.unsent == {sid}
        assert (await pk.session(sid)).state == "resuming"
        assert await pk.kit.transitions(sid) == before
        pk.guest.fail.clear()
        await pk.journal(sid, state="prompt_delivering", at=AT)
        assert (await pk.session(sid)).state == "idle"

    run(rig, body)

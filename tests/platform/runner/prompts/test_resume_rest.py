"""U-RUN-prompts: a session resumed for a prompt that falls away leaves `resuming` by itself (`Resumer.rest`), and a
caller with an outdated `suspended` state sends the guest no second request (ADR-1495 section 7, addendum of
2026-12-27).

Through the real queue, resume, journal and delivery round. Red before: the session was still `resuming` after the
rounds, until the hub's watchdog failed it `stalled` after 20 minutes; the outdated caller's request went out."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.orchestrator import gate
from agent_runner.prompts.deliver import TYPED_RETRY_S
from agent_runner.prompts.resume import REST_S, RESUMED, RETRY
from agent_runner.sessions import records

from ..reconcile.rig import Rig
from ..sessions.kit import session_id
from .kit import PKit, add_prompt, pull, run, setup

AT = "2026-11-21T12:00:02.000Z"


async def waiting(env: Any) -> tuple[PKit, str, str]:
    """A suspended session with a routed prompt: `(kit, session, event)`."""
    pk = await setup(env)
    sid = await pk.add_session(state="suspended")
    event_id = add_prompt(env, 1, "follow")
    await pull(env)
    await pk.route(sid, 1, event_id)
    return pk, sid, event_id


async def ready(pk: PKit, sid: str) -> None:
    for state in ("sandbox_ready", "agent_starting", "prompt_delivering"):
        await pk.journal(sid, state=state, at=AT)


async def rounds(pk: PKit) -> None:
    """Two rounds of the delivery loop, `REST_S` apart."""
    await pk.deliverer.run_once()
    pk.env.clock.now += REST_S
    await pk.deliverer.run_once()


def refusal() -> GuestRefused:
    return GuestRefused("register_prompt", 422, "prompt_invalid")


def creates(pk: PKit) -> int:
    return pk.guest.names().count("create_session")


def during_the_resume(pk: PKit, monkeypatch: Any, act: Any) -> None:
    """`act` runs while the resume checks the guest, before its request goes out."""
    starter = pk.deliverer.resumer.starter
    check = starter._check_guest

    async def checked(guest: Any, desired: Any) -> None:
        await check(guest, desired)
        await act()

    monkeypatch.setattr(starter, "_check_guest", checked)


@pytest.mark.parametrize("ready_first", [False, True])
@pytest.mark.parametrize("falls_away", ["refused", "withdrawn", "elsewhere"])
def test_a_session_whose_prompt_falls_away_during_its_resume_is_idle(
    rig: Rig, monkeypatch: Any, falls_away: str, ready_first: bool
) -> None:
    """Whether the agent reports ready before or after the delivery's rounds saw that nothing is left to deliver."""

    async def body(env: Any) -> None:
        pk, sid, event_id = await waiting(env)
        if falls_away == "refused":
            pk.guest.prompt_errors = [refusal()]

        async def act() -> None:
            if falls_away == "withdrawn":
                await pk.deliverer.withdraw(frozenset({event_id}))
            elif falls_away == "elsewhere":
                async with env.pool.connection() as conn:
                    await conn.execute(
                        "UPDATE runner.prompt_delivery SET session_id = %s WHERE event_id = %s",
                        (session_id(80), event_id),
                    )

        during_the_resume(pk, monkeypatch, act)
        await pk.advance(sid)
        assert (await pk.session(sid)).state == "resuming"
        if ready_first:
            await ready(pk, sid)
        await pk.deliverer.rest_resuming()
        pk.env.clock.now += REST_S
        await pk.deliverer.rest_resuming()
        if not ready_first:
            # its request is with the guest: it waits for the agent, however long nothing is to be delivered
            assert (await pk.session(sid)).state == "resuming"
            await ready(pk, sid)
            await pk.deliverer.rest_resuming()
            pk.env.clock.now += REST_S
            await pk.deliverer.rest_resuming()
        assert (await pk.session(sid)).state == "idle"
        assert await pk.kit.transitions(sid) == [("resuming", None), ("idle", None)]
        assert creates(pk) == 1

    run(rig, body)


def test_a_session_whose_agent_could_not_take_the_prompt_is_idle_and_takes_the_next_one(rig: Rig) -> None:
    """The guest took the prompt and reports later that it could not type it (`prompt_refused`)."""

    async def body(env: Any) -> None:
        pk, sid, event_id = await waiting(env)
        await pk.advance(sid)
        await ready(pk, sid)
        await rounds(pk)
        assert (await pk.session(sid)).state == "resuming"  # the prompt is open: its acceptance is awaited
        await pk.journal(sid, state="prompt_refused", reason="delivery_failed", prompt_id=event_id, at=AT)
        await rounds(pk)
        assert (await pk.session(sid)).state == "idle"
        later = add_prompt(env, 2, "later")
        await pull(env)
        await pk.route(sid, 2, later)
        await pk.advance(sid)
        assert pk.guest.sent() == [event_id, later]
        assert creates(pk) == 1

    run(rig, body)


def test_a_session_whose_prompt_is_withdrawn_before_any_request_went_out_is_suspended(rig: Rig) -> None:
    """No request reached a guest, so no agent will report ready: back to `suspended`, not before."""

    async def body(env: Any) -> None:
        pk, sid, event_id = await waiting(env)
        pk.guest.fail["health"] = GuestUnreachable("health")
        await pk.advance(sid)
        await pk.deliverer.rest_resuming()
        pk.env.clock.now += REST_S
        await pk.deliverer.rest_resuming()
        assert (await pk.session(sid)).state == "resuming"  # the prompt still waits for the next attempt
        await pk.deliverer.withdraw(frozenset({event_id}))
        await rounds(pk)
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason) == ("suspended", None)
        assert creates(pk) == 0

    run(rig, body)


def test_a_session_whose_vm_stopped_meanwhile_is_suspended(rig: Rig) -> None:
    """Its agent was ready, but none runs in a stopped VM: `suspended`, so the next prompt resumes it."""

    async def body(env: Any) -> None:
        pk, sid, _event_id = await waiting(env)
        pk.guest.prompt_errors = [refusal()]
        await pk.advance(sid)
        await ready(pk, sid)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        await rounds(pk)
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)


def test_a_session_somebody_works_on_does_not_rest(rig: Rig) -> None:
    """The lock's holder resumes the session or hands it something over: the time counts anew from its end."""

    async def body(env: Any) -> None:
        pk, sid, _event_id = await waiting(env)
        pk.guest.prompt_errors = [refusal()]
        await pk.advance(sid)
        await ready(pk, sid)
        await pk.deliverer.rest_resuming()
        pk.env.clock.now += REST_S
        async with pk.deliverer.lock(sid):
            await pk.deliverer.rest_resuming()
        async with pk.deliverer.resumer._lock(sid):
            await pk.deliverer.rest_resuming()
        await pk.deliverer.rest_resuming()
        assert (await pk.session(sid)).state == "resuming"
        pk.env.clock.now += REST_S
        await pk.deliverer.rest_resuming()
        assert (await pk.session(sid)).state == "idle"

    run(rig, body)


def test_a_resume_that_begins_while_another_session_rests_is_left_alone(rig: Rig, monkeypatch: Any) -> None:
    """Two sessions are due; while the first rests, a resume of the second begins: it is skipped, never waited for."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        first, second = sorted([await pk.add_session(1, "resuming"), await pk.add_session(2, "resuming")])
        resumer = pk.deliverer.resumer
        resumer.opened |= {first, second}
        put_back = resumer._put_back

        async def resumed_meanwhile(sid: str) -> None:
            if sid == first:
                await resumer._lock(second).acquire()
            await put_back(sid)

        monkeypatch.setattr(resumer, "_put_back", resumed_meanwhile)
        await pk.deliverer.rest_resuming()
        pk.env.clock.now += REST_S
        await asyncio.wait_for(pk.deliverer.rest_resuming(), 20)
        assert [(await pk.session(sid)).state for sid in (first, second)] == ["suspended", "resuming"]
        resumer._lock(second).release()
        await pk.deliverer.rest_resuming()
        assert (await pk.session(second)).state == "suspended"

    run(rig, body)


def test_the_ready_report_ends_with_a_move_to_another_vm(rig: Rig) -> None:
    """The note is of the agent on the VM the session stays on; on another VM a new agent reports ready itself."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="resuming")
        vm_id = (await pk.session(sid)).vm_id
        for moved_to, kept in ((vm_id, records.AGENT_READY), (None, records.AGENT_READY), (session_id(77), None)):
            async with env.pool.connection() as conn:
                await records.update(conn, sid, resume_reason=records.AGENT_READY)
            await pk.deliverer.resumer._move(sid, None, moved_to)
            assert (await pk.session(sid)).resume_reason == kept

    run(rig, body)


def test_the_ready_report_ends_with_a_restart_of_the_vm(rig: Rig) -> None:
    """The VM stopped after the agent was ready, and the next resume starts it again: the new agent is awaited."""

    async def body(env: Any) -> None:
        pk, sid, event_id = await waiting(env)
        await pk.advance(sid)
        await ready(pk, sid)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        await pk.age(event_id, int(TYPED_RETRY_S) + 1)
        pk.guest.prompt_errors = [refusal()]
        await pk.advance(sid)
        assert creates(pk) == 2
        assert (await pk.session(sid)).resume_reason is None
        await rounds(pk)
        assert (await pk.session(sid)).state == "resuming"

    run(rig, body)


def test_the_ready_report_is_remembered_over_another_resume(rig: Rig) -> None:
    """A prompt still `typed` after `TYPED_RETRY_S` resumes the session again. The guest's agent runs already and does
    not report ready a second time, so the note stays; refused then, the prompt leaves an `idle` session."""

    async def body(env: Any) -> None:
        pk, sid, event_id = await waiting(env)
        await pk.advance(sid)
        await ready(pk, sid)
        await pk.age(event_id, int(TYPED_RETRY_S) + 1)
        pk.guest.prompt_errors = [refusal()]
        await pk.advance(sid)
        assert creates(pk) == 2  # a caller that read `resuming` asks the guest again on purpose
        assert (await pk.session(sid)).resume_reason == records.AGENT_READY
        await rounds(pk)
        assert (await pk.session(sid)).state == "idle"

    run(rig, body)


def test_an_outdated_suspended_state_sends_no_second_request(rig: Rig) -> None:
    """The caller read the session `suspended`, and begins after another resume succeeded and before the agent is ready:
    `resumed` without a request, and the reason of the running resume stays."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        stale = await pk.session(sid)
        resumer = pk.deliverer.resumer
        assert await resumer.wake(stale) == RESUMED
        pk.guest.fail["create_session"] = GuestRefused("create_session", 409, "id_conflict")
        assert await resumer.resume(stale) == RESUMED
        assert creates(pk) == 1
        stored = await pk.session(sid)
        assert (stored.state, stored.resume_reason) == ("resuming", records.TERMINAL_WAKE)
        # a later pause ends that resume: the next one is a request of its own
        del pk.guest.fail["create_session"]
        await ready(pk, sid)
        await pk.set_state(sid, "suspended")
        assert await resumer.resume(await pk.session(sid)) == RESUMED
        assert creates(pk) == 2

    run(rig, body)


def test_a_resume_that_was_cut_off_does_not_count_as_one(rig: Rig) -> None:
    """The session was resumed, paused and resumed again, and that attempt was cancelled: a caller with an outdated
    `suspended` state sends the request, which no guest may have."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        resumer = pk.deliverer.resumer
        assert await resumer.wake(await pk.session(sid)) == RESUMED
        await ready(pk, sid)
        await pk.set_state(sid, "suspended")
        stale = await pk.session(sid)
        pk.guest.fail["create_session"] = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await resumer.wake(stale)
        assert (await pk.session(sid)).state == "resuming"
        del pk.guest.fail["create_session"]
        before = creates(pk)
        assert await resumer.resume(stale) == RESUMED
        assert creates(pk) == before + 1

    run(rig, body)


def test_an_outdated_caller_with_a_held_prompt_tries_again(rig: Rig, monkeypatch: Any) -> None:
    """The running resume brings a hosted orchestrator back without its prompt (`orchestrator.gate.waking`): the caller
    with the prompt gets `retry`, never `resumed`, and no second request goes out."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        stale = await pk.session(sid)
        resumer = pk.deliverer.resumer
        assert await resumer.wake(stale) == RESUMED

        async def waking(_env: Any, _session_id: str) -> bool:
            return True

        monkeypatch.setattr(gate, "waking", waking)
        assert await resumer.resume(stale) == RETRY
        assert creates(pk) == 1

    run(rig, body)


def test_an_outdated_suspended_state_after_a_lost_answer_does_not_fail_the_session(rig: Rig) -> None:
    """The first request went out and its answer was lost, so the second caller has to ask again; the guest that took
    the first one answers `id_conflict`. Red before: that failed the session, because the caller read `suspended`."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        stale = await pk.session(sid)
        resumer = pk.deliverer.resumer
        pk.guest.fail["create_session"] = GuestUnreachable("create_session")
        assert await resumer.wake(stale) == RETRY
        pk.guest.fail["create_session"] = GuestRefused("create_session", 409, "id_conflict")
        assert await resumer.wake(stale) == RESUMED
        assert (await pk.session(sid)).state == "resuming"

    run(rig, body)

"""U-RUN-prompts: idle -> suspend, follow-up prompts that resume a suspended session with `--resume` on its VM, and a
suspended session whose VM changed (05-runner.md sections 6.3, 3.5; 03-api.md sections 4.6.3, 7.1). The restore and
the emergency path of restarted sessions are tested in `contexts/` (KOR-33)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.model import access, gateways, ordered, orders
from agent_runner.profiles import session_request as profiles_request
from agent_runner.prompts import resume, wake
from agent_runner.prompts.deliver import TYPED_RETRY_S
from agent_runner.prompts.resume import RESTART_LINE, Resumer, desired_of
from agent_runner.sessions.desired import Program, vm_choice
from agent_runner.sessions.extensions import RequestAmender
from agent_runner.vm.refused import VmRefused

from ..held import no_frame_kept
from ..reconcile.rig import Rig
from ..sessions.kit import TASK, desired, session_id, wire
from .kit import CLAUDE_ID, MODEL, PromptGuest, add_prompt, pull, run, setup

AT = "2026-11-21T12:00:02.000Z"


def test_an_idle_session_is_suspended_after_the_idle_time(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        busy = await pk.add_session(2, state="idle")
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(busy, 1, event_id)
        await pk.set_state(busy, "working")  # its prompt waits
        await pk.set_state(busy, "idle")
        working = await pk.add_session(3, state="working")
        await pk.deliverer.suspend_idle()  # first sight: idle from now
        env.clock.now += 59
        await pk.deliverer.suspend_idle()
        assert ("control", (sid, "suspend")) not in pk.guest.calls
        env.clock.now += 1
        await pk.deliverer.suspend_idle()
        assert ("control", (sid, "suspend")) in pk.guest.calls
        assert (await pk.session(sid)).state == "suspended"
        assert ("suspended", None) in await pk.kit.transitions(sid)
        # a session with an open prompt and a working session are not suspended
        assert ("control", (busy, "suspend")) not in pk.guest.calls
        assert ("control", (working, "suspend")) not in pk.guest.calls
        assert sid not in pk.deliverer.idle_since

    run(rig, body)


def test_the_main_orchestrators_session_is_never_suspended_when_idle(rig: Rig) -> None:
    """A suspend would end the orchestrator's keys in the VM while the hub keeps it active (review KOR-57 b no. 1)."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at, handed_over_at)"
                " VALUES (%s, %s, 'handed_over', now(), now())",
                (sid, session_id(9)),
            )
        await pk.deliverer.suspend_idle()
        env.clock.now += 3600
        await pk.deliverer.suspend_idle()
        assert ("control", (sid, "suspend")) not in pk.guest.calls
        assert (await pk.session(sid)).state == "idle"

    run(rig, body)


def test_the_idle_time_restarts_with_every_turn_and_failed_suspends_are_retried(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="working")
        await pk.journal(sid, state="idle", at=AT)
        assert pk.deliverer.idle_since[sid] == env.clock.now
        env.clock.now += 30
        await pk.journal(sid, state="prompt_accepted", prompt_id=session_id(9), at=AT)  # a turn: not idle
        assert sid not in pk.deliverer.idle_since
        await pk.journal(sid, state="idle", at=AT)
        env.clock.now += 61
        # the guest's session started a turn meanwhile: counted again from now
        pk.guest.fail["control"] = GuestRefused("control", 409, "state_conflict")
        await pk.deliverer.suspend_idle()
        assert pk.deliverer.idle_since[sid] == env.clock.now
        env.clock.now += 61
        pk.guest.fail["control"] = GuestUnreachable("control")
        await pk.deliverer.suspend_idle()
        assert (await pk.session(sid)).state == "idle"
        assert any("suspend_retry" in line for line in pk.lines)
        # a VM that does not run is not asked
        row = await pk.vm()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (row.id,))
        del pk.guest.fail["control"]
        calls = len(pk.guest.calls)
        await pk.deliverer.suspend_idle()
        assert len(pk.guest.calls) == calls
        # an idle time of a session that is no longer idle is dropped
        pk.deliverer.observe(sid, "idle")
        await pk.set_state(sid, "working")
        await pk.deliverer.suspend_idle()
        assert sid not in pk.deliverer.idle_since
        # the session changed while waiting for its lock: nothing
        await pk.set_state(sid, "working")
        await pk.deliverer._suspend(await pk.session(sid))
        assert len(pk.guest.calls) == calls

    run(rig, body)


def test_a_follow_up_prompt_resumes_a_suspended_session_with_resume(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        event_id = add_prompt(env, 1, "follow", text="Und jetzt?")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        names = pk.guest.names()
        assert names.index("create_session") < names.index("put_credential") < names.index("register_prompt")
        request = next(value for name, value in pk.guest.calls if name == "create_session")
        assert request["session_id"] == sid
        assert request["resume_claude_session_id"] == CLAUDE_ID
        assert (request["task_id"], request["parent_session_id"], request["depth"]) == (TASK, None, 0)
        assert "initial_prompt" not in request
        assert pk.guest.texts() == ["Und jetzt?"]
        # the session's own VM is asked for first (ADR-075 section 6)
        assert pk.kit.vms.calls[-1]["prefer"] == [(await pk.session(sid)).vm_id]
        assert ("resuming", None) in await pk.kit.transitions(sid)
        # the guest's journal: the resumed start, then the acceptance
        for state in ("sandbox_ready", "agent_starting", "prompt_delivering"):
            await pk.journal(sid, state=state, at=AT)
        assert (await pk.session(sid)).state == "resuming"
        await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
        assert (await pk.session(sid)).state == "working"
        assert (await pk.row(event_id)).state == "accepted"

    run(rig, body)


def test_a_resume_on_the_own_vm_runs_the_amenders_that_hold_for_every_start(rig: Rig) -> None:
    """ADR-320 §3: the amenders marked `on_resume` (the rights profile) amend the request of a resume on the session's
    own VM as well, the others (restore) only that of a moved session; before, the guest of a resumed session lost its
    profile and with it the orchestrator's tool lock."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        seen: list[str] = []

        async def every(_context: Any, session: Any, request: dict[str, Any]) -> None:
            seen.append("every")
            request["profile"] = {"name": "orchestrator", "operations": ["subagent.request"], "reads": "all"}

        async def moved_only(_context: Any, session: Any, request: dict[str, Any]) -> None:
            seen.append("moved")

        pk.kit.session_env.amenders = [
            RequestAmender("test.every", every, on_resume=True),
            RequestAmender("test.moved", moved_only),
        ]
        sid = await pk.add_session(state="suspended")
        event_id = add_prompt(env, 1, "follow", text="Und jetzt?")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        request = next(value for name, value in pk.guest.calls if name == "create_session")
        assert request["resume_claude_session_id"] == CLAUDE_ID
        assert request["profile"]["name"] == "orchestrator"
        assert seen == ["every"]
        assert [item.on_resume for item in profiles_request.AMENDERS] == [True]

    run(rig, body)


def test_resume_retries_and_failures(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, guest=PromptGuest())
        sid = await pk.add_session(state="suspended", claude=None)
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(sid, 1, event_id)
        # guest not reachable: the session stays resuming, retried after the backoff
        pk.guest.fail["create_session"] = GuestUnreachable("sessions")
        await pk.deliverer.advance(sid)
        assert (await pk.session(sid)).state == "resuming"
        assert (await pk.row(event_id)).state == "pending"
        # the guest took the first request: a repeat with another context is `id_conflict` and still resumes
        pk.guest.fail["create_session"] = GuestRefused("sessions", 409, "id_conflict")
        await pk.advance(sid, later=1.0)
        request = [value for name, value in pk.guest.calls if name == "create_session"][-1]
        assert "resume_claude_session_id" not in request  # no Claude session ID known: the guest uses its own
        assert pk.guest.sent() == [event_id]

    run(rig, body)


def test_a_resume_the_device_cannot_hold_reports_the_figures(rig: Rig) -> None:
    """ADR-5880 section 4: a resume whose VM was refused ends with the figures, as a start does; another failure of the
    VM names none."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        refused, broken = await pk.add_session(state="suspended"), await pk.add_session(2, state="suspended")
        pk.kit.session_env.desired = {**(pk.kit.session_env.desired or {}), "refusal_reports": True}
        pk.kit.vms.error = VmRefused("disk", 16384, 9000)
        assert await Resumer(pk.kit.session_env).resume(await pk.session(refused)) == "capacity_exhausted"
        pk.kit.vms.error = RunnerError("lima_failed", "x")
        assert await Resumer(pk.kit.session_env).resume(await pk.session(broken)) == "vm_start_failed"
        ends = {
            item["session_id"]: item.get("refusal")
            for item in await pk.kit.of_kind("session_transition")
            if item["state"] == "failed"
        }
        assert ends == {refused: {"resource": "disk", "need_mib": 16384, "free_mib": 9000}, broken: None}
        await env.sync.pusher.drain()  # the hub's contract takes both

    run(rig, body)


async def resumed(env: Any, **failures: BaseException) -> tuple[Any, str]:
    pk = await setup(env)
    sid = await pk.add_session(state="suspended")
    pk.guest.fail.update(failures)
    return pk, await Resumer(pk.kit.session_env).resume(await pk.session(sid))


def test_resume_failure_reasons(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk, outcome = await resumed(env, create_session=GuestRefused("sessions", 409, "state_conflict"))
        assert outcome == "sandbox_failed"
        sid = session_id(1)
        assert (await pk.session(sid)).state == "failed"
        assert ("control", (sid, "stop")) in pk.guest.calls

    async def protocol(env: Any) -> None:
        from agent_runner.guestlink.errors import GuestProtocolError  # noqa: PLC0415

        _pk, outcome = await resumed(env, create_session=GuestProtocolError("sessions"))
        assert outcome == "sandbox_failed"

    async def wrong_answer(env: Any) -> None:
        pk = await setup(env)
        pk.guest.create_answer = {"state": "working"}
        sid = await pk.add_session(state="suspended")
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == "sandbox_failed"

    async def capacity(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        sid2 = await pk.add_session(2, state="suspended")
        pk.kit.vms.error = RunnerError("capacity_exhausted", "x")
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == "capacity_exhausted"
        pk.kit.vms.error = RunnerError("lima_failed", "x")
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid2)) == "vm_start_failed"

    async def other_vm(env: Any) -> None:
        # the session's VM is gone: it moves to the workgroup's VM and - without a checkpoint - takes the reported
        # emergency path instead of failing `vm_start_failed` (KOR-33)
        pk = await setup(env)
        sid = await pk.add_session(state="suspended", vm_id="vm-0000ffff")
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == "resumed"
        assert (await pk.session(sid)).vm_id == (await pk.vm()).id
        request = next(value for name, value in pk.guest.calls if name == "create_session")
        assert "resume_claude_session_id" not in request
        assert request["harness"]["context_markdown"].endswith(RESTART_LINE.format(task_id=TASK))
        fallback = [item for item in await env.audits() if item["action"] == "session.context_fallback"]
        assert [item["detail"] for item in fallback] == [{"reason": "context_missing"}]
        # its VM row is gone (the session names none any more): the choice of the workgroup applies (ADR-075)
        assert pk.kit.vms.calls[-1] == {"session_id": None, "prefer": []}

    async def unreachable_vm(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        pk.kit.vms.client_error = RunnerError("vm_unreachable", "x")
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == "retry"

    async def unexpected(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        pk.kit.vms.error = ValueError("boom")
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == "agent_start_failed"
        assert any("resume_error" in line for line in pk.lines)

    for case in (body, protocol, wrong_answer, capacity, other_vm, unreachable_vm, unexpected):
        run(rig, case)


@pytest.mark.parametrize(("kind", "outcome"), [("refused", "vm_start_failed"), ("unexpected", "agent_start_failed")])
def test_a_resume_without_a_vm_leaves_no_failure_behind(rig: Rig, kind: str, outcome: str) -> None:
    """The failure of the VM's choice waits in the frame for the session's move to `resuming`: kept there, it would hold
    the session's desired entry until a garbage collection."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        session = await pk.session(await pk.add_session(state="suspended"))
        pk.kit.vms.error = RunnerError("lima_failed", "x") if kind == "refused" else ValueError("boom")
        with no_frame_kept(Resumer._resume_once):
            assert await Resumer(pk.kit.session_env).resume(session) == outcome
            pk.kit.vms.error = None  # the kit's own name of it

    run(rig, body)


def test_a_resume_whose_order_is_refused_answers_retry_and_never_waits(rig: Rig) -> None:
    """ADR-818 section 5: the runner's own check refuses the ordered access (this device has no key of DFX access).
    The hub's next order comes with a device state, and a resume runs inside reconcile steps - so it never waits: it
    answers `retry` before anything went to the guest, which is no attempt, and the next resume takes the order the
    device state names then or, when none came in time, fails the session with the reason people see. A session
    that was `suspended` is `suspended` again afterwards, so the callers that resume suspended sessions only try it
    again; one that was `resuming` already (left so by a daemon restart) stays as it is."""

    async def body(env: Any) -> None:
        pk = await setup(env, key=None)
        sid = await pk.add_session(state="suspended")
        resumer = Resumer(pk.kit.session_env)
        assert await resumer.resume(await pk.session(sid)) == "retry"
        assert any(f"resume_deferred session_id={sid} reason=order_pending" in line for line in pk.lines)
        assert (sid in resumer.unsent, resumer.attempts) == (True, {})
        assert (await pk.session(sid)).state == "suspended"
        assert [state for state, _reason in await pk.kit.transitions(sid)][-2:] == ["resuming", "suspended"]
        assert "create_session" not in [name for name, _value in pk.guest.calls]
        # no next order came in time (the suites run with no time for it): the next resume fails the session
        assert await resumer.resume(await pk.session(sid)) == "model_access_unavailable"
        # a session left `resuming` by a restart of the daemon is not put back: its guest may have taken a request
        left = await pk.add_session(2, state="resuming")
        assert await resumer.resume(await pk.session(left)) == "retry"
        assert (await pk.session(left)).state == "resuming"

    run(rig, body)


def test_a_resume_tied_to_its_vm_without_room_waits(rig: Rig) -> None:
    """ADR-364 addendum 1, point 7: its own VM has no room and the session may not leave it (`vm_full`): it waits, as
    often as it takes - never counted as an attempt, never failed - before any transition: the session stays
    `suspended` and nothing reaches the hub, so it does not count as working on the VM and the hub's watchdog of
    undelivered prompts keeps bounding the wait (second review: a `resuming`/`suspended` flip per attempt reset it)."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        before = await pk.kit.transitions(sid)
        pk.kit.vms.error = RunnerError("vm_full", "task_active")
        resumer = Resumer(pk.kit.session_env)
        for _ in range(resume.MAX_ATTEMPTS + 1):
            assert await resumer.resume(await pk.session(sid)) == "retry"
        assert (await pk.session(sid)).state == "suspended"
        assert await pk.kit.transitions(sid) == before
        assert sid not in resumer.attempts
        assert any(f"resume_deferred session_id={sid} reason=vm_full" in line for line in pk.lines)
        assert not [name for name, _ in pk.guest.calls if name == "create_session"]
        assert sid in resumer.waiting  # the cause a child's instruction names (`subagents.turns`)
        pk.kit.vms.error = None  # room again: the next attempt resumes it
        assert await resumer.resume(await pk.session(sid)) == "resumed"
        assert sid not in resumer.waiting
        # stopped before its resume began: no VM is chosen (none restarted or cloned for it)
        gone = await pk.add_session(2, state="suspended")
        session = await pk.session(gone)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopping' WHERE id = %s", (gone,))
        calls = len(pk.kit.vms.calls)
        assert await resumer.resume(session) == "ended"
        assert len(pk.kit.vms.calls) == calls
        # stopped while its VM was chosen: no guest session is started
        late = await pk.add_session(3, state="suspended")
        ensure = pk.kit.vms.ensure_vm

        async def stopped_meanwhile(*args: Any, **kwargs: Any) -> Any:
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (late,))
            return await ensure(*args, **kwargs)

        pk.kit.vms.ensure_vm = stopped_meanwhile  # type: ignore[method-assign]
        assert await resumer.resume(await pk.session(late)) == "ended"
        assert not [name for name, _ in pk.guest.calls if name == "create_session"][1:]

    run(rig, body)


def test_a_wake_that_waits_for_room_leaves_the_session_suspended(rig: Rig) -> None:
    """The device has no room for the stopped VM of a suspended session (`capacity_exhausted`). Nothing of the hub
    follows a wake for a finished subagent, so the failure would end the task (2026-12-28): the session stays
    `suspended` without any transition, and a later wake resumes it. A wake the hub goes on from elsewhere (a monitor
    run) and a resume for a prompt still fail, so that the hub places them on another device."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        # all of them before the first failure: the kit asks for the VM of a session it adds as well
        broken = await pk.session(await pk.add_session(2, state="suspended"))
        left = await pk.session(await pk.add_session(3, state="resuming"))
        monitored = await pk.add_session(4, state="suspended")
        prompted = await pk.add_session(5, state="suspended")
        before = await pk.kit.transitions(sid)
        pk.kit.vms.error = RunnerError("capacity_exhausted", "memory")
        resumer = pk.deliverer.resumer
        for _ in range(resume.MAX_ATTEMPTS + 1):
            assert await wake.wake_vm(pk.deliverer, sid, waits_for_room=True) is None
        assert (await pk.session(sid)).state == "suspended"
        assert await pk.kit.transitions(sid) == before
        assert (sid in resumer.attempts, sid in resumer.waiting) == (False, False)
        assert any(f"resume_deferred session_id={sid} reason=capacity_exhausted" in line for line in pk.lines)
        assert "create_session" not in pk.guest.names()
        pk.kit.vms.error = None  # room again: the next wake resumes it
        assert await wake.wake_vm(pk.deliverer, sid, waits_for_room=True) is not None
        assert (await pk.session(sid)).state == "resuming"
        # another failure of the VM's choice still ends the session, and so does no room for one left `resuming`
        pk.kit.vms.error = RunnerError("lima_failed", "x")
        assert await resumer.wake(broken, waits_for_room=True) == "vm_start_failed"
        pk.kit.vms.error = RunnerError("capacity_exhausted", "memory")
        assert await resumer.wake(left, waits_for_room=True) == "capacity_exhausted"
        assert await wake.wake_vm(pk.deliverer, monitored) is None
        assert await resumer.resume(await pk.session(prompted)) == "capacity_exhausted"
        assert [(await pk.session(item)).state for item in (monitored, prompted)] == ["failed", "failed"]

    run(rig, body)


def test_a_failed_resume_leaves_the_prompt_for_the_next_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(sid, 1, event_id)
        pk.guest.fail["create_session"] = GuestRefused("sessions", 409, "state_conflict")
        await pk.deliverer.advance(sid)
        assert (await pk.session(sid)).state == "failed"
        assert (await pk.row(event_id)).state == "pending"
        new = await pk.add_session(2)
        await pk.route(new, 1, event_id)
        del pk.guest.fail["create_session"]
        await pk.deliverer.advance(new)
        assert pk.guest.sent() == [event_id]

    run(rig, body)


def test_a_registered_prompt_of_a_resuming_session_is_resumed_and_sent_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(sid, 1, event_id)
        pk.guest.prompt_errors = [GuestUnreachable("prompts")]
        await pk.deliverer.advance(sid)
        assert (await pk.row(event_id)).state == "registered"
        # the daemon restarted while resuming: the resume is repeated, then the prompt is sent with the same ID
        await pk.advance(sid, later=1.0)
        assert [name for name in pk.guest.names() if name == "create_session"] == ["create_session"] * 2
        assert pk.guest.sent() == [event_id, event_id]
        # a resume that has to be retried leaves the row
        await pk.set_state(sid, "resuming")
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.prompt_delivery SET state = 'registered'")
        pk.guest.fail["create_session"] = GuestUnreachable("sessions")
        await pk.advance(sid, later=5.0)
        assert pk.guest.sent() == [event_id, event_id]

    run(rig, body)


def test_a_typed_prompt_of_a_resuming_session_is_handed_over_again_only_after_the_retry_time(rig: Rig) -> None:
    """A session resumed for a prompt stays `resuming` until the guest accepts it, so it never becomes ready for the
    `TYPED_RETRY_S` rule of a ready session: its `typed` row is not handed over again at once (nothing twice), and a
    row still `typed` after `TYPED_RETRY_S` - the guest lost the registration - is resumed and handed over exactly once
    more with the same prompt ID, never left for the hub's watchdog."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        event_id = add_prompt(env, 1, "p", text="Weiter?")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert pk.guest.sent() == [event_id]
        assert ((await pk.session(sid)).state, (await pk.row(event_id)).state) == ("resuming", "typed")
        # before the retry time: no resume and no hand-over again
        await pk.age(event_id, int(TYPED_RETRY_S) - 10)
        await pk.advance(sid, later=TYPED_RETRY_S - 10)
        assert pk.guest.names().count("create_session") == 1
        assert pk.guest.sent() == [event_id]
        # after it: resumed and handed over once more, with the same prompt ID
        await pk.age(event_id, int(TYPED_RETRY_S) + 1)
        await pk.advance(sid, later=11.0)
        assert pk.guest.names().count("create_session") == 2
        assert pk.guest.sent() == [event_id, event_id]
        assert (await pk.row(event_id)).state == "typed"
        # the new hand-over starts the time again: nothing more at once
        await pk.advance(sid, later=1.0)
        assert pk.guest.sent() == [event_id, event_id]

    run(rig, body)


def test_the_desired_entry_gives_the_owner_preferences_of_a_resume(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        session = await pk.session(sid)
        senv = pk.kit.session_env
        assert desired_of(senv, session).model_access_pref == "platform"
        assert desired_of(senv, session).model_id_pref == MODEL
        senv.desired = {"sessions": [wire(desired(1, state="suspended", model_access_pref="auto"))]}
        assert desired_of(senv, session).model_access_pref == "auto"
        # an entry of another task or a malformed one is not used
        senv.desired = {"sessions": [wire(desired(1, task_id=session_id(4)))]}
        assert desired_of(senv, session).model_access_pref == "platform"
        senv.desired = {"sessions": [{"session_id": sid, "depth": "x"}, "junk"]}
        assert desired_of(senv, session).model_access_pref == "platform"

    run(rig, body)


def test_a_resumed_child_the_hub_does_not_list_takes_the_size_the_hub_named(rig: Rig) -> None:
    """ADR-1085 (Review 1 of #1226): a child the device state does not list yet takes the size of a new VM its
    registration answer named (`child_vm_cpus`, `orders.remembered_cpus`), else the `vm_cpus` of the listed sessions of
    its workgroup; without either it gets no new VM of a guessed size (`size_named` False, `resume._named_cpus`)."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        session = await pk.session(sid)
        senv = pk.kit.session_env
        senv.desired = {"sessions": []}
        unnamed = desired_of(senv, session)
        assert unnamed.vm_cpus is None
        assert vm_choice(unnamed) == {"size_named": False}
        # another session of its workgroup is listed: the hub's size of the workgroup's VMs
        senv.desired = {"sessions": [wire(desired(2, vm_cpus=12))]}
        assert desired_of(senv, session).vm_cpus == 12
        # the registration answer named the child's size: it comes first
        orders.remember_cpus(senv.context, sid, 8)
        assert vm_choice(desired_of(senv, session)) == {"cpus": 8}
        senv.desired = {"sessions": []}
        assert desired_of(senv, session).vm_cpus == 8
        # and so does its agent program, with the program's model (`child_program`, ADR-1027); none: the first one
        assert desired_of(senv, session).agent_program is None
        decided = Program("second-model", (("second-model", 272_000),), (), ())
        orders.remember_program(senv.context, sid, ("codex-app-server", decided))
        found = desired_of(senv, session)
        assert (found.agent_program, found.program) == ("codex-app-server", decided)
        assert (found.model_id_pref, found.model_required) == ("second-model", True)
        orders.remember_program(senv.context, sid, ("codex-app-server", replace(decided, model_id=None)))
        found = desired_of(senv, session)
        assert (found.model_id_pref, found.model_required) == (None, False)  # the program's own default

    run(rig, body)


def test_a_session_stopped_before_its_resume_is_left_alone(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        session = await pk.session(sid)
        await pk.set_state(sid, "stopping")  # the stop hint arrived after the delivery read the session
        assert await Resumer(pk.kit.session_env).resume(session) == "ended"
        assert "create_session" not in pk.guest.names()
        assert (await pk.session(sid)).state == "stopping"

    run(rig, body)


def test_an_unhealthy_guest_fails_the_resume_after_the_attempt_limit(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        pk.guest.state = "broken"
        resumer = Resumer(pk.kit.session_env)
        outcomes = [await resumer.resume(await pk.session(sid)) for _ in range(resume.MAX_ATTEMPTS)]
        assert outcomes == ["retry"] * (resume.MAX_ATTEMPTS - 1) + ["guest_unreachable"]
        assert (await pk.session(sid)).state == "failed"
        assert resumer.attempts == {}

    run(rig, body)


def test_a_resume_whose_claim_the_hub_did_not_answer_is_retried_then_fails_without_access(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-775 section 3: an unanswered claim of a resume outside Anthropic is tried again like a guest that did not
    answer; used up, the session fails `model_access_unavailable` - never `claim_unanswered`, never outside."""

    async def unanswered(_env: Any, _wanted: Any) -> Any:
        raise access.ClaimUnanswered

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        monkeypatch.setattr(ordered, "attempt", unanswered)  # a resume tries its order once (`ordered.attempt`)
        resumer = Resumer(pk.kit.session_env)
        outcomes = [await resumer.resume(await pk.session(sid)) for _ in range(resume.MAX_ATTEMPTS)]
        assert outcomes == ["retry"] * (resume.MAX_ATTEMPTS - 1) + [access.UNAVAILABLE]
        assert (await pk.session(sid)).state == "failed"
        assert any(f"resume_retry session_id={sid} attempt=1 reason=claim_unanswered" in line for line in pk.lines)

    run(rig, body)


async def withdrawn_while_created(
    env: Any, monkeypatch: pytest.MonkeyPatch, *, moved: bool
) -> tuple[Any, str, str, list[tuple[int, str]]]:
    """A resume whose session's access is withdrawn (`gateways.withdraw`, as the purge of a deleted login makes it)
    while the guest answers its `POST /v1/sessions`; `moved`: the session's VM runs full (`FakeVms.full`), so the
    resume creates the guest session on a new VM. Returns the kit, the session, its VM before the resume and the VM of
    every guest client in order with the number of guest calls made before it (`vm_of`): every VM of the kit answers
    with the same fake guest."""
    pk = await setup(env)
    sid = await pk.add_session(state="suspended")
    old = (await pk.session(sid)).vm_id
    assert old is not None
    if moved:
        pk.kit.vms.full.add(old)
    reached: list[tuple[int, str]] = []
    client = pk.kit.vms.client

    async def recording(row: Any) -> Any:
        reached.append((len(pk.guest.calls), row.id))
        return await client(row)

    create = pk.guest.create_session

    async def created_while_withdrawn(request: Any) -> dict[str, Any]:
        answer = await create(request)
        await gateways.withdraw(pk.kit.session_env, await pk.session(sid), "credential_deleted")
        return answer

    monkeypatch.setattr(pk.kit.vms, "client", recording)
    monkeypatch.setattr(pk.guest, "create_session", created_while_withdrawn)
    assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == resume.ENDED
    assert any(f"resume_withdrawn session_id={sid}" in line for line in pk.lines)
    assert (await pk.session(sid)).state == "failed"
    async with env.pool.connection() as conn:
        cur = await conn.execute("SELECT failure_reason FROM runner.session WHERE id = %s", (sid,))
        assert await cur.fetchone() == (access.UNAVAILABLE,)
    delivered = [value[1] for name, value in pk.guest.calls if name == "put_credential"]
    assert all("withdrawn" in str(body.get("auth_value", "")) for body in delivered)  # the withdrawal's only
    assert pk.guest.names().count("create_session") == 1
    return pk, sid, old, reached


def vm_of(reached: list[tuple[int, str]], index: int) -> str:
    """The VM the guest call at `index` went to: that of the last guest client taken before it."""
    return [vm_id for before, vm_id in reached if before <= index][-1]


def test_a_resume_whose_access_is_withdrawn_while_it_creates_the_guest_session_delivers_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #2311 at 02617a2a: the session's login is deleted while its resume waits for the guest's
    `POST /v1/sessions`, and the withdrawal (`gateways.withdraw`, as the purge of the deleted record makes it) fails
    the session with `model_access_unavailable` and stops its guest. The resume checks under the session's lock after
    the create (`Resumer._withdrawn`): it delivers nothing of the deleted access, stops the new guest session and ends
    (`ended`) without overwriting that cause. On the session's own VM two stops follow the withdrawal's credential:
    the withdrawal's (`gateways._withdraw`) and the resume's own."""

    async def body(env: Any) -> None:
        pk, sid, old, reached = await withdrawn_while_created(env, monkeypatch, moved=False)
        calls = pk.guest.calls
        created = pk.guest.names().index("create_session")
        withdrawal = next(i for i, (name, _value) in enumerate(calls) if name == "put_credential" and i > created)
        stops = [i for i, (name, value) in enumerate(calls) if (name, value) == ("control", (sid, "stop"))]
        assert len(stops) == 2
        assert all(i > withdrawal for i in stops)  # the withdrawal's stop and the resume's own
        assert [vm_of(reached, i) for i in stops] == [old, old]

    run(rig, body)


def test_a_resume_moved_to_another_vm_whose_access_is_withdrawn_stops_the_guest_session_it_created(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2311 at 087f9d6f: a resume that moved to another VM writes the session's new `vm_id` only after
    the check under the session's lock. A withdrawal while the guest answers the create reads the old VM, so its
    credential and its stop reach the old VM; only the resume's own stop (`stop_guest` with the new VM) reaches the
    guest session it created on the new VM."""

    async def body(env: Any) -> None:
        pk, sid, old, reached = await withdrawn_while_created(env, monkeypatch, moved=True)
        calls = pk.guest.calls
        created = pk.guest.names().index("create_session")
        new = vm_of(reached, created)
        assert new != old
        assert any(f"resume_moved session_id={sid} vm_id={new}" in line for line in pk.lines)
        withdrawal = [i for i, (name, _value) in enumerate(calls) if name == "put_credential" and i > created]
        assert [vm_of(reached, i) for i in withdrawal] == [old]
        stops = [i for i, (name, value) in enumerate(calls) if (name, value) == ("control", (sid, "stop"))]
        assert [vm_of(reached, i) for i in stops] == [old, new]  # the withdrawal's on the old VM, the resume's own
        assert all(i > created for i in stops)
        assert (await pk.session(sid)).vm_id == old  # the new VM is never written: nothing was delivered there

    run(rig, body)


def test_a_resume_whose_record_was_purged_after_its_opening_delivers_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 4: the record a resume opened is purged before the resume publishes its
    stamp, so the purge's listener found the session without that stamp and left it (`gateways.on_purge`). Under the
    session's lock, before it delivers, the resume reads whether the record its stamp names is still cached
    (`access.record_present`, tested on the cache rows in `test_program_provision.py`); here it is gone: nothing is
    delivered, the session fails with `model_access_unavailable`, the new guest session is stopped and the resume
    ends (`ended`)."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        asked: list[Any] = []

        async def purged(_env: Any, stamp: Any, _program: Any) -> bool:
            asked.append(stamp)
            return False

        monkeypatch.setattr(access, "record_present", purged)
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == resume.ENDED
        assert len(asked) == 1
        assert asked[0] is not None  # the stamp the resume proposed (`access.Provisions.proposed`)
        assert any(f"resume_record_gone session_id={sid}" in line for line in pk.lines)
        assert (await pk.session(sid)).state == "failed"
        async with env.pool.connection() as conn:
            cur = await conn.execute("SELECT failure_reason FROM runner.session WHERE id = %s", (sid,))
            assert await cur.fetchone() == (access.UNAVAILABLE,)
        names = pk.guest.names()
        assert "put_credential" not in names
        stops = [i for i, (name, value) in enumerate(pk.guest.calls) if (name, value) == ("control", (sid, "stop"))]
        assert stops
        assert all(i > names.index("create_session") for i in stops)
        assert sid not in access.provisions(pk.kit.session_env.context).stamps
        assert sid not in access.provisions(pk.kit.session_env.context).proposed

    run(rig, body)


def test_a_withdrawal_waiting_behind_a_moved_resume_reaches_the_vm_the_session_is_on(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2334 at 0246740c, finding 4: a withdrawal (`gateways.withdraw`, as a purge makes it) whose snapshot
    of the session names its former VM waits for the session's lock while a resume that moved the session to another VM
    delivers under it. Once it has the lock it reads the session's row again (`gateways._current`): its credential
    reaches the new VM, where the guest session now runs, never the former one."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        snapshot = await pk.session(sid)
        old = snapshot.vm_id
        assert old is not None
        pk.kit.vms.full.add(old)  # the resume moves to a new VM
        reached: list[tuple[int, str]] = []
        client = pk.kit.vms.client

        async def recording(row: Any) -> Any:
            reached.append((len(pk.guest.calls), row.id))
            return await client(row)

        put = pk.guest.put_credential
        waiting: list[asyncio.Task[None]] = []

        async def put_while_purged(session_id: str, credential: Any) -> Any:
            if not waiting:
                withdrawal = gateways.withdraw(pk.kit.session_env, snapshot, "credential_deleted")
                waiting.append(asyncio.create_task(withdrawal))
                await asyncio.sleep(0)  # it waits for the session's lock the resume holds
            return await put(session_id, credential)

        monkeypatch.setattr(pk.kit.vms, "client", recording)
        monkeypatch.setattr(pk.guest, "put_credential", put_while_purged)
        assert await Resumer(pk.kit.session_env).resume(snapshot) == resume.RESUMED
        await asyncio.wait_for(waiting[0], timeout=5)
        new = (await pk.session(sid)).vm_id
        assert new is not None
        assert new != old
        puts = [i for i, (name, _value) in enumerate(pk.guest.calls) if name == "put_credential"]
        assert len(puts) == 2  # the resume's delivery, then the withdrawal
        assert [vm_of(reached, i) for i in puts] == [new, new]
        assert "withdrawn" in str(pk.guest.calls[puts[1]][1][1].get("auth_value", ""))

    run(rig, body)


def test_a_resume_stores_its_access_before_it_creates_the_guest_session(rig: Rig) -> None:
    """Every transition after the claim names the session's new access (ADR-775 section 3): the access is on the row
    when the guest is asked to create the session."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        seen: list[Any] = []
        original = pk.guest.create_session

        async def create(request: Any) -> Any:
            seen.append((await pk.session(sid)).model_access)
            return await original(request)

        pk.guest.create_session = create  # type: ignore[method-assign]
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == "resumed"
        assert seen == [(await pk.session(sid)).model_access]
        assert seen[0] is not None

    run(rig, body)


def test_after_a_device_restart_the_waiting_prompt_of_a_working_session_is_delivered(rig: Rig) -> None:
    """HOT-25: the device restarted (power cut) while a main session worked. Its VM is `stopped`, the store still says
    `working`, and a follow-up prompt waits for it at the guest (handed over at once, held for the end of the turn).
    The session area suspends it (`device_restart`); the guest's hold is gone with its session, so the next round of
    the deliverer resumes it on its VM with `--resume` and hands the waiting prompt over again."""
    from agent_runner.sessions.service import SessionService  # noqa: PLC0415

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="working")
        event_id = add_prompt(env, 1, "follow", text="Weiter nach dem Stromausfall")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert pk.guest.texts() == ["Weiter nach dem Stromausfall"]  # working: the guest holds it
        assert (await pk.row(event_id)).state == "typed"
        row = await pk.vm()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (row.id,))  # the restart
        assert await SessionService(pk.kit.session_env).vms_stopped() == 1
        assert ("suspended", "device_restart") in await pk.kit.transitions(sid)
        await pk.deliverer.run_once()
        request = next(value for name, value in pk.guest.calls if name == "create_session")
        assert (request["session_id"], request["resume_claude_session_id"]) == (sid, CLAUDE_ID)
        assert pk.kit.vms.calls[-1]["prefer"] == [row.id]  # its own VM, started again
        assert pk.guest.texts() == ["Weiter nach dem Stromausfall"] * 2
        await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
        assert (await pk.row(event_id)).state == "accepted"

    run(rig, body)

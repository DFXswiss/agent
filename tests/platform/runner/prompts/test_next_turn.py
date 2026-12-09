"""U-RUN-prompts (ADR-641 section 3, 05-runner.md section 6.3): a changed task model applies from the next turn. An idle
main session whose entry requires another model than the one it runs on is suspended at once and resumed on that
model with its next prompt (`claude --resume` with the new `--model`); a prompt that reaches it before that suspends
and resumes it first. A working session finishes its turn; a person's terminal, the main orchestrator's session and a
refused suspend are left alone without a loop."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.model import access
from agent_runner.prompts.deliver import DEFAULT_TARGET
from agent_runner.terminal import attached

from ..reconcile.rig import Rig
from ..sessions.kit import deciding, desired, session_id, wire
from .kit import CLAUDE_ID, MODEL, PKit, add_prompt, pull, run, setup

AT = "2026-11-21T12:00:02.000Z"
PRO = "deepseek/deepseek-v4-pro"
"""The task's new model: allowed for the `platform` access the sessions of the prompt kit run on (with `MODEL`)."""


def task_state(*numbers: int, model: str | None = PRO, required: bool = True) -> dict[str, Any]:
    """The device state: the sessions `numbers` of a task whose model is `model` (ADR-641 section 2)."""
    return {
        **deciding(),
        "sessions": [
            wire(desired(n, state="idle", model_access_pref="platform", model_id_pref=model, model_required=required))
            for n in numbers
        ],
    }


def suspends(pk: PKit, sid: str) -> int:
    return pk.guest.calls.count(("control", (sid, "suspend")))


def created(pk: PKit) -> list[dict[str, Any]]:
    return [value for name, value in pk.guest.calls if name == "create_session"]


def test_an_idle_session_is_suspended_at_once_and_resumed_on_the_tasks_new_model(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        senv = pk.kit.session_env
        sid = await pk.add_session(state="idle")
        working = await pk.add_session(2, state="working")
        same = await pk.add_session(3, state="idle")
        senv.desired = {
            **deciding(),
            "sessions": [*task_state(1, 2)["sessions"], *task_state(3, model=MODEL)["sessions"]],
        }
        await pk.deliverer.suspend_idle()  # first sight, without waiting for the idle time
        assert suspends(pk, sid) == 1
        assert (await pk.session(sid)).state == "suspended"
        assert any(f"model_switch session_id={sid} model={PRO} at=idle" in line for line in pk.lines)
        # a working session finishes its turn; one on the task's model already is not touched
        assert suspends(pk, working) == 0
        assert suspends(pk, same) == 0
        # the next prompt resumes it with the task's model, in the same conversation
        event_id = add_prompt(env, 1, "follow", text="Weiter")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        [request] = created(pk)
        assert (request["session_id"], request["resume_claude_session_id"]) == (sid, CLAUDE_ID)
        assert request["model"]["model_id"] == PRO
        assert (await pk.session(sid)).model_id == PRO
        assert pk.guest.texts() == ["Weiter"]
        # the turn on the task's model ends; idle on it: nothing more until the idle time
        await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
        await pk.journal(sid, state="idle", at=AT)
        assert (await pk.session(sid)).state == "idle"
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 1

    run(rig, body)


def test_a_prompt_to_an_idle_session_on_another_model_suspends_and_resumes_it_first(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        senv = pk.kit.session_env
        sid = await pk.add_session(state="idle")
        senv.desired = task_state(1)
        event_id = add_prompt(env, 1, "p", text="Neue Aufgabe")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)  # holds the session's lock: the suspend must not take it again
        names = pk.guest.names()
        assert names.index("control") < names.index("create_session") < names.index("register_prompt")
        assert suspends(pk, sid) == 1
        [request] = created(pk)
        assert request["model"]["model_id"] == PRO
        assert pk.guest.sent() == [event_id]
        assert ("suspended", None) in await pk.kit.transitions(sid)
        assert any(f"model_switch session_id={sid} model={PRO} at=prompt" in line for line in pk.lines)

    run(rig, body)


def test_a_session_whose_resolution_this_daemon_does_not_know_keeps_its_model(rig: Rig) -> None:
    """A session resolved by an older runner or before a restart of the daemon: its entry names a preference only (no
    task model), so nothing tells that it changed - it keeps its model until its next resume."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        pk.kit.session_env.desired = task_state(1, required=False)  # the person's default: a preference only
        await pk.deliverer.suspend_idle()
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert suspends(pk, sid) == 0
        assert created(pk) == []
        assert pk.guest.sent() == [event_id]

    run(rig, body)


async def turn(env: Any, pk: PKit, sid: str, seq: int) -> None:
    """A prompt to the session, delivered (a resume first when it is suspended), accepted, and the turn's end."""
    event_id = add_prompt(env, seq, f"p{seq}")
    await pull(env)
    await pk.route(sid, seq, event_id)
    await pk.deliverer.advance(sid)
    await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
    await pk.journal(sid, state="idle", at=AT)


def test_a_cleared_task_model_applies_from_the_next_turn_without_a_loop(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        senv = pk.kit.session_env
        sid = await pk.add_session(state="idle")
        senv.desired = task_state(1)  # the task's model
        await pk.deliverer.suspend_idle()
        await turn(env, pk, sid, 1)
        assert (await pk.session(sid)).model_id == PRO
        assert access.provisions(env.context).models[sid] == (PRO, True)  # what the resume resolved with
        # the task's model is cleared: the person's default (none) - the platform access resolves it to its default
        senv.desired = task_state(1, model=None, required=False)
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 2
        assert any(f"model_switch session_id={sid} model={MODEL} at=idle" in line for line in pk.lines)
        await turn(env, pk, sid, 2)
        assert [request["model"]["model_id"] for request in created(pk)] == [PRO, MODEL]
        assert (await pk.session(sid)).model_id == MODEL
        assert access.provisions(env.context).models[sid] == (None, False)
        # the resume stored what the comparison expects: no further switch
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 2
        assert (await pk.session(sid)).state == "idle"

    run(rig, body)


def test_a_changed_personal_default_never_switches_a_running_session(rig: Rig) -> None:
    """`PUT /v1/me/settings` with a new default model: the entry's preference changes, never required. The idle
    session keeps its model through the idle round and its next prompt; its next start or resume takes the new one."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        senv = pk.kit.session_env
        sid = await pk.add_session(state="suspended")
        senv.desired = task_state(1, model=MODEL, required=False)  # the person's default
        await turn(env, pk, sid, 1)  # resumed: resolved with the preference
        assert access.provisions(env.context).models[sid] == (MODEL, False)
        senv.desired = task_state(1, required=False)  # the person chose another default
        await pk.deliverer.suspend_idle()
        await turn(env, pk, sid, 2)
        assert suspends(pk, sid) == 0
        assert [request["model"]["model_id"] for request in created(pk)] == [MODEL]
        assert (await pk.session(sid)).model_id == MODEL
        assert not any("model_switch" in line for line in pk.lines)

    run(rig, body)


def test_a_clear_without_a_switch_then_a_changed_default_switches_nothing(rig: Rig) -> None:
    """The task's model is cleared while the session already runs what the person's default resolves to: no switch,
    and the resolution counts as the preference from then on, so a later change of the default switches nothing
    either (ADR-641 section 3)."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        senv = pk.kit.session_env
        models = access.provisions(env.context).models
        sid = await pk.add_session(state="suspended")
        senv.desired = task_state(1, model=MODEL)  # the task's model: the one the session runs
        await turn(env, pk, sid, 1)
        assert models[sid] == (MODEL, True)
        senv.desired = task_state(1, model=MODEL, required=False)  # cleared: the default resolves to the same model
        await pk.deliverer.suspend_idle()
        assert models[sid] == (MODEL, False)
        senv.desired = task_state(1, required=False)  # then the person chose another default
        await pk.deliverer.suspend_idle()
        await turn(env, pk, sid, 2)
        assert suspends(pk, sid) == 0
        assert [request["model"]["model_id"] for request in created(pk)] == [MODEL]
        assert (await pk.session(sid)).model_id == MODEL
        assert not any("model_switch" in line for line in pk.lines)

    run(rig, body)


def test_what_a_cleared_or_unchanged_entry_switches_to(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        senv = pk.kit.session_env
        deliverer = pk.deliverer
        models = access.provisions(env.context).models
        sid = await pk.add_session(state="idle")
        session = await pk.session(sid)
        # the entry names what the session was resolved with: nothing to change
        models[sid] = (PRO, False)
        senv.desired = task_state(1, required=False)
        assert deliverer._new_model(session) is None
        # a changed personal default (resolved with a preference, never required) that resolves to another model:
        # nothing either - it applies at the next start or resume
        models[sid] = (MODEL, False)
        assert deliverer._new_model(session) is None
        # a cleared task model whose preference the access kind resolves to the model it runs: nothing either, and it
        # counts as the preference from now on - a later change of the default switches nothing
        models[sid] = (PRO, True)
        senv.desired = task_state(1, model="claude-opus-5-5", required=False)
        assert deliverer._new_model(session) is None
        assert models[sid] == ("claude-opus-5-5", False)
        senv.desired = task_state(1, required=False)
        assert deliverer._new_model(session) is None
        # Claude Code's default (no `--model`) on a subscription: the sentinel, tried once
        on_opus = replace(session, model_access="subscription", model_id="claude-opus-5-5")
        models[sid] = ("claude-opus-5-5", True)
        senv.desired = task_state(1, model=None, required=False)
        assert deliverer._new_model(on_opus) == DEFAULT_TARGET
        deliverer.switched[sid] = DEFAULT_TARGET
        assert deliverer._new_model(on_opus) is None
        # a required entry without a model, a session without a resolved access: nothing
        senv.desired = task_state(1, model=None)
        assert deliverer._new_model(session) is None
        assert deliverer._new_model(replace(session, model_access=None)) is None

    run(rig, body)


def test_a_refused_suspend_does_not_loop_and_is_tried_again_after_the_next_turn(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        pk.kit.session_env.desired = task_state(1)
        pk.guest.fail["control"] = GuestRefused("control", 409, "state_conflict")
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 1
        assert pk.deliverer.switched[sid] == PRO
        # not again at once for the same model, neither by the idle rule's round nor by a prompt
        await pk.deliverer.suspend_idle()
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert suspends(pk, sid) == 1
        assert pk.guest.sent() == [event_id]  # on its model
        assert created(pk) == []
        # the turn ran; idle again, the switch is tried once more and now taken
        await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
        await pk.deliverer.suspend_idle()
        assert sid not in pk.deliverer.switched
        await pk.journal(sid, state="idle", at=AT)
        del pk.guest.fail["control"]
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 2
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)


def test_a_suspend_that_did_not_reach_the_guest_is_tried_again_by_the_next_prompt(rig: Rig) -> None:
    """Nothing was decided when the guest was not reached: the switch is not remembered as tried, so the prompt that
    reaches the idle session suspends and resumes it first (ADR-641 section 3)."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        pk.kit.session_env.desired = task_state(1)
        pk.guest.fail["control"] = GuestUnreachable("control")
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 1
        assert (await pk.session(sid)).state == "idle"
        assert sid not in pk.deliverer.switched
        assert any("suspend_retry" in line for line in pk.lines)
        del pk.guest.fail["control"]
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert suspends(pk, sid) == 2
        [request] = created(pk)
        assert request["model"]["model_id"] == PRO
        assert pk.guest.sent() == [event_id]

    run(rig, body)


def test_a_suspend_while_the_vm_does_not_run_is_tried_again_once_it_runs(rig: Rig) -> None:
    """A VM that does not run is a guest that was not reached: the switch is not remembered as tried, so the idle rule's
    next round makes it once the VM runs again (ADR-641 section 3)."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        pk.kit.session_env.desired = task_state(1)
        row = await pk.vm()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (row.id,))
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 0
        assert sid not in pk.deliverer.switched
        assert (await pk.session(sid)).state == "idle"
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (row.id,))
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 1
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)


def test_a_refused_suspend_before_a_prompt_hands_it_over_on_the_sessions_model(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await pk.add_session(state="idle")
        pk.kit.session_env.desired = task_state(1)
        pk.guest.fail["control"] = GuestRefused("control", 409, "state_conflict")
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert suspends(pk, sid) == 1
        assert created(pk) == []
        assert pk.guest.sent() == [event_id]
        assert (await pk.session(sid)).model_id == MODEL

    run(rig, body)


def test_a_terminal_and_the_main_orchestrator_keep_their_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        watched = await pk.add_session(state="idle")
        orchestrator = await pk.add_session(2, state="idle")
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at, handed_over_at)"
                " VALUES (%s, %s, 'handed_over', now(), now())",
                (orchestrator, session_id(9)),
            )
        pk.kit.session_env.desired = task_state(1, 2)
        first = add_prompt(env, 1, "p1")
        second = add_prompt(env, 2, "p2")
        await pull(env)
        with attached.held(watched):
            await pk.deliverer.suspend_idle()
            await pk.route(watched, 1, first)
            await pk.deliverer.advance(watched)
        await pk.route(orchestrator, 2, second)
        await pk.deliverer.advance(orchestrator)
        await pk.deliverer.suspend_idle()
        assert suspends(pk, watched) == 0
        assert suspends(pk, orchestrator) == 0
        assert created(pk) == []
        assert sorted(pk.guest.sent()) == sorted([first, second])

    run(rig, body)

"""U-RUN-prompts (ADR-791, replacing the switch of ADR-641 section 3): a session never changes its model. A changed or
cleared task model, like a changed personal default, neither suspends an idle session early nor switches it before a
prompt; the idle rule suspends it after its idle time as for every session, and its resume runs the model it is bound
to. The guest answers of the idle rule's suspend (refused, not reached, a VM that does not run) decide nothing."""

from __future__ import annotations

from typing import Any

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable

from ..reconcile.rig import Rig
from ..sessions.kit import deciding, desired, wire
from .kit import CLAUDE_ID, MODEL, PKit, add_prompt, pull, run, setup

AT = "2026-11-21T12:00:02.000Z"
PRO = "deepseek/deepseek-v4-pro"
"""The task's new model: allowed for the `platform` access the sessions of the prompt kit run on (with `MODEL`)."""
BIND = "UPDATE runner.session SET bound_family = 'openrouter', bound_model_id = %s WHERE id = %s"


def task_state(*numbers: int, model: str | None = PRO, required: bool = True) -> dict[str, Any]:
    """The device state: the sessions `numbers` of a task whose model is `model` (ADR-641 section 2), each with the
    binding the hub set for it (`binding`: `MODEL` on DFX access; ADR-791, ADR-818 section 11)."""
    return {
        **deciding(),
        "sessions": [
            wire(
                desired(
                    n,
                    state="idle",
                    model_access_pref="platform",
                    model_id_pref=model,
                    model_required=required,
                    bound_family="openrouter",
                    bound_model_id=MODEL,
                )
            )
            for n in numbers
        ],
    }


def suspends(pk: PKit, sid: str) -> int:
    return pk.guest.calls.count(("control", (sid, "suspend")))


def created(pk: PKit) -> list[dict[str, Any]]:
    return [value for name, value in pk.guest.calls if name == "create_session"]


async def bound(env: Any, pk: PKit, n: int = 1, state: str = "idle") -> str:
    """A session of the prompt kit bound to `MODEL` on DFX access, as its first resolution bound it."""
    sid = await pk.add_session(n, state=state)
    async with env.pool.connection() as conn:
        await conn.execute(BIND, (MODEL, sid))
    return sid


def test_a_changed_task_model_never_switches_an_idle_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=60)
        sid = await bound(env, pk)
        pk.kit.session_env.desired = task_state(1)  # the task's model changed to PRO
        await pk.deliverer.suspend_idle()  # first sight: not suspended before its idle time
        assert suspends(pk, sid) == 0
        event_id = add_prompt(env, 1, "p", text="Neue Aufgabe")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert suspends(pk, sid) == 0
        assert created(pk) == []
        assert pk.guest.sent() == [event_id]
        assert (await pk.session(sid)).model_id == MODEL
        assert not any("model_switch" in line for line in pk.lines)

    run(rig, body)


def test_a_session_suspended_by_the_idle_rule_resumes_on_its_bound_model(rig: Rig) -> None:
    """The task's model (or, cleared, the person's default) names another model: the resume after the idle rule's
    suspend still runs the model the session is bound to, in the same conversation."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=0)
        sid = await bound(env, pk)
        for state in (task_state(1), task_state(1, model=None, required=False)):
            pk.kit.session_env.desired = state
            await pk.deliverer.suspend_idle()
            assert (await pk.session(sid)).state == "suspended"
            seq = len(created(pk)) + 1
            event_id = add_prompt(env, seq, f"p{seq}", text="Weiter")
            await pull(env)
            await pk.route(sid, seq, event_id)
            await pk.deliverer.advance(sid)
            request = created(pk)[-1]
            assert (request["session_id"], request["resume_claude_session_id"]) == (sid, CLAUDE_ID)
            assert request["model"]["model_id"] == MODEL
            assert (await pk.session(sid)).model_id == MODEL
            await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
            await pk.journal(sid, state="idle", at=AT)
        assert len(created(pk)) == 2

    run(rig, body)


def test_a_refused_suspend_counts_the_idle_time_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=0)
        sid = await bound(env, pk)
        pk.kit.session_env.desired = task_state(1)
        pk.guest.fail["control"] = GuestRefused("control", 409, "state_conflict")
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 1
        assert (await pk.session(sid)).state == "idle"
        assert any(f"suspend_refused session_id={sid}" in line for line in pk.lines)
        del pk.guest.fail["control"]
        await pk.deliverer.suspend_idle()
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)


def test_a_suspend_that_did_not_reach_the_guest_is_tried_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=0)
        sid = await bound(env, pk)
        pk.kit.session_env.desired = task_state(1)
        pk.guest.fail["control"] = GuestUnreachable("control")
        await pk.deliverer.suspend_idle()
        assert (await pk.session(sid)).state == "idle"
        assert any(f"suspend_retry session_id={sid}" in line for line in pk.lines)
        del pk.guest.fail["control"]
        row = await pk.vm()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (row.id,))
        await pk.deliverer.suspend_idle()  # its VM does not run: not reached either
        assert suspends(pk, sid) == 1
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (row.id,))
        await pk.deliverer.suspend_idle()
        assert suspends(pk, sid) == 2
        assert (await pk.session(sid)).state == "suspended"

    run(rig, body)

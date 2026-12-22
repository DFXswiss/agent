"""U-RUN-prompts (ADR-1148 section 5): the hold by urgency reaches the device as an ordinary access order with a wait on
the access the session runs on, and the runner carries it out as every wait - no code of its own decides anything.

End to end over the real runner code: the held order interrupts and suspends the working session
(`agent_runner.model.fallback`), a prompt that arrives meanwhile stays pending (`agent_runner.billing.pause.deferred`
through `agent_runner.model.pauses.held`), the release order resumes the session with the continuation of an available
access, and then the waiting prompt is delivered - each once, nothing lost. Credit first: a release while the
organization's credit is used up continues nothing until the credit is back."""

from __future__ import annotations

from typing import Any

from agent_runner.model import fallback, pauses
from agent_runner.sessions.records import time_text

from ..reconcile.rig import Rig
from .kit import PKit, add_prompt, pull, run, setup

UNTIL = 1795000000.0
"""The time of the hub's next look a held order names (`agent_hub.urgency.rule.HOLD_NEXT` after the decision)."""


def _ordered(pk: PKit, sid: str, seq: int, *, wait: dict[str, Any] | None, reason: str | None, **extra: Any) -> None:
    """The hub's device state names a new order for the session: the access of its current order (DFX platform access
    in this kit), with `wait` and the cause of the hold or its release (`cause.reason`)."""
    state = pk.kit.session_env.desired
    assert state is not None
    cause = {"trigger": "timer", "reason": reason}
    sessions = [
        {**item, "access": {**item["access"], "seq": seq, "wait": wait, "cause": cause}}
        if item["session_id"] == sid
        else item
        for item in state["sessions"]
    ]
    pk.kit.session_env.desired = {**state, "sessions": sessions, **extra}


def _billing(exhausted: bool, org: str) -> dict[str, Any]:
    return {"billing": {"api": 1, "active": True, "orgs": {org: {"exhausted": exhausted}}}}


def test_a_hold_suspends_the_session_keeps_a_prompt_and_continues_both_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(1, state="working")
        org = (await pk.session(sid)).org_id
        # the held order: the same access, the wait of the hub's next look, no choice of DFX access
        _ordered(pk, sid, 2, wait={"until": time_text(UNTIL), "dfx_choice": False}, reason="urgency_hold")
        await fallback.run_once(pk.deliverer)
        assert ("control", (sid, "interrupt")) in pk.guest.calls
        assert (await pk.session(sid)).state == "suspended"
        assert pauses.held(env.context, sid)
        pause = await _pause(pk, sid)
        assert pause is not None
        assert (pause.kind, pause.interrupted, pause.until) == (pauses.WAIT, True, pauses.stamp(UNTIL))
        # a prompt arrives meanwhile: it stays pending, nothing reaches the guest
        event_id = add_prompt(env, 1, "follow", text="Weiter?")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        assert pk.guest.texts() == []
        assert (await pk.row(event_id)).state == "pending"
        # the same held order again (an unchanged hold): nothing changes
        await fallback.run_once(pk.deliverer)
        assert await _pause(pk, sid) == pause
        # the release arrives while the organization's credit is used up: credit first, nothing continues
        _ordered(pk, sid, 3, wait=None, reason=None, **_billing(True, org))
        await fallback.run_once(pk.deliverer)
        await pk.deliverer.advance(sid)
        assert pk.guest.texts() == []
        assert pauses.held(env.context, sid)
        # credit is back: the session is resumed with the continuation of an available access, then the prompt
        _ordered(pk, sid, 3, wait=None, reason=None, **_billing(False, org))
        await fallback.run_once(pk.deliverer)
        assert pk.guest.texts() == [fallback.AVAILABLE]
        assert await _pause(pk, sid) is None
        assert not pauses.held(env.context, sid)
        await pk.set_state(sid, "idle")
        await pk.deliverer.advance(sid)
        assert pk.guest.texts() == [fallback.AVAILABLE, "Weiter?"]
        # nothing twice: more runs and deliveries send nothing
        await fallback.run_once(pk.deliverer)
        await pk.deliverer.advance(sid)
        assert pk.guest.texts() == [fallback.AVAILABLE, "Weiter?"]
        assert len(set(pk.guest.sent())) == 2

    run(rig, body)


def test_a_released_hold_wakes_the_delivery_and_resumes_the_idle_session_for_its_prompt(rig: Rig) -> None:
    """2026-12-19 (tasks #1718 and #2216): a session held while idle stays `suspended` after the release (no turn to
    continue); the prompt that arrived during the hold is said once (`resume_held`), the release wakes the delivery at
    once (`fallback.release_wake`), and the delivery resumes the session and hands it the prompt - no continuation
    sentence, nothing twice."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(1, state="idle")
        _ordered(pk, sid, 2, wait={"until": time_text(UNTIL), "dfx_choice": False}, reason="urgency_hold")
        await fallback.run_once(pk.deliverer)
        assert (await pk.session(sid)).state == "suspended"
        pause = await _pause(pk, sid)
        assert pause is not None
        assert not pause.interrupted
        event_id = add_prompt(env, 1, "follow", text="Weiter?")
        await pull(env)
        await pk.route(sid, 1, event_id)
        await pk.deliverer.advance(sid)
        await pk.deliverer.advance(sid)
        assert pk.guest.texts() == []
        assert [line for line in pk.lines if "resume_held" in line and event_id in line] != []
        assert len([line for line in pk.lines if "resume_held" in line]) == 1  # said once per prompt
        # the release: the hold ends, the session stays suspended, and the delivery is woken at once
        pk.deliverer.trigger.clear()
        _ordered(pk, sid, 3, wait=None, reason=None)
        await fallback.run_once(pk.deliverer)
        assert await _pause(pk, sid) is None
        assert not pauses.held(env.context, sid)
        assert (await pk.session(sid)).state == "suspended"
        assert pk.deliverer.trigger.is_set()
        await pk.deliverer.advance(sid)
        assert "create_session" in pk.guest.names()  # resumed for the prompt
        assert pk.guest.texts() == ["Weiter?"]
        # a run that releases nothing wakes nothing
        pk.deliverer.trigger.clear()
        await fallback.run_once(pk.deliverer)
        assert not pk.deliverer.trigger.is_set()
        await pk.deliverer.advance(sid)
        assert pk.guest.texts() == ["Weiter?"]

    run(rig, body)


async def _pause(pk: PKit, sid: str) -> pauses.Pause | None:
    async with pk.env.pool.connection() as conn:
        return await pauses.get(conn, sid)

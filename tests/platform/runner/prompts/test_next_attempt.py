"""U-RUN-prompts: the instruction of a session the hub started again reaches it (ADR-371, 03-api.md section 4.6.3).

The incident of 2026-12-04: three main sessions the hub had started again after a failure (`platform_recovery`)
restored their checkpoint, reached `prompt_delivering` and waited there for more than 15 minutes; their instruction
never came (`runner.prompts first_prompt` was missing from the log, and nothing said why). The prompt row still
belonged to the failed session: a `failed` row (the guest could not get the prompt into the TUI) stayed final, and the
routing to the new session ended silently as `elsewhere` with every reconcile.
"""

from __future__ import annotations

from typing import Any

from agent_runner.prompts import first, queue
from agent_runner.prompts.deliver import Routing

from ..reconcile.rig import Rig
from ..sessions.kit import TASK, WG
from .kit import add_prompt, pull, run, setup
from .test_first import AT, routed


def test_a_prompt_whose_delivery_failed_goes_with_the_start_of_the_next_attempt(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        lost = await pk.add_session(1, state="sandbox_ready")
        event_id = add_prompt(env, 1, "first", text="Behebe den Fehler")
        await pull(env)
        pk.kit.session_env.desired = routed(lost, (1, event_id))
        handed = await first.first_prompt(env.context, await pk.session(lost))
        assert handed is not None and handed.prompt_id == event_id
        await pk.journal(lost, state="agent_starting", at=AT)
        # the guest could not get it into the TUI: the session fails `delivery_failed`, the row `failed`
        await pk.journal(lost, state="prompt_refused", prompt_id=event_id, reason="delivery_failed", at=AT)
        assert (await pk.session(lost)).state == "failed"
        assert (await pk.row(event_id)).state == "failed"
        # the hub's next attempt takes the instruction over (it was never delivered): it goes with its start
        attempt = await pk.add_session(2, state="sandbox_ready")
        pk.kit.session_env.desired = routed(attempt, (1, event_id))
        found = await first.first_prompt(env.context, await pk.session(attempt))
        assert found is not None
        assert (found.prompt_id, found.text) == (event_id, "Behebe den Fehler")
        row = await pk.row(event_id)
        assert (row.session_id, row.state, row.channel) == (attempt, "registered", "start")
        assert any(f"first_prompt session_id={attempt} event_id={event_id}" in line for line in pk.lines)
        assert not any("route_elsewhere" in line for line in pk.lines)

    run(rig, body)


def test_a_failed_row_stays_final_in_its_own_session(rig: Rig) -> None:
    """Within the session that failed to deliver it, the row stays `failed`: routed there again it is not reopened."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(1, state="idle")
        event_id = add_prompt(env, 1, "first")
        await pull(env)
        await pk.route(sid, 1, event_id)
        async with env.pool.connection() as conn:
            assert await queue.set_state(conn, event_id, "failed")
        await pk.route(sid, 1, event_id)
        assert await pk.rows() == {event_id: "failed"}
        await pk.deliverer.run_once()
        assert pk.guest.sent() == []

    run(rig, body)


def test_a_routing_held_by_a_live_session_is_said_once_and_moves_once_it_ended(rig: Rig) -> None:
    """The row stays with a session that has not ended here: the log names the holder once, the routing is repeated
    with every reconcile and moves the row as soon as the holder ended."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        holder = await pk.add_session(1, state="vm_assigning")
        event_id = add_prompt(env, 1, "first")
        await pull(env)
        await pk.route(holder, 1, event_id)
        attempt = await pk.add_session(2, state="prompt_delivering")
        for _ in range(2):
            await pk.deliverer.apply_desired(routed(attempt, (1, event_id)))
        noted = [line for line in pk.lines if "route_elsewhere" in line]
        assert len(noted) == 1
        assert (
            f"runner.prompts route_elsewhere session_id={attempt} event_id={event_id} holder={holder}"
            " holder_state=vm_assigning row_state=pending"
        ) in noted[0]
        await pk.deliverer.run_once()
        assert pk.guest.sent() == []
        # the holder ended (the hub no longer lists it, the runner stopped it): the next routing moves the row
        await pk.set_state(holder, "stopped")
        await pk.deliverer.apply_desired(routed(attempt, (1, event_id)))
        row = await pk.row(event_id)
        assert (row.session_id, row.state) == (attempt, "pending")
        await pk.deliverer.run_once()
        assert pk.guest.sent() == [event_id]

    run(rig, body)


def test_an_accepted_row_of_an_unknown_session_is_said_with_its_holder_unknown(rig: Rig) -> None:
    """A row the hub's delivered list made `accepted` for a session this device does not know (after a store wipe)
    stays final; the routing to another session says so."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        event_id = add_prompt(env, 1, "first")
        await pull(env)
        other = "01930005-0000-7000-8000-000000000077"
        attempt = await pk.add_session(2, state="prompt_delivering")
        await pk.deliverer.apply_desired(routed(attempt, (1, event_id), delivered={other: [event_id]}))
        row = await pk.row(event_id)
        assert (row.session_id, row.state) == (other, "accepted")
        expected = (
            f"runner.prompts route_elsewhere session_id={attempt} event_id={event_id} holder={other}"
            " holder_state=unknown row_state=accepted"
        )
        assert any(expected in line for line in pk.lines)

    run(rig, body)


def test_a_prompt_the_inbox_has_not_reached_is_said_once(rig: Rig) -> None:
    """The event of a routing is not stored and its scope's cursor is below it (the scope waits, for example for a
    key, `runner.inbox key_waiting`): nothing is refused, the log names it once, the next routing tries again."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(1, state="prompt_delivering")
        event_id = "01930006-0000-7000-8000-000000000042"
        for _ in range(2):
            await pk.deliverer.route([Routing(TASK, sid, WG, 900, event_id)])
        noted = [line for line in pk.lines if "route_waiting" in line]
        assert len(noted) == 1
        assert f"runner.prompts route_waiting session_id={sid} event_id={event_id} scope={WG} seq=900 cursor=" in noted[0]
        assert await pk.audit_codes() == []
        assert await pk.rows() == {}

    run(rig, body)


def test_a_resume_does_not_hand_over_a_row_routed_to_another_session_meanwhile(rig: Rig) -> None:
    """A long resume of a session: meanwhile the hub ended it and routed its prompt to the next attempt. The delivery
    of the old session, when it comes back, leaves that row alone."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        old = await pk.add_session(1, state="idle")
        event_id = add_prompt(env, 1, "first")
        await pull(env)
        await pk.route(old, 1, event_id)
        head = await pk.row(event_id)
        await pk.set_state(old, "stopped")
        attempt = await pk.add_session(2, state="sandbox_ready")
        await pk.route(attempt, 1, event_id)
        await pk.deliverer._send(await pk.session(old), head)
        row = await pk.row(event_id)
        assert (row.session_id, row.state) == (attempt, "pending")
        assert pk.guest.sent() == []
        assert any(f"runner.prompts not_handed session_id={old} event_id={event_id}" in line for line in pk.lines)

    run(rig, body)

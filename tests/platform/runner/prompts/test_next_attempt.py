"""U-RUN-prompts: the instruction of a session the hub started again reaches it, and a routing that cannot take effect
says why (ADR-371, ADR-087 section 3.4, 03-api.md section 4.6.3).

The incident of 2026-12-04: three main sessions the hub had started again after a failure (`platform_recovery`)
restored their checkpoint, reached `prompt_delivering` and waited there for more than 15 minutes; their instruction
never came (`runner.prompts first_prompt` was missing from the log, and nothing said why). The row of the instruction
stayed with an earlier session: accepted by the session whose turn was interrupted, while the hub had not named that
session in the attempt's `failovers` entry (an attempt after an attempt that delivered nothing,
`agent_hub.sessions.recovery`, "A chain of attempts"). The routing ended as `elsewhere` with every reconcile, silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_runner.guestlink.errors import GuestRefused
from agent_runner.prompts import deliver, first, queue
from agent_runner.prompts.deliver import Routing
from agent_runner.prompts.resume import RESUMED

from ..reconcile.rig import Rig
from ..sessions.kit import TASK, WG
from .kit import PKit, PromptGuest, add_prompt, pull, run, setup
from .test_first import AT, routed


def failover(desired: dict[str, Any], session: str, lost: str) -> dict[str, Any]:
    """The desired state with the `failovers` entry of `session`, which continues `lost`."""
    return {**desired, "failovers": [{"session_id": session, "from_session": lost, "cancelled_runs": 0}]}


def noted(pk: PKit, kind: str) -> list[str]:
    return [line for line in pk.lines if f"runner.prompts {kind} " in line]


def test_the_attempt_after_an_attempt_that_delivered_nothing_starts_with_the_instruction(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        lost = await pk.add_session(1, state="working")
        event_id = add_prompt(env, 1, "first", text="Behebe den Fehler")
        await pull(env)
        await pk.route(lost, 1, event_id)
        await pk.journal(lost, state="prompt_accepted", prompt_id=event_id, at=AT)
        assert (await pk.row(event_id)).state == "accepted"
        await pk.set_state(lost, "failed")  # its VM went away while the turn ran
        # the hub's first attempt failed its start before the instruction reached it (no row of it here); the second
        # attempt, as the hub before this change described it: no `failovers` entry - nothing, and the log says why
        second = await pk.add_session(3, state="sandbox_ready")
        pk.kit.session_env.desired = routed(second, (1, event_id))
        assert await first.first_prompt(env.context, await pk.session(second)) is None
        [line] = noted(pk, "route_elsewhere")
        assert f"session_id={second} event_id={event_id} holder={lost}" in line
        assert "holder_state=failed row_state=accepted" in line
        # with the hub's marks the attempt continues the session that accepted it: the instruction goes with its start
        third = await pk.add_session(4, state="sandbox_ready")
        pk.kit.session_env.desired = failover(routed(third, (1, event_id)), third, lost)
        found = await first.first_prompt(env.context, await pk.session(third))
        assert found is not None
        assert (found.prompt_id, found.text) == (event_id, "Behebe den Fehler")
        row = await pk.row(event_id)
        assert (row.session_id, row.state, row.channel) == (third, "registered", "start")
        assert any(f"first_prompt session_id={third} event_id={event_id}" in line for line in pk.lines)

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
        [line] = noted(pk, "route_elsewhere")
        assert f"session_id={attempt} event_id={event_id} holder={holder}" in line
        assert "holder_state=vm_assigning row_state=pending" in line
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
        [line] = noted(pk, "route_elsewhere")
        assert f"holder={other} holder_state=unknown row_state=accepted" in line

    run(rig, body)


def test_a_prompt_the_inbox_has_not_reached_is_said_once(rig: Rig) -> None:
    """The event of a routing is not stored and its scope's cursor is below it (the scope waits, for example for a
    key, `runner.inbox key_waiting`): nothing is refused, the log names it once, the next routing tries again. The
    memory of what was said is bounded."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(1, state="prompt_delivering")
        event_id = "01930006-0000-7000-8000-000000000042"
        for _ in range(2):
            await pk.deliverer.route([Routing(TASK, sid, WG, 900, event_id)])
        [line] = noted(pk, "route_waiting")
        assert f"session_id={sid} event_id={event_id} scope={WG} seq=900 cursor=" in line
        assert await pk.audit_codes() == []
        assert await pk.rows() == {}
        # full: the memory starts over, and the routing is said once more
        pk.deliverer.noted = {("missing", str(n), sid) for n in range(deliver.NOTED_MAX)}
        await pk.deliverer.route([Routing(TASK, sid, WG, 900, event_id)])
        assert len(noted(pk, "route_waiting")) == 2
        assert pk.deliverer.noted == {("missing", event_id, sid)}

    run(rig, body)


def test_a_resume_does_not_hand_over_a_row_routed_to_another_session_meanwhile(rig: Rig) -> None:
    """A long resume of a suspended session: meanwhile the hub ended it and routed its prompt to the next attempt.
    When the resume comes back, the old session's delivery leaves that row alone."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        old = await pk.add_session(1, state="suspended")
        event_id = add_prompt(env, 1, "first")
        await pull(env)
        await pk.route(old, 1, event_id)
        attempt = await pk.add_session(2, state="sandbox_ready")

        async def resume(_session: Any, _amend: Any = None) -> str:
            await pk.set_state(old, "stopped")
            await pk.route(attempt, 1, event_id)
            return RESUMED

        pk.deliverer.resumer.resume = resume  # type: ignore[method-assign,assignment]
        await pk.deliverer.advance(old)
        row = await pk.row(event_id)
        assert (row.session_id, row.state) == (attempt, "pending")
        assert pk.guest.sent() == []
        assert any(f"not_handed session_id={old} event_id={event_id}" in line for line in pk.lines)

    run(rig, body)


@dataclass
class MovingGuest(PromptGuest):
    """A guest whose registration runs `during` first: what happens elsewhere while the call is on its way."""

    during: Any = None

    async def register_prompt(self, sid: str, prompt_id: str, text: str, speaker: str | None = None) -> dict[str, Any]:
        if self.during is not None:
            await self.during()
        return await super().register_prompt(sid, prompt_id, text, speaker)


def test_a_late_guest_answer_of_the_old_session_leaves_the_moved_row_alone(rig: Rig) -> None:
    """The old session ends while its guest call runs; the hub's next attempt takes the prompt with its start. The
    old guest's late refusal - `not_found` (would make it routable again: a second delivery), another error (would
    refuse it: the instruction lost) or `state_conflict` - changes nothing of the attempt's row."""

    async def body(env: Any) -> None:
        guest = MovingGuest()
        pk = await setup(env, guest=guest)

        def mover(old: str, attempt: str, seq: int, event_id: str) -> Any:
            async def moved() -> None:
                await pk.set_state(old, "stopped")
                pk.kit.session_env.desired = routed(attempt, (seq, event_id))
                assert await first.first_prompt(env.context, await pk.session(attempt)) is not None

            return moved

        for n, error in enumerate(("not_found", "id_conflict", "state_conflict")):
            old = await pk.add_session(10 + n, state="idle")
            attempt = await pk.add_session(20 + n, state="sandbox_ready")
            event_id = add_prompt(env, 1 + n, f"p{n}")
            await pull(env)
            await pk.route(old, 1 + n, event_id)
            guest.during = mover(old, attempt, 1 + n, event_id)
            guest.prompt_errors = [GuestRefused("prompts", 404 if error == "not_found" else 409, error)]
            await pk.deliverer.advance(old)
            row = await pk.row(event_id)
            assert (row.session_id, row.state, row.channel) == (attempt, "registered", "start")
            said = f"guest_refused session_id={old} event_id={event_id} error={error}"
            assert any(said in line for line in pk.lines)
        assert await pk.audit_codes() == []
        async with env.pool.connection() as conn:
            assert not await queue.set_state(conn, event_id, "failed", session_id=old)

    run(rig, body)

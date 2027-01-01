"""U-RUN-model (KONZEPT E-73, ADR-818 section 6; ADR-081 sections 4 and 5): the step `model_fallback` carries the
access order of a running session out - it pauses, suspends, resumes and continues - and decides nothing. This suite
holds the edges of that execution: a wait the hub moves, a hub that takes no wait fields, a credit pause, a guest
that cannot be reached, a session that changed meanwhile, a resume that must wait or fails, a VM that stopped; and
the wiring of the step: the reconcile step, the daemon tasks, the first prompt of a start that waits.

Real session starts and resumes against the fake guest over the credential hub and a real store; the deliverer of the
prompt area holds the session locks (`fallback_kit`)."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.model import (
    access,
    fallback,
    gateways,
    ordered,
    orders,
    pauses,
    reconcile,
    retry,
    session_request,
    tasks,
)
from agent_runner.prompts.resume import RESUMED, desired_of
from agent_runner.reconcile.engine import Run
from agent_runner.sessions.records import time_text
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from agent_runner.vm import records as vm_records
from tests.platform.kind_cases import each_kind

from ..credentials.continued import continued_request, set_turn
from ..credentials.kit import BOB
from ..sessions.kit import CLAUDE, ORG, session_id
from .fallback_kit import AT, ENTRY_A, HOUR, FKit, listed, on_entry, on_file, on_platform, order, state
from .kit import ALICE, FLASH, api_key_body, store_record
from .test_operator import token
from .test_orders import NEXT_S, POLL_S, case, obeying, ran_on, secret, started, waiting

VM = "vm-00000001"
FAMILY = SUBSCRIPTIONS[0].family
"""The provider family of the kit's sessions, which run the first program."""
EXHAUSTED = {"billing": {"api": 1, "active": True, "orgs": {ORG: {"exhausted": True}}}}
"""`billing` of a device state whose organization has no credit left (`billing.state.exhausted`)."""


def controls(found: FKit, sid: str) -> list[str]:
    return [value[1] for name, value in found.guest.calls if name == "control" and value[0] == sid]


async def transitions(found: FKit, sid: str) -> list[dict[str, Any]]:
    return [body for body in await found.kit.of_kind("session_transition") if body["session_id"] == sid]


async def vm_state(found: FKit, value: str) -> None:
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.vm SET state = %s WHERE id = %s", (value, VM))


def test_a_wait_is_carried_out_as_the_hub_names_it_and_follows_its_changes(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        context = found.context
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        until = AT + HOUR
        # a hub that takes no fields of the model fallback: suspended for the wait, without `wait_until`
        found.set_desired(state(listed(1, {**order(2, "api_key"), "wait": waiting(until)}), api=False))
        await fallback.run_once(found.deliverer)
        last = (await transitions(found, sid))[-1]
        assert (last["state"], last["reason"]) == ("suspended", access.QUOTA)
        assert "wait_until" not in last
        assert "dfx_choice" not in last
        assert pauses.held(context, sid)
        # the hub moves the end of the wait and offers DFX access: the row follows the order
        later = until + HOUR
        found.set_desired(obeying(listed(1, {**order(3, "api_key"), "wait": waiting(later, True)})))
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.until, pause.dfx_choice) == (pauses.stamp(later), True)
        # the same wait again: nothing changes, the session keeps holding its prompts
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) == pause
        assert pauses.held(context, sid)
        # the order waits no more, but the organization's credit is used up: credit first, nothing is continued
        found.set_desired({**obeying(listed(1, order(4, "api_key"))), **EXHAUSTED})
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is not None
        assert pauses.held(context, sid)
        assert found.guest.texts() == []
        # credit is back: resumed on the ordered access with the sentence of the move
        found.set_desired(obeying(listed(1, order(4, "api_key"))))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert (await found.stored(sid)).model_access == "api_key"
        assert len(found.guest.texts()) == 1
        assert not pauses.held(context, sid)

    case(store_dsn, tmp_path, body)


def test_a_hub_with_the_fields_gets_the_wait_in_the_transition(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        until = AT + HOUR
        found.set_desired(obeying(listed(1, {**order(2, "api_key"), "wait": waiting(until, True)})))
        await fallback.run_once(found.deliverer)
        last = (await transitions(found, sid))[-1]
        assert (last["state"], last["reason"], last["wait_until"], last["dfx_choice"]) == (
            "suspended",
            access.QUOTA,
            time_text(until),
            True,
        )
        # the session ended meanwhile: its pause ends with it
        await found.state(sid, "stopped")
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert f"model_pause_ended session_id={sid}" in found.log()

    case(store_dsn, tmp_path, body)


@each_kind()
def test_a_suspension_of_the_default_model_names_null_only_to_a_hub_that_takes_it(
    store_dsn: str, tmp_path: Path, subscription_kind: str
) -> None:
    """The same for the sessions of both programs; the golden image names no version of the further one."""
    program = BY_KIND[subscription_kind].program

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        sid = await started(found, 1, on_entry("a"))
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET program_versions = '{}'")
            await conn.execute(
                "UPDATE runner.session SET model_id = NULL, agent_program = %s WHERE id = %s", (program, sid)
            )
        for said in ({}, {"transition_resets": True}):
            found.env.sync.take(said)
            await found.state(sid, "working")
            await fallback.suspend(env, sid, fallback.SWITCH_REASON, {})
            last = (await transitions(found, sid))[-1]
            none = None if said else "left out"
            assert (last["state"], last.get("model_id", "left out")) == ("suspended", none)
            version = CLAUDE if program == SUBSCRIPTIONS[0].program else none
            assert last.get("agent_version", "left out") == version

    case(store_dsn, tmp_path, body)


def test_a_guest_that_cannot_be_reached_is_asked_again_by_the_next_run(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        found.guest.calls.clear()
        found.guest.fail["control"] = GuestUnreachable("control")
        found.set_desired(obeying(listed(1, order(2, "api_key"))))
        # the interrupt of the running turn fails: the pause is recorded, the session runs on and holds nothing
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.suspended, pause.interrupted) == (pauses.SWITCH, False, True)
        assert controls(found, sid) == ["interrupt"]
        assert not pauses.held(found.context, sid)
        # the next run asks again; the turn ended meanwhile, so only the suspension is asked - it fails as well
        await found.state(sid, "idle")
        await fallback.run_once(found.deliverer)
        assert controls(found, sid) == ["interrupt", "suspend"]
        assert (await found.stored(sid)).state == "idle"
        assert "model_suspend_failed" in found.log()
        # the guest answers again: suspended, resumed on the ordered access and told (its turn was interrupted)
        del found.guest.fail["control"]
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert (await found.stored(sid)).model_access == "api_key"
        names = fallback.names(FAMILY)
        expected = fallback.ORDERED.format(source=names["operator"], target=names["api_key"])
        assert found.guest.texts() == [expected]

    case(store_dsn, tmp_path, body)


@each_kind()
def test_the_continued_session_reads_the_names_of_its_own_provider(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """The sentence names the subscription behind the program this device provisioned the session for. The move itself is
    the first program's: the session is suspended and woken by a stand-in, only the sentence is looked at."""
    entry = BY_KIND[subscription_kind]

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET agent_program = %s WHERE id = %s", (entry.program, sid))

        async def resumed(session: Any) -> str:
            await found.state(session.id, "idle")
            async with found.env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET model_access = 'platform' WHERE id = %s", (sid,))
            return RESUMED

        monkeypatch.setattr(found.deliverer.resumer, "resume", resumed)
        monkeypatch.setattr(fallback, "label_of", moved_label)
        found.set_desired(obeying(listed(1, order(2, "platform", None))))
        await fallback.run_once(found.deliverer)
        [told] = found.guest.texts()
        assert told == fallback.sentence("operator", "platform", None, family=entry.family)
        assert f"from the organization's {entry.name} subscription to" in told

    async def moved_label(_env: Any, session: Any) -> tuple[str, str | None]:
        return ("platform" if session.model_access == "platform" else "operator"), None

    case(store_dsn, tmp_path, body)


def test_a_session_suspended_or_ended_meanwhile_and_a_failing_round(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        # an order without an access is no occasion for this step: the renewal withdraws the access
        found.set_desired(obeying(listed(1, order(2, None, None, reason=access.UNAVAILABLE))))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert (await found.stored(sid)).state == "working"
        # the session is suspended by another rule between the look at its order and its lock: nothing is paused
        label_of = fallback.label_of

        async def suspended_meanwhile(env_: Any, session: Any) -> tuple[str, str | None]:
            await found.state(session.id, "suspended")
            return await label_of(env_, session)

        found.set_desired(obeying(listed(1, order(3, "api_key"))))
        monkeypatch.setattr(fallback, "label_of", suspended_meanwhile)
        await fallback.run_once(found.deliverer)
        monkeypatch.setattr(fallback, "label_of", label_of)
        assert await found.pause_row(sid) is None
        # a pause the guest could not take yet, and the session was suspended by the idle rule meanwhile: the row
        # follows, and the interrupted session is resumed on the ordered access
        await found.state(sid, "working")
        found.guest.fail["control"] = GuestUnreachable("control")
        await fallback.run_once(found.deliverer)
        del found.guest.fail["control"]
        await found.state(sid, "suspended")
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert (await found.stored(sid)).model_access == "api_key"
        assert len(found.guest.texts()) == 1
        # `suspend` of a session that may no longer be suspended writes no transition
        await found.state(sid, "failed")
        before = len(await transitions(found, sid))
        await fallback.suspend(env, sid, fallback.SWITCH_REASON, {})
        assert len(await transitions(found, sid)) == before
        # a round that fails for one session is logged and leaves the others to the run
        other = await started(found, 2, on_entry("b"))
        found.set_desired(obeying(listed(2, order(2, "api_key"))))
        found.guest.fail["control"] = RuntimeError("boom")
        await fallback.run_once(found.deliverer)
        assert f"model_fallback_failed session_id={other} error=RuntimeError" in found.log()
        assert not pauses.held(found.context, other)
        # a step without a daemon context does nothing
        await fallback.run_once(SimpleNamespace(env=SimpleNamespace(context=None)))

    case(store_dsn, tmp_path, body)


def test_a_continuation_waits_for_its_vm_its_guest_and_its_resume(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ordered, "NEXT_S", 0.0)

    async def body(found: FKit) -> None:
        context = found.context
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        until = AT + HOUR
        found.set_desired(obeying(listed(1, {**on_entry("a", 2), "wait": waiting(until)})))
        await fallback.run_once(found.deliverer)
        assert (await found.stored(sid)).state == "suspended"
        # a prompt of a person resumed the session meanwhile; its order waits no more, but its VM does not run now
        await found.state(sid, "idle")
        await vm_state(found, "stopped")
        found.set_desired(obeying(listed(1, on_entry("a", 3))))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is not None
        assert pauses.held(context, sid)
        # the VM runs again, the guest does not take the sentence yet
        await vm_state(found, "running")
        found.guest.fail["register_prompt"] = GuestUnreachable("register_prompt")
        await fallback.run_once(found.deliverer)
        assert f"model_continue_failed session_id={sid} code=guest_unreachable" in found.log()
        assert await found.pause_row(sid) is not None
        # then it does: told that the quota is back (the same access) - the same prompt as the try before, so the
        # guest takes it once -, without a second resume
        del found.guest.fail["register_prompt"]
        creates = found.guest.names().count("create_session")
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.AVAILABLE] * 2
        assert len(set(found.guest.sent())) == 1
        assert found.guest.names().count("create_session") == creates
        assert await found.pause_row(sid) is None

        # a move whose resume cannot reach the guest is tried again by the next run ...
        other = await started(found, 2, on_entry("b"))
        found.set_desired(obeying(listed(2, order(2, "api_key", former=ran_on("operator", "exhausted", until)))))
        found.guest.fail["create_session"] = GuestUnreachable("create_session")
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(other) is not None
        assert (await found.stored(other)).state in ("resuming", "suspended")
        del found.guest.fail["create_session"]
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(other) is None
        assert found.guest.texts()[-1] == fallback.sentence("operator", "api_key", pauses.stamp(until), family=FAMILY)
        assert secret(found.credentials()[-1][1]) != token(2)
        # ... and one whose resume fails ends the pause without a sentence: the ordered record is gone, the runner's
        # check refuses the order, and no other access is taken. The first run keeps the pause open for the hub's
        # next order; none comes in time (the suites run with no time for it), and the next run fails the session
        third = await started(found, 3, on_entry("a"))
        found.set_desired(obeying(listed(3, on_file("gone", 2))))
        await gateways.refresh(found.kit.session_env, await found.stored(third))
        told = len(found.guest.texts())
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(third) is not None
        assert ("failed", access.UNAVAILABLE) not in await found.kit.transitions(third)
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(third) is None
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(third)
        assert len(found.guest.texts()) == told

    case(store_dsn, tmp_path, body)


def real_times_and_no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The times of `ordered` as the daemon runs with them - the suites switch them off (conftest) -, and a sleep
    that fails the test: nothing inside the step may wait for the hub's next order."""
    assert NEXT_S == 90.0
    monkeypatch.setattr(ordered, "NEXT_S", NEXT_S)
    monkeypatch.setattr(ordered, "POLL_S", POLL_S)

    async def never(_seconds: float) -> None:
        raise AssertionError("the step model_fallback waited for the hub's next order")

    monkeypatch.setattr(ordered, "sleep", never)


def test_the_step_never_waits_for_the_next_order_of_a_refused_resume(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session is moved to another access kind, and the runner's own check refuses the ordered access at the
    resume. The hub's next order can only arrive with a new device state, which the reconcile engine takes after
    this step - so the step must come back at once: with the real time of `ordered` (90 s) it neither sleeps nor
    lets the clock pass, keeps the pause open, and its next run resumes the session on the order the device state
    names then. Without a new order the session fails once that time has passed."""
    real_times_and_no_sleep(monkeypatch)

    async def body(found: FKit) -> None:
        env, context = found.kit.session_env, found.context
        now = [5000.0]
        asked: list[float] = []

        def clock() -> float:
            asked.append(now[0])
            return now[0]

        env.clock = clock
        sid = await started(found, 1, on_entry("a"))
        # the hub orders the owner's own API key; the owner has no such record on this device
        found.set_desired(obeying(listed(1, order(2, "api_key", former=ran_on("operator", "unusable")))))
        await fallback.run_once(found.deliverer)
        refused = [{"session_id": sid, "seq": 2, "reason": "missing"}]
        assert await found.kit.of_kind("access_refused") == refused
        assert f"resume_deferred session_id={sid} reason=order_pending" in found.log()
        # the pause stays open, the session holds its prompts and is `suspended` again; nothing went to the guest
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.interrupted) == (pauses.SWITCH, True)
        assert pauses.held(context, sid)
        assert (await found.stored(sid)).state == "suspended"
        assert found.guest.names().count("create_session") == 1  # the start's
        assert sid in found.deliverer.resumer.unsent
        assert orders.memory(context).refusals == {sid: orders.Refusal(2, 1, now[0])}
        assert set(asked) == {now[0]}  # no time passed inside the step
        # the same order at the next run: still pending, reported once
        now[0] += 5.0
        await fallback.run_once(found.deliverer)
        assert await found.kit.of_kind("access_refused") == refused
        assert await found.pause_row(sid) is not None
        # the next device state brings the hub's next order: the run resumes the session on it and continues it
        found.set_desired(obeying(listed(1, order(3, "platform", None, former=ran_on("operator", "unusable")))))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert (await found.stored(sid)).model_access == "platform"
        assert found.guest.texts() == [fallback.sentence("operator", "platform", None, family=FAMILY)]
        assert orders.memory(context).refusals == {}
        assert not pauses.held(context, sid)

    case(store_dsn, tmp_path, body)


def test_an_order_of_another_kind_that_does_not_serve_the_required_model_is_never_ignored(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A running main session with a required model gets an order for another access kind whose catalog does not
    serve that model. `ordered.outcome` answered None for it, as for an order without an access - which the step
    leaves to the renewal, and the renewal keeps the gateway of a main session for an order of another kind: the
    session ran on, on the access the order had left, and nobody was told. Now the order is carried out like any
    order of another kind: the session is paused, its resume reports the refusal (`access_refused`,
    `model_not_served`), and the hub's next order continues it."""
    real_times_and_no_sleep(monkeypatch)
    required = {"model_id_pref": FLASH, "model_required": True}

    async def body(found: FKit) -> None:
        env, context = found.kit.session_env, found.context
        env.clock = lambda: 5000.0
        sid = await started(found, 1, on_platform(), **required)
        unserved = order(2, former=ran_on("platform", "unusable"))
        found.set_desired(obeying(listed(1, unserved, **required)))
        wanted = desired_of(env, await found.stored(sid))
        assert ordered.outcome(env, wanted) == ordered.Unserved(orders.MODEL_NOT_SERVED)
        # the renewal alone keeps the gateway of a main session for an order of another kind ...
        await gateways.refresh(env, await found.stored(sid))
        assert (await found.stored(sid)).state == "working"
        assert await found.kit.of_kind("access_refused") == []
        # ... so the step carries the order out: paused, and the resume's own check reports the refusal
        await fallback.run_once(found.deliverer)
        refused = [{"session_id": sid, "seq": 2, "reason": orders.MODEL_NOT_SERVED}]
        assert await found.kit.of_kind("access_refused") == refused
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.interrupted, pause.from_access) == (pauses.SWITCH, True, "platform")
        assert pauses.held(context, sid)
        assert (await found.stored(sid)).state == "suspended"
        assert controls(found, sid) == ["interrupt", "suspend"]
        # the same order at the next run: the pause stays open, the refusal is reported once
        await fallback.run_once(found.deliverer)
        assert await found.kit.of_kind("access_refused") == refused
        assert await found.pause_row(sid) is not None
        # the hub decides again without the refused access: the session continues on its next order
        found.set_desired(obeying(listed(1, on_platform(3), **required)))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert (await found.stored(sid)).model_access == "platform"
        assert found.guest.texts() == [fallback.AVAILABLE]
        assert not pauses.held(context, sid)

    case(store_dsn, tmp_path, body)


def test_a_wait_and_a_withdrawal_carry_an_order_the_check_refuses_out_as_well(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other readers of `ordered.outcome`: a session that waits is resumed when its order names an access - also
    one the runner's check refuses, which the resume then reports instead of the session waiting for good -, and a
    session whose access was withdrawn is paused for such an order, not failed (`gateways._paused`)."""
    real_times_and_no_sleep(monkeypatch)
    required = {"model_id_pref": FLASH, "model_required": True}

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        env.clock = lambda: 5000.0
        # a session that waits on DFX access
        sid = await started(found, 1, on_platform(), **required)
        found.set_desired(obeying(listed(1, {**on_platform(2), "wait": waiting(AT + HOUR)}, **required)))
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, (await found.stored(sid)).state) == (pauses.WAIT, "suspended")
        # the order waits no more and names an access that does not serve the model: resumed, refused, reported
        found.set_desired(obeying(listed(1, order(3), **required)))
        await fallback.run_once(found.deliverer)
        assert await found.kit.of_kind("access_refused") == [
            {"session_id": sid, "seq": 3, "reason": orders.MODEL_NOT_SERVED}
        ]
        assert await found.pause_row(sid) is not None
        # a running session whose access is withdrawn while its order names such an access: a switch pause
        other = await started(found, 2, on_platform(), **required)
        found.set_desired(obeying(listed(1, order(3), **required), listed(2, order(2), **required)))
        await gateways.withdraw(env, await found.stored(other), gateways.ORDERED)
        paused = await found.pause_row(other)
        assert paused is not None
        assert (paused.kind, paused.until) == (pauses.SWITCH, None)
        assert ("failed", access.UNAVAILABLE) not in await found.kit.transitions(other)

    case(store_dsn, tmp_path, body)


def test_a_refused_resume_without_a_next_order_fails_when_its_time_has_passed(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's next order never comes: the pause stays open, run after run and without a wait inside any of them,
    while the time `ordered.NEXT_S` runs, and the session fails with the reason people see once it has passed."""
    real_times_and_no_sleep(monkeypatch)

    async def body(found: FKit) -> None:
        now = [5000.0]
        found.kit.session_env.clock = lambda: now[0]
        sid = await started(found, 1, on_entry("b"))
        found.set_desired(obeying(listed(1, order(2, "api_key"))))
        await fallback.run_once(found.deliverer)
        now[0] += NEXT_S - 1.0
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is not None
        assert ("failed", access.UNAVAILABLE) not in await found.kit.transitions(sid)
        now[0] += 1.0
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)
        assert orders.memory(found.context).refusals == {}
        assert len(await found.kit.of_kind("access_refused")) == 1

    case(store_dsn, tmp_path, body)


def test_a_wait_that_ends_before_the_guest_was_suspended_ends_without_a_suspension(
    store_dsn: str, tmp_path: Path
) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found, 1, order())
        await found.state(sid, "idle")
        found.guest.calls.clear()
        found.guest.fail["control"] = GuestUnreachable("control")
        # the hub orders a wait on the access the session runs on; the guest cannot be asked to suspend
        found.set_desired(obeying(listed(1, {**order(2), "wait": waiting(AT + HOUR)})))
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.suspended, pause.interrupted) == (pauses.WAIT, False, False)
        assert pauses.held(found.context, sid)
        # the order waits no more before the session was ever suspended: the pause just ends, nothing is asked
        del found.guest.fail["control"]
        found.set_desired(obeying(listed(1, order(3))))
        asked = len(controls(found, sid))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        assert len(controls(found, sid)) == asked
        assert (await found.stored(sid)).state == "idle"
        assert found.guest.texts() == []
        assert not pauses.held(found.context, sid)

    case(store_dsn, tmp_path, body)


def test_a_purge_leaves_a_bound_session_and_a_starting_session_is_never_paused(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        bound = await started(found, 1, on_entry("a"))
        # the owner's own subscription record is removed: a session bound to a subscription of the organization does
        # not run on it, so nothing is withdrawn from it
        credentials = len(found.credentials())
        await gateways.on_purge(found.context, ALICE, "claude_subscription")
        assert len(found.credentials()) == credentials
        assert (await found.stored(bound)).state == "working"
        # a session that is still starting is not paused when its access is withdrawn - it fails, whatever its order
        # names: only a running main session is carried over to its next order
        starting = await started(found, 2, order())
        await found.state(starting, "agent_starting")
        found.set_desired(obeying(listed(2, order(2, "api_key"))))
        await gateways.withdraw(env, await found.stored(starting), "credential_deleted")
        assert await found.pause_row(starting) is None
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(starting)
        assert secret(found.credentials()[-1][1]) == "withdrawn"

    case(store_dsn, tmp_path, body)


def test_the_reconcile_steps_run_only_with_a_device_state_and_their_area(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        context = found.context
        assert [(step.order, step.name) for step in reconcile.STEPS] == [(75, "model"), (57, "model_fallback")]
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        found.guest.calls.clear()
        found.set_desired(obeying(listed(1, order(2, "api_key"))))
        # without a device state (a pending device) neither step does anything
        await reconcile.fallback_step(Run(context=context, sync=None, book=None, desired=None))  # type: ignore[arg-type]
        await reconcile.step(Run(context=context, sync=None, book=None, desired=None))  # type: ignore[arg-type]
        assert controls(found, sid) == []
        # with one the step carries the order out
        await reconcile.fallback_step(Run(context=context, sync=None, book=None, desired={}))  # type: ignore[arg-type]
        assert controls(found, sid) == ["interrupt", "suspend"]
        # the renewal step provisions what the session's order names now (its gateway is on the API key)
        found.replace("a", token(5))
        credentials = len(found.credentials())
        await reconcile.step(Run(context=context, sync=None, book=None, desired={}))  # type: ignore[arg-type]
        assert len(found.credentials()) == credentials
        # a device without the prompt area or the session area: nothing to do
        monkeypatch.setattr(reconcile, "deliverer_for", lambda _context: None)
        monkeypatch.setattr(reconcile, "service_for", lambda _context: None)
        await reconcile.fallback_step(Run(context=context, sync=None, book=None, desired={}))  # type: ignore[arg-type]
        await reconcile.step(Run(context=context, sync=None, book=None, desired={}))  # type: ignore[arg-type]

    case(store_dsn, tmp_path, body)


def test_the_daemon_task_runs_every_few_seconds_and_logs_failing_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        stopping = asyncio.Event()
        sleeps: list[float] = []
        seen: list[Any] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 3:
                stopping.set()

        async def run_once(deliverer: Any) -> None:
            seen.append(deliverer)
            if len(seen) == 1:
                raise RuntimeError("round")

        retried: list[Any] = []

        async def retry_once(deliverer: Any) -> None:
            retried.append(deliverer)
            if len(retried) == 2:
                raise ValueError("retry round")

        # each round asks for the deliverer once per step: the orders, then the continuation after a rate limit
        deliverers = iter([None, None, "d1", "d1", "d2", "d2"])
        monkeypatch.setattr(tasks, "deliverer_for", lambda _context: next(deliverers))
        monkeypatch.setattr(fallback, "run_once", run_once)
        monkeypatch.setattr(retry, "run_once", retry_once)
        log = io.StringIO()
        context = SimpleNamespace(stopping=stopping, host=SimpleNamespace(sleep=sleep), log=log)
        await tasks.run_fallback(context)
        assert (seen, retried, sleeps) == (["d1", "d2"], ["d1", "d2"], [fallback.TICK_S] * 3)
        assert log.getvalue() == (
            "runner.model model_fallback_tick_failed error=RuntimeError\n"
            "runner.model model_retry_tick_failed error=ValueError\n"
        )

    asyncio.run(main())


def test_the_task_of_the_shared_subscriptions_renews_bound_sessions_and_drops_ended_bindings(
    store_dsn: str, tmp_path: Path
) -> None:
    async def body(found: FKit) -> None:
        context = found.context
        store_record(found.env, "anthropic_api_key", api_key_body())
        bound = await started(found, 1, on_entry("a"))
        plain = await started(found, 2, order(1, "api_key"))
        found.set_desired(obeying(listed(1, on_entry("a")), listed(2, order(1, "api_key"))))
        found.guest.calls.clear()
        # the subscription is renewed elsewhere: the bound session's gateway gets the new token, no other session's
        found.replace("a", token(3))
        await tasks.tick(context)
        assert [(sid, secret(body)) for sid, body in found.credentials()] == [(bound, token(3))]
        assert plain not in [sid for sid, _body in found.credentials()]
        # a renewal that fails for a session is logged with the session and leaves the round alive
        found.replace("a", token(4))
        found.guest.fail["put_credential"] = RuntimeError("boom")
        await tasks.tick(context)
        assert f"operator_refresh_failed session_id={bound} error=RuntimeError" in found.log()
        # a session that is no longer live loses its binding: no gateway holds that token any more
        del found.guest.fail["put_credential"]
        assert found.pool.bindings == {bound: ENTRY_A}
        await found.state(bound, "stopped")
        await gateways.refresh_all(found.kit.session_env, set())
        assert found.pool.bindings == {}
        assert int((await found.env.rows("SELECT count(*) FROM runner.operator_binding"))[0][0]) == 0
        # and nothing of all this left a mark: the table of the former marks stays empty
        assert await found.limits() == 0

    case(store_dsn, tmp_path, body)


def test_the_task_of_the_shared_subscriptions_ends_at_once_without_an_identity_and_logs_failing_rounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def main() -> None:
        stopping = asyncio.Event()
        sleeps: list[float] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 2:
                stopping.set()

        log = io.StringIO()
        # no identity: the task ends at once, also with the settings of the former token files; a tick without a
        # session service does nothing
        config = SimpleNamespace(operator_subscription_dir="/pool", operator_subscription_orgs=(ORG,))
        off = SimpleNamespace(config=config, stopping=stopping, host=SimpleNamespace(sleep=sleep), log=log)
        await tasks.run(off)
        assert sleeps == []
        await tasks.tick(off)
        on = SimpleNamespace(identity=object(), stopping=stopping, host=SimpleNamespace(sleep=sleep), log=log)
        calls: list[Any] = []

        async def tick(context: Any) -> None:
            calls.append(context)
            if len(calls) == 1:
                raise RuntimeError("boom")

        monkeypatch.setattr(tasks, "tick", tick)
        await tasks.run(on)
        assert (len(calls), sleeps) == (2, [tasks.TICK_S, tasks.TICK_S])
        assert log.getvalue() == "runner.model operator_tick_failed error=RuntimeError\n"
        assert [spec.name for spec in tasks.TASKS] == ["operator_subscriptions", "model_fallback", "usage_merge"]

    asyncio.run(main())


def test_after_a_restart_the_binding_is_read_on_the_connection_of_the_journal(store_dsn: str, tmp_path: Path) -> None:
    """The binding says which subscription served a request (`model.usage`). A restarted daemon reads the bindings
    of its store once - also when the first to ask is the journal consumer, inside its transaction: it reads them on
    the connection it holds and takes no second one (review of HOT-42)."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        # a restarted daemon: the pool knows no binding until it has read the store
        found.pool.bindings.clear()
        found.pool.loaded = False
        found.emit(200, sid)
        await found.consume()
        assert found.pool.loaded
        assert found.pool.bindings == {sid: ENTRY_A}

    case(store_dsn, tmp_path, body)


def test_the_first_prompt_of_a_start_that_waits_is_kept_back(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        context = found.context
        sid = session_id(1)
        session = SimpleNamespace(id=sid)
        prompt = "01930070-0000-7000-8000-000000000001"
        # a session that holds nothing: its request goes out as it is
        request: dict[str, Any] = {"initial_prompt": {"prompt_id": prompt, "text": "Hello"}}
        await session_request.amend(context, session, request)  # type: ignore[arg-type]
        assert "initial_prompt" in request
        # a start whose order waits (`pauses.pend`): its first prompt stays pending and is delivered after the wait
        pauses.pend(context, sid)
        await session_request.amend(context, session, request)  # type: ignore[arg-type]
        assert "initial_prompt" not in request
        assert f"runner.model first_prompt_held session_id={sid}" in found.log()
        # a request without a first prompt is left as it is
        bare: dict[str, Any] = {"session_id": sid}
        await session_request.amend(context, session, bare)  # type: ignore[arg-type]
        assert bare == {"session_id": sid}
        assert found.log().count("first_prompt_held") == 1

    case(store_dsn, tmp_path, body)


async def typed(found: FKit, sid: str, value: bool) -> None:
    """Mark the session's current turn as typed into its pane or not (`runner.session.turn_typed`)."""
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET turn_typed = %s WHERE id = %s", (value, sid))


def test_a_wait_of_a_typed_turn_continues_it_as_a_typed_turn_of_its_writer(store_dsn: str, tmp_path: Path) -> None:
    """ADR-636 point 5 under the hub's orders (ADR-818): the waiting turn was typed into the pane, bob its attached
    writer. The model pause records bob with the typed flag, keeps both while the turn state changes, and the
    continuation names bob for the audit and is a typed turn again: its operations are stamped typed."""

    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        await set_turn(found.env.pool, sid, BOB)
        await typed(found, sid, True)
        found.set_desired(obeying(listed(1, {**order(2, "api_key"), "wait": waiting(AT + HOUR)})))
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.interrupted, pause.actor_id, pause.actor_typed) == ("wait", True, BOB, True)
        await set_turn(found.env.pool, sid, ALICE)
        await typed(found, sid, False)
        found.set_desired(obeying(listed(1, order(3, "api_key"))))
        await fallback.run_once(found.deliverer)
        (prompt_id,) = found.guest.sent()
        prompts = await found.env.rows("SELECT actor_id::text, actor_typed FROM runner.platform_prompt")
        assert prompts == [(BOB, True)]
        row = await vm_records.get(found.env.pool, VM)
        assert row is not None
        op = await continued_request(found.kit.session_env, row, sid, prompt_id)
        assert (op.actor_id, op.actor_typed) == (BOB, True)

    case(store_dsn, tmp_path, body)

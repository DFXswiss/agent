"""U-RUN-model (HOT-26; ADR-092 section 5, ADR-081 section 4; KONZEPT E-73, ADR-818 section 6): a session survives the
renewal of its subscription.

A renewal revokes the former access token at once. The upstream double below does what the provider does: a renewal
makes the former token invalid in the middle of a turn, so the turn's next request is refused (`401`) and the turn
ends with the error. The runner holds the session's prompts from that `usage` record on, waits until its turn ended
and its gateway holds a valid access - the renewed record of the ordered subscription, or the entry a new
order of the hub names; never another one this device picked -, and continues the session with the renewal sentence:
no person writes anything. The audit `session.model_switched` of it is the hub's, this device writes none. After a
few continuations without a successful answer, without a valid access in time, or when the session ended, the error
stays visible as before and the prompts are delivered. A model the subscription does not cover takes the same way:
the session waits for the hub's next order and never changes its model.

Real session starts, the real journal handlers and the reconcile step `model_fallback` against the fake guest over
the credential hub and a real store."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.billing import pause as credit
from agent_runner.credentials import cache, subscriptions
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.model import access, fallback, gateways, operator, orders, pauses, retry, revocation
from agent_runner.model.operator import Entry, Use
from agent_runner.model.orders import Order
from agent_runner.quota import renewal
from agent_runner.sessions.records import time_text
from agent_runner.vm import records as vm_records

from ..credentials.continued import continued_audits, continued_request, set_turn
from ..credentials.kit import BOB
from ..sessions.kit import desired, order_wire, session_id
from .fallback_kit import AT, ENTRY_A, ENTRY_B, HOUR, FKit, fallback_kit, listed, on_entry, order, state
from .kit import ALICE, OPUS, TOKEN, api_key_body, model_env, store_record, subscription_body
from .test_operator import token

NEW = token(9)
"""The access token a renewal hands out."""
Body = Callable[[FKit], Awaitable[None]]
NOT_IN_PLAN = revocation.MODEL_NOT_IN_PLAN


class Upstream:
    """The provider of the subscription tokens: a renewal revokes the former token at once."""

    def __init__(self, *valid: str) -> None:
        self.valid = set(valid)

    def renew(self, former: str, new: str) -> None:
        self.valid.discard(former)
        self.valid.add(new)

    def status(self, held: str) -> int:
        return 200 if held in self.valid else 401


def run(dsn: str, body: Body, **options: Any) -> None:
    async def main() -> None:
        async with model_env(dsn) as env, fallback_kit(env, **options) as found:
            found.kit.session_env.clock = found.clock
            await body(found)

    asyncio.run(main())


def first_order(found: FKit) -> Order:
    """What the hub of these suites orders for a new session: the shared subscription `a` where the kit has the
    pool, else the owner's own subscription."""
    pooled = operator.pool_for(found.context) is found.pool
    return orders.parse(on_entry("a")) if pooled else Order(1, "subscription", "own")


async def running(found: FKit, n: int = 1, state_: str = "working", **overrides: Any) -> str:
    """A started session. The device state lists it with its order while it starts: the runner opens the record of a
    shared subscription only for an order of the device state or a session bound to it (`operator.refresh_shared`) -
    afterwards the session's binding does that, and the state is again the one the test set."""
    before = found.kit.session_env.desired
    assert before is not None, "the kit starts with a device state"
    if "model_access_pref" not in overrides:
        given = first_order(found)
        found.set_desired(state(listed(n, order_wire(given), **overrides)))
        overrides.setdefault("access", given)
    assert (await found.start(n, **overrides)).started, found.log()
    found.set_desired(dict(before))
    await found.state(session_id(n), state_)
    return session_id(n)


def held_token(found: FKit, sid: str) -> str:
    """The token the session's gateway holds: the last provisioning of the session."""
    found_ = [str(c["auth_value"]) for s, c in found.credentials() if s == sid]
    return found_[-1].removeprefix("Bearer ")


async def request(found: FKit, upstream: Upstream, sid: str) -> int:
    """One model request of the session's gateway with the token it holds, journaled like the gateway does."""
    status = upstream.status(held_token(found, sid))
    found.emit(status, sid)
    await found.consume()
    return status


async def audits(found: FKit) -> list[dict[str, Any]]:
    return [body for body in await found.kit.of_kind("audit") if body["action"] == "session.model_switched"]


def held(found: FKit, sid: str) -> bool:
    return pauses.held(found.context, sid)


async def deferred(found: FKit, sid: str) -> bool:
    return credit.deferred(found.kit.session_env, await found.stored(sid))


def test_the_renewal_of_the_shared_subscription_in_the_middle_of_a_turn(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        assert found.pool.bindings == {sid: ENTRY_A}
        upstream = Upstream(token(1), token(2))
        assert await request(found, upstream, sid) == 200
        # the subscription is renewed: the provider revokes the former token before the gateway has the new one
        found.replace("a", NEW)
        upstream.renew(token(1), NEW)
        assert await request(found, upstream, sid) == 401
        assert f"runner.model access_refused session_id={sid} access=operator" in found.log()
        assert held(found, sid)
        assert await deferred(found, sid)  # a waiting prompt is not handed to the dead token
        await fallback.run_once(found.deliverer)  # the turn still runs: nothing is sent
        assert found.guest.texts() == []
        assert held(found, sid)
        await found.state(sid, "idle")  # the turn ended with the error
        await fallback.run_once(found.deliverer)
        assert held_token(found, sid) == NEW
        assert found.guest.texts() == [fallback.RENEWED]
        assert f"runner.model model_continued session_id={sid} from=operator to=operator cause=renewed" in found.log()
        assert not held(found, sid)
        assert not await deferred(found, sid)  # the waiting prompts follow the sentence
        # the refusal went to the hub as a fact; the row `renewed` of the task is the hub's, this device writes none
        assert [(item["seq"], item["status"]) for item in await found.kit.of_kind("access_observation")] == [(1, "401")]
        assert await audits(found) == []
        assert await found.limits() == 0
        await found.env.sync.pusher.drain()  # the contract-checking hub takes the observation
        await found.state(sid, "working")
        assert await request(found, upstream, sid) == 200  # the turn goes on with the new token
        assert revocation.revocations(found.context).tries == {}
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.RENEWED]
        for secret in (token(1), NEW):
            assert secret not in found.log()

    run(store_dsn, body, own=False)


def test_a_new_token_that_arrived_before_the_refusal_continues_at_once(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        upstream = Upstream(token(1), token(2))
        found.replace("a", NEW)
        upstream.renew(token(1), NEW)
        await gateways.refresh(found.kit.session_env, await found.stored(sid))  # the operator task's tick
        assert held_token(found, sid) == NEW
        found.emit(401, sid)  # the late record of the request that carried the former token
        await found.consume()
        # the turn had ended on a rate limit as well: the renewal sentence continues it, the retry does not again
        journal = SimpleNamespace(env=found.kit.session_env)
        async with found.env.pool.connection() as conn:
            await retry.observe(journal, conn, await found.stored(sid), {"state": "idle", "stop_error": "rate_limit"})
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.RENEWED]
        found.wall.now += retry.BACKOFF_S[0]
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.RENEWED]
        assert await audits(found) == []

    run(store_dsn, body, own=False)


def test_a_refused_subscription_that_is_not_renewed_keeps_the_session_until_the_hub_orders_another(
    store_dsn: str,
) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        upstream = Upstream(token(2))  # `a` was revoked from outside and never replaced
        assert await request(found, upstream, sid) == 401
        await found.state(sid, "idle")
        # `b` would work, but this device moves no session by itself: it waits for the hub
        await fallback.run_once(found.deliverer)
        assert found.pool.bindings == {sid: ENTRY_A}
        assert found.guest.texts() == []
        assert held(found, sid)
        # the hub learned the refusal and orders the other one: provisioned in place, then continued
        found.set_desired(state(listed(1, on_entry("b", 2))))
        await fallback.run_once(found.deliverer)
        assert found.pool.bindings == {sid: ENTRY_B}
        assert held_token(found, sid) == token(2)
        assert found.guest.texts() == [fallback.RENEWED]
        assert not held(found, sid)
        assert await request(found, upstream, sid) == 200

    run(store_dsn, body, own=False)


def refuse_model(found: FKit, sid: str, model: str = OPUS) -> None:
    """The provider answers that the subscription does not cover `model` ("usage credits are required")."""
    found.emit(429, sid, model=model, refusal=NOT_IN_PLAN)


def test_a_model_the_subscription_does_not_cover_waits_for_the_order_of_the_hub(store_dsn: str) -> None:
    """HOT-26, ADR-081 section 4 point 8 and ADR-818 section 6: the session keeps its model and its prompts wait; the
    hub learns the refusal and decides. Another subscription of the organization takes the session in place; a wait
    or another access kind is carried out like any order; this device picks nothing and remembers no access as not
    covering a model."""

    async def body(found: FKit) -> None:
        context = found.context
        sid = await running(found, state_="idle")
        refuse_model(found, sid)
        refuse_model(found, sid)  # a repeated refusal of the same model keeps the first note
        await found.consume()
        noted = revocation.revocations(context).refused[sid]
        assert (noted.model, noted.label) == (OPUS, "operator")
        assert held(found, sid)
        assert f"model_refused session_id={sid} access=operator model={OPUS}" in found.log()
        sent = await found.kit.of_kind("access_observation")
        assert [(item["status"], item["model"]) for item in sent] == [(NOT_IN_PLAN, OPUS)] * 2
        # nothing is marked and nothing is picked: `b` is there and the session stays on `a`
        await fallback.run_once(found.deliverer)
        assert (found.pool.bindings, found.guest.texts(), held(found, sid)) == ({sid: ENTRY_A}, [], True)
        assert await found.limits() == 0
        # the hub orders the other one: provisioned in place, and the session is told
        found.set_desired(state(listed(1, on_entry("b", 2))))
        await fallback.run_once(found.deliverer)
        assert found.pool.bindings == {sid: ENTRY_B}
        assert found.guest.texts() == [fallback.MODEL_SERVED.format(model=OPUS)]
        assert not held(found, sid)
        assert await audits(found) == []
        # refused there as well, and the hub answers with a wait: the refusal is settled and the wait carried out
        await found.state(sid, "idle")
        refuse_model(found, sid)
        await found.consume()
        until = AT + HOUR
        waiting = {**on_entry("b", 3), "wait": {"until": time_text(until), "dfx_choice": False}}
        found.set_desired(state(listed(1, waiting)))
        await fallback.run_once(found.deliverer)
        assert sid not in revocation.revocations(context).refused
        assert f"access_renewal_given_up session_id={sid} reason=ordered" in found.log()
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.until) == (pauses.WAIT, pauses.stamp(until))

    run(store_dsn, body, own=False)


def test_a_refused_model_without_an_order_in_time_is_given_up(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        # a session that was suspended meanwhile (idle rule): its next prompt resumes it on its order
        other = await running(found, 2, state_="idle")
        refuse_model(found, other)
        await found.consume()
        await found.state(other, "suspended")
        await fallback.run_once(found.deliverer)
        assert f"access_renewal_given_up session_id={other} reason=suspended" in found.log()
        # no order within the time: the error stays visible and the prompts are delivered
        third = await running(found, 3, state_="working")
        refuse_model(found, third)
        await found.consume()
        await fallback.run_once(found.deliverer)  # its turn still runs
        assert held(found, third)
        found.clock.now += revocation.WAIT_S
        await fallback.run_once(found.deliverer)
        assert f"access_renewal_given_up session_id={third} reason=no_access" in found.log()
        assert not held(found, third)
        # a refusal of another model than the session runs on is reported, and the session goes on
        fourth = await running(found, 4, model_id_pref=OPUS)
        refuse_model(found, fourth, model="claude-fable-5-2")
        await found.consume()
        assert not held(found, fourth)
        assert (await found.kit.of_kind("access_observation"))[-1]["model"] == "claude-fable-5-2"

    run(store_dsn, body, own=False)


def test_the_renewed_record_of_the_own_subscription(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, model_access_pref="subscription")
        upstream = Upstream(NEW)
        assert await request(found, upstream, sid) == 401
        assert f"access_refused session_id={sid} access=subscription" in found.log()
        await found.state(sid, "idle")
        await fallback.run_once(found.deliverer)  # no new access yet: it waits
        assert found.guest.texts() == []
        assert held(found, sid)
        store_record(found.env, "claude_subscription", subscription_body(NEW), version=2)
        await cache.refresh_owner(found.context, ALICE)  # the hint of the renewed record
        await fallback.run_once(found.deliverer)
        assert held_token(found, sid) == NEW
        assert found.guest.texts() == [fallback.RENEWED]
        assert f"model_continued session_id={sid} from=subscription to=subscription cause=renewed" in found.log()
        assert await audits(found) == []  # the hub writes the row `renewed` when the record is stored

    run(store_dsn, body, pooled=False)


@pytest.mark.parametrize("actor", [BOB, None])
def test_the_renewal_keeps_the_person_of_the_interrupted_turn(store_dsn: str, actor: str | None) -> None:
    """HOT-51 point 7 (task "PRD-Betrieb der Passkey-Wallet", 2026-12-01): bob instructs the turn in alice's task; the
    provider revokes the session's token in the middle of it ("OAuth token revoked"), the turn ends, and the platform
    continues it on the renewed access. The renewal sentence carries the platform's sender line, but a `github.*` step
    after it acts for bob - it is not refused with `github_not_connected` and nobody writes the instruction again. A
    turn without a person stays without one. The audit `session.continued` names the person."""

    async def body(found: FKit) -> None:
        sid = await running(found)
        await set_turn(found.env.pool, sid, actor)
        upstream = Upstream(token(2))  # `a` was revoked and never replaced
        assert await request(found, upstream, sid) == 401
        await found.state(sid, "idle")  # the turn ended with the error; `idle` closes it, the person stays
        found.set_desired(state(listed(1, on_entry("b", 2))))  # the hub orders the one that works
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.RENEWED]
        assert found.guest.speakers() == [fallback.LINE]
        (prompt_id,) = found.guest.sent()
        row = await vm_records.get(found.env.pool, "vm-00000001")
        assert row is not None
        op = await continued_request(found.kit.session_env, row, sid, prompt_id, op_type="github.create_branch")
        assert op.actor_id == actor
        assert continued_audits(await found.env.audits()) == [
            {"cause": "model", "continuation_id": prompt_id, "triggered_by": actor}
        ]
        assert f"cause=renewed acting={actor or '-'}" in found.log()
        await found.env.sync.pusher.drain()  # the contract-checking hub takes the audit row

    run(store_dsn, body, own=False)


def test_without_a_valid_access_in_time_the_error_stays(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        found.emit(401, sid)
        await found.consume()
        await fallback.run_once(found.deliverer)
        assert held(found, sid)
        found.clock.now += revocation.WAIT_S
        await fallback.run_once(found.deliverer)
        assert f"runner.model access_renewal_given_up session_id={sid} reason=no_access" in found.log()
        assert not held(found, sid)
        assert found.guest.texts() == []

    run(store_dsn, body, pooled=False)


def test_after_a_few_failed_continuations_the_error_stays_visible(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        upstream = Upstream()  # the new tokens do not work either
        for n in range(revocation.MAX_TRIES):
            found.replace("a", token(20 + n))
            assert await request(found, upstream, sid) == 401
            await fallback.run_once(found.deliverer)
            assert len(found.guest.texts()) == n + 1
        assert await request(found, upstream, sid) == 401
        await fallback.run_once(found.deliverer)
        assert f"runner.model access_renewal_given_up session_id={sid} reason=tries" in found.log()
        assert len(found.guest.texts()) == revocation.MAX_TRIES
        assert len(set(found.guest.sent())) == revocation.MAX_TRIES  # one prompt ID per refusal
        assert not held(found, sid)
        # a later refusal starts again
        assert await request(found, upstream, sid) == 401
        assert held(found, sid)

    run(store_dsn, body, own=False)


def test_a_turn_that_goes_on_by_itself_needs_no_continuation(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        found.emit(401, sid)
        await found.consume()
        found.emit(401, sid)  # a repeated refusal keeps the first mark
        await found.consume()
        first = revocation.revocations(found.context).refused[sid]
        assert first.paused_at == datetime.fromtimestamp(found.wall.now, UTC)
        found.emit(200, sid)  # Claude Code retried with the new token
        await found.consume()
        assert f"runner.model access_answered session_id={sid}" in found.log()
        assert not held(found, sid)
        await found.state(sid, "idle")
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == []

    run(store_dsn, body, pooled=False)


def test_what_is_not_marked(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        parent = await running(found)
        child = await running(found, 2, depth=1, parent_session_id=parent)
        found.emit(401, child)  # a subagent's one turn ends with the error, like before
        found.emit(429, parent)  # another answer: a fact for the hub, no refusal of the token
        refuse_model(found, child)
        await found.consume()
        assert revocation.revocations(found.context).refused == {}
        env = SimpleNamespace(context=None)
        own = revocation.Seen(401, None, "subscription")
        revocation.observe(env, await found.stored(parent), own)
        context = SimpleNamespace()
        env = SimpleNamespace(context=context)
        session = await found.stored(parent)
        for status in (None, True, "401"):
            revocation.observe(env, session, revocation.Seen(status, None, "subscription"))
        assert revocation.revocations(context).refused == {}

    run(store_dsn, body, pooled=False)


def test_an_api_key_session_is_not_marked(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await running(found, model_access_pref="api_key")
        found.emit(401, sid)
        await found.consume()
        assert not held(found, sid)

    run(store_dsn, body, pooled=False)


def test_ended_sessions_are_forgotten(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found)
        other = await running(found, 2, state_="idle")
        for refused in (sid, other):
            found.emit(401, refused)
        await found.consume()
        await fallback.run_once(found.deliverer)
        found_ = revocation.revocations(found.context)
        found_.tries[other] = 1
        await found.state(sid, "stopped")
        await found.state(other, "failed")
        await fallback.run_once(found.deliverer)
        assert (found_.refused, found_.provisioned_at, found_.tries) == ({}, {}, {})
        assert not held(found, sid)
        assert not held(found, other)

    run(store_dsn, body, pooled=False)


def test_a_guest_that_cannot_take_the_sentence_now_gets_the_same_one_later(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        found.replace("a", NEW)
        found.emit(401, sid)
        await found.consume()
        found.guest.prompt_errors.append(GuestUnreachable("prompts"))
        await fallback.run_once(found.deliverer)
        assert f"runner.model model_continue_failed session_id={sid}" in found.log()
        assert held(found, sid)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        await fallback.run_once(found.deliverer)  # the VM is not running: tried again
        assert held(found, sid)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running'")
        await fallback.run_once(found.deliverer)
        assert len(found.guest.texts()) == 2
        assert len(set(found.guest.sent())) == 1  # the same prompt ID both times
        assert not held(found, sid)

    run(store_dsn, body, own=False)


def test_a_session_that_moved_on_meanwhile_is_looked_at_again(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        found.emit(401, sid)
        await found.consume()
        revocation.provisioned(found.context, sid, found.clock())

        class Changing:
            def __init__(self, session_id: str) -> None:
                self.session_id = session_id

            async def __aenter__(self) -> None:
                await found.state(self.session_id, "working")  # a prompt of a person was taken meanwhile

            async def __aexit__(self, *_exc: object) -> None:
                return None

        monkeypatch.setattr(found.deliverer, "lock", Changing)
        assert await fallback.renew(found.deliverer, await found.stored(sid))
        assert found.guest.texts() == []

    run(store_dsn, body, pooled=False)


def test_credit_first(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        found.emit(401, sid)
        await found.consume()
        revocation.provisioned(found.context, sid, found.clock())
        exhausted = {"api": 1, "active": True, "orgs": {desired().org_id: {"exhausted": True}}}
        found.set_desired(state(listed(1, order()), billing=exhausted))
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == []
        assert held(found, sid)
        found.set_desired(state(listed(1, order())))
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.RENEWED]

    run(store_dsn, body, pooled=False)


# -- hand-over of a renewal on this device (ADR-092 section 5) ------------------------------------------------------

RECORD = "01930099-0000-7000-8000-0000000000c1"
SHARED = operator.SHARED_PREFIX + RECORD


def test_a_renewal_on_this_device_reaches_the_bound_sessions_first(store_dsn: str, monkeypatch: Any) -> None:
    async def body(found: FKit) -> None:
        sid = await running(found, state_="idle")
        other = await running(found, 2, state_="idle")
        pool = found.pool
        setattr(found.context, operator.ATTRIBUTE, pool)

        async def kept(_context: Any, _pool: Any) -> None:
            return None  # the record is not fetched in this unit: the entry stays as set

        monkeypatch.setattr(operator, "refresh_shared", kept)
        pool.shared[SHARED] = Entry((0, 0, 1, 0), token(1))
        pool.uses[SHARED] = Use(owner=ALICE, pool=False, orgs=frozenset({desired().org_id}), version=1)
        pool.released = {SHARED: frozenset({desired().org_id})}  # the hub releases it for the organization
        await operator.bind(found.context, pool, sid, SHARED)
        # the gateway holds that entry (a binding alone proves no delivery, `gateways.Holding.entry`): as after a
        # restart of the daemon whose last confirmed delivery was the entry
        access.provisions(found.context).stamps.pop(sid, None)
        await access.keep_held(found.kit.session_env, sid, "entry:" + SHARED, "subscription")
        await gateways.refresh(found.kit.session_env, await found.stored(sid))
        assert held_token(found, sid) == token(1)
        before = len(found.credentials())
        await gateways.hand_over(found.context, RECORD, 2, NEW)
        assert held_token(found, sid) == NEW
        assert pool.current(SHARED) == (NEW, (0, 0, 2, 0))
        assert len(found.credentials()) == before + 1  # the session bound elsewhere got nothing
        assert held_token(found, other) == TOKEN
        assert access.provisions(found.context).stamps[sid].operator == (SHARED, (0, 0, 2, 0))
        # what the pool would not take, or an entry it does not hold, changes nothing
        await gateways.hand_over(found.context, RECORD, 3, "not-a-token")
        await gateways.hand_over(found.context, "01930099-0000-7000-8000-0000000000c2", 2, NEW)
        assert pool.current(SHARED) == (NEW, (0, 0, 2, 0))
        assert len(found.credentials()) == before + 1

    run(store_dsn, body, pooled=False)


def test_a_hand_over_names_the_login_it_replaces_by_its_time_and_signature(monkeypatch: Any) -> None:
    handed: list[tuple[Any, ...]] = []

    async def hand_over(_context: Any, *args: Any, at: str | None = None, sig: str | None = None) -> None:
        handed.append((*args, at, sig))

    monkeypatch.setattr(gateways, "hand_over", hand_over)
    renewer = renewal.Renewer(context=SimpleNamespace(log=io.StringIO()))
    signed, ends = "2026-01-01T00:00:00.000Z", "2026-01-02T00:00:00.000Z"
    item = subscriptions.Subscription(RECORD, ALICE, False, 4, {"header": {"ts": signed}, "sig": "signature"})
    asyncio.run(renewer._hand_over(item, NEW, ends))
    assert handed == [(RECORD, 5, NEW, ends, signed, "signature")]


def test_a_failing_hand_over_only_logs(monkeypatch: Any) -> None:
    async def failing(*_args: Any, **_named: Any) -> None:
        raise RuntimeError("pool")

    monkeypatch.setattr(gateways, "hand_over", failing)
    log = io.StringIO()
    renewer = renewal.Renewer(context=SimpleNamespace(log=log))
    item = subscriptions.Subscription(RECORD, ALICE, False, 4, {})
    asyncio.run(renewer._hand_over(item, NEW))
    assert log.getvalue() == f"runner.renewal hand_over_failed id={RECORD} error=RuntimeError\n"

"""Running sessions whose access order changed: paused, resumed and continued as the hub ordered (KOR-50, ADR-081
sections 4 and 5; KONZEPT E-73, ADR-818 section 6).

`run_once(deliverer)` is the reconcile step `model_fallback` (order 57, after `billing`, on every desired state) and
the daemon task of the same name (every `TICK_S`). Each session is handled under the deliverer's lock of that session,
so no prompt is handed over in between; every pause is recorded in `runner.model_pause` (`model.pauses`) before the
guest is asked anything.

**This step decides nothing.** The hub decides which access a session runs on, when it moves and when it waits, and
sends that as the session's access order (`model.orders`); this device keeps no limit of an access, knows no order
between the access kinds and looks for no other access. The occasion to act is the order of a running session
(`working`, `idle`) without a pause (`check`):

1. **Same kind** - a new order of the kind the session runs on needs no pause: the renewal provisions the ordered
   entry in place and the model stays (`model.gateways.ordered_target`);
2. a **subagent session** is never paused: its turn ends on the provider's refusal and the platform continues it
   (`model.retry`, the same as a main session's turn); every run aligns its continuation with the wait its order
   names (`retry.align`): not before the hub's `until`, and at its own backoff time again once the order waits no
   more. While its order waits - no access, with the hub's `until` - it keeps the access it runs on: that is what
   its continuation runs on. An order of another kind of the same upstream (own subscription, own API key, a
   subscription of the organization) is provisioned in place by the renewal as well. An order without an access
   and without a wait, and an order its gateway cannot take in place - the hub orders a wait instead of that one
   for a running subagent -, are withdrawn by the renewal, which fails it (`model.gateways.ordered_target`);
3. **another kind** (`model.ordered.away`) - the session is paused like a credit pause (guest `interrupt` when a turn
   runs, `suspend`; reason `model_switched`) and resumed at once; the resume provisions the ordered access after the
   runner's own check (`model.ordered.attempt`) and, when a turn was interrupted, the session gets the sentence
   below. When that check refuses the order, the resume answers `retry` at once and the pause stays open: **this
   step never waits for the hub's next order** - it runs inside the reconcile engine, where no new device state
   can arrive meanwhile -, and its next run resumes the session on the order the device state names then. An
   order of another kind whose catalog does not serve the session's required model is such an order
   (`ordered.outcome`: `Unserved`, never mistaken for an order without an access): the session is paused all the
   same and never keeps running on the access the order left, and the refusal is reported (`access_refused`,
   `model_not_served`);
4. **a wait** - the session is suspended with the reason `model_quota_exhausted` and, towards a hub with
   `model_fallback.api`, the hub's `until` and `dfx_choice` in its transition; prompts that arrive meanwhile stay
   pending (`billing.pause.deferred`);
5. **no access** - nothing is done here: the renewal withdraws the access (`model.gateways`).

A suspended session without such a pause (the idle timer, a credit pause) whose turn waits for its continuation follows
its order as well (`_align_suspended`, 2026-12-31): once a newer order names an access without a wait, the time the
provider named on the former access holds it no more. Before, only a running session was aligned, so one suspended
meanwhile kept the wait of the used-up subscription for hours after the hub had moved it to a free one.

A session without an order - a hub that sends none (`subscriptions.api` below 6, ADR-818 section 7) or a session the
device state does not list - is left as it is: it keeps what its gateway holds.

An open pause (also the one a new main session got at its start, `model.ordered`) is carried on at every run: a
running session is suspended first when it is not yet; a session that started on an access whose order waits keeps
its first prompt back (`model.session_request`) and is not suspended while it is still in the start chain (the hub
refuses a start state going straight to `suspended`; it gets no `wait_until` then) - its pause just ends once its
order waits no more, and its prompt is delivered; then the pause ends as soon as the order names an access without a
wait. An interrupted session is resumed and gets the sentence; a session that was idle stays suspended until its next
prompt, which is then delivered. A session that is idle because the provider's rate limit ended its turn (its
continuation is due, `model.retry.waiting`) counts as interrupted: its work was not done, so it is continued as well -
without this, the pause ended silently and the continuation, which waits for the pause, never came (tasks stopped for
good on a `429` until a person wrote). **Credit first**: while the session's credit pause holds
(`billing.pause.credit_holds`) nothing is continued here. A session whose access was withdrawn (`model.gateways`) is
always suspended first, also when its order names the same access again before this run: its gateway holds no
credential, and only the resume provisions one anew.

**Released holds**: a run after which a session it held before is held no more (its pause ended: the hub's order waits
no more - quota back, an urgency hold released -, a pending wait seen, a refusal settled) wakes the delivery
(`release_wake`): the prompts that arrived during the wait are handed over at once - a session that stayed
`suspended` is resumed for them (`deliver.Deliverer`) - and do not wait for the delivery's next round.

**The sentence comes from the order's fields** (`cause.former`, `model.orders.Order.former_until` and `why`):
`SWITCHED` with the release time the hub names for the former access, `REMOVED` when the hub says the owner's record
was removed, else the neutral `ORDERED`; `AVAILABLE` when the session continues on the access it ran on. This device
adds no knowledge of its own. **The hub writes the wait and the audit** (`hub.session.wait_until`, `dfx_choice`,
`session.model_switched` with its causes): this device sends neither a model-quota `session_wait` nor that audit row.

**Refused access** (HOT-26, `renew`; ADR-092 section 5, ADR-081 section 4 point 7): a main session whose access the
provider refused (`401` after a renewal revoked the former token, `model.revocation`) holds its prompts from that
record on; the refusal itself went to the hub as an observation. While the hub keeps the session's order (the owner's
own subscription whose record is being renewed, ADR-818 section 6), this device continues it without a person: once
its turn has ended (`idle`) and the credit allows it, the run renews its provisioning (`model.gateways.refresh`: the
renewed record or file of the ordered access, never another one) and, as soon as a valid access is there
(`revocation.renewed`), hands it the renewal sentence (`RENEWED`); the held prompts follow it in their order. The
sentence has the platform's sender line (`LINE`) and is recorded first with the person of the interrupted turn and its
typed flag (`acting.continue_turn`, audit `session.continued`; HOT-51 point 7): the continued turn names that person in
the audit only, its connections follow the task (the owner's released records, KONZEPT E-72, ADR-636). After
`revocation.MAX_TRIES` continuations without a successful answer, without a valid access within `revocation.WAIT_S`,
or when the session ended, the refusal is given up: the error stays visible as before and the held prompts are
delivered. The session is never suspended for it and no `runner.model_pause` row is written. **A refused access and
an order**: when the hub answers the refusal with an order for another access, a wait or none, nothing is renewed in
place; the refusal is settled and the order carried out like for any session (`_ordered_first`).

**Model not in the plan** (HOT-26, the same flow): a refusal `model_not_in_plan` of the session's model ("Usage credits
are required for this model") notes the session as refused; the hub learns it as an observation and decides. When
its next order names another subscription of the organization, the renewal provisions it in place and the session
gets `MODEL_SERVED` (`_valid`: its gateway holds another entry than the refused one). When the order waits (no
subscription covers the model: the hub waits for the refusal's time) or names another access kind, the order is
carried out as above. The session keeps its model throughout; this device never picks a subscription for it. Without
either within `revocation.WAIT_S` the refusal is given up as above.

The sentences have a stable prompt ID per pause (`prompt_id`; a refusal: its time), so a repeated hand-over is the same
prompt for the guest; they carry no user text. The sentences of a pause have the platform's sender line (`LINE`,
ADR-083; an older guest gets them without). **The person of the interrupted turn** (HOT-28): the pause records the
acting user of the session's turn (`runner.model_pause.actor_id`); the sentence is stored with that person before it
is handed over (`acting.continuation`), so the continued turn - on the new access, also after a restart of the daemon -
is attributed to the same person for the audit only; its access follows the task (ADR-636, `credentials.acting`). A
turn without acting user stays without one, and so does a turn whose person no longer writes in the session's
workgroup (`acting.still_acting`, checked in the transaction that stores the sentence). The audit `session.continued`
names the person the continued turn is attributed to.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from typing import Any

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.model import access, gateways, limits, ordered, orders, pauses, policy, retry, revocation
from agent_runner.model.access import Resolved, Wait
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import RESUMED, RETRY, desired_of, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession, time_text
from agent_runner.subscription_kinds import BY_FAMILY
from agent_runner.sync.outbox import order_lock

TICK_S = 5.0
RUNNING = frozenset({"working", "idle"})
SUSPENDABLE = RUNNING
"""Only a running session is suspended (the hub refuses a start state going straight to `suspended`): a waiting start
that is still in the start chain (`prompt_delivering` without its first prompt) only holds its prompts."""
RESUMABLE = frozenset({"suspended", "resuming"})
SWITCH_REASON = "model_switched"
SWITCHED = (
    "The platform switched this session's model access from {source} to {target} because {source} is used up until"
    " {time}. Continue the interrupted work."
)
AVAILABLE = "The model quota is available again. Continue the interrupted work."
REMOVED = (
    "The platform switched this session's model access from {source} to {target} because {source} was removed."
    " Continue the interrupted work."
)
ORDERED = "The platform switched this session's model access from {source} to {target}. Continue the interrupted work."
"""The sentence of a move the hub ordered without a release time of the former access (ADR-818 section 6)."""
LINE = speaker.check(speaker.PLATFORM_MODEL_CONTINUATION)
"""The sender line of the sentences (ADR-083 section 1): the platform, not a person."""
CAUSE = "model"
"""The cause of their `runner.platform_prompt` rows and of the audit `session.continued` (HOT-28)."""
RENEWED = (
    "The platform renewed this session's model access; the last request was refused with the former access."
    " Continue the interrupted work."
)
MODEL_SERVED = (
    "The platform moved this session to a subscription that serves {model}; the last request was refused because the"
    " former subscription does not cover {model}. Continue the interrupted work."
)
RENEWED_CAUSE = "renewed"
LOCK = "_model_fallback_lock"


def names(family: str) -> dict[str, str]:
    """How the sentences name each access kind to a session of the provider `family`: the kinds are the same for every
    family, the subscription and the API key behind them are its own (`subscription_kinds`)."""
    entry = BY_FAMILY[family]
    return {
        "subscription": f"the own {entry.name} subscription",
        "api_key": f"the own {entry.company} API key",
        "operator": f"the organization's {entry.name} subscription",
        "platform": "DFX model access",
    }


def sentence(source: str, target: str, until: datetime | None, *, family: str, removed: bool = False) -> str:
    """The continuation prompt of a pause (ADR-081 section 5), rendered from what the hub's order says, in the `names`
    of the session's provider `family`, and nothing else (ADR-818 section 6): `SWITCHED` with the release time `until`
    the order names for the former access; without one the removal sentence when the order says the former access was
    `removed`, else the neutral `ORDERED`."""
    if source == target:
        return AVAILABLE
    named = names(family)
    if until is None:
        return (REMOVED if removed else ORDERED).format(source=named[source], target=named[target])
    when = until.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return SWITCHED.format(source=named[source], target=named[target], time=when)


def prompt_id(session_id: str, paused_at: datetime) -> str:
    """The stable ID of the continuation prompt of one pause."""
    seed = hashlib.sha256(f"model:{session_id}:{paused_at.timestamp()}".encode()).digest()[:10]
    return uuid7(int(paused_at.timestamp() * 1000), seed)


def _line(env: SessionEnv, text: str) -> None:
    env.log(f"runner.model {text}")


async def label_of(env: SessionEnv, session: LocalSession) -> tuple[str, str | None]:
    """The access label (`model.access.Resolved.label`) and access key of the session's current access: what its last
    start or resume stored, the pool's entry from its binding (`model.access.stored_access`). A running session
    started before the label was stored and bound to no entry of the pool runs on its `model_access`."""
    found = await access.stored_access(env, session)
    return found if found is not None else (str(session.model_access), limits.access_key(env, session, None))


async def suspend(env: SessionEnv, session_id: str, reason: str, extra: dict[str, Any]) -> None:
    """The `suspended` transition with `reason` and the wait fields of ADR-081 (`records.advance` with a body that
    carries `extra`)."""
    async with env.transaction() as conn:
        await order_lock(conn)
        found = await records.get(conn, session_id, lock=True)
        if found is not None and records.allowed(found.state, "suspended"):
            await records.update(conn, session_id, state="suspended")
            updated = await records.get(conn, session_id)
            assert updated is not None
            body = await records.transition_body(conn, env.outbox, updated, "suspended", reason, at=env.at())
            await env.outbox.enqueue(conn, "session_transition", {**body, **extra})
        await pauses.update(conn, session_id, suspended=True)


async def _pause_guest(env: SessionEnv, session: LocalSession, pause: pauses.Pause) -> bool:
    """Interrupt (a running turn) and suspend the session's guest session; True when it is suspended."""
    working = session.state == "working"
    if working and not await credit.guest_control(env, session, "interrupt", label="model"):
        return False
    tries = credit.SUSPEND_TRIES if working else 1
    if not await credit.guest_control(env, session, "suspend", tries, label="model"):
        return False
    if pause.kind == pauses.WAIT:
        extra: dict[str, Any] = {}
        if policy.api(env.desired):
            until = pause.until
            extra = {
                "wait_until": None if until is None else time_text(until.timestamp()),
                "dfx_choice": pause.dfx_choice,
            }
        await suspend(env, session.id, access.QUOTA, extra)
    else:
        await suspend(env, session.id, SWITCH_REASON, {})
    _line(env, f"model_paused session_id={session.id} kind={pause.kind}")
    return True


def _order(env: SessionEnv, session: LocalSession) -> orders.Order | None:
    """The session's access order (`ordered.current`), None without one."""
    return ordered.current(env, desired_of(env, session))


async def _align_child(env: SessionEnv, session_id: str, order: orders.Order | None) -> None:
    """A subagent is never paused: its turn ends on the provider's refusal and is continued (`model.retry`), not
    before the end of the wait its order names."""
    until, seq = (None, None) if order is None else (order.until, order.seq)
    missing = order is not None and order.missing
    async with env.transaction() as conn:
        await retry.align(env, conn, session_id, until, seq, missing=missing)


async def _align_suspended(env: SessionEnv, session: LocalSession) -> None:
    """A suspended session without a pause of this module - by the idle timer or a credit pause - whose turn waits for
    its continuation: the hub moves it like a running one, so a newer order that names an access without a wait
    releases the time the provider named on the former one (`retry.align`), and `retry.run_once` resumes the session at
    its own time. An order that waits or names no access releases nothing: a resume would only wait again."""
    order = _order(env, session)
    if session.depth > 0:
        await _align_child(env, session.id, order)
    elif order is not None and order.kind is not None and order.until is None:
        async with env.transaction() as conn:
            await retry.align(env, conn, session.id, None, order.seq)


async def check(deliverer: Any, session: LocalSession) -> bool:
    """A running session without a pause (module docstring); True when it now holds its prompts. The occasion is the
    session's order and nothing this device knows (ADR-818 section 6): an order that names something its gateway
    cannot take in place (`ordered.away`: a wait, no access, another kind)."""
    env: SessionEnv = deliverer.env
    wanted = desired_of(env, session)
    order = ordered.current(env, wanted)
    if session.depth > 0:
        await _align_child(env, session.id, order)
        return False
    if order is None or not ordered.away(env, session.model_access, wanted):
        if order is not None:
            # an order the gateway takes in place (another access of the same kind, no wait): a continuation the
            # provider's time held on the old access is due at its own time again (`retry.align`)
            async with env.transaction() as conn:
                await retry.align(env, conn, session.id, None, order.seq)
        return False
    outcome = ordered.outcome(env, wanted)
    if outcome is None:
        return False  # an order without an access: the renewal withdraws it (`model.gateways`)
    # an order whose access does not serve the session's model (`ordered.Unserved`) names an access all the same:
    # the session leaves the one it runs on like for any other kind, and its resume reports the refusal
    label, _key = await label_of(env, session)
    wait = isinstance(outcome, Wait)
    # until when the access the session ran on is used up, as its order says (`cause.former`)
    release = order.former_until
    async with deliverer.lock(session.id):
        async with env.transaction() as conn:
            current = await records.get(conn, session.id)
            if current is None or current.state not in RUNNING:
                return False
            # a turn the provider's rate limit ended is interrupted work as well (`model.retry`)
            interrupted = current.state == "working" or await retry.waiting(conn, session.id)
            await pauses.record(
                conn,
                session.id,
                kind=pauses.WAIT if wait else pauses.SWITCH,
                interrupted=interrupted,
                at=env.wall(),
                until=outcome.until if isinstance(outcome, Wait) else release,
                choice=outcome.choice if isinstance(outcome, Wait) else False,
                from_access=label,
                from_model=current.model_id,
            )
            pause = await pauses.get(conn, session.id)
        assert pause is not None
        paused = await _pause_guest(env, current, pause)
    if wait or not paused:
        return wait
    return await _continue(deliverer, session.id, pause)


async def _end(env: SessionEnv, session_id: str, audit: dict[str, Any] | None = None) -> None:
    """End the pause; `audit`: the row `session.continued` of its continuation, in the same transaction."""
    async with env.transaction() as conn:
        await pauses.end(conn, env, session_id)
        if audit is not None:
            await env.outbox.enqueue(conn, "audit", audit)
    _line(env, f"model_pause_ended session_id={session_id}")


async def _continue(deliverer: Any, session_id: str, pause: pauses.Pause) -> bool:
    """End the pause: resume an interrupted session and hand it the sentence (module docstring); True while it must
    be tried again."""
    env: SessionEnv = deliverer.env
    async with deliverer.lock(session_id):
        async with env.transaction() as conn:
            session = await records.get(conn, session_id)
        if pause.interrupted and session is not None and session.state not in records.FINAL:
            if session.state in RESUMABLE:
                outcome = await deliverer.resumer.resume(session)
                if outcome == RETRY:
                    return True
                if outcome != RESUMED:
                    await _end(env, session_id)
                    return False
            async with env.transaction() as conn:
                current = await records.get(conn, session_id)
            assert current is not None
            row = await vm_running(env, current)
            if row is None:
                return True
            target, _key = await label_of(env, current)
            # the sentence is rendered from the fields of the order (ADR-818 section 6)
            order = _order(env, current)
            # a pause recorded without a time (a withdrawn access) takes the release the order names
            until = pause.until if pause.until is not None or order is None else pauses.stamp(order.former_until)
            removed = order is not None and order.why == orders.REMOVED
            family = await gateways.family_of_session(env, current)
            text = sentence(pause.from_access, target, until, family=family, removed=removed)
            continued = prompt_id(session_id, pause.paused_at)
            async with env.transaction() as conn:
                actor = await acting.still_acting(env.context, conn, session_id, pause.actor_id)
                await acting.continuation(
                    conn,
                    session_id=session_id,
                    prompt_id=continued,
                    actor_id=actor,
                    cause=CAUSE,
                    actor_typed=pause.actor_typed,
                )
            try:
                async with await env.client(row) as guest:
                    await speaker.register(
                        env, guest, vm_id=row.id, session_id=session_id, prompt_id=continued, text=text, line=LINE
                    )
            except (GuestError, RunnerError) as exc:
                _line(env, f"model_continue_failed session_id={session_id} code={exc.code}")
                return True
            _line(
                env,
                f"model_continued session_id={session_id} from={pause.from_access} to={target} acting={actor or '-'}",
            )
            audit = acting.continued(
                task_id=current.task_id, session_id=session_id, prompt_id=continued, actor_id=actor, cause=CAUSE
            )
            async with env.transaction() as conn:
                # the sentence continues a turn the rate limit ended as well: its retry is not handed over again
                await retry.handed_over(env, conn, session_id, datetime.fromtimestamp(env.wall(), UTC))
            await _end(env, session_id, audit)
            return False
        await _end(env, session_id)
    return False


async def carry_on(deliverer: Any, session: LocalSession, pause: pauses.Pause) -> bool:
    """An open pause (module docstring); True while the session holds its prompts."""
    env: SessionEnv = deliverer.env
    waiting = pause.kind == pauses.WAIT
    outcome = ordered.outcome(env, desired_of(env, session)) if waiting else None
    if isinstance(outcome, Wait):
        await _follow(env, session.id, pause, outcome)
    if await credit.credit_holds(env, session):
        return waiting
    if not pause.suspended:
        if session.state in RESUMABLE:
            async with env.transaction() as conn:
                await pauses.update(conn, session.id, suspended=True)
        else:
            _label, key = await label_of(env, session)
            starting = session.state not in SUSPENDABLE
            # a session whose access was withdrawn (an ended release, `model.gateways`) holds no credential any more:
            # it is suspended, so its resume resolves the access anew, even when that access is free again
            withdrawn = session.id in access.provisions(env.context).withdrawn
            free = isinstance(outcome, Resolved) and not pause.interrupted and (starting or outcome.key == key)
            if free and not withdrawn:
                # free again before it was suspended; a start that waits on another access than the one now free
                # gets its prompt there and, should that access still be used up, is moved like a running session
                await _end(env, session.id)
                return False
            async with deliverer.lock(session.id):
                async with env.transaction() as conn:
                    current = await records.get(conn, session.id)
                assert current is not None  # listed by this run; only this device ends it
                if current.state not in SUSPENDABLE or not await _pause_guest(env, current, pause):
                    return waiting
    if waiting and not isinstance(outcome, (Resolved, ordered.Unserved)):
        return True
    if waiting and pause.interrupted and isinstance(outcome, Resolved):
        # the wait of many sessions ended at the same moment: the first answer on the access tells it for the others
        until = await retry.held(env, session.id, outcome.key)
        if until is not None:
            await retry.report_hold(env, session.id, until)
            return True
    # the order names an access: the resume provisions it, or - when the runner's check refuses it - reports that
    return await _continue(deliverer, session.id, pause)


async def _follow(env: SessionEnv, session_id: str, pause: pauses.Pause, outcome: Wait) -> None:
    """The wait of the order changed (another end, the DFX choice): the row follows it."""
    until = pauses.stamp(outcome.until)
    if (until, outcome.choice) != (pause.until, pause.dfx_choice):
        async with env.transaction() as conn:
            await pauses.update(conn, session_id, until=until, dfx_choice=outcome.choice)


async def renew(deliverer: Any, session: LocalSession) -> bool:
    """A main session whose access the provider refused (module docstring: refused access); True while it holds its
    prompts."""
    env: SessionEnv = deliverer.env
    context = env.context
    found = revocation.revocations(context)
    refused = found.refused[session.id]
    tries = found.tries.get(session.id, 0)
    if refused.model is not None and session.state in RESUMABLE:
        # suspended meanwhile (idle rule): its next prompt resumes it, and the resume provisions its order
        return _give_up(env, session.id, "suspended")
    if refused.model is None and tries >= revocation.MAX_TRIES:
        return _give_up(env, session.id, "tries")
    if session.state == "idle" and not await credit.credit_holds(env, session):
        await gateways.refresh(env, session)
        stamp = access.provisions(context).stamps.get(session.id)
        if _valid(context, session.id, refused, stamp):
            return await _renewed(deliverer, session.id, refused, tries)
    if env.clock() - refused.at >= revocation.WAIT_S:
        return _give_up(env, session.id, "no_access")
    return True


def _valid(context: Any, session_id: str, refused: revocation.Refusal, stamp: object) -> bool:
    """The refused session's gateway holds an access that can serve it now: after a refused token a renewed one
    (`revocation.renewed`); after a refused model another subscription - the entry a new order of the hub named,
    provisioned in place (`model.gateways.ordered_target`). This device never looks for that subscription itself."""
    if refused.model is None:
        return revocation.renewed(context, session_id, refused, stamp)
    return stamp is not None and stamp != refused.stamp


def _give_up(env: SessionEnv, session_id: str, reason: str) -> bool:
    revocation.settle(env.context, session_id, continued=False)
    _line(env, f"access_renewal_given_up session_id={session_id} reason={reason}")
    return False


async def _renewed(deliverer: Any, session_id: str, refused: revocation.Refusal, tries: int) -> bool:
    """Continue the refused session on its valid access: the renewal sentence (or, for a model the former access did
    not cover, the model sentence; its prompt ID stable per refusal and try) with the platform's sender line, recorded
    first with the person of the interrupted turn (`acting.turn_actor`, HOT-51 point 7: the continued turn keeps that
    person for the audit; its access follows the task, KONZEPT E-72), then the audit lines; True while it must be
    tried again (it is no longer idle, its VM or guest cannot be reached now)."""
    env: SessionEnv = deliverer.env
    async with deliverer.lock(session_id):
        async with env.transaction() as conn:
            current = await records.get(conn, session_id)
        assert current is not None  # listed by this run; only this device ends it
        row = await vm_running(env, current) if current.state == "idle" else None
        if row is None:
            return True
        target, _key = await label_of(env, current)
        prompt = prompt_id(f"{session_id}:renewed:{tries}", refused.paused_at)
        async with env.transaction() as conn:
            actor = await acting.continue_turn(env.context, conn, session_id=session_id, prompt_id=prompt, cause=CAUSE)
        try:
            async with await env.client(row) as guest:
                text = RENEWED if refused.model is None else MODEL_SERVED.format(model=refused.model)
                await speaker.register(
                    env, guest, vm_id=row.id, session_id=session_id, prompt_id=prompt, text=text, line=LINE
                )
        except (GuestError, RunnerError) as exc:
            _line(env, f"model_continue_failed session_id={session_id} code={exc.code}")
            return True
        async with env.transaction() as conn:
            # a turn the rate limit ended as well is continued by this sentence: its retry is not handed over again
            await retry.handed_over(env, conn, session_id, datetime.fromtimestamp(env.wall(), UTC))
    revocation.settle(env.context, session_id, continued=True)
    _line(
        env,
        f"model_continued session_id={session_id} from={refused.label} to={target} cause={RENEWED_CAUSE}"
        f" acting={actor or '-'}",
    )
    continued = acting.continued(
        task_id=current.task_id, session_id=session_id, prompt_id=prompt, actor_id=actor, cause=CAUSE
    )
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", continued)
    return False


def _ordered_first(env: SessionEnv, session: LocalSession) -> bool:
    """A running main session whose access the provider refused got an order of the hub for another access, a wait
    or no access (`ordered.away`, ADR-818 section 6: the hub moves a session whose access cannot be used): the
    refusal is settled - nothing is renewed in place any more - and the order is carried out like for any session
    (`check`). False without an order, for a subagent and while the order keeps the access."""
    if session.depth > 0 or session.state not in RUNNING:
        return False
    if not ordered.away(env, session.model_access, desired_of(env, session)):
        return False
    revocation.settle(env.context, session.id, continued=False)
    _line(env, f"access_renewal_given_up session_id={session.id} reason=ordered")
    return True


def run_lock(context: Any) -> asyncio.Lock:
    """One run at a time per daemon: the reconcile step and the daemon task never overlap."""
    found = getattr(context, LOCK, None)
    if isinstance(found, asyncio.Lock):
        return found
    created = asyncio.Lock()
    setattr(context, LOCK, created)
    return created


async def run_once(deliverer: Any) -> None:
    """One run over the sessions of this device (module docstring), serialized per daemon (`run_lock`). The sessions
    it holds replace the held set as a whole; a wait recorded meanwhile by a start or resume (`pauses.pend`) stays held
    until a run has seen its row."""
    env: SessionEnv = deliverer.env
    context = env.context
    if context is None:
        return
    async with run_lock(context):
        await _run(deliverer, env, context)


async def _run(deliverer: Any, env: SessionEnv, context: Any) -> None:
    async with env.transaction() as conn:
        local = await records.listed(conn)
        open_pauses = {pause.session_id: pause for pause in await pauses.open_pauses(conn)}
    state = pauses.state_of(context)
    before = set(state.sessions)
    was_held = before | state.pending | state.refused
    held_now: set[str] = set()
    live = {session.id for session in local}
    for session_id in [sid for sid in open_pauses if sid not in live]:
        await _end(env, session_id)
    revocation.prune(context, live)
    refused = revocation.revocations(context).refused
    for session in local:
        found = open_pauses.get(session.id)
        try:
            if found is not None:
                held = await carry_on(deliverer, session, found)
            elif session.id in refused and not _ordered_first(env, session):
                held = await renew(deliverer, session)
            elif session.state in RUNNING or (session.depth > 0 and session.state == "suspended"):
                # a suspended subagent may wait for its continuation, whose time follows its order as well (`check`)
                held = await check(deliverer, session)
            else:
                if session.state in RESUMABLE:
                    await _align_suspended(env, session)
                held = False
        except Exception as exc:
            _line(env, f"model_fallback_failed session_id={session.id} error={type(exc).__name__}")
            held = session.id in before  # unknown: as before
        if held:
            held_now.add(session.id)
    state.sessions = held_now
    state.pending -= set(open_pauses)
    released = {sid for sid in was_held if not pauses.held(context, sid)}
    if released:
        # the prompts these sessions held go out now - a suspended one is resumed for them (`release_wake`)
        _line(env, f"model_hold_released sessions={len(released)}")
        release_wake(deliverer)


def release_wake(deliverer: Any) -> None:
    """Wake the delivery after a run let sessions go (module docstring, "Released holds"); a deliverer without a wake
    (a test double) is left alone."""
    wake = getattr(deliverer, "wake", None)
    if callable(wake):
        wake()

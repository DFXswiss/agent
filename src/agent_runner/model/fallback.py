"""Running sessions on a used-up access: moved, paused and continued by themselves (KOR-50, ADR-081 sections 4 and 5).

`run_once(deliverer)` is the reconcile step `model_fallback` (order 57, after `billing`, on every desired state) and
the daemon task of the same name (every `TICK_S`). Each session is handled under the deliverer's lock of that session,
so no prompt is handed over in between; every pause is recorded in `runner.model_pause` (`model.pauses`) before the
guest is asked anything.

For a running session (`working`, `idle`) without a pause whose access is used up (`model.limits`; for a session on a
required model also when the latest reading shows the week of its model's family used up, `limits.Limits.used_up`,
ADR-641 section 6 - the pause's `until` is then that week's release):

1. **Same kind** - a session on a used-up operator file whose pool has another selectable file is left to its renewal
   (`model.gateways`, in place, the model stays);
2. a **subagent session** is never paused and no longer stopped: its turn ends on the provider's refusal and the
   platform continues it (`model.retry`, the same as a main session's turn); every run aligns its continuation with
   its access (`retry.align`): while the access is used up it waits until the release, and once the access is free
   again - released earlier, or the session moved to another file of the pool - it is due at once, so the
   instruction goes on when capacity is back instead of failing and having to be started again;
3. **other kind** - another access is allowed now (`model.access.decide`): the session is paused like a credit pause
   (guest `interrupt` when a turn runs, `suspend`; reason `model_switched`) and resumed at once; the resume resolves
   the access anew and, when a turn was interrupted, the session gets the switch sentence (`SWITCHED`);
4. **nothing allowed** - the session is suspended with the reason `model_quota_exhausted` and, towards a hub with
   `model_fallback.api`, `wait_until` and `dfx_choice` in its transition; prompts that arrive meanwhile stay pending
   (`billing.pause.deferred`). Without any release time (only refused files) nothing is done: the gateway keeps what
   it holds.

An open pause (also the one a new main session got at its start, `model.access.hold`) is carried on at every run:
a running session is suspended first when it is not yet; a session that started on the access with the earliest
release keeps its first prompt back (`model.session_request`) and is not suspended while it is still in the start
chain (the hub refuses a start state going straight to `suspended`; it gets no `wait_until` then) - its pause just
ends once any access is allowed, and its prompt is delivered (should its access still be used up, it is moved like a
running session); then the pause
ends as soon as an access is allowed again (its `until` passed, a quota reading or a renewed file released one
earlier, the owner's setting or the task's consent allows a DFX access). An interrupted session is resumed and gets
the switch sentence (`SWITCHED`) when its access kind changed, else `AVAILABLE`; a session that was idle stays
suspended until its next prompt, which is then delivered. A session that is idle because the provider's rate limit
ended its turn (its continuation is due, `model.retry.waiting`) counts as interrupted: its work was not done, so it is
continued as well - without this, the pause ended silently and the continuation, which waits for the pause, never
came (tasks stopped for good on a `429` until a person wrote). **Credit first**: while the session's credit pause holds
(`billing.pause.credit_holds`) nothing is continued here. **No flapping**: a running session is never moved back;
the next resume or start resolves anew. A session whose access was withdrawn (an ended release, ADR-788 section 4)
is always suspended first, also when its access is free again before this run: its gateway holds no credential, and
only the resume resolves one anew.

**Removed own access** (ADR-081 section 4 point 9): a `switch` pause without `until` is written by `model.gateways`
when the owner's own record of a running main session was deleted and another access is allowed; it is carried on
like any switch, and an interrupted session gets the removal sentence (`REMOVED`) instead of `SWITCHED`.

Each run first repeats the quota reads of the `429` checks the usage endpoint did not answer
(`model.exhaustion.recheck`, ADR-081 section 2), so an access confirmed used up by such a read is handled by the same
run.

**Refused access** (HOT-26, `renew`; ADR-092 section 5, ADR-081 section 4 point 7): a main session whose access the
provider refused (`401` after a renewal revoked the former token, `model.revocation`) holds its prompts from that
record on. Once its turn has ended (`idle`) and the credit allows it, the run renews its provisioning
(`model.gateways.refresh`: the renewed record or file of the same subscription, else another usable file of the
operator's pool by the rules of ADR-052) and, as soon as a valid access is there (`revocation.renewed`), hands it the
renewal sentence (`RENEWED`) - no person needs to write anything; the held prompts follow it in their order. The
sentence has the platform's sender line (`LINE`) and is recorded first with the person of the interrupted turn
(`acting.turn_actor`, `acting.continuation`, audit `session.continued`; HOT-51 point 7): the continued turn acts for
that person, so a GitHub operation of that person's instruction is not refused for want of an acting user. Towards a
hub with `model_fallback.api >= 2` the audit `session.model_switched` with the cause `renewed` (metadata only) gives
the task its quiet line. After `revocation.MAX_TRIES` continuations without a successful answer, without a valid access
within `revocation.WAIT_S`, or when the session ended, the refusal is given up: the error stays visible as before and
the held prompts are delivered. The session is never suspended for it and no `runner.model_pause` row is written.

**Model not in the plan** (HOT-26, the same flow): a refusal `model_not_in_plan` of the session's model ("Usage credits
are required for this model") marks the access as not covering the model (`model.limits.Limits.refuses`) and the
session as refused. Once it is idle, the run renews its provisioning; the operator pool moves it to another file that
is not known to refuse the model (`model.gateways.operator_target`, the file with the most room first) and the session
gets `MODEL_SERVED` with the audit line `renewed`. Without such a file it keeps its model, never moves to another one,
and waits with its prompts held; the wait is told once (log `model_access_wait`, audit `session.model_switched` with
the cause `model_unavailable`: "no subscription with access to <model> free") and ends when a file that serves the
model becomes usable or the refusal's time (`model.limits.REFUSED_MODEL_S`) passed (then the former access is tried
again). No tries limit and no `revocation.WAIT_S` here: each refusal marks one more file. The used-up check of step 1
already looks only for files that serve the session's model.

**The hub decides** (KONZEPT E-69, ADR-818 section 6): towards a hub that sends access orders (`model.orders.obeys`)
this step decides nothing. The occasion to pause a running session is its order - another access kind than it runs on,
a wait, or no access (`model.ordered.away`) - and "an access is allowed now" is what the order says
(`model.access.decide` answers from it): another kind is paused and resumed at once on the ordered access, a wait is
suspended with the hub's `until` and `dfx_choice` and continued when an order without a wait arrives. A subagent is
not paused here (step 2 above): an order without an access is withdrawn by the renewal, which fails it. A new order
of the same kind needs no pause: the renewal provisions it in place (`model.gateways`). **The sentence comes from the
order's fields** (`cause.former`, `model.orders.Order.former_until` and `why`): `SWITCHED` with the release time the
hub names for the former access, `REMOVED` when the hub says the owner's record was removed, else the neutral
`ORDERED` - this device adds no knowledge of its own. **The hub writes the wait and the audit** (ADR-818 section 6,
step 4): towards such a hub this device sends no `session_wait` (`pauses.report`) and no `session.model_switched`
(`_audit`; the rows of a move were the resume's, which answers from the order as well) - both stay towards a hub
with `subscriptions.api` below 6 until the former resolution is removed. **A refused access and an order** (HOT-26):
a main session whose access the provider refused and whose order names another access, a wait or none is no longer
renewed in place; its refusal is settled and the order carried out (`_ordered_first`).

The sentences have a stable prompt ID per pause (`prompt_id`; a refusal: its time), so a repeated hand-over is the same
prompt for the guest; they carry no user text. The sentences of a pause have the platform's sender line (`LINE`,
ADR-083; an older guest gets them without). **The person of the interrupted turn** (HOT-28): the pause records the
acting user of the session's turn (`runner.model_pause.actor_id`); the sentence is stored with that person before it
is handed over (`acting.continuation`), so the continued turn - on the new access, also after a restart of the daemon -
acts for the same person; a turn without acting user stays without one, and so does a turn whose person no longer
writes in the session's workgroup (`acting.still_acting`, checked in the transaction that stores the sentence). The
audit `session.continued` names the person the continued turn acts for.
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
from agent_runner.model import (
    access,
    exhaustion,
    gateways,
    hosted,
    limits,
    operator,
    ordered,
    orders,
    pauses,
    policy,
    retry,
    revocation,
)
from agent_runner.model.access import Resolved, Wait
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import RESUMED, RETRY, desired_of, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession, time_text
from agent_runner.sync.outbox import order_lock

TICK_S = 5.0
RUNNING = frozenset({"working", "idle"})
SUSPENDABLE = RUNNING
"""Only a running session is suspended (the hub refuses a start state going straight to `suspended`): a waiting start
that is still in the start chain (`prompt_delivering` without its first prompt) only holds its prompts."""
RESUMABLE = frozenset({"suspended", "resuming"})
SWITCH_REASON = "model_switched"
NAMES = {
    "subscription": "the own Claude subscription",
    "api_key": "the own Anthropic API key",
    "operator": "the organization's Claude subscription",
    "platform": "DFX model access",
}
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
WAIT_CAUSE = "model_unavailable"
LOCK = "_model_fallback_lock"


def sentence(source: str, target: str, until: datetime | None, *, ordered: bool = False, removed: bool = False) -> str:
    """The continuation prompt of a pause (ADR-081 section 5); a pause without `until` is the move away from a removed
    own access (`model.gateways`, ADR-081 section 4 point 9) or - `ordered`: towards a hub that decides the model
    access - a move the hub ordered for another reason than a used-up access (ADR-818 section 6): the removal
    sentence when its order says the former access was `removed`, else the neutral one."""
    if source == target:
        return AVAILABLE
    if until is None:
        neutral = ordered and not removed
        return (ORDERED if neutral else REMOVED).format(source=NAMES[source], target=NAMES[target])
    when = until.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return SWITCHED.format(source=NAMES[source], target=NAMES[target], time=when)


def prompt_id(session_id: str, paused_at: datetime) -> str:
    """The stable ID of the continuation prompt of one pause."""
    seed = hashlib.sha256(f"model:{session_id}:{paused_at.timestamp()}".encode()).digest()[:10]
    return uuid7(int(paused_at.timestamp() * 1000), seed)


def _line(env: SessionEnv, text: str) -> None:
    env.log(f"runner.model {text}")


async def label_of(env: SessionEnv, session: LocalSession) -> tuple[str, str | None]:
    """The access label (`model.access.Resolved.label`) and access key of the session's current access: what its last
    resolution stored, the pool's entry from its binding (`model.access.stored_access`). A running session resolved
    before the label was stored and bound to no entry of the pool runs on its `model_access`."""
    found = await access.stored_access(env, session)
    return found if found is not None else (str(session.model_access), exhaustion.access_key(env, session, None))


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
            version = await records.agent_version(conn, updated.vm_id)
            body = records.transition_body(updated, "suspended", reason, env.at(), version)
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


async def _used_up(env: SessionEnv, session: LocalSession) -> tuple[str, limits.Limit] | None:
    """The label and the limit of a running session's used-up access that its renewal cannot fix in place (step 1),
    None when its access is not used up. A session on a required model counts the week of its model's family as well
    (`limits.Limits.used_up`, `gateways.required_week`; ADR-641 section 6): Claude Code would change the model itself
    when that week is used up, which a required model must not."""
    label, key = await label_of(env, session)
    week = await gateways.required_week(env, session)
    limit = None if key is None else limits.limits_for(env.context).used_up(key, week)
    if key is None or limit is None:
        return None
    if key.startswith(limits.OPERATOR):
        # the pool with its shared subscriptions read (after a restart it may not have been built yet)
        pool = await operator.refreshed(env.context)
        exclude = (key[len(limits.OPERATOR) :],)
        org = await hosted.org_for(env.context, session)
        other = None if pool is None else pool.choose(exclude=exclude, org_id=org, model=session.model_id, week=week)
        if other is not None:
            return None  # step 1: the renewal moves it to another file
    return label, limit


async def _ordered_away(env: SessionEnv, session: LocalSession) -> tuple[str, None] | None:
    """The label of a running session's access when its order names something its gateway cannot take in place
    (`ordered.away`: a wait, no access, another kind), None when the order is carried out by the renewal."""
    if not ordered.away(env, session.model_access, desired_of(env, session)):
        return None
    label, _key = await label_of(env, session)
    return label, None


def _order(env: SessionEnv, session: LocalSession) -> orders.Order | None:
    """The session's access order towards a hub that decides the model access, None towards any other hub."""
    return ordered.current(env, desired_of(env, session)) if orders.obeys(env.desired) else None


def _ordered_release(env: SessionEnv, session: LocalSession) -> float | None:
    """Until when the access the session ran on is used up, as its order says (`cause.former`, ADR-818 section 6);
    None when the order names no such time or the hub sends no orders."""
    order = _order(env, session)
    return None if order is None else order.former_until


async def check(deliverer: Any, session: LocalSession) -> bool:
    """A running session without a pause (steps 1-4 of the module docstring); True when it now holds its prompts.
    Towards a hub that decides the model access the occasion is the session's order, not a limit this device keeps
    (`_ordered_away`, ADR-818 section 6)."""
    env: SessionEnv = deliverer.env
    found: tuple[str, limits.Limit | None] | None
    found = await _ordered_away(env, session) if orders.obeys(env.desired) else await _used_up(env, session)
    if session.depth > 0:
        # step 2: the turn ends on the provider's refusal and is continued once its access is free (`model.retry`)
        limit = None if found is None else found[1]
        async with env.transaction() as conn:
            await retry.align(conn, session.id, None if limit is None else limit.until)
        return False
    if found is None:
        return False
    label, limit = found
    outcome = await access.decide(env, desired_of(env, session))
    if outcome is None:
        return False
    wait = isinstance(outcome, Wait)
    # the release of the former access: this device's limit, or - towards a hub that decides - what its order says
    release = _ordered_release(env, session) if limit is None else limit.until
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
            if isinstance(outcome, Wait):
                await pauses.report(conn, env, session.id, outcome.until, outcome.choice)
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
            # towards a hub that decides, the sentence is rendered from the fields of its order (ADR-818 section 6)
            order = _order(env, current)
            # a pause recorded without a time (a withdrawn access) takes the release the order names
            until = pause.until if pause.until is not None or order is None else pauses.stamp(order.former_until)
            text = sentence(
                pause.from_access,
                target,
                until,
                ordered=orders.obeys(env.desired),
                removed=order is not None and order.why == orders.REMOVED,
            )
            continued = prompt_id(session_id, pause.paused_at)
            async with env.transaction() as conn:
                actor = await acting.still_acting(env.context, conn, session_id, pause.actor_id)
                await acting.continuation(conn, session_id=session_id, prompt_id=continued, actor_id=actor, cause=CAUSE)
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
                await retry.handed_over(conn, session_id, datetime.fromtimestamp(env.wall(), UTC))
            await _end(env, session_id, audit)
            return False
        await _end(env, session_id)
    return False


async def carry_on(deliverer: Any, session: LocalSession, pause: pauses.Pause) -> bool:
    """An open pause (module docstring); True while the session holds its prompts."""
    env: SessionEnv = deliverer.env
    waiting = pause.kind == pauses.WAIT
    outcome = await access.decide(env, desired_of(env, session)) if waiting else None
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
    if waiting and not isinstance(outcome, Resolved):
        return True
    return await _continue(deliverer, session.id, pause)


async def _follow(env: SessionEnv, session_id: str, pause: pauses.Pause, outcome: Wait) -> None:
    """The wait changed (another release time, the DFX choice): the row follows it and the hub is told; an unchanged
    wait sends nothing (`pauses.report`)."""
    until = pauses.stamp(outcome.until)
    async with env.transaction() as conn:
        if (until, outcome.choice) != (pause.until, pause.dfx_choice):
            await pauses.update(conn, session_id, until=until, dfx_choice=outcome.choice)
        await pauses.report(conn, env, session_id, outcome.until, outcome.choice)


async def renew(deliverer: Any, session: LocalSession) -> bool:
    """A main session whose access the provider refused (module docstring: refused access); True while it holds its
    prompts."""
    env: SessionEnv = deliverer.env
    context = env.context
    found = revocation.revocations(context)
    refused = found.refused[session.id]
    tries = found.tries.get(session.id, 0)
    if refused.model is not None:
        return await _model_refused(deliverer, session, refused, tries)
    if tries >= revocation.MAX_TRIES:
        return _give_up(env, session.id, "tries")
    if session.state == "idle" and not await credit.credit_holds(env, session):
        await gateways.refresh(env, session)
        stamp = access.provisions(context).stamps.get(session.id)
        if revocation.renewed(context, session.id, refused, stamp):
            return await _renewed(deliverer, session.id, refused, tries)
    if env.clock() - refused.at >= revocation.WAIT_S:
        return _give_up(env, session.id, "no_access")
    return True


async def _model_refused(deliverer: Any, session: LocalSession, refused: revocation.Refusal, tries: int) -> bool:
    """A main session whose access does not cover its model (module docstring: model not in the plan); True while it
    holds its prompts."""
    env: SessionEnv = deliverer.env
    context = env.context
    model = refused.model
    assert model is not None
    if session.state in RESUMABLE:
        # suspended meanwhile (idle rule): its next prompt resumes it, and the resume chooses an access for the model
        return _give_up(env, session.id, "suspended")
    if session.state != "idle" or await credit.credit_holds(env, session):
        return True
    await gateways.refresh(env, session)
    stamp = access.provisions(context).stamps.get(session.id)
    label, key = await label_of(env, session)
    assert key is not None  # a subscription can run out
    identity = None if stamp is None or stamp.operator is None else operator.identity_text(stamp.operator[1])
    moved = stamp is not None and stamp != refused.stamp
    if moved or not limits.limits_for(context).refuses(key, model, identity):
        return await _renewed(deliverer, session.id, refused, tries)
    found = revocation.revocations(context)
    if session.id not in found.announced:
        found.announced.add(session.id)
        _line(env, f"model_access_wait session_id={session.id} access={label} model={model}")
        await _audit(env, session, refused.label, label, WAIT_CAUSE, model=model)
    return True


def _give_up(env: SessionEnv, session_id: str, reason: str) -> bool:
    revocation.settle(env.context, session_id, continued=False)
    _line(env, f"access_renewal_given_up session_id={session_id} reason={reason}")
    return False


async def _audit(
    env: SessionEnv, session: LocalSession, source: str, target: str, cause: str, *, model: str | None = None
) -> None:
    """`session.model_switched` with a cause of HOT-26 (`renewed`, `model_unavailable`); only towards a hub with
    `model_fallback.api >= 2`; the session's model (or the refused one) on both sides. None towards a hub that
    decides the model access (`orders.obeys`): that hub writes the row itself (ADR-818 section 6)."""
    if not policy.renewed_api(env.desired) or orders.obeys(env.desired):
        return
    shown = session.model_id or model
    detail = {
        "from_access": access.KIND_OF[source],
        "to_access": access.KIND_OF[target],
        "from_model": shown,
        "to_model": shown,
        "cause": cause,
        "until": None,
    }
    audit = {
        "action": "session.model_switched",
        "result": "ok",
        "task_id": session.task_id,
        "session_id": session.id,
        "target_kind": "session",
        "target_id": session.id,
        "detail": detail,
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", audit)


async def _renewed(deliverer: Any, session_id: str, refused: revocation.Refusal, tries: int) -> bool:
    """Continue the refused session on its valid access: the renewal sentence (or, for a model the former access did
    not cover, the model sentence; its prompt ID stable per refusal and try) with the platform's sender line, recorded
    first with the person of the interrupted turn (`acting.turn_actor`, HOT-51 point 7: the continued turn keeps that
    person's GitHub connection), then the audit lines; True while it must be tried again (it is no longer idle, its VM
    or guest cannot be reached now)."""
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
            actor = await acting.still_acting(env.context, conn, session_id, await acting.turn_actor(conn, session_id))
            await acting.continuation(conn, session_id=session_id, prompt_id=prompt, actor_id=actor, cause=CAUSE)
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
            await retry.handed_over(conn, session_id, datetime.fromtimestamp(env.wall(), UTC))
    revocation.settle(env.context, session_id, continued=True)
    _line(
        env,
        f"model_continued session_id={session_id} from={refused.label} to={target} cause={RENEWED_CAUSE}"
        f" acting={actor or '-'}",
    )
    await _audit(env, current, refused.label, target, RENEWED_CAUSE, model=refused.model)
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
    (`check`). False towards a hub that sends no orders, for a subagent and while the order keeps the access."""
    if not orders.obeys(env.desired) or session.depth > 0 or session.state not in RUNNING:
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
    await limits.prune(context)
    await exhaustion.recheck(env)
    async with env.transaction() as conn:
        local = await records.listed(conn)
        open_pauses = {pause.session_id: pause for pause in await pauses.open_pauses(conn)}
    state = pauses.state_of(context)
    before = set(state.sessions)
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
            elif session.state in RUNNING:
                held = await check(deliverer, session)
            else:
                held = False
        except Exception as exc:
            _line(env, f"model_fallback_failed session_id={session.id} error={type(exc).__name__}")
            held = session.id in before  # unknown: as before
        if held:
            held_now.add(session.id)
    state.sessions = held_now
    state.pending -= set(open_pauses)
    for session_id in [sid for sid in state.reported if sid not in live]:
        del state.reported[session_id]

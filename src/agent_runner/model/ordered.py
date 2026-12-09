"""The access order carried out: this device provisions exactly what the hub ordered (KONZEPT E-69, ADR-818 sections
5 to 7; 05-runner.md section 10.1). It checks, and never chooses.

This is the only way a session of this device gets a model access:

- `current(env, desired)` - the session's order: its entry of the last desired state, else the one its start was
  given. **A hub that sends no orders** (`orders.obeys`: `subscriptions.api` below 6) has none for any session,
  whatever an entry carries (ADR-818 section 7): this device has no choice logic of its own, so towards such a hub it
  starts and resumes no session on a model access - the start fails loudly with `access_order_missing` - and a
  session that already runs keeps what its gateway holds.
- `resolve(env, desired)` - a start, a resume or a continuation: the session gets the access its order names
  (`provide`) and nothing else. Without an order it gets none (`access_order_missing`); an order without an access
  ends the start with the hub's reason (`model_access_unavailable`, a child that would have to wait
  `model_quota_exhausted`). An order with a wait starts a main session on the named access and records its pause with
  the hub's `until` and `dfx_choice` (`_waits`, `model.pauses`; `model.session_request` keeps its first prompt
  back).
- `provide(env, desired, order)` - the runner's own check of the ordered access (ADR-090 section 3):
  * `own`: the owner's record of that kind opens on this device (`access.owner_status`);
  * `shared`: only the ordered record is opened (`operator.refresh_shared`); the row of `subscriptions.shared` names
    an organization the session may be served for (`hosted.served_for`: its own, for the hosted orchestrator one of
    its owner), the sealed use of the record allows that organization, the record verifies and its token is current;
  * `file`: such an organization may use the operator's token files, and the file is the runner's own and readable
    (the checks of `operator.Pool.scan`);
  * `platform`: this device holds the key of the organization's DFX access; a spent platform budget refuses the
    start with `budget_exceeded` as before;
  * and the catalog of the ordered access serves the session's model (a required model is never replaced).
  A failed check raises `Refused`: nothing is provisioned, the refusal is reported once (`access_refused`) and no
  other access is taken in its place. The start then waits `NEXT_S` for the hub's next order - the hub decides again
  at once, and when that decision fails, with its periodic job within 60 s (`agent_hub.models.occasions.review`),
  which is why the wait is longer than that period - and gives up after `TRIES` refused orders or without a new one
  (`model_access_unavailable`).
- `outcome(env, desired)` - what a start or resume would get now, without provisioning anything: the access of the
  order, its wait, or nothing. The steps that pause and continue running sessions (`model.fallback`,
  `model.gateways`) read the hub's decision through it.
- `away(env, model_access, desired)` - a running session's order names another access kind than the one it runs
  on, a wait or no access: the session is paused and resumed on what the order names (`model.fallback`). An order
  of the same kind is provisioned in place by the renewal (`model.gateways.target`).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from agent_runner.model import access, hosted, limits, operator, orders, pauses, provision, selection
from agent_runner.model.access import AccessRefused, Resolved, Stamp, Wait
from agent_runner.model.orders import Order
from agent_runner.sessions.desired import Desired
from agent_runner.sessions.records import time_text

TRIES = 3
"""Orders of one start or resume the runner's check may refuse before the session fails."""
NEXT_S = 90.0
"""How long a start waits for the hub's next order after it refused one: longer than the 60 s in which the hub's
periodic job decides again when the decision at once failed (module docstring). The order comes at once as a rule,
so the whole time passes only when the hub made none."""
POLL_S = 0.2
sleep = asyncio.sleep
"""The pause between two looks for the next order (a name of its own: tests replace it, never the loop's)."""
REASONS = frozenset({access.UNAVAILABLE, access.QUOTA})
"""The session failure reasons an order without an access may name."""


class Refused(Exception):
    """The runner's own check refused the ordered access: `reason` is a reason of `access_refused`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _line(env: Any, text: str) -> None:
    env.log(f"runner.model {text}")


def _base(env: Any, desired: Desired) -> selection.Request:
    return selection.Request(
        preference=desired.model_access_pref,
        model_pref=desired.model_id_pref,
        device_kind=env.device_kind,
        owner_id=desired.owner_id,
    )


def _choice(env: Any, desired: Desired, order: Order) -> selection.Choice:
    """The model of the session on the ordered access; `Refused` when its catalog does not serve the model."""
    step = "subscription" if order.label == orders.OPERATOR else str(order.kind)
    base = _base(env, desired)
    if order.kind == "platform":
        request = replace(base, preference="platform", platform_key_available=True)
    else:
        request = replace(base, preference=step, credentials=frozenset({step}))
    found = access._select(env, request) if access.serves(env, desired, step) else None
    if found is None:
        raise Refused(orders.MODEL_NOT_SERVED)
    return found


async def _own(env: Any, desired: Desired, order: Order, choice: selection.Choice) -> Resolved:
    kind = str(order.kind)
    status = await access.owner_status(env, desired.owner_id, provision.CREDENTIAL_KINDS[kind])
    if isinstance(status, str):
        raise Refused(orders.ABSENT if status == access.MISSING else orders.UNREADABLE)
    secret, version = status
    body = provision.owner_credential(
        kind=kind, secret=secret, upstream=access.upstream_anthropic(env.context), catalog=env.catalog
    )
    key = limits.own_key(desired.owner_id) if kind == "subscription" else None
    stamp = Stamp(access=kind, owner_id=desired.owner_id, version=version)
    return Resolved(choice=choice, credential=body, stamp=stamp, label=kind, key=key)


async def _platform(env: Any, desired: Desired, choice: selection.Choice, *, start: bool) -> Resolved:
    key = env.platform_key(desired.org_id)
    if key is None:
        raise Refused(orders.ABSENT)
    body, budget = await access.platform_body(env, desired.org_id, key)
    if start and provision.budget_exhausted(budget):
        raise AccessRefused(access.BUDGET)
    stamp = Stamp(
        access="platform",
        owner_id=desired.owner_id,
        key_digest=access.key_digest(key),
        budget=access.budget_stamp(budget),
    )
    return Resolved(choice=choice, credential=body, stamp=stamp, label="platform", key=access.dfx_key(env))


def _missing(pool: operator.Pool, record: str, name: str) -> str:
    """Why the ordered record is no entry of the pool: its token expired, it does not verify, or it does not open."""
    expiry = pool.expires.get(name)
    if expiry is not None and pool.wall() >= expiry - operator.EXPIRY_MARGIN_S:
        return orders.TOKEN_EXPIRED
    return orders.RECORD_INVALID if pool.reported.get(f"shared:{record}") == "invalid" else orders.UNREADABLE


async def entry(env: Any, desired: Desired, order: Order) -> tuple[str, str, operator.Identity]:
    """`(name, token, identity)` of the ordered subscription of the organization after the runner's own check (module
    docstring); `Refused` with the reason when a check fails."""
    name = order.entry
    assert name is not None  # only an order with the source `shared` or `file` is asked
    orgs = await hosted.of_desired(env, desired)
    pool = await operator.refreshed(env.context)
    if pool is None:
        raise Refused(orders.ABSENT)
    if order.source == orders.FILE:
        found = pool.files.get(name)
        if not any(pool.allows(org) for org in orgs):
            raise Refused(orders.NOT_RELEASED)
        if found is None:
            raise Refused(orders.ABSENT)
    else:
        record = str(order.subscription_id)
        found = pool.shared.get(name)
        released = [org for org in orgs if pool.lists(name, org)]
        if not released:
            raise Refused(orders.NOT_RELEASED)
        if found is None or name not in pool.uses:
            raise Refused(_missing(pool, record, name))
        if not any(pool.seals(name, org) for org in released):
            raise Refused(orders.SEALED_USE)
    if found.token is None or found.identity is None:
        raise Refused(orders.UNREADABLE)
    return name, found.token, found.identity


async def provide(env: Any, desired: Desired, order: Order, *, start: bool = True) -> Resolved:
    """The provisioning of the ordered access after the runner's own check (module docstring). `start` false: a
    renewal of a running session, whose gateway refuses requests over the budget itself."""
    if order.kind is None or (order.label == orders.OPERATOR and env.context is None):
        raise Refused(orders.ORDER_INVALID)
    choice = _choice(env, desired, order)
    if order.kind == "platform":
        return await _platform(env, desired, choice, start=start)
    if order.source == orders.OWN:
        return await _own(env, desired, order, choice)
    name, token, identity = await entry(env, desired, order)
    return await access.on_entry(env, desired, _base(env, desired), name, (token, identity))


async def report(env: Any, session_id: str, order: Order, reason: str) -> None:
    """Tell the hub that the runner's check refused the order (`access_refused`, once per order)."""
    _line(env, f"order_refused session_id={session_id} seq={order.seq} reason={reason}")
    async with env.transaction() as conn:
        await orders.refused(env, conn, session_id, order.seq, reason)


def current(env: Any, desired: Desired) -> Order | None:
    """The newest order of the session: its entry of the last desired state, else the one its start was given. None
    towards a hub that sends no orders (`orders.obeys`), whatever an entry carries (module docstring, ADR-818 section
    7)."""
    if not orders.obeys(env.desired):
        return None
    return orders.listed(env.desired).get(desired.session_id) or desired.access


async def _next(env: Any, desired: Desired, after: int) -> Order | None:
    """The hub's next order of the session (a `seq` above `after`), None when none came within `NEXT_S`."""
    deadline = env.clock() + NEXT_S
    while True:
        found = current(env, desired)
        if found is not None and found.seq > after:
            return found
        if env.clock() >= deadline:
            return None
        await sleep(POLL_S)


async def resolve(env: Any, desired: Desired) -> Resolved:
    """The model access of a start or resume by the session's order (module docstring); `AccessRefused` with the
    session failure reason when it gets none."""
    order = current(env, desired)
    for _try in range(TRIES):
        if order is None:
            raise AccessRefused(orders.MISSING)
        if order.kind is None:
            raise AccessRefused(order.reason if order.reason in REASONS else access.UNAVAILABLE)
        try:
            found = await provide(env, desired, order)
        except Refused as refused:
            await report(env, desired.session_id, order, refused.reason)
            order = await _next(env, desired, order.seq)
            if order is None:
                break
            continue
        return await _resolved(env, desired, order, found)
    raise AccessRefused(access.UNAVAILABLE)


async def _resolved(env: Any, desired: Desired, order: Order, found: Resolved) -> Resolved:
    """Keep what was provisioned (`access.Provisions`, the label and the access key of the session) and the order it
    was provisioned under; a main session whose order waits gets its pause (`_waits`). A provisioning is a new one: a
    withdrawal of the session's former access (`model.gateways`) no longer applies to it."""
    if order.until is not None and desired.depth == 0:
        found = replace(found, wait=Wait(until=order.until, choice=order.choice))
    context = env.context
    _line(env, f"order_provisioned session_id={desired.session_id} seq={order.seq} access={found.label}")
    if context is None:
        return found
    kept = access.provisions(context)
    kept.stamps[desired.session_id] = found.stamp
    kept.models[desired.session_id] = (desired.model_id_pref, desired.model_required)
    kept.withdrawn.discard(desired.session_id)
    orders.memory(context).held[desired.session_id] = order.seq
    if found.stamp.operator is None:
        await operator.unbind(context, desired.session_id)
    await access.remember(env, desired.session_id, found.label, found.key)
    if found.wait is not None:
        await _waits(env, desired, found, found.wait)
    return found


async def _waits(env: Any, desired: Desired, found: Resolved, wait: Wait) -> None:
    """Record the wait the hub ordered for a main session that starts (or resumes) on its access: paused before its
    first prompt (`model.pauses`, `model.fallback`). The hub wrote the wait of the session itself with the order."""
    async with env.transaction() as conn:
        await pauses.record(
            conn,
            desired.session_id,
            kind=pauses.WAIT,
            interrupted=False,
            at=env.wall(),
            until=wait.until,
            choice=wait.choice,
            from_access=found.label,
            from_model=found.choice.model_id,
        )
    pauses.pend(env.context, desired.session_id)
    _line(
        env,
        f"model_wait session_id={desired.session_id} until={time_text(wait.until)} choice={str(wait.choice).lower()}",
    )


def key_of(env: Any, desired: Desired, order: Order) -> str | None:
    """The access key (`model.limits`) of the access an order names, None for one that cannot run out."""
    if order.entry is not None:
        return limits.operator_key(order.entry)
    if order.kind == "subscription":
        return limits.own_key(desired.owner_id)
    return access.dfx_key(env) if order.kind == "platform" else None


def outcome(env: Any, desired: Desired) -> Resolved | Wait | None:
    """What a start or resume of the session would get now by its order (module docstring): a wait while the order
    waits, else its access (the label and the access key only: nothing is opened), None without an order or an
    access."""
    order = current(env, desired)
    if order is None:
        return None
    if order.until is not None:
        return Wait(until=order.until, choice=order.choice)
    if order.kind is None:
        return None
    try:
        choice = _choice(env, desired, order)
    except Refused:
        return None
    stamp = Stamp(access=order.kind, owner_id=desired.owner_id)
    return Resolved(choice=choice, credential={}, stamp=stamp, label=str(order.label), key=key_of(env, desired, order))


def away(env: Any, model_access: str | None, desired: Desired) -> bool:
    """The order of a running session on the access kind `model_access` names something its gateway cannot take in
    place (module docstring): a wait, no access, or another access kind."""
    order = current(env, desired)
    return order is not None and (order.until is not None or order.kind != model_access)

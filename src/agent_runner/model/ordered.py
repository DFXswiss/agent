"""The access order carried out: this device provisions exactly what the hub ordered (KONZEPT E-73, ADR-818 sections
5 to 7; 05-runner.md section 10.1). It checks, and never chooses.

This is the only way a session of this device gets a model access:

- `current(env, desired)` - the session's order: its entry of the last desired state, else the one its start was
  given. **A hub that sends no orders** (`orders.obeys`: `subscriptions.api` below 6) has none for any session,
  whatever an entry carries (ADR-818 section 7): this device has no choice logic of its own, so towards such a hub it
  starts and resumes no session on a model access - the start fails loudly with `access_order_missing` - and a
  session that already runs keeps what its gateway holds.
- `attempt(env, desired)` - a start, a resume or a continuation: the session gets the access its order names
  (`provide`) and nothing else. Without an order it gets none (`access_order_missing`); an order without an access
  ends the start with the hub's reason (`model_access_unavailable`, a child that would have to wait
  `model_quota_exhausted`). An order with a wait starts a main session on the named access and records its pause with
  the hub's `until` and `dfx_choice` (`_waits`, `model.pauses`; `model.session_request` keeps its first prompt
  back). It never waits (below); `resolve(env, desired)` is the same for a start, which may wait in its own task.
- `provide(env, desired, order)` - the runner's own check of the ordered access (ADR-090 section 3):
  * `own`: the owner's record of that kind opens on this device (`access.owner_opened`) and its sealed use names
    the owner or it needs none (else `sealed_use`, `operator.serves_owner`); for a session of the second
    agent program the record of its family, `openai_api_key` or `openai_subscription` (`_program_own`, owner decision
    of 2026-12-14: the same direct path as the first program where the VM does not take the relay form; its
    organization's or a person's released subscription, `shared`, opened on this device like the first program's,
    `_program_org`, ADR-1882 amendments of 2026-12-23 and 2026-12-27);
  * `shared`: only the ordered record is opened for it (`operator.refresh_shared`: besides the ordered records only
    those a live session is bound to or holds as its installed holder, `operator._installed` - a binding alone proves
    no delivery -, whose sealed use is checked while its gateway may hold the token); the row of `subscriptions.shared`
    names what the session may be served for (`hosted.served_for`: its organization, its owner's own sessions, for the
    hosted orchestrator an organization of its owner), the sealed use of the record allows it, the record verifies and
    its token is current;
  * `file`: refused `missing` - a token file is no subscription and no access (ADR-538); the hub decides again;
  * `platform`: this device holds the key of the organization's DFX access; a spent platform budget refuses the
    start with `budget_exceeded` as before; a start or resume there is refused (`logs_read`) once the task has read
    production logs, and claimed at the hub first while it asks for claims (`outside`, ADR-775 section 3: DFX access
    is outside the permitted provider families, `provision.LOG_PROVIDERS`);
  * and the catalog of the ordered access serves the session's model (a required model is never replaced).
  A failed check raises `Refused`: nothing is provisioned, the refusal is reported once (`access_refused`) and no
  other access is taken in its place. The session then takes the hub's next order, for up to `NEXT_S` - the hub
  decides again at once, and when that decision fails, with its periodic job within 60 s
  (`agent_hub.models.occasions.review`), which is why the time is longer than that period - and gets no access after
  `TRIES` refused orders, the last of which is not waited on, or without a new one (`model_access_unavailable`).
  **Where that time passes:** never inside the reconcile engine. `attempt` answers `Pending` at once; a start waits
  in the session's own task (`resolve`), a resume answers `retry` and is tried again by the next run of its caller
  with the order the device state names then (`prompts.resume`), and a pause of `model.fallback` stays open
  meanwhile.
- `outcome(env, desired)` - what a start or resume would get now, without provisioning anything: the access of the
  order, its wait, `Unserved` when the catalog of the ordered access does not serve the session's model (the check
  would refuse it), or nothing. The steps that pause and continue running sessions (`model.fallback`,
  `model.gateways`) read the hub's decision through it: an order of another kind is never ignored because its
  access cannot serve the model - the session is paused, and its resume reports the refusal.
- `away(env, model_access, desired)` - a running session's order names another access kind than the one it runs
  on, a wait or no access: the session is paused and resumed on what the order names (`model.fallback`). An order
  of the same kind is provisioned in place by the renewal (`model.gateways.target`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from agent_runner.credentials import cache, program_records
from agent_runner.loki import claims as log_claims
from agent_runner.model import access, hosted, limits, operator, orders, pauses, provision, relay, selection, served
from agent_runner.model.access import AccessRefused, Resolved, Stamp, Wait
from agent_runner.model.orders import Order
from agent_runner.sessions import records as session_records
from agent_runner.sessions.desired import Desired
from agent_runner.sessions.records import time_text

TRIES = 3
"""Orders of one start or resume the runner's check may refuse before the session fails."""
NEXT_S = 90.0
"""How long a session whose order the runner's check refused takes the hub's next order: longer than the 60 s in
which the hub's periodic job decides again when the decision at once failed (module docstring). The order comes at
once as a rule, so the whole time passes only when the hub made none."""
POLL_S = 0.2
sleep = asyncio.sleep
"""The pause of a start between two tries (`resolve`; a name of its own: tests replace it, never the loop's)."""
COMBINATION_UNAVAILABLE = "combination_unavailable"
"""The hub's reason for a task whose pinned combination cannot run (ADR-1027, `cause.detail` names why): the runner
ends the session with it and tries nothing else - the hub decided, the runner only carries it out (E-76)."""
REASONS = frozenset({access.UNAVAILABLE, access.QUOTA, COMBINATION_UNAVAILABLE})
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


def _served(env: Any, desired: Desired, order: Order) -> selection.Choice:
    """The model of the session on the ordered access; `Refused` when its catalog does not serve the model. A session
    of a further agent program runs the hub's model (`Desired.program`, None: the program's own default) - no catalog
    of the first program and no choice of the runner applies (rule E-76)."""
    if desired.program is not None:
        return selection.Choice(access=str(order.kind), model_id=desired.program.model_id)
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


def model_of(env: Any, desired: Desired, order: Order) -> selection.Choice:
    """The access kind and model `provide` gives the session on the ordered access (`_served`), without opening,
    binding or provisioning anything: for a caller that must know the model before it provisions
    (`model.gateways._other_kind`). `Refused` when the catalog of the ordered access does not serve the model."""
    return _served(env, desired, order)


_OWN_REFUSED = {access.MISSING: orders.ABSENT, access.SEALED_USE: orders.SEALED_USE}
"""The reason of a refused order `own` for what `access.owner_opened` answered; every other one is `unreadable`."""


async def _own(env: Any, desired: Desired, order: Order, choice: selection.Choice) -> Resolved:
    kind = str(order.kind)
    found = await access.owner_opened(env, desired.owner_id, provision.credential_kind(provision.CLAUDE, kind))
    if isinstance(found, str):
        raise Refused(_OWN_REFUSED.get(found, orders.UNREADABLE))
    body = provision.owner_credential(
        kind=kind, secret=found.secret, upstream=access.upstream_anthropic(env.context), catalog=env.catalog
    )
    key = limits.own_key(desired.owner_id) if kind == "subscription" else None
    # the record it opened from: a resume delivers it only while exactly that record is cached (`access.record_present`)
    version, sig = found.version, found.signature
    stamp = Stamp(access=kind, owner_id=desired.owner_id, version=version, record=found.source, signature=sig)
    return Resolved(choice=choice, credential=body, stamp=stamp, label=kind, key=key)


async def _program_own(env: Any, desired: Desired, order: Order, choice: selection.Choice, *, start: bool) -> Resolved:
    """The owner's own record of a further program's family on the direct path (owner decision of 2026-12-14): opened
    under the owner's `CK` like the first program's (`access.owner_opened`), provisioned with the family's upstream,
    wire and the hub's allow-list (`access.own_body`). No token file and no DFX access exists for such a family on this
    path; the organization's subscription of the family (an order `shared` of the kind `subscription`, ADR-1882 as
    amended on 2026-12-21 and 2026-12-23) is opened here as well, with the organization's credential key, exactly as
    this device opens the organization's first-program subscriptions (`_program_org`); any other order is
    `order_invalid`. Its family is one of the permitted provider families (`provision.LOG_PROVIDERS`, ADR-775 section 3
    as amended on 2026-12-23): a start makes no check of production logs, exactly as a start on the first program's own
    access; a family outside the list would make it as a start on DFX access does (`outside`). Its access key is none:
    the first program's own limits
    (`limits.own_key`) do not measure it; the hub keeps the limits of either record."""
    family = provision.family_of(desired.agent_program)
    shared = order.source == orders.SHARED and order.kind == "subscription"
    if family is None or order.kind not in provision.ACCESS_KINDS or (order.source != orders.OWN and not shared):
        raise Refused(orders.ORDER_INVALID)
    kind = str(order.kind)
    if start and not access.logs_permitted(kind, family):
        await outside(env, desired)
    if shared:
        return await _program_org(env, desired, order, choice, family)
    found = await access.owner_opened(env, desired.owner_id, provision.credential_kind(family, kind))
    if isinstance(found, str):
        raise Refused(_OWN_REFUSED.get(found, orders.UNREADABLE))
    body = access.own_body(env, desired, kind, found)
    # the record it opened from: another record of the owner at the same version is a new provisioning, and so is
    # another login of the same record at the same version (`access.same_login`)
    version, sig = found.version, found.signature
    stamp = Stamp(access=kind, owner_id=desired.owner_id, version=version, record=found.source, signature=sig)
    return Resolved(choice=choice, credential=body, stamp=stamp, label=kind, key=None)


async def _program_org(env: Any, desired: Desired, order: Order, choice: selection.Choice, family: str) -> Resolved:
    """A released subscription of a further program's family on the direct path (ADR-1882 as amended on 2026-12-23 and
    2026-12-27: held, released and opened like the first program's). When the hub's list names the ordered record
    (`subscriptions.shared` with its `kind`), its owner's one is opened after the two checks of the first program
    (`_released_opened`), a person's and an organization's alike. The list of an older hub, or one read before this
    device's announcement, names no record of the family: then the session's
    organization's record of the family's subscription kind the order names (`subscription_id`), its primary or a
    further one, opened by that ID with the organization's credential key this device holds
    (`program_records.opened`); else `unreadable` - never another record and never the owner's own. Without an
    organization or a record ID the order is `order_invalid`. For a session of an admin's private organization
    while the hub's switch `admin_private_accesses`
    is on, the record of an organization its owner is an active admin of by this device's verified logs serves as well,
    and for the hosted orchestrator that of an organization its owner is an active user member of
    (`hosted.of_desired`, ADR-1907, ADR-320; inventory AP-01), opened the same way with that organization's credential
    key and only when it is exactly the ordered record - asked only after the session's own organization, as before."""
    org = getattr(desired, "org_id", None)
    record = order.subscription_id
    if not org or record is None:
        raise Refused(orders.ORDER_INVALID)
    kind = provision.credential_kind(family, "subscription")
    context = env.context
    if context is None:
        raise Refused(orders.ABSENT)
    found = await _released_opened(env, desired, kind, str(record))
    if found is None:
        try:
            found = str(org), await _org_opened(context, str(org), kind, str(record))
        except Refused as refused:
            holder, served = await _served_opened(env, desired, str(org), kind, str(record))
            if served is None:
                raise refused from None
            found = holder, served
    owner, opened = found
    return _program_resolved(env, desired, choice, family, str(record), owner=owner, opened=opened)


async def _released_opened(
    env: Any, desired: Desired, kind: str, record: str
) -> tuple[str, tuple[str, str | None, int]] | None:
    """`(owner, (secret, account, version))` of the record `record` of `kind` the hub's list releases (`_program_org`);
    None when the list does not name it. `Refused` as for the first program (`entry`): `not_released` when the list
    releases it for none of what the session may be served for (`hosted.served_for`), `sealed_use` when its sealed use
    allows none of those it is released for."""
    rows = operator.listed_shared(getattr(env, "desired", None), kind) or []
    named = next(((owner, orgs) for found, owner, orgs in rows if found == record), None)
    if named is None:
        return None
    owner, orgs = named
    served = await hosted.of_desired(env, desired)
    released = sorted(org for org in served if operator.listed_as(org) in (orgs or frozenset()))
    if not released:
        raise Refused(orders.NOT_RELEASED)
    if await program_records.is_org(env.context, owner):
        return owner, await _org_opened(env.context, owner, kind, record, released)
    try:
        version, body = await program_records.person(env.context, owner, record)
    except cache.CredentialUnavailable as exc:
        raise Refused(orders.ABSENT if exc.reason == "missing" else orders.UNREADABLE) from None
    try:
        return owner, (*_secret(env.context, owner, kind, body, released), version)
    finally:
        body.clear()


def _secret(
    context: Any, owner: str, kind: str, body: Mapping[str, Any], orgs: Iterable[str]
) -> tuple[str, str | None]:
    """`(secret, account)` of an opened record of `owner` whose sealed use allows one of `orgs`
    (`operator.sealed_use_allows`); else `Refused`."""
    if not any(operator.sealed_use_allows(context, owner, body.get("use"), org) for org in orgs):
        raise Refused(orders.SEALED_USE)
    secret = provision.owner_secret(kind, body)
    if secret is None:
        raise Refused(orders.UNREADABLE)
    return secret, provision.owner_account(kind, body)


def _program_resolved(
    env: Any,
    desired: Desired,
    choice: selection.Choice,
    family: str,
    record: str,
    *,
    owner: str,
    opened: tuple[str, str | None, int],
) -> Resolved:
    """The provisioning of the opened record `record` of `owner` (`_program_org`)."""
    secret, account_id, version = opened
    found = access.Opened(secret, version, account_id)
    body = access.own_body(env, desired, "subscription", found, family)
    # the stamp names the record's owner and the record: a move between the session owner's own record and a released
    # one is a new provisioning, whatever their versions, and so is another record of the same owner at the same
    # version (a login moved back and another one moved in before this device renewed), and another login of the same
    # record at the same version (`access.unchanged`)
    login = access.key_digest(secret)
    stamp = Stamp(access="subscription", owner_id=owner, version=version, record=record, login=login)
    return Resolved(choice=choice, credential=body, stamp=stamp, label="subscription", key=None)


async def _org_opened(
    context: Any, org: str, kind: str, record: str, orgs: Iterable[str] | None = None
) -> tuple[str, str | None, int]:
    """`(secret, account, version)` of the organization's record `record` of `kind`, opened with its credential key
    this device holds (`_program_org`), whose sealed use allows one of `orgs` (default: the organization itself);
    `Refused` when it is not exactly that record, does not open or its use allows none."""
    try:
        async with program_records.opened(context, org, kind, record) as (header, opened):
            secret, account_id = _secret(context, org, kind, opened, (org,) if orgs is None else orgs)
            return secret, account_id, int(header.get("version", access.UNKNOWN_VERSION))
    except cache.CredentialUnavailable as exc:
        raise Refused(orders.ABSENT if exc.reason == "missing" else orders.UNREADABLE) from None


async def _served_opened(
    env: Any, desired: Desired, org: str, kind: str, record: str
) -> tuple[str, tuple[str, str | None, int] | None]:
    """The ordered record of another organization the session is served for (`_program_org`): the first of
    `hosted.of_desired` - the one check of the first program's entries (`entry`): for a session of an admin's private
    organization (ADR-1907) and for the hosted orchestrator (ADR-320), by this device's verified logs and the hub's
    switch in the desired state -, in the order of their IDs, whose record is exactly the ordered one; `(org, None)`
    without any."""
    served = await hosted.of_desired(env, desired)
    for other in sorted(served - {org, operator.own(str(desired.owner_id))}):
        try:
            return other, await _org_opened(env.context, other, kind, record)
        except Refused:
            continue
    return org, None


async def outside(env: Any, desired: Desired) -> None:
    """The check of a start or resume on an access outside the permitted provider families (DFX access, a family
    without a direct path; ADR-775 section 3 as amended on 2026-12-23, `access.logs_permitted`): `Refused` with
    `logs_read` when the session's task has read production logs (`access.logs_read`: the hub's mark, or a query of
    the task on this device) or when the hub refuses the claim of the start (`loki.claims`: a query on another device
    this device has not heard of yet); `access.ClaimUnanswered` when the hub does not answer the claim - the start or
    resume is tried again, nothing leaves the permitted families on a guess. Nothing is asked without
    `outside_claims`."""
    if await access.logs_read(env, desired):
        raise Refused(orders.LOGS_READ)
    answer = await log_claims.claim(env.context, env.desired, desired.session_id)
    if answer == log_claims.UNANSWERED:
        raise access.ClaimUnanswered
    if answer == log_claims.READ:
        raise Refused(orders.LOGS_READ)


async def _platform(env: Any, desired: Desired, choice: selection.Choice, *, start: bool) -> Resolved:
    key = env.platform_key(desired.org_id)
    if key is None:
        raise Refused(orders.ABSENT)
    if start:
        await outside(env, desired)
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
    if pool.lapses(name):
        return orders.TOKEN_EXPIRED
    return orders.RECORD_INVALID if pool.reported.get(f"shared:{record}") == "invalid" else orders.UNREADABLE


async def entry(env: Any, desired: Desired, order: Order) -> tuple[str, str, operator.Identity]:
    """`(name, token, identity)` of the ordered subscription of the organization after the runner's own check (module
    docstring); `Refused` with the reason when a check fails. The token is read where it is handed out
    (`operator.Pool.current`): one that lapsed while the refresh read other records is refused (`token_expired`) after
    the release decisions of the verified record (Review 2 of #2371 at aadebc80, finding 3)."""
    name = order.entry
    assert name is not None  # only an order with the source `shared` or `file` is asked
    if order.source == orders.FILE:
        raise Refused(orders.ABSENT)  # a token file is no access (module docstring), whatever an older hub orders
    orgs = await hosted.of_desired(env, desired)
    pool = await operator.refreshed(env.context)
    if pool is None:
        raise Refused(orders.ABSENT)
    missing = _missing(pool, str(order.subscription_id), name)
    released = [org for org in orgs if pool.lists(name, org)]
    if not released:
        raise Refused(orders.NOT_RELEASED)
    if name not in pool.shared or name not in pool.uses:
        raise Refused(missing)
    if not any(pool.seals(name, org) for org in released):
        raise Refused(orders.SEALED_USE)
    current = pool.current(name)
    if current is None:
        raise Refused(orders.TOKEN_EXPIRED)  # it lapsed since the refresh read the record
    return name, current[0], current[1]


async def _relayed(env: Any, desired: Desired) -> bool:
    """The session's VM takes the relay form (`model.relay.applies`, ADR-538 section 3a); the store is read only on a
    platform device whose hub names the relay."""
    if getattr(env, "device_kind", None) != "platform" or not relay.central(getattr(env, "desired", None)):
        return False
    async with env.transaction() as conn:
        row = await session_records.get(conn, desired.session_id)
    return await relay.applies(env, None if row is None else row.vm_id)


async def _relay(env: Any, desired: Desired, order: Order, choice: selection.Choice, *, start: bool) -> Resolved:
    """The ordered access in the relay form: nothing is opened and no secret is built - the check of the order (the
    sealed use, the record, the token) is the central executor's, which reports `access_refused` itself. The
    provisioning carries the policy of the access (`relay.placeholder`); the start or renewal puts the hub's grant in
    (`relay.ready`). A start on an access outside the permitted provider families (`access.logs_permitted`: DFX
    access, and every access of a family outside `provision.LOG_PROVIDERS`, such as the relayed third program's) still
    makes the check of production logs, and a start on DFX access the check of the budget, which need no credential
    (ADR-775 section 3 as amended on 2026-12-23)."""
    kind = str(order.kind)
    policy: dict[str, Any] = {"models_allowed": models_allowed(env, desired, kind)}
    if start and not access.logs_permitted(kind, provision.family_of(getattr(desired, "agent_program", None))):
        # outside the permitted provider families: DFX access, and every access of a family without a direct path
        # (the kind names are the same on every family) - the check of production logs, ADR-775 section 3
        await outside(env, desired)
    if kind == "platform":
        found, budget = await access.platform_body(env, desired.org_id, None)
        if start and provision.budget_exhausted(budget):
            raise AccessRefused(access.BUDGET)
        policy.update(found)
    stamp = Stamp(access=kind, owner_id=desired.owner_id, grant="")
    key = access.dfx_key(env) if kind == "platform" else None
    # the pool's label for a subscription of the first program's pool; a further family keeps its kind (`label_of`)
    label = label_of(desired, order)
    return Resolved(choice=choice, credential=relay.placeholder(kind, policy), stamp=stamp, label=label, key=key)


def models_allowed(env: Any, desired: Desired, kind: str) -> list[dict[str, Any]]:
    """`models_allowed` of a provisioning: the hub's allow-list of the pinned family for a session of a further agent
    program (`Desired.program`, rule E-76), else the catalog's of the access kind."""
    program = getattr(desired, "program", None)  # a caller's desired entry of an older form names none
    if program is not None:
        return list(program.models())
    return provision.models_of(env.catalog, kind)


async def provide(env: Any, desired: Desired, order: Order, *, start: bool = True) -> Resolved:
    """The provisioning of the ordered access after the runner's own check (module docstring). `start` false: a
    renewal of a running session, whose gateway refuses requests over the budget itself. A session of a further agent
    program takes the relay form where its VM takes it, else the direct path of its family like the first program
    (owner decision of 2026-12-14, `_program_own`); a program without a direct path (`provision.family_of`: none) is
    refused there (`order_invalid`)."""
    if order.kind is None or (order.label == orders.OPERATOR and env.context is None):
        raise Refused(orders.ORDER_INVALID)
    choice = _served(env, desired, order)
    if await _relayed(env, desired):
        return await _relay(env, desired, order, choice, start=start)
    if provision.family_of(getattr(desired, "agent_program", None)) != provision.CLAUDE:
        return await _program_own(env, desired, order, choice, start=start)
    if desired.program is not None:
        # the hub's decision of a further program for a session that names the first one: nothing of either fits
        raise Refused(orders.ORDER_INVALID)
    if order.kind == "platform":
        return await _platform(env, desired, choice, start=start)
    if order.source == orders.OWN:
        return await _own(env, desired, order, choice)
    name, token, identity = await entry(env, desired, order)
    return await access.on_entry(env, desired, _base(env, desired), name, (token, identity))


async def report(env: Any, session_id: str, order: Order, reason: str) -> None:
    """Tell the hub that the runner's check refused the order (`access_refused`, once per order). Reported means
    stored: when the transaction of the item does not commit, the order is not marked as reported
    (`orders.unreported`) and the next check of it reports it again."""
    _line(env, f"order_refused session_id={session_id} seq={order.seq} reason={reason}")
    stored = False
    try:
        async with env.transaction() as conn:
            stored = await orders.refused(env, conn, session_id, order.seq, reason)
    except BaseException:
        if stored:
            orders.unreported(env.context, session_id, order.seq)
        raise


def current(env: Any, desired: Desired) -> Order | None:
    """The newest order of the session: its entry of the last desired state, else the one its start was given. None
    towards a hub that sends no orders (`orders.obeys`), whatever an entry carries (module docstring, ADR-818 section
    7)."""
    if not orders.obeys(env.desired):
        return None
    return orders.listed(env.desired).get(desired.session_id) or desired.access


class Pending(Exception):
    """The runner's check refused the session's order and the hub's next one has not come yet: nothing was
    provisioned, and the caller tries again later (`attempt`)."""


def _refusals(env: Any) -> dict[str, orders.Refusal]:
    """The refused orders of the starts and resumes of this daemon (`orders.Memory.refusals`); without a daemon
    context nothing is remembered."""
    return {} if env.context is None else orders.memory(env.context).refusals


async def attempt(env: Any, desired: Desired) -> Resolved:
    """One try to give a start or resume the access its order names (module docstring). **It never waits**: it runs
    inside reconcile steps as well (a resume: of the step `model_fallback`, of `billing`, of the delivery of a
    prompt), and no new device state - the only thing that brings the hub's next order - can arrive while a step of
    the engine waits. So a refused order is reported, remembered (`orders.Memory.refusals`: the refused `seq`, the
    refused orders so far and the time) and answered with `Pending`; the caller tries again - a start in its own task
    (`resolve`; also a start the start guard sets up again, `sessions.start.Starter.restart`, which runs in a
    background task), a resume with its next run (`prompts.resume`: `retry`) -, and that try takes the hub's newer
    order.
    While the order is still the refused one it is `Pending` again until `NEXT_S` passed since the refusal.
    `AccessRefused` with the session failure reason when the session gets no access: without an order, with an order
    without an access, after `TRIES` refused orders - at once, the last refusal is not waited on - and without a new
    order within `NEXT_S`."""
    sid = desired.session_id
    order = current(env, desired)
    if order is None:
        raise AccessRefused(orders.MISSING)
    if order.kind is None:
        raise AccessRefused(order.reason if order.reason in REASONS else access.UNAVAILABLE)
    if desired.bound_family is not None and access.foreign(env.catalog, desired.bound_family, desired.bound_model_id):
        # bound to a model of the other provider family (served across families before the binding, ADR-791
        # section 5): no access of its family can run it - the session ends visibly instead of being tried
        raise AccessRefused(access.NOT_ALLOWED)
    kept = _refusals(env)
    waited = kept.get(sid)
    if waited is not None and order.seq <= waited.seq:
        # the refused order still: the hub's next one has not come
        if env.clock() - waited.at < NEXT_S:
            raise Pending
        del kept[sid]
        raise AccessRefused(access.UNAVAILABLE)
    try:
        found = await provide(env, desired, order)
    except Refused as refused:
        await report(env, sid, order, refused.reason)
        tries = 1 if waited is None else waited.tries + 1
        if env.context is None or tries >= TRIES:
            # the last try, or nothing can be remembered: no next order is waited for
            kept.pop(sid, None)
            raise AccessRefused(access.UNAVAILABLE) from None
        kept[sid] = orders.Refusal(order.seq, tries, env.clock())
        raise Pending from None
    kept.pop(sid, None)
    return await _resolved(env, desired, order, found)


async def resolve(env: Any, desired: Desired) -> Resolved:
    """The model access of a start by the session's order (module docstring): `attempt`, tried again every `POLL_S`
    while the hub's next order is awaited. Only for a caller that may wait - a start runs in the session's own task
    (`sessions.service.SessionService.schedule_start`; one the start guard sets up again in a background task,
    `SessionService.schedule`), outside the reconcile engine and its locks; a caller inside a reconcile step - a
    resume - calls `attempt` and comes back with its next run. `AccessRefused` with the session failure
    reason when the session gets no access."""
    while True:
        try:
            return await attempt(env, desired)
        except Pending:
            await sleep(POLL_S)


async def _resolved(env: Any, desired: Desired, order: Order, found: Resolved) -> Resolved:
    """Keep what was resolved (`access.Provisions.proposed`, the label and the access key of the session) and the order
    it was resolved under; a main session whose order waits gets its pause (`_waits`). The stamp is proposed only: the
    start or resume publishes it as installed once its guest confirmed the delivery
    (`sessions.start.Starter._provision`) and drops it on every other outcome, and the stamp of a former guest session
    no longer says what this one holds - until then the holder the session's row keeps decides (`access.held`). A
    provisioning is a new one: a withdrawal of the session's former access (`model.gateways`) no longer applies to
    it."""
    if order.until is not None and desired.depth == 0:
        found = replace(found, wait=Wait(until=order.until, choice=order.choice))
    context = env.context
    _line(env, f"order_provisioned session_id={desired.session_id} seq={order.seq} access={found.label}")
    if context is None:
        return found
    kept = access.provisions(context)
    kept.stamps.pop(desired.session_id, None)
    kept.proposed[desired.session_id] = found.stamp
    kept.withdrawn.discard(desired.session_id)
    kept.resting.discard(desired.session_id)
    # the store part of a former withdrawal (`gateways.finish_withdrawal`) is never carried out on this new guest
    kept.transitions.pop(desired.session_id, None)
    if found.stamp.grant is None:
        # through the relay the central executor reports what the provider answered (ADR-538 section 3a step 7)
        orders.memory(context).held[desired.session_id] = order.seq
    else:
        orders.memory(context).held.pop(desired.session_id, None)
    if found.stamp.operator is None:
        await operator.unbind(context, desired.session_id)
    # the program the session runs: the hub's pin, the first program for a task that is not pinned
    program = getattr(desired, "agent_program", None) or provision.FIRST_PROGRAM
    await access.remember(
        env, desired.session_id, found.label, found.key, (desired.bound_family, desired.bound_model_id), program=program
    )
    if found.stamp.grant is not None:
        await served.note_order(env, desired.session_id, desired.owner_id, order, program=program)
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


def label_of(desired: Desired, order: Order) -> str:
    """The access label a provisioning of the order keeps (`runner.session.model_label`): the order's (`operator` for a
    subscription of the first program's pool), but the access kind for a session of a further program's family - its
    organization's subscription (`shared`, ADR-1882 as amended) is no entry of the pool, and a renewal under the same
    order keeps the label its start stored (`_program_own`)."""
    if provision.family_of(getattr(desired, "agent_program", None)) != provision.CLAUDE:
        return str(order.kind)
    return str(order.label)


def key_of(env: Any, desired: Desired, order: Order) -> str | None:
    """The access key (`model.limits`) of the access an order names, None for one that cannot run out."""
    if provision.family_of(getattr(desired, "agent_program", None)) != provision.CLAUDE:
        # a further program's own record or its organization's subscription: no limit of the first program measures
        # it (`_program_own`); the hub keeps the limits of either
        return None
    if order.entry is not None:
        return limits.operator_key(order.entry)
    if order.kind == "subscription":
        return limits.own_key(desired.owner_id)
    return access.dfx_key(env) if order.kind == "platform" else None


@dataclass(frozen=True)
class Unserved:
    """`outcome` of an order that names an access the runner's own check refuses before anything is opened: the
    catalog of the ordered access does not serve the session's model (`reason`: the reason of `access_refused`). It
    is no order without an access: the order names one, so the session leaves the access it runs on and its resume
    reports the refusal and takes the hub's next order (`attempt`)."""

    reason: str


def outcome(env: Any, desired: Desired) -> Resolved | Wait | Unserved | None:
    """What a start or resume of the session would get now by its order (module docstring): a wait while the order
    waits, else its access (the label and the access key only: nothing is opened) - or `Unserved` when the catalog
    of that access does not serve the session's model, so the caller can tell an order the check refuses from an
    order that names nothing -, None without an order or an access."""
    order = current(env, desired)
    if order is None:
        return None
    if order.until is not None:
        return Wait(until=order.until, choice=order.choice)
    if order.kind is None:
        return None
    try:
        choice = _served(env, desired, order)
    except Refused as refused:
        return Unserved(refused.reason)
    stamp = Stamp(access=order.kind, owner_id=desired.owner_id)
    label = label_of(desired, order)
    return Resolved(choice=choice, credential={}, stamp=stamp, label=label, key=key_of(env, desired, order))


def away(env: Any, model_access: str | None, desired: Desired) -> bool:
    """The order of a running session on the access kind `model_access` names something its gateway cannot take in
    place (module docstring): a wait, no access, or another access kind."""
    order = current(env, desired)
    return order is not None and (order.until is not None or order.kind != model_access)

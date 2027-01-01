"""The credentials of running sessions' gateways kept current (05-runner.md sections 2.6, 10.1, 10.2; 03-api.md sections
6.1 `platform_budget` and 7.1 `PUT /v1/sessions/{id}/credential`; ADR-010, ADR-026).

A session's gateway holds the credential it was provisioned with at the start (`model.ordered`). Afterwards:

- **Renewal** (`refresh_all`, reconcile step `model` after the credential step): for every session whose guest holds
  a credential (`RENEWED` states; not while its start or stop runs, not while it resumes - the resume provisions
  itself) the provisioning it should have now is compared with the last one (`access.Stamp`): the owner's record
  version for `subscription`/`api_key` (the record is decrypted only when the version changed), the platform key and
  the organization's daily budget (`platform_budget` of the desired state: limit and spent amount of today, so the
  gateways of several VMs of one organization learn what the others spent; plus the cost of this device's `usage`
  items the hub has not counted yet and the journal position of the session's VM, `model.uncounted`, KOR-10) for
  `platform`. A difference is provisioned again (`PUT .../credential` replaces the credential and restarts the
  gateway's observed cost). A guest that cannot be reached, a platform key file that cannot be read right now or a
  record that does not open on this device yet (its `CK` epoch has not arrived) keep the current provisioning; the
  next run tries again.
- **Withdrawal** (`withdraw`, 05 section 2.6: deleted credentials only): when the owner's record was deleted (purged
  from the cache - the listener registered with `credentials.cache.subscribe` acts at once, the renewal finds a purge
  it missed or one that hit a session whose start was running) the gateway gets a provisioning without secret and
  without allowed models (`provision.withdrawn_credential`: every further request is refused), the session fails
  with `model_access_unavailable` (with its `session.status` event) and its guest session is stopped. **A removed
  credential is never kept** - this is a security property of the device and no choice: the person removed the
  record, so its token leaves the gateway at once, before any order of the hub arrives. **What the session runs on
  next is the hub's decision** (ADR-081 section 4 point 9, ADR-818 section 6): this device picks no replacement. A
  running main session (`working`, `idle`) is paused instead of failed when its access order says what comes next
  (`_paused`, `ordered.outcome`): an order that names an access gives a `switch` pause (`model.pauses`), its prompts
  are held, and the reconcile step `model_fallback` suspends it and resumes it on the ordered access after the
  runner's own check - while the order still names the removed record that check refuses it (`access_refused`), the
  pause stays open and a later run resumes the session on the hub's next order (`model.ordered.attempt`: never
  waited for inside the step); an order that waits gives a `wait` pause with
  the hub's `until`. Without an order, with an order without an access, for a subagent and for a session that is
  still starting it fails. A subagent whose refused turn the platform still continues is the exception (ADR-4686,
  `_rests`): it does nothing that needs an access until that continuation, so its gateway is emptied all the same,
  but it is neither ended nor continued (`Provisions.resting`, `model.retry`) until the hub's next order names an
  access, which the renewal delivers in place (`refresh`); an order that names neither an access nor a wait ends it.
- **Served across families** (ADR-791 section 5): before a renewal, and for a `suspended` session at every run, a
  session whose gateway refused a model of another provider family (`model.usage`), or whose binding names another
  family than its access or a model of the other family (a session served across families before the binding
  existed), fails with `model_not_allowed` (with its `session.status` event) and its guest session is stopped, so it
  never stays idle swallowing prompts; a new prompt starts a new session of the task.
- Renewal and withdrawal of one session run under one lock (`Provisions.lock`, `session_lock`) and a withdrawn
  session is never renewed again, so a renewal that decrypted the old record before the purge cannot put it back
  afterwards (until a resume provisioned its order anew, `model.ordered.attempt`, or, for a resting subagent, a
  renewal that began after the withdrawal). A purge decides each session under
  its lock on the provisioning installed then, and a purge listener inside one session's renewal takes no other
  session's lock (`on_purge`, `Provisions.later`).
- **Lost credential** (`credential_missing`, AUD-01 A-04): the gateway's credential lives in the memory of the guest's
  API process, so a restart of `agent-guest-api` loses it and the gateway answers `503` with the journal record
  `guest.error credential_missing`. The journal handler (`sessions/journal.py`) calls `credential_missing`: the
  session's stamp is dropped and the credential provisioned again at once (`reprovision`, a task of its own, under the
  session's lock); a deleted credential withdraws the session (`model_access_unavailable`). A credential that cannot be
  used right now, or a guest that does not take it, is tried again by the next renewal, which sees no stamp. Such a
  record proves nothing about what the guest holds now (it is reported more than once, and an old one may be handled
  after a later delivery), so the holder the session's row keeps stays: a failed delivery of that holder withdraws
  nothing, one of another holder withdraws (`_undelivered`). Every delivery - a start's, a resume's, a renewal's, a
  reprovisioning's - writes ahead (`access.before_delivery`): a change of the holder keeps the new holder when the
  guest held nothing and none known (NULL) otherwise, and drops the stamp until the guest confirms it, so a lost
  answer, a stop of the daemon or a store failure in between never leaves the former holder named; only a refusal the
  guest made before it took anything (`guestlink.errors.credential_not_taken`) puts the former value back.
  Records within `COOLDOWN_S` of a provisioning are stale and ignored.
- **The hub's order** (KONZEPT E-73, ADR-818 section 6): a running session's gateway follows its access order
  (`ordered_target`). A new order of the same kind is provisioned in place - another subscription of the
  organization, or the owner's own record after one - and the model stays; an order of another kind keeps the gateway
  as it is until the step `model_fallback` has suspended the session, whose resume provisions the order; an order
  without an access, and an ordered access the runner's own check refuses (reported as `access_refused`), are
  withdrawn at once - the gateway never keeps the token of a subscription the order no longer names - and the session
  is paused (a `switch` pause, or a `wait` pause with the hub's `until`) or, when its order names nothing, fails.
  A **subagent** is never paused or suspended for its access (`model.fallback`): one whose order waits without an
  access keeps its gateway - its continuation is aligned with the hub's `until` -; one whose order names another
  kind of the same upstream (own subscription, own API key, a subscription of the organization) gets the ordered
  access in place, with its model; and only an order its gateway cannot take in place - which the hub does not
  make for a running subagent - takes its access away at once, because its gateway must not keep the former token.
  **This device moves no session to another entry by itself**: it knows no other entry to take.
- **Bound entry** (`bound_target`; `model.operator`, ADR-090 section 3): a session bound to an entry of the
  organization's pool is renewed from that entry, not from its owner's own record: its stamp carries the entry's name
  and identity, so a renewed short-lived token is provisioned again at the next renewal (the task
  `operator_subscriptions` runs it every few seconds for bound sessions). The order of a session names its entry, so
  this is `ordered_target`; `bound_target` is what is left for a bound session **without an order** - a hub that
  sends none (`subscriptions.api` below 6, ADR-818 section 7: sessions that already run keep what they hold) or a
  session the device state does not list: the same entry again when this device still reads a token from it, else
  the gateway keeps what it holds - also a further subscription whose record this device cannot open right now,
  while the hub's list still names it for the session. The record of a further subscription a live session is bound
  to is opened and verified whether an order names it or not (`operator.refresh_shared`): the session runs on its
  token, and only the opened record says whether its sealed use still allows the session's organization. The
  owner's record does not matter for a bound session (a purge of it does not withdraw it).
- **Ended release** (ADR-788 section 4): the gateway never keeps the token of a subscription the hub's list no longer
  shows for the session's organization. For a session whose order names an access the runner's own check of the
  ordered entry finds it (`ordered.entry`: `not_released`, `sealed_use`) and the access is withdrawn as above. For a
  bound session without an order `bound_target` applies the same test (`operator.Pool.ended`: the hub's list - the
  one rule of the page "Subscriptions" and of the placement - no longer names the organization for this device, also
  when the device lost the owner's key eligibility, or the sealed use of the opened record no longer allows it):
  `ENDED`, not `KEEP` - the access is withdrawn at once, every further request is refused, and the session fails (it
  has no order that says what comes next). A subagent whose order waits without an access gets that test as well,
  before its gateway keeps what it holds (`_without_access`): its order names no entry a check could refuse. A pool
  that has read no list yet, an entry that is still released but cannot be opened right now and an
  entry listed without `orgs` (a hub before ADR-788) keep what they hold; an entry a list with an unreadable row does
  not name (`Pool.unsettled`) is neither ended nor revoked. A token file is released for nobody, whatever the list
  says and also without one (`_holds_token_file`, ADR-538). When the organization may no longer use the operator's
  subscriptions at all, the access is withdrawn.
- **Refused access** (HOT-26): every provisioning of a running session (renewal, reprovisioning) is noted for
  `model.revocation`, so a session whose access the provider refused (`401`) is continued once it holds a valid one.
- **Hand-over of a renewal** (`hand_over`, HOT-26, ADR-092 section 5): a renewal on this device puts the new token of
  a shared subscription into the pool and provisions the sessions bound to it at once, before the hub has the new
  record version.
- **Budget refusal of new work** (`platform_budget_spent`): the organization's daily platform budget is spent; used by
  the pre-check of `subagent.request` (operation code `budget_exceeded`); new platform sessions are refused by
  `model.ordered` (session reason `budget_exceeded`).

Secrets exist only in the request body for one call; stamps keep the record version and a SHA-256 digest of the
platform key or of a released login's token, never a secret.
"""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused, credential_not_taken
from agent_runner.model import access, hosted, operator, ordered, orders, pauses, provision, relay, revocation, served
from agent_runner.model.access import Stamp, provisions
from agent_runner.orgs.db import session as store_session
from agent_runner.prompts import queue
from agent_runner.prompts.resume import child_model, desired_of
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.events import fail
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.service import ATTRIBUTE as SERVICE_ATTRIBUTE
from agent_runner.sessions.service import SessionService
from agent_runner.sessions.stop import stop_guest
from agent_runner.vm import records as vm_records

LIVE = frozenset({"sandbox_ready", "agent_starting", "prompt_delivering", "working", "idle", "resuming"})
# a resume provisions the session itself (with a possibly different kind): it is withdrawn, never renewed
RENEWED = LIVE - {"resuming"}
CHECKED = RENEWED | {"suspended"}
"""States whose binding the renewal checks (ADR-791 section 5): the renewed ones, and a paused session that would only
show its wrong binding at its next resume."""
MOVABLE = frozenset({"working", "idle"})
"""States in which a session whose access was withdrawn is paused instead of failed (`model.fallback` pauses only
these)."""
KEEP = "keep"
ENDED = "release_ended"
"""`target` of a session without an order whose shared subscription is no longer released for its organization
(ADR-788 section 4); also the cause of its withdrawal."""
ORDERED = "order_withdrawn"
"""`target` of a session whose access order names no access (ADR-818 section 6); also the cause of its withdrawal."""
REFUSED = "order_refused"
"""`target` of a session whose ordered access the runner's own check refused; also the cause of its withdrawal."""
IN_PLACE = provision.ACCESS_KINDS
"""The access kinds one gateway route serves (`subscription`: the owner's own or one of the organization, and
`api_key`; `access.upstream_of`, for the second program its family's): an order from one to the other is provisioned
into a running gateway in place. DFX access goes through another upstream, with other model names: a session reaches
it only by a resume."""
MOVED = "order_other_kind"
"""`target` of a subagent whose access order names a kind its gateway cannot take in place (`IN_PLACE`): nothing
suspends and resumes a subagent, so its gateway would keep the former token; also the cause of its withdrawal. The
hub does not order this for a running subagent (ADR-818 section 6: it orders a wait instead)."""
HOLDER_UNKNOWN = "holder_unknown"
"""The cause of a withdrawal while the holder the guest may hold is not known and cannot be established as still
authorized: a reprovisioning that cannot deliver now (`KEEP`, `reprovision`: the gateway lost its credential, and no
later delivery may guess what it held - the session is paused for its order, a resume provisions under the start
protocol, or fails `model_access_unavailable`). Never the `target` of a renewal: a session of the organization's
pool whose holder is not known keeps what it holds unless an order or a verified end of a release says otherwise
(`_unknown_bound`, `_waiting`, `_subscription_target`; owner decision on #2371: no session is stopped by the
upgrade)."""
WITHDRAWALS = frozenset({ENDED, ORDERED, REFUSED, MOVED, HOLDER_UNKNOWN})
"""The targets that take the access away at once without a deleted record."""
DELETED = "credential_deleted"
"""The cause of a withdrawal whose record was deleted."""
LOST = "credential_missing"
"""The cause of a withdrawal whose record was found deleted while the gateway asked for its credential again
(`reprovision`)."""
RESTS = frozenset({DELETED, LOST, ENDED, REFUSED})
"""The causes of a withdrawal the hub answers with another order: a subagent whose refused turn is still continued
waits for it (`_rests`). An order that names nothing (`ORDERED`) or what the gateway cannot take (`MOVED`) is that
answer already, and a holder that is not known is never kept."""
PROGRAM_SQL = "SELECT agent_program FROM runner.session WHERE id = %s"


async def family_of_session(env: SessionEnv, session: LocalSession) -> str:
    """The provider family of the session's own records: the program this device provisioned it for
    (`runner.session.agent_program`, `access.remember`), also for a session the hub no longer lists; else the program
    of the hub's entry (`desired_of`), the first program's family for none. A relay-only program has no family of its
    own records (`provision.family_of`: None) and takes the first program's here: its guest refuses that body, so it
    fails closed - its access was never provisioned on this device."""
    program = await stored_program(env, session)
    if program is None:
        program = desired_of(env, session).agent_program
    return provision.family_of(program) or provision.CLAUDE


async def stored_program(env: SessionEnv, session: LocalSession) -> str | None:
    """The program this device provisioned the session for (`runner.session.agent_program`), None before that."""
    async with store_session(env.db) as conn:
        row = await (await conn.execute(PROGRAM_SQL, (session.id,))).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def _line(env: SessionEnv, text: str) -> None:
    env.log(f"runner.model {text}")


Read = tuple[Any, orders.Order | None]
"""A session as its start needs it (`desired_of`) and its access order, read once for one renewal (`read_order`)."""


def read_order(env: SessionEnv, session: LocalSession) -> Read:
    """The session's entry and its current access order, read **once** per renewal: the target, the row that
    follows it (`taken`) and the `seq` kept for the observations (`note_order`) all speak of this order - also when
    a new device state with another order arrives while the credential is put to the guest. That order is carried
    out by the next renewal."""
    wanted = desired_of(env, session)
    return wanted, ordered.current(env, wanted)


async def target(
    env: SessionEnv, session: LocalSession, read: Read
) -> tuple[Stamp, dict[str, Any] | None] | str | None:
    """The stamp the session's provisioning should have now and the body when it must be built; None when the access
    is gone (the owner's record was deleted); `KEEP` when it cannot be used right now (platform key file unreadable,
    record that does not open on this device yet, fetch failure): the gateway keeps its credential and the next run
    tries again (05 section 2.6 withdraws deleted credentials only). For an owner credential whose version did not
    change the body is not built (no decryption). `read`: the session's entry and order of this renewal
    (`read_order`)."""
    kind = session.model_access
    wanted, order = read
    if relay.central(env.desired) and await relay.applies(env, session.vm_id):
        return await relay_target(env, session, order, wanted)
    if order is not None:
        found = await ordered_target(env, session, wanted, order)
        if found is not None:
            return found
    if kind == "platform":
        return await _platform_target(env, session)
    held = await holding(env, session)
    if order is None:
        renewed = _held_session(env, session, held)
        if renewed is None:
            return KEEP
        session, kind = renewed, renewed.model_access
    # what the gateway holds decides, not the stored kind alone: a subagent's switch in place onto an entry of the pool
    # whose delivery the guest took before the daemon stopped keeps `entry:<name>` while `model_access` still names the
    # former kind (`taken` had not run yet), and an unknown holder may hold such an entry (Review 2 of #2371, finding 1)
    if kind == "subscription" or await _pool_evidence(env, session, held):
        return await _subscription_target(env, session, wanted)
    return await owner_target(env, session, wanted)


async def _platform_target(env: SessionEnv, session: LocalSession) -> tuple[Stamp, dict[str, Any] | None] | str:
    """`target` of a session on DFX access without an order that names another one: the key and the budget, or `KEEP`
    while the platform key file cannot be read."""
    key = env.platform_key(session.org_id)
    if key is None:
        _line(env, f"platform_key_unusable session_id={session.id}")
        return KEEP
    body, budget = await access.platform_body(env, session.org_id, key, session.vm_id)
    stamp = Stamp(
        access="platform",
        owner_id=session.owner_id or "",
        key_digest=access.key_digest(key),
        budget=access.budget_stamp(budget),
    )
    return stamp, body


async def _subscription_target(
    env: SessionEnv, session: LocalSession, wanted: Any
) -> tuple[Stamp, dict[str, Any] | None] | str | None:
    """`target` of a session on a subscription, or holding an entry of the pool (`_pool_evidence`), without an order
    that names another access."""
    # without an order the gateway keeps what it holds (ADR-818 section 7): the entry of the pool it holds - the
    # confirmed stamp's, else the holder the session's row keeps -, never one a binding names that an order made
    # before its delivery (`_ordered_entry`, `access.on_entry`): a binding proves no completed change
    held = await holding(env, session)
    installed = held.entry
    if await _holds_token_file(env, session, held):
        _line(env, f"shared_release_ended session_id={session.id} file=token_file")
        return ENDED
    evidence = await _pool_evidence(env, session, held)
    # a restarted daemon has no pool yet: an entry the session holds or may hold makes it (`operator.ensure`)
    pool = operator.ensure(env.context, held=evidence)
    if evidence and pool is None:
        # the gateway holds or may hold an entry of the pool, and no pool can be made: the desired state carries no
        # list of shared subscriptions (absent, not empty) or the device has no identity. The evidence to decide on is
        # missing and no order names another access, so it keeps what it holds (ADR-818 section 7) - neither the
        # owner's record in its place nor a withdrawal (Review 2 of #2371 at 2fa4fcf3, finding 2)
        _line(env, f"pool_unknown_kept session_id={session.id}")
        return KEEP
    if installed == access.UNKNOWN_HOLDER and evidence and pool is not None:
        return await _unknown_holder(env, session)
    if installed not in (None, access.UNKNOWN_HOLDER) and pool is not None:
        return await bound_target(env, session, str(installed))
    return await owner_target(env, session, wanted)


async def _pool_evidence(env: SessionEnv, session: LocalSession, held: Holding) -> bool:
    """The gateway of `session` holds, or may hold, an entry of the organization's pool by the persisted state: the
    entry it holds (`Holding.entry`), or for an unknown holder a binding the store keeps (`operator.stored_binding`) or
    the session's origin on the pool (`operator.used_pool`: an order that moved it off the pool unbound it and cleared
    its holder before a delivery that never completed). Then a daemon restarted without a pool makes
    one for the complete list of the desired state, also an empty one (`operator.ensure`), and the list is
    evaluated against that entry - an ended release withdraws it, an unknown holder keeps what it holds -, never skipped
    (Review 2 of #2371); where no pool can be made the gateway keeps what it holds (`_subscription_target`, `_waiting`).
    False for a session that never held such an entry."""
    installed = held.entry
    if env.context is None or installed is None:
        return False
    if installed != access.UNKNOWN_HOLDER:
        return True
    if await operator.stored_binding(env.context, session.id) is not None:
        return True
    return await operator.used_pool(env.context, session.id)


async def _holds_token_file(env: SessionEnv, session: LocalSession, held: Holding) -> bool:
    """The entry the gateway of `session` holds - for an unknown holder the one the store binds it to
    (`operator.stored_binding`) - is a token file. One is released for nobody (`operator.Pool.ended`, ADR-538), whatever
    the hub lists, so its end is known without a pool: a restarted daemon whose desired state carries no list of shared
    subscriptions makes none, and the session would keep the token."""
    name = held.entry
    if env.context is not None and name == access.UNKNOWN_HOLDER:
        name = await operator.stored_binding(env.context, session.id)
    return name not in (None, access.UNKNOWN_HOLDER) and not str(name).startswith(orders.SHARED_PREFIX)


async def _unknown_holder(env: SessionEnv, session: LocalSession) -> str:
    """`_subscription_target` of a session that may hold an entry of the pool but whose holder is not known: the test
    of the entry it is bound to (`_unknown_bound`), else the end of every release (`_origin_ended`)."""
    name = await operator.bound(env.context, session.id)
    if name is not None:
        return await _unknown_bound(env, session, name)
    # unbound before a delivery that never completed, or running since before the holder was kept: no entry is known to
    # test, and only an order or a verified end of a release takes the access away (owner decision on #2371) - here the
    # end of every release for the session's organizations, else the gateway keeps what it holds
    if await _origin_ended(env, session):
        _line(env, f"shared_release_ended session_id={session.id}")
        return ENDED
    _line(env, f"pool_holder_unknown_kept session_id={session.id}")
    return KEEP


async def _unknown_bound(env: SessionEnv, session: LocalSession, name: str) -> str:
    """`target` of a session bound to the entry `name` whose holder is not known: an ended release (`ENDED`) of the
    bound entry - a verified end - withdraws for that cause; otherwise the gateway keeps what it holds (`KEEP`,
    `bound_holder_unknown_kept`). Only an order of the hub or a verified end of a release takes the access away, so no
    session that runs at the upgrade - whose holder the runner did not keep yet - is stopped by it (owner decision on
    #2371, after Review 2 of #2349, finding 3, and of #2371 at aadebc80, finding 1). Nothing is delivered on a guess
    either: the binding proves no completed change; an order of the hub provisions it anew."""
    found = await bound_target(env, session, name)
    if found == ENDED:
        return ENDED
    _line(env, f"bound_holder_unknown_kept session_id={session.id}")
    return KEEP


@dataclass(frozen=True)
class Holding:
    """What the gateway of a session holds now (`holding`): the one answer every renewal, target, purge and comparison
    of this module takes it from (Review 2 of #2371 at 2fa4fcf3, findings 1 and 2). `holder` in the form of
    `access.holder_of` (`entry:<name>`, `owner:<owner>[:<record>]`, `relay`, `access.HELD_NONE`), None when it is not
    known; `kind` the access kind of what it holds, None when it is not known; `stamp` the provisioning the guest
    confirmed in this daemon, None without one."""

    holder: str | None
    kind: str | None
    stamp: Stamp | None = None

    @property
    def entry(self) -> str | None:
        """The entry of the organization's pool it holds; `access.UNKNOWN_HOLDER` for an unknown holder; None for every
        other holder. Never the binding (`operator.bound`), which an order writes before its delivery."""
        if self.holder is None:
            return access.UNKNOWN_HOLDER
        return self.holder.removeprefix(ENTRY) if self.holder.startswith(ENTRY) else None

    def owner(self, session: LocalSession) -> str | None:
        """The owner whose record it holds (`access.owner_held`): that owner, the session's owner for the relay form,
        nobody (None) for an entry of the pool or `HELD_NONE`, `access.UNKNOWN_HOLDER` for an unknown holder."""
        return access.owner_held(self.holder, session.owner_id or "")


async def holding(env: SessionEnv, session: LocalSession) -> Holding:
    """What the gateway of `session` holds (`Holding`): the provisioning the guest confirmed in this daemon (only a
    confirmed delivery installs a stamp, `access.Provisions.stamps`), its holder and access kind; without a stamp -
    after a restart of the daemon, or while a delivery that changed the holder is not confirmed - the holder the
    session's row keeps (`access.held`) with its kind (`access.held_access`, `subscription` for an entry of the pool),
    each None when it is not known. Without a daemon context the session's owner on its stored kind, the rule before."""
    if env.context is None:
        return Holding("owner:" + (session.owner_id or ""), session.model_access)
    stamp = provisions(env.context).stamps.get(session.id)
    if stamp is not None:
        return Holding(access.holder_of(stamp), stamp.access, stamp)
    kept = await access.held(env, session.id)
    if kept is None:
        return Holding(None, None)
    kind = "subscription" if kept.startswith(ENTRY) else await access.held_access(env, session.id)
    return Holding(kept, kind)


def _held_session(env: SessionEnv, session: LocalSession, held: Holding) -> LocalSession | None:
    """`target` of a session without an order renews what its gateway holds (ADR-818 section 7), by the access kind
    it holds (`Holding.kind`), not by `model_access`: a subagent's switch in place whose delivery the guest took before
    the daemon stopped leaves `model_access` at the former kind (`taken` had not run yet), and renewing by it would
    open the other kind's record - withdrawing a valid credential or putting another one in its place without an order
    (Review 2 of #2371 at 24fb8e53, finding 1). The session as the renewal sees it; None (`KEEP`) for a known holder
    whose kind is not known - never guessed - and for one on DFX access, which only a resume puts in place. An unknown
    holder is renewed by the stored kind, whose own rules decide (`_pool_evidence`, `owner_target`)."""
    held_kind = session.model_access if held.holder is None else held.kind
    if held_kind is None or held_kind == "platform":
        _line(env, f"held_kind_kept session_id={session.id} kind={held_kind}")
        return None
    return session if held_kind == session.model_access else replace(session, model_access=held_kind)


ENTRY = "entry:"
"""The prefix of a holder of the organization's pool (`access.holder_of`)."""


Target = tuple[Stamp, dict[str, Any] | None] | str


def _kind_step(env: SessionEnv, session: LocalSession, order: orders.Order) -> str | None:
    """The step of `ordered_target` for an order of another kind than the session runs on: `KEEP` for a main session
    (the step `model_fallback` carries it out), `MOVED` for a subagent whose gateway cannot take it in place; None:
    the order is carried out in place."""
    if order.kind == session.model_access:
        return None
    if session.depth == 0:
        return KEEP
    if not {order.kind, session.model_access} <= IN_PLACE:
        _line(env, f"order_of_another_kind session_id={session.id} seq={order.seq} kind={order.kind}")
        return MOVED
    return None


async def relay_target(
    env: SessionEnv, session: LocalSession, order: orders.Order | None, wanted: Any = None
) -> Target:
    """`target` of a session whose gateway reaches the central model relay (ADR-538 section 3a, `model.relay`): no
    record is opened and no secret built on this device. The order is carried out by the steps of `ordered_target`
    (`_without_access`, `_kind_step`) - an order without an access is withdrawn (`ORDERED`; a subagent whose order
    waits keeps its gateway), an order of another kind is carried out by the step `model_fallback` for a main session
    (`KEEP`) and in place for a subagent of the same upstream (`IN_PLACE`), else `MOVED` -, and the ordered access
    must serve the session's model (`ordered.model_of`, for a subagent the model it runs; `REFUSED` with
    `access_refused` otherwise, as on the direct path). What the gateway gets is the relay form: the policy of the
    ordered kind and the hub's newest grant for the guest's current boot key. Without such a grant the gateway keeps
    what it holds (`KEEP`) and the key is reported again (`relay.report_key`), so the central executor issues one."""
    if order is None:
        return KEEP
    if order.kind is None:
        return await _without_access(env, session, order)
    step = _kind_step(env, session, order)
    if step is not None:
        return step
    if wanted is not None:
        try:
            choice = ordered.model_of(env, await child_model(env, wanted), order)
            if session.depth > 0 and choice.model_id != session.model_id:
                raise ordered.Refused(orders.MODEL_NOT_SERVED)
        except ordered.Refused as refused:
            await ordered.report(env, session.id, order, refused.reason)
            return REFUSED
    kind = str(order.kind)
    # a further program's session: the hub's allow-list of its family (`Desired.program`, rule E-76)
    models = provision.models_of(env.catalog, kind) if wanted is None else ordered.models_allowed(env, wanted, kind)
    policy: dict[str, Any] = {"models_allowed": models}
    budget = None
    if kind == "platform":
        found, budget = await access.platform_body(env, session.org_id, None, session.vm_id)
        policy.update(found)
    key = await relay.current_key(env, session.id)
    grant = relay.grant_of(env, session.id, key)
    if grant is None:
        if key is not None:
            await relay.report_key(env, session.id, key)
        return KEEP
    stamp = Stamp(
        access=kind, owner_id=session.owner_id or "", budget=access.budget_stamp(budget), grant=str(grant["grant_id"])
    )
    held = provisions(env.context).stamps.get(session.id) == stamp
    return stamp, None if held else relay.form(relay.placeholder(kind, policy), grant)


async def ordered_target(env: SessionEnv, session: LocalSession, wanted: Any, order: orders.Order) -> Target | None:
    """`target` of a running session by its access order (KONZEPT E-73, ADR-818 section 6), None for an order whose
    access is renewed by the rules of its kind (the owner's own record: only a new version is opened; DFX access: the
    key and the budget):

    - an order without an access: `ORDERED` - the access is withdrawn at once. Not for a **subagent whose order
      waits** (no access, with the hub's `until`: every access it may use is used up, ADR-081 section 4): `KEEP` -
      a subagent is never paused, its turn ends on the provider's refusal and its continuation is aligned with that
      `until` (`model.fallback.check`, `retry.align`; 05-runner.md section 10.7), so the access it runs on is the one
      it continues on. Only an order without an access **and without a wait** takes a subagent's access away - and
      an ended release of the shared subscription its gateway is bound to (`ENDED`, `_without_access`): a wait never
      keeps the token of a subscription that is no longer released for the session's organization;
    - an order of another kind than the session runs on: `KEEP` for a main session - the step `model_fallback`
      suspends it and its resume provisions the order (`model.ordered.away`). A **subagent** is never suspended by
      that step. A kind of the upstream its gateway reaches (`IN_PLACE`: the own subscription, the own API key, a
      subscription of the organization) is provisioned in place like a renewal, the model stays (`_other_kind`,
      `taken`). A kind its gateway cannot take in place (DFX access) is not ordered by the hub for a running
      subagent - it orders a wait instead (ADR-818 section 6); should such an order arrive, the token of the former
      access is never silently kept: `MOVED` - the access is withdrawn at once and the subagent ends;
    - a subscription of the organization: the ordered entry after the runner's own check (`ordered.entry`), in place -
      the session is bound to it and its token provisioned when the gateway holds another one. A failed check is
      reported (`access_refused`) and answers `REFUSED`: the gateway never keeps the token of a subscription the
      order no longer names, and no other entry is taken in its place;
    - the owner's own record after a subscription of the organization: the record is opened as a start opens it
      (`ordered.provide`), the binding to the pool ends and the record is provisioned; a record that does not open
      is refused as above."""
    if order.kind is None:
        return await _without_access(env, session, order)
    step = _kind_step(env, session, order)
    if step is not None:
        return step
    carried = _ordered_entry if order.kind == session.model_access else _other_kind
    try:
        return await carried(env, session, wanted, order)
    except ordered.Refused as refused:
        await ordered.report(env, session.id, order, refused.reason)
        return REFUSED


async def _without_access(env: SessionEnv, session: LocalSession, order: orders.Order) -> str:
    """`ordered_target` of an order without an access: `KEEP` for a subagent whose order waits - it waits on the
    access it runs on, and its continuation is aligned with the order's `until` -, else `ORDERED`. The waiting
    subagent keeps no token of an ended release either (ADR-788 section 4): its order names no entry the runner's
    check of an order could refuse, so the entry its gateway is bound to gets the test of a session without an order
    (`_release_ended`) first - `ENDED` takes the access away at once."""
    if session.depth > 0 and order.until is not None:
        return await _waiting(env, session, order)
    _line(env, f"order_without_access session_id={session.id} seq={order.seq}")
    return ORDERED


async def _waiting(env: SessionEnv, session: LocalSession, order: orders.Order) -> str:
    """`_without_access` of a subagent whose order waits: the entry of the organization's pool its gateway holds - the
    one it holds (`holding`: its confirmed stamp, else the holder its row keeps), never the binding, which an order
    may have replaced before a delivery that did not complete (Review 2 of #2349, finding 3) - gets the test of an
    ended release (`ENDED`); for a holder that is not known the one entry known for it, the one its binding names, gets
    that test, and otherwise the gateway keeps what it holds (`KEEP`, `bound_holder_unknown_kept`): the order waits and
    names no access, and only an order that names one or a verified end of a release takes the access away (owner
    decision on #2371). A restarted daemon without a pool makes one when the session holds or may hold an entry of the
    pool (`_pool_evidence`); where none can be made (no list of shared subscriptions, no device identity) the gateway
    keeps what it holds. A token file needs no pool for its end (`_holds_token_file`)."""
    if env.context is None:
        return KEEP
    held = await holding(env, session)
    installed = held.entry
    if await _holds_token_file(env, session, held):
        _line(env, f"shared_release_ended session_id={session.id} file=token_file seq={order.seq}")
        return ENDED
    if operator.ensure(env.context, held=await _pool_evidence(env, session, held)) is None:
        return KEEP
    unknown = installed == access.UNKNOWN_HOLDER
    entry = await operator.bound(env.context, session.id) if unknown else installed
    if entry is not None and await _release_ended(env, session, entry):
        _line(env, f"shared_release_ended session_id={session.id} file={_entry_text(entry)} seq={order.seq}")
        return ENDED
    origin = entry is None and unknown and await operator.used_pool(env.context, session.id)
    if origin and await _origin_ended(env, session):
        _line(env, f"shared_release_ended session_id={session.id} seq={order.seq}")
        return ENDED
    if unknown:
        _line(env, f"bound_holder_unknown_kept session_id={session.id} seq={order.seq}")
    return KEEP


async def _release_ended(env: SessionEnv, session: LocalSession, name: str) -> bool:
    """The entry `name` the session's gateway holds is no longer released for any
    organization the session may be served for, by the pool read again now (`operator.refreshed`, which opens the
    records live sessions are bound to and those their gateways hold; `_ended`). The organizations are read before the
    refresh and its result is consumed without an await in between, so the decision is that one refresh's view
    (Review 2 of #2371 at 3ddfc199, finding 1)."""
    orgs = await hosted.of_session(env.context, session)
    pool = await operator.refreshed(env.context)
    assert pool is not None  # `_waiting` found one
    return _ended(pool, name, orgs)


async def _origin_ended(env: SessionEnv, session: LocalSession) -> bool:
    """For a gateway whose holder is not known, that is bound to no entry and whose only evidence of the pool is its
    origin (`operator.used_pool`), no entry is known to test: only the end of every release is a verified end - the
    pool read again now releases nothing for any organization the session may be served for
    (`operator.Pool.releases_nothing`; Review 2 of #2371 at 1b197332, finding 2). The organizations are read before the
    refresh, as `_release_ended` reads them."""
    orgs = await hosted.of_session(env.context, session)
    pool = await operator.refreshed(env.context)
    return pool is not None and bool(orgs) and all(pool.releases_nothing(org) for org in orgs)


async def _other_kind(env: SessionEnv, session: LocalSession, wanted: Any, order: orders.Order) -> Target:
    """`ordered_target` of a subagent whose order names another kind of the upstream its gateway reaches
    (`IN_PLACE`): the ordered access is provisioned in place, after the runner's own check, as a start provisions
    it (`ordered.provide`) - the session is bound to an ordered entry of the organization's subscriptions, or its
    binding ends. The model stays: the subagent keeps the model its start took (`child_model`: the one the hub decided
    for it, also in place of the one it asked for), and an access that
    would run another one is refused (`ordered.Refused`), like every failed check. The model is checked first
    (`ordered.model_of`, the choice `provide` makes): `provide` binds the session to an ordered entry of the pool, and
    a refused order leaves no binding to an entry the session never runs on."""
    child = await child_model(env, wanted)
    if ordered.model_of(env, child, order).model_id != session.model_id:
        raise ordered.Refused(orders.MODEL_NOT_SERVED)
    found = await ordered.provide(env, child, order, start=False)
    assert found.choice.model_id == session.model_id  # `provide` makes the choice of `model_of`
    if found.stamp.operator is None:
        await operator.unbind(env.context, session.id)
    return found.stamp, found.credential


async def taken(
    env: SessionEnv, session: LocalSession, stamp: Stamp, read: Read, before: Stamp | None = None
) -> LocalSession:
    """The session after a renewal (`before`: the stamp its gateway held until then; `read`: the entry and order
    the renewal's target was made for, `read_order` - never read again here). When the renewal provisioned
    the access its order names, the session's row follows: the label and the access key of the ordered access
    (`access.remember`, with the session's agent program, which a row keeps once) whenever they differ from the stored
    ones - an order of the same kind moves a session in
    place between the owner's own subscription and a subscription of the organization, which are both `subscription`
    (`_ordered_entry`), and the continuation sentence and its next pause name the access
    by that label and key (`model.fallback`) -, in the relay form the record of the order is noted for the usage of its
    requests (`served.note_order`), and for a gateway that took an access of another
    kind in place (a subagent, `_other_kind`) the access kind as well. So the next renewal and the observations of
    its requests speak of the access it runs on now. A session without an order - it keeps what it holds, renewed by
    the rules of its kind -, and one whose gateway held this order's access already and whose row followed this order
    (its `seq` is kept, `note_order`), is returned as it is. A confirmed stamp that matches the order is no such proof:
    a renewal without an order may have installed it while the row kept the former kind (a subagent's switch in place
    whose `taken` never ran), so the row and the order's `seq` are reconciled without a duplicate delivery (Review 2 of
    #2371 at aadebc80, finding 2)."""
    wanted, order = read
    if provisions(env.context).stamps.get(session.id) != stamp or order is None:
        return session
    followed = orders.memory(env.context).held.get(session.id) == order.seq
    if before == stamp and followed and stamp.access == session.model_access:
        return session
    # with an order only the ordered access is provisioned (`ordered_target`): `stamp` is the target of this order
    assert order.kind == stamp.access
    label, key = ordered.label_of(wanted, order), ordered.key_of(env, wanted, order)
    if await access.stored_access(env, session) != (label, key):
        # the program the session runs, as its start keeps it (`ordered.provide`): kept once, never replaced, so a
        # renewal never leaves the row without one (`loki.reads.task_outside` counts none as outside)
        program = getattr(wanted, "agent_program", None) or provision.FIRST_PROGRAM
        await access.remember(env, session.id, label, key, program=program)
        _line(env, f"order_access session_id={session.id} seq={order.seq} access={label}")
    if stamp.grant is not None:
        # two records of one access have the same label and key, so this never depends on them
        program = getattr(wanted, "agent_program", None)
        await served.note_order(env, session.id, session.owner_id, order, program=program)
    if stamp.access == session.model_access:
        return session
    async with env.transaction() as conn:
        await records.update(conn, session.id, model_access=stamp.access)
    _line(env, f"order_in_place session_id={session.id} seq={order.seq} from={session.model_access} to={stamp.access}")
    return replace(session, model_access=stamp.access)


def _foreign(held: Holding, session: LocalSession) -> bool:
    """The gateway holds another owner's record than the session's (`Holding.owner`: the organization's record of a
    further family), or one that is not known - which every decision treats as another owner's."""
    owner = held.owner(session)
    return owner is not None and owner != (session.owner_id or "")


async def _ordered_entry(env: SessionEnv, session: LocalSession, wanted: Any, order: orders.Order) -> Target | None:
    """`ordered_target` of an order of the session's kind; `ordered.Refused` when the runner's own check fails."""
    held = await holding(env, session)
    known = held.stamp
    if order.source == orders.SHARED and await family_of_session(env, session) != provision.CLAUDE:
        # the organization's subscription of a further program's family: opened on this device with the organization's
        # key like its first-program subscriptions (ADR-1882 amendment of 2026-12-23, `ordered._program_org`), in place
        found = await ordered.provide(env, wanted, order, start=False)
        return found.stamp, None if access.unchanged(known, found.stamp) else found.credential
    if order.label != orders.OPERATOR:
        # the gateway holds a credential of another owner (the organization's record of a further family): a move to
        # the owner's own record is a change of the installed owner, never a renewal of the same owner's record - also
        # after a restart of the daemon, from the holder the session's row keeps (`holding`); an unknown holder counts
        # as another owner's, so the own record is opened as a start opens it and refused when it does not open.
        # The first program's family holds no other owner's record outside the pool, whose binding has its own rule
        foreign = _foreign(held, session) and (
            known is not None or await family_of_session(env, session) != provision.CLAUDE
        )
        # the pool's entry the gateway may hold (`Holding.entry`): also one whose binding an earlier order dropped
        # before a delivery that did not complete - the own record is then opened and delivered, never left to the
        # renewal without an order, which would keep that entry
        pooled = held.entry is not None or await operator.bound(env.context, session.id) is not None
        if not foreign and not pooled:
            return None
        # from a subscription of the organization to the owner's own record: opened as a start opens it, and refused
        # (`ordered.Refused`, the old credential withdrawn) when it does not open - the gateway keeps nothing
        found = await ordered.provide(env, wanted, order, start=False)
        await operator.unbind(env.context, session.id)
        return found.stamp, found.credential
    name, token, identity = await ordered.entry(env, wanted, order)
    pool = operator.ensure(env.context)
    assert pool is not None  # `ordered.entry` read the entry from it
    if pool.bindings.get(session.id) != name:
        await operator.bind(env.context, pool, session.id, name)
        _line(env, f"order_entry session_id={session.id} seq={order.seq} file={_entry_text(name)}")
    stamp = Stamp(access="subscription", owner_id=session.owner_id or "", operator=(name, identity))
    if known == stamp:
        return known, None
    upstream = access.upstream_anthropic(env.context)
    return stamp, provision.owner_credential(kind="subscription", secret=token, upstream=upstream, catalog=env.catalog)


def note_order(env: SessionEnv, session: LocalSession, stamp: Stamp, read: Read) -> None:
    """Keep the `seq` of the order the session's gateway holds after a renewal (`orders.Memory.held`): the
    observations of its requests are reported under it (`model.orders.observed`). `read`: the order the renewal's
    target was made for (`read_order`) - not a newer one that arrived meanwhile, which the gateway does not hold."""
    if provisions(env.context).stamps.get(session.id) != stamp:
        return
    if stamp.grant is not None:
        # the relay reports what the provider answered on this access (ADR-538 section 3a step 7), never twice
        orders.memory(env.context).held.pop(session.id, None)
        return
    order = read[1]
    if order is not None and order.kind == session.model_access:
        orders.memory(env.context).held[session.id] = order.seq


async def owner_target(
    env: SessionEnv, session: LocalSession, wanted: Any = None
) -> tuple[Stamp, dict[str, Any] | None] | str | None:
    """`target` of a session on the owner's own `subscription` or `api_key` credential - of the second program's
    family for a session of that program (`wanted`: its entry, `read_order`), renewed by the same rule: a new record
    version is opened and provisioned (for a subscription login the version the one renewing device wrote,
    `quota.program_renewal`)."""
    kind, owner = session.model_access, session.owner_id or ""
    # the program this device provisioned the session for wins over an entry the hub no longer lists
    program = await stored_program(env, session) if env.context is not None else None
    if program is None and wanted is not None:
        program = wanted.agent_program
    family = provision.family_of(program) or provision.CLAUDE
    if family != provision.CLAUDE and (wanted is None or wanted.program is None):
        return KEEP  # no hub entry to take the family's allow-list from: the gateway keeps what it holds
    held = await holding(env, session)
    known = held.stamp
    if _foreign(held, session) and (known is not None or family != provision.CLAUDE):
        # the gateway holds another owner's record (the organization's of a further family) and no order names the
        # own one: this renewal of the owner's own record never changes the installed owner (a change of owner is an
        # order's, `_ordered_entry`, which refuses a record that does not open); without an order the session keeps
        # what it holds (ADR-818 section 7), and a purge of that record withdraws it (`on_purge`). The same after a
        # restart of the daemon for another owner's record of the family or one not known (a delivery whose outcome
        # is not known, a session from before the holder was kept); the first program's family holds no other owner's
        # record outside the pool, whose binding has its own rule
        return KEEP
    credential_kind = provision.credential_kind(family, str(kind))
    async with store_session(env.db) as conn:
        found = await cache.cached(conn, owner, credential_kind)
    if found is None:
        return None
    # the same version of the same record of the owner: a gateway that holds the organization's record of the family
    # (`ordered._program_org`, the stamp names the organization) is provisioned anew, whatever the versions, and so is
    # one that holds another record of the owner at that version (the stamp names its record, for every family), and one
    # that holds the owner's record of the other kind: an API key and a subscription of the same owner may both be at
    # version 1, and an order for the one never keeps the other live (Review 2 of #2371 at 2fa4fcf3, finding 1). A login
    # stored again under the same ID and version is another one as well: its signature tells (`Stamp.signature`)
    record = access.record_of(found)
    if (
        known is not None
        and held.kind == kind
        and held.owner(session) == owner
        and (known.version, known.record) == (found[0], record)
        and access.same_login(known.signature, cache.signature(found[1]))
    ):
        return known, None
    return await _opened_target(env, session, wanted, family)


async def _opened_target(env: SessionEnv, session: LocalSession, wanted: Any, family: str) -> Target:
    """`owner_target` once the record must be opened: the stamp and the body of the new version, `KEEP` when it does
    not open on this device right now."""
    kind, owner = session.model_access, session.owner_id or ""
    credential_kind = provision.credential_kind(family, str(kind))
    if family != provision.CLAUDE:
        opened = await access.owner_opened(env, owner, credential_kind)
        if isinstance(opened, str):
            return KEEP
        body = access.own_body(env, wanted, str(kind), opened, family)
        sig = opened.signature
        return Stamp(str(kind), owner, version=opened.version, record=opened.source, signature=sig), body
    first = await access.owner_opened(env, owner, credential_kind)
    if isinstance(first, str):
        return KEEP
    upstream = access.upstream_anthropic(env.context)
    body = provision.owner_credential(kind=str(kind), secret=first.secret, upstream=upstream, catalog=env.catalog)
    return Stamp(str(kind), owner, version=first.version, record=first.source, signature=first.signature), body


async def bound_target(env: SessionEnv, session: LocalSession, name: str) -> tuple[Stamp, dict[str, Any] | None] | str:
    """`target` of a session bound to the entry `name` of the organization's subscriptions that no order of its kind
    covers (module docstring: bound entry): the same entry again, or nothing. This device takes no other entry in
    its place (ADR-818 section 1). The organizations are read before the refresh, as `ordered.entry` reads them, and
    the refreshed pool is consumed without an await in between: no other refresh publishes its list or entries while
    this decision reads them, so it never combines the views of two refreshes (Review 2 of #2371 at 3ddfc199, finding
    1)."""
    orgs = await hosted.of_session(env.context, session)
    pool = await operator.refreshed(env.context)
    assert pool is not None  # `operator.bound` found a binding
    # an entry of a hub before ADR-788 (a row without `orgs`) keeps a session already on it by the former rules
    former = any(pool.former(name, org) for org in orgs)
    if not any(pool.serves(org) for org in orgs) and not former:
        return _not_served(env, session, pool, name, orgs)
    stays = former or any(pool.allowed(name, org) for org in orgs)
    current = pool.current(name) if stays else None
    if current is None:
        if _ended(pool, name, orgs):
            _line(env, f"shared_release_ended session_id={session.id} file={_entry_text(name)}")
            return ENDED
        # gone, unreadable or not opened right now: the gateway keeps what it holds until the next order
        pool.note(f"kept:{session.id}", name, f"operator_entry_kept session_id={session.id} file={_entry_text(name)}")
        return KEEP
    pool.reported.pop(f"kept:{session.id}", None)
    token, identity = current
    stamp = Stamp(access="subscription", owner_id=session.owner_id or "", operator=(name, identity))
    known = provisions(env.context).stamps.get(session.id)
    if known == stamp:
        return known, None
    upstream = access.upstream_anthropic(env.context)
    return stamp, provision.owner_credential(kind="subscription", secret=token, upstream=upstream, catalog=env.catalog)


def _entry_text(name: str) -> str:
    """The entry of a line of the log: a shared subscription by its record, a token file a session is still bound to
    without its name, which a person chose."""
    return name if name.startswith(orders.SHARED_PREFIX) else "token_file"


def _ended(pool: operator.Pool, name: str, orgs: frozenset[str]) -> bool:
    """The entry `name` is no longer released for any organization the session may be served for
    (`operator.Pool.ended`, ADR-788 section 4); a token file never is (ADR-538)."""
    return all(pool.ended(name, org) for org in orgs)


def _not_served(env: SessionEnv, session: LocalSession, pool: operator.Pool, name: str, orgs: frozenset[str]) -> str:
    """`target` of a bound session none of whose organizations the pool serves any more: `ENDED` for an ended release,
    `KEEP` while a list with an unreadable row leaves it unknown (ADR-788 section 4) and for a further subscription
    the list still names for the session whose record could not be opened now - a failed fetch, an expired token, a
    record that does not verify right now (ADR-818 section 7: a session that already runs keeps what it holds)."""
    if _ended(pool, name, orgs):
        _line(env, f"shared_release_ended session_id={session.id} file={_entry_text(name)}")
        return ENDED
    if pool.unsettled(name):
        shown = _entry_text(name)
        pool.note(f"kept:{session.id}", name, f"shared_list_unreadable session_id={session.id} file={shown}")
        return KEEP
    if pool.released is None:
        # the desired state carries no list of shared subscriptions (absent, not empty): no end of the release is known
        # and no access was revoked, so the gateway keeps what it holds (Review 2 of #2371 at 2fa4fcf3, finding 2)
        pool.note(f"kept:{session.id}", name, f"shared_list_absent session_id={session.id} file={_entry_text(name)}")
        return KEEP
    # the hub's list still names the further subscription - for the session, or in a row without `orgs`
    # (`operator.Pool.unknown`) -, and this device could not open its record now (`operator.refresh_shared` tries for
    # every session bound to it or holding it, with or without an order). Nothing is known against it: the session keeps
    # what it holds (ADR-818 section 7)
    pool.note(f"kept:{session.id}", name, f"operator_entry_kept session_id={session.id} file={_entry_text(name)}")
    return KEEP


async def put(env: SessionEnv, session: LocalSession, body: Mapping[str, Any]) -> bool:
    """`PUT .../credential` to the session's guest; False when it could not be delivered now. A refusal the guest
    makes before it hands the credential over (`guestlink.errors.credential_not_taken`: `404 not_found`, `400
    request_invalid`) is noted (`access.Provisions.put_refused`): the guest provably did not take it. Every other
    failure - a server error after the hand-off, an answer without a known code, a put without an answer - may have
    been taken (`_deliver`)."""
    refused = provisions(env.context).put_refused
    refused.discard(session.id)
    row = None if session.vm_id is None else await vm_records.get(env.db, session.vm_id)
    if row is None or row.state != "running":
        return False
    try:
        async with await env.client(row) as guest:
            answer = await guest.put_credential(session.id, body)
    except GuestRefused as exc:
        budget = body.get("budget")
        if exc.error == "request_invalid" and isinstance(budget, Mapping) and "journal_through" in budget:
            # a guest built from contracts before KOR-10 refuses the field (closed object): without it the gateway
            # keeps its `old spent + observed` bound
            _line(env, f"credential_without_journal_through session_id={session.id}")
            without = {name: value for name, value in budget.items() if name != "journal_through"}
            return await put(env, session, {**body, "budget": without})
        _line(env, f"credential_refused session_id={session.id} error={exc.error}")
        if credential_not_taken(exc):
            refused.add(session.id)
        return False
    except (GuestError, RunnerError) as exc:
        _line(env, f"credential_unreachable session_id={session.id} code={exc.code}")
        return False
    if "relay" in body:
        return await relay.answered(env, session.id, answer)
    return True


_HELD: ContextVar[frozenset[str]] = ContextVar("gateways_held", default=frozenset())
"""The sessions whose lock (`Provisions.lock`) the current task holds (`session_lock`)."""


@asynccontextmanager
async def session_lock(context: Any, session_id: str) -> AsyncIterator[None]:
    """The one lock of a session's renewal, reprovisioning and withdrawal (`Provisions.lock`), never acquired twice by
    one task: a purge listener that runs inside a renewal of the same session (`cache.purge` of a record the renewal
    fetched) decides under the lock the renewal holds instead of waiting for itself."""
    if session_id in _HELD.get():
        yield
        return
    async with provisions(context).lock(session_id):
        token = _HELD.set(_HELD.get() | {session_id})
        try:
            yield
        finally:
            _HELD.reset(token)


async def withdraw(env: SessionEnv, session: LocalSession, cause: str) -> None:
    """Take the access away from a running session (module docstring); serialized with its renewal."""
    found = provisions(env.context)
    async with session_lock(env.context, session.id):
        current = await _current(env, session)
        if current is None:
            found.withdrawn.add(session.id)  # the row is gone: nothing is left to withdraw
            return
        await _withdraw_marked(env, current, cause)


async def _withdraw_marked(env: SessionEnv, session: LocalSession, cause: str) -> None:
    """`_withdraw` of a session the caller decided to withdraw under its lock: marked withdrawn (`Provisions.withdrawn`)
    before the withdrawal, so a purge listener inside it does not withdraw the session twice, and the mark is taken
    back when the withdrawal fails, so neither a retry nor the next renewal skips a session whose credential may still
    be live (Review 2 of #2375, finding 1, and its siblings). Only a mark this call set is taken back: a session marked
    by an earlier withdrawal that went through stays marked (Review 2 of #2375 at 89988fd5, finding 2). A withdrawal
    whose guest part went through and only its session transition failed stays marked as well: the next renewal of all
    sessions finishes it (`Provisions.transitions`, `finish_withdrawal`; Review 2 of #2375 at f77e22bd, finding 2)."""
    found = provisions(env.context)
    marked = session.id not in found.withdrawn
    found.withdrawn.add(session.id)
    try:
        await _withdraw(env, session, cause)
    except BaseException:
        if marked and session.id not in found.transitions:
            found.withdrawn.discard(session.id)
        raise


async def _current(env: SessionEnv, session: LocalSession) -> LocalSession | None:
    """The session's row as it is now, read under its lock (the caller holds it): a resume that moved the session to
    another VM (`prompts.resume.Resumer._resume`, which writes the new `vm_id` and delivers under this lock) may have
    ended while a withdrawal waited for the lock with an older snapshot, so the credential and the stop go to the VM
    the session is on now (`put`, `stop_guest`). None once the row is gone."""
    async with env.transaction() as conn:
        return await records.get(conn, session.id)


async def _withdraw(env: SessionEnv, session: LocalSession, cause: str) -> None:
    kind = str(session.model_access)
    family = provision.CLAUDE if kind == "platform" else await family_of_session(env, session)
    upstream = env.upstream_openrouter if kind == "platform" else access.upstream_of(env.context, family, kind)
    delivered = await put(env, session, provision.withdrawn_credential(kind=kind, upstream=upstream, family=family))
    held = provisions(env.context)
    # the guest part went through: from here on the rest is kept until it is stored (`finish_withdrawal`), before any
    # store write, so neither a failed holder update nor one whose answer was lost loses it
    held.transitions[session.id] = (kind, cause, delivered)
    held.stamps.pop(session.id, None)
    held.proposed.pop(session.id, None)
    await _transition(env, session, kind, cause, delivered)


async def _transition(env: SessionEnv, session: LocalSession, kind: str, cause: str, delivered: bool) -> None:
    """The store part of a withdrawal whose guest part went through (`_withdraw`), kept in `Provisions.transitions`
    until it is stored and safe to repeat (`finish_withdrawal`): the holder `HELD_NONE` when the guest took the
    withdrawal (`access.keep_held`, the same value again), then the pause for its order (`_paused`, `pauses.record`
    carries an open pause on) or the failure with its guest stopped; dropped from `Provisions.transitions` once
    stored (Review 2 of #2375 at d796df62, finding 2). A subagent that `_rests` gets neither."""
    found = provisions(env.context)
    pending = found.transitions
    if delivered:
        await access.keep_held(env, session.id, access.HELD_NONE)  # the guest took the withdrawal: it holds nothing
    if delivered and cause in RESTS and await _rests(env, session):
        pending.pop(session.id, None)
        found.resting.add(session.id)
        _line(env, f"access_withdrawn session_id={session.id} access={kind} cause={cause} waits=true")
        return
    found.resting.discard(session.id)
    # after an undelivered change of the holder (`_renew`), and for a holder that is not known (`reprovision`), a guest
    # that did not take the withdrawal either may still hold the former credential: never paused then - the session
    # fails and its guest is stopped
    if (delivered or cause not in (UNDELIVERED, HOLDER_UNKNOWN)) and await _paused(env, session):
        pending.pop(session.id, None)
        _line(env, f"access_withdrawn session_id={session.id} access={kind} cause={cause} paused=true")
        return
    async with env.transaction() as conn:
        moved = await fail(conn, env.outbox, session.id, access.UNAVAILABLE, at=env.at())
    pending.pop(session.id, None)
    _line(env, f"access_withdrawn session_id={session.id} access={kind} cause={cause}")
    if moved is not None:
        await stop_guest(env, session.id)


async def finish_withdrawal(env: SessionEnv, session: LocalSession) -> None:
    """Store the transition of a withdrawal of `session` whose guest part went through but whose pause or failure
    failed (`Provisions.transitions`), under its lock and on its row as it is now - also when its gateway holds
    nothing any more, which no purge decides again (Review 2 of #2375 at f77e22bd, finding 2). Nothing for a session
    without one; a session whose row is gone drops it. A new provisioning of the session drops it as well
    (`ordered._resolved`), so it never reaches a guest provisioned after the withdrawal."""
    held = provisions(env.context)
    if session.id not in held.transitions:
        return
    async with session_lock(env.context, session.id):
        pending = held.transitions.get(session.id)
        current = None if pending is None else await _current(env, session)
        if pending is None or current is None:
            held.transitions.pop(session.id, None)
            return
        await _transition(env, current, *pending)


async def _rests(env: SessionEnv, session: LocalSession) -> bool:
    """A subagent the hub decides the access of is idle on a refused turn the platform still continues (ADR-4686,
    `model.retry`): ending it would lose that turn and every instruction behind it, although nothing runs that needs
    an access now. One that works, or whose last turn ended for good, does not rest."""
    if session.depth == 0 or read_order(env, session)[1] is None:
        return False
    async with env.transaction() as conn:
        current = await records.get(conn, session.id)
        return current is not None and current.state == "idle" and await queue.continuation_due(conn, session.id)


async def _paused(env: SessionEnv, session: LocalSession) -> bool:
    """A running main session whose access was withdrawn is paused instead of failed when its access order says what
    it runs on next (`ordered.outcome`; module docstring: withdrawal): a `switch` pause for an order that names an
    access - the resume provisions it after the runner's own check, and reports an access that check refuses, also
    one whose catalog does not serve the session's model (`ordered.Unserved`) -, a `wait` pause with the hub's
    `until` and `dfx_choice` for an order that waits. True when it got one. Without an order, with an order without
    an access and for a subagent there is nothing to carry out: the session fails. This device looks for no access of
    its own."""
    if session.depth > 0:
        return False
    outcome = ordered.outcome(env, desired_of(env, session))
    if outcome is None:
        return False
    found = await access.stored_access(env, session)
    wait = outcome if isinstance(outcome, access.Wait) else None
    async with env.transaction() as conn:
        current = await records.get(conn, session.id)
        if current is None or current.state not in MOVABLE:
            return False
        await pauses.record(
            conn,
            session.id,
            kind=pauses.SWITCH if wait is None else pauses.WAIT,
            interrupted=current.state == "working",
            at=env.wall(),
            until=None if wait is None else wait.until,
            choice=False if wait is None else wait.choice,
            from_access=str(session.model_access) if found is None else found[0],
            from_model=current.model_id,
        )
    pauses.pend(env.context, session.id)
    return True


async def misbound(env: SessionEnv, session: LocalSession) -> bool:
    """The session is served across provider families (ADR-791 section 5): its gateway refused a model of another
    family (`access.Provisions.refused`, `model.usage`), or its binding names another family than its access, or a
    model of the other family (a session served across families before the binding existed). A model of its own family
    that this device's catalog does not list is no such case (a catalog of another release)."""
    if session.id in provisions(env.context).refused:
        return True
    family, model = await access.binding(env, desired_of(env, session))
    if family is None:
        return False
    return access.FAMILY_OF[str(session.model_access)] != family or access.foreign(env.catalog, family, model)


async def _ended_misbound(env: SessionEnv, session: LocalSession) -> bool:
    """End a session served across families visibly: `failed` with `model_not_allowed` and its guest session stopped,
    never an idle session that swallows prompts; True when it was such a session. The caller holds its lock. It counts
    as withdrawn only once the failure is stored: a store error leaves it to the next check instead of skipping it."""
    if not await misbound(env, session):
        return False
    async with env.transaction() as conn:
        # `fail` marks it, so that no cached checkpoint of it is restored again (`contexts.restore`)
        moved = await fail(conn, env.outbox, session.id, access.NOT_ALLOWED, at=env.at())
    provisions(env.context).withdrawn.add(session.id)
    _line(env, f"model_not_allowed session_id={session.id} access={session.model_access}")
    if moved is not None:
        await stop_guest(env, session.id)
    return True


async def check_binding(env: SessionEnv, session: LocalSession) -> None:
    """`_ended_misbound` for a session that holds no credential now (`suspended`), under its lock."""
    found = provisions(env.context)
    async with session_lock(env.context, session.id):
        if session.id not in found.withdrawn:
            await _ended_misbound(env, session)


async def refresh(env: SessionEnv, session: LocalSession) -> None:
    """Provision, keep or withdraw what the session's gateway holds (`target`), under its lock. A withdrawn session is
    left alone, except a subagent that waits with an emptied gateway (`Provisions.resting`): while nothing serves it
    nothing is put, the access of a later order is delivered, and an order that names none ends it (`_transition`). It
    rests until the delivery is confirmed, so its turn is not continued on a gateway that may still be empty
    (`model.retry`)."""
    found = provisions(env.context)
    async with session_lock(env.context, session.id):
        rests = session.id in found.withdrawn and session.id in found.resting
        if (session.id in found.withdrawn and not rests) or await _ended_misbound(env, session):
            return
        read = read_order(env, session)
        wanted = await target(env, session, read)
        if rests:
            if wanted is None or (isinstance(wanted, str) and wanted in RESTS | {KEEP}):
                return  # nothing serves it yet, and its gateway is empty already
            found.withdrawn.discard(session.id)
        if session.id in found.withdrawn:
            return  # a purge of the record `target` fetched withdrew it meanwhile (`on_purge` under this lock)
        if wanted is None or (isinstance(wanted, str) and wanted in WITHDRAWALS):
            await _withdraw_marked(env, session, DELETED if wanted is None else str(wanted))
            return
        if wanted != KEEP:
            assert not isinstance(wanted, str)
            before = found.stamps.get(session.id)
            await _renew(env, session, *wanted)
            if session.id in found.withdrawn:
                return  # an undelivered change of the holder withdrew it (`_renew`)
            if session.id in found.stamps:
                found.resting.discard(session.id)
            note_order(env, await taken(env, session, wanted[0], read, before), wanted[0], read)


UNDELIVERED = "credential_undelivered"
"""The cause of a withdrawal after a change of owner or record whose delivery the guest refused or did not confirm
(`_renew`)."""


def changes_holder(known: Stamp | None, stamp: Stamp) -> bool:
    """`stamp` names another holder than the provisioning the gateway holds (`known`): another entry of the
    organization's pool (`Stamp.operator`, its name) or a move between the pool and an owner's record - the first
    program's switch between the own subscription and the organization's -, a move between the owner's own login and
    the organization's, or another record of the same owner (`Stamp.record`). Never a renewal of the same entry or
    record, nor the relay form (`Stamp.grant`, which holds no secret). Without a stamp (nothing provisioned in this
    daemon, for example after its restart) nothing is known here: `_same_holder_kept` decides from the holder the
    session's row keeps."""
    if known is None or known.grant is not None or stamp.grant is not None:
        return False
    entry = None if known.operator is None else known.operator[0]
    if entry != (None if stamp.operator is None else stamp.operator[0]):
        return True
    if entry is not None:
        return False  # the same entry of the pool, renewed
    if known.owner_id != stamp.owner_id:
        return True
    return known.record is not None and stamp.record is not None and known.record != stamp.record


async def _same_holder_kept(env: SessionEnv, session: LocalSession, stamp: Stamp) -> bool:
    """Whether a failed delivery of `stamp` may keep the session: the holder the session's row keeps (`access.held`,
    `runner.session.held_holder`, kept by the write-ahead of every delivery, `access.before_delivery`) is the one
    `stamp` names, or the guest provably holds nothing (`access.HELD_NONE`: a withdrawal it took): nothing of another
    holder is live then, and the next renewal tries again. Another holder, and an unknown one (a delivery that changed
    the holder whose outcome is not known), are not kept: the access is withdrawn. A live session provisioned before
    the holder was kept gets its holder from the runner migration `20261224013500_session_held_holder_backfill` before
    the first renewal; that holder is a guess - the row may have been NULL because a change of the holder was cut
    off -, so until a delivery confirms it (`access.backfilled`) a failed delivery is not kept either and withdraws as
    before the holder was kept (`UNDELIVERED`). A row kept before every family's holder named its record counts as the
    holder of its owner's record (`access.same_holder`), until a delivery the guest takes writes the new form.
    Not `runner.session.model_key`, which `operator.bind` rewrites before a delivery, and which names no owner of a
    further family's login."""
    found = await access.held(env, session.id)
    if found == access.HELD_NONE:
        return True
    return access.same_holder(found, access.holder_of(stamp)) and not await access.backfilled(env, session.id)


async def _deliver(env: SessionEnv, session: LocalSession, stamp: Stamp, body: Mapping[str, Any]) -> bool:
    """`put` the provisioning `stamp` under the write-ahead of every delivery (`access.before_delivery`, as the start
    and the resume deliver, `sessions.start.Starter._provision`): before a delivery that changes the holder the
    session's row keeps either that holder (the guest held nothing) or none known, and the gateway's stamp is dropped,
    so neither a lost answer nor a stop of the daemon nor a store failure between the delivery and its record leaves the
    former holder named while the guest may hold the new one. Once the guest took it, its holder is kept. Only a
    refusal the guest made before it took anything (`Provisions.put_refused`, `guestlink.errors.credential_not_taken`)
    puts the former value and stamp back. The body names the subscription record it was opened from, for the usage of
    the requests it serves (`served.marked`)."""
    found = provisions(env.context)
    body = await served.marked(env, session.id, session.vm_id, stamp, body)
    holder = access.holder_of(stamp)
    known = found.stamps.get(session.id)
    before = await access.before_delivery(env, session.id, holder, stamp.access)
    # a stamp of another holder or another access kind (a subagent's switch in place, `_other_kind`) no longer says
    # what the guest holds once this delivery went out
    dropped = known is not None and (access.holder_of(known), known.access) != (holder, stamp.access)
    if dropped:
        found.stamps.pop(session.id, None)
    if await put(env, session, body):
        await access.keep_held(env, session.id, holder, stamp.access)
        return True
    if session.id in found.put_refused:
        await access.after_refusal(env, session.id, before, holder, stamp.access)
        if dropped and session.id not in found.stamps:
            assert known is not None
            found.stamps[session.id] = known
    return False


async def _undelivered(env: SessionEnv, session: LocalSession, known: Stamp | None, stamp: Stamp) -> bool:
    """A failed delivery of `stamp` (the gateway held `known` before it) that must withdraw the access: a change of the
    holder the stamp names (`changes_holder`); without a stamp - after a restart of the daemon, a `credential_missing`
    (`reprovision` drops it) or a delivery whose outcome is not known (`_deliver` drops it) - a holder the session's row
    keeps that is neither the one `stamp` names nor none (`_same_holder_kept`). A stamp exists only for a holder the
    guest confirmed in this daemon. Withdraws it (`UNDELIVERED`) and answers True; False keeps the session for the next
    try."""
    if not changes_holder(known, stamp) and (known is not None or await _same_holder_kept(env, session, stamp)):
        return False
    _line(env, f"credential_undelivered session_id={session.id} access={stamp.access}")
    await _withdraw_marked(env, session, UNDELIVERED)
    return True


async def _renew(env: SessionEnv, session: LocalSession, stamp: Stamp, body: dict[str, Any] | None) -> None:
    """Put the provisioning `stamp` to the session's guest. A renewal of the same holder whose delivery fails keeps
    what the gateway holds and the next run tries again. A change of the holder (`changes_holder`, or the holder the
    session's row keeps, `_same_holder_kept`) whose delivery the guest refused or did not confirm is fail-closed: the
    session's access is withdrawn at once (`UNDELIVERED`, `_undelivered`), so the former owner's or record's credential
    never stays live under an order that no longer names it. The delivery keeps its holder (`_deliver`)."""
    found = provisions(env.context)
    known = found.stamps.get(session.id)
    if access.unchanged(known, stamp):
        return
    assert body is not None  # `target` builds the body whenever the stamp changed
    if await _deliver(env, session, stamp, body):
        found.stamps[session.id] = stamp
        orders.provisioned(env.context, session.id, stamp.operator, env.wall())
        revocation.provisioned(env.context, session.id, env.clock())
        _line(env, f"credential_renewed session_id={session.id} access={stamp.access}")
        return
    await _undelivered(env, session, known, stamp)


def running_service(context: Any) -> SessionService | None:
    """The session service of the daemon once the session area built it (never builds one)."""
    found = getattr(context, SERVICE_ATTRIBUTE, None)
    return found if isinstance(found, SessionService) else None


async def live_sessions(env: SessionEnv, busy: set[str], states: frozenset[str] = LIVE) -> list[LocalSession]:
    async with env.transaction() as conn:
        found = await records.listed(conn)
    return [s for s in found if s.state in states and s.model_access is not None and s.id not in busy]


async def refresh_all(env: SessionEnv, busy: set[str]) -> None:
    """Renew or withdraw the credential of every live session; the state kept for other sessions is dropped. A
    session whose start runs (`busy`) is renewed - or withdrawn when its record was deleted meanwhile - on the first
    run after its start ended. A withdrawal whose session transition failed is finished first (`finish_withdrawal`),
    then a purge kept for a session (`Provisions.purges`) is decided before its renewal (`retry_purges`) - for every
    live session the purge listener lists (`on_purge`), also a `resuming` one, which is never renewed here (Review 2
    of #2375 at d796df62, finding 1)."""
    live = await live_sessions(env, busy, CHECKED)
    found = provisions(env.context)
    every = await live_sessions(env, set())
    keep = {s.id for s in every} | busy
    for stale in [sid for sid in found.stamps if sid not in keep]:
        del found.stamps[stale]
    # a start or a set-up-again start is `busy` or `agent_starting`, a resume `resuming`: a proposal of neither is left
    # by one that ended before its delivery
    for stale in [sid for sid in found.proposed if sid not in keep]:
        del found.proposed[stale]
    found.refused &= keep | {s.id for s in live}
    found.put_refused &= keep
    done_at = reprovisions(env.context).done_at
    for stale in [sid for sid in done_at if sid not in keep]:
        del done_at[stale]
    for stale in [sid for sid in found.locks if sid not in keep and not found.locks[sid].locked()]:
        del found.locks[stale]
    found.withdrawn &= keep
    found.resting &= keep
    _prune_kept(found, keep)
    orders.forget(env.context, keep, env.desired)
    await operator.prune(env.context, keep)
    # a resume provisions the session itself: its obligations are carried out, nothing is renewed
    resuming = [s for s in every if s.state not in CHECKED and s.id not in busy]
    for session in [*live, *resuming]:
        try:
            await finish_withdrawal(env, session)
            # a purge a failed task left is decided first (`retry_purges`): the renewal alone may keep the credential
            await retry_purges(env, session)
            if session.state in CHECKED:
                await (refresh if session.state in RENEWED else check_binding)(env, session)
        except Exception as exc:
            _line(env, f"refresh_failed session_id={session.id} error={type(exc).__name__}")


def _prune_kept(found: access.Provisions, keep: set[str]) -> None:
    """The obligations `refresh_all` keeps: a purge kept for every session (`ANY_SESSION`, a listener that could not
    list them) becomes each kept session's - fail-closed, `_purge_one` decides each on the holder it holds -, and the
    purges and unfinished transitions of sessions that ended are dropped."""
    every = found.purges.pop(ANY_SESSION, set())
    if every:
        for sid in keep:
            found.purges.setdefault(sid, set()).update(every)
    for stale in [sid for sid in found.purges if sid not in keep]:
        del found.purges[stale]
    for stale in [sid for sid in found.transitions if sid not in keep]:
        del found.transitions[stale]


async def _holds(env: SessionEnv, session: LocalSession, owner: str) -> bool:
    """The gateway of `session` holds a credential of `owner` (`on_purge`): `Holding.owner` - the stamp's (the owner's
    own record, the organization for the organization's record of a further family, `ordered._program_org`; nobody for
    an entry of the organization's pool, whose binding has its own rule; the session's owner for the relay form), or
    after a restart of the daemon the holder the session's row keeps, so a session on the organization's record is
    decided on that record and not on its owner's own. An unknown holder counts as the session's owner's and as its
    organization's: a purge of either withdraws it."""
    found = (await holding(env, session)).owner(session)
    if found == access.UNKNOWN_HOLDER:
        return owner in (session.owner_id, getattr(session, "org_id", None))
    return found == owner


async def on_purge(context: Any, owner: str, credential_kind: str, record: str | None = None) -> None:
    """Listener of the credential cache: a deleted credential is withdrawn from the sessions of its family whose
    gateway holds it (`_holds` on `holding`: the owner's own record, or an organization's record of a further family -
    a deleted `openai_subscription` from the second program's sessions on `subscription`, never from the first
    program's). A
    member's session on the organization's record keeps it when the member deletes an own login, and a purge of the
    organization's record withdraws it from the sessions that hold it, whatever their owner. `record`: the ID of the
    purged record; a session whose gateway holds another record of the same owner that this device still caches keeps it
    (an organization holds several records of the second program, ADR-1882 as amended on 2026-12-24, `_other_held`).

    Each session is decided under its own lock (`_purge_one`): a renewal that switches the gateway between the owner's
    own record and the organization's one - or a subagent's access between its kinds - runs to its end first, so a
    purge of the record it leaves never withdraws the record it installed, and a purge of the record it installs is
    decided on the stamp it stored. The cache deleted the record before it calls this listener, so a session with no
    renewal in flight whose gateway holds no credential of `owner` can never come to hold it, and is not waited for.
    The listener may run inside the renewal of one session (a fetch of its `target` purged the record): that session
    is decided under the lock its renewal holds, and no other session's lock is taken while it is held - each other
    session is left to a task of its own (`Provisions.later`), which takes that session's lock alone once it is free
    and decides it the same way, so no purge is lost and no two renewals wait for each other. The same while a refresh
    of the pool runs (`Pool.refreshing`): the read of a shared record may purge one, and a renewal waits for the pool
    under its session's lock.

    Each session's decision stands alone: one that fails (a store error) is kept as that session's obligation
    (`Provisions.purges`, bound to the purged record) and the next session is still decided or left to its task; a list
    of the sessions that fails is kept for every session (`ANY_SESSION`). The next `refresh_all` decides them under each
    session's lock (Review 2 of #2375 at f77e22bd, finding 1)."""
    found = provision.family_of_kind(credential_kind)
    service = running_service(context)
    if found is None or service is None:
        return
    try:
        sessions = await live_sessions(service.env, set(service.tasks))
    except Exception as exc:
        _kept(service.env, ANY_SESSION, (owner, *found, record), exc)
        return
    for session in sessions:
        try:
            await _purge_listed(context, service.env, session, owner, found, record=record)
        except Exception as exc:
            _kept(service.env, session.id, (owner, *found, record), exc)


ANY_SESSION = "*"
"""The key of a purge kept for every session (`Provisions.purges`): the listener could not list the sessions
(`on_purge`); the next `refresh_all` gives it to each session it keeps."""


def _kept(env: SessionEnv, session_id: str, purge: tuple[str, str, str, str | None], exc: BaseException) -> None:
    """Keep a purge that could not be decided as the obligation of `session_id` (`Provisions.purges`) for the next
    `refresh_all`, and log it."""
    provisions(env.context).purges.setdefault(session_id, set()).add(purge)
    _line(env, f"purge_failed session_id={session_id} error={type(exc).__name__} retry=true")


async def _purge_listed(
    context: Any, env: SessionEnv, session: LocalSession, owner: str, found: tuple[str, str], *, record: str | None
) -> None:
    """One listed session of `on_purge`: passed by when its gateway cannot hold a credential of `owner` and no renewal
    of it runs, left to a task of its own (`_later`) when the listener holds another session's lock or a refresh of the
    pool runs, whose read may have called it, else decided here (`_purge_one`)."""
    held, inside = provisions(context), _HELD.get()
    own = session.id in inside
    if not own and not held.lock(session.id).locked() and not await _holds(env, session, owner):
        return
    pool = operator.pool_for(context)
    if (inside or (pool is not None and pool.refreshing.locked())) and not own:
        _later(context, env, session, owner, found, purged=record)
        return
    await _purge_one(context, env, session, owner, found, record=record)


def _later(
    context: Any,
    env: SessionEnv,
    session: LocalSession,
    owner: str,
    found: tuple[str, str],
    *,
    purged: str | None = None,
) -> None:
    """The purge of `session`, left to a task of its own by a listener that holds another session's lock or runs beside
    a refresh of the pool, which may be waiting for it (`_purge_listed`) - started in a fresh context, so it does not
    inherit the listener's held locks (`_HELD`) and takes `session`'s lock itself.
    A task that fails before it decided the session (a store error, for example) leaves the purge as an obligation of
    the session (`Provisions.purges`): the cache deleted the record already and calls no listener for it again, so the
    next `refresh_all` decides it under the session's lock (`retry_purges`, Review 2 of #2266, finding 9). The purge is
    bound to the purged record (`purged`), whatever is delivered meanwhile. Without its ID it is
    bound to the record the installed stamp names when the listener leaves it (`Stamp.record`), so another record of
    the same owner, family and kind delivered before the decision is kept (Review 2 of #2375, finding 2). While the
    session's lock is held - a renewal, reprovisioning or resume of it may be delivering another record, whose stamp
    follows only its delivery (`_renew`), and the cache names no record it deleted - the purge is bound to no record
    and decided on the holder alone (Review 2 of #2375 at 89988fd5, finding 1)."""
    held = provisions(context)
    stamp = held.stamps.get(session.id)
    record = purged
    if record is None and stamp is not None and not held.lock(session.id).locked():
        record = stamp.record
    loop = asyncio.get_running_loop()
    decided = _purge_one(context, env, session, owner, found, record=record)
    task = loop.create_task(decided, context=contextvars.Context())
    held.later.add(task)

    def done(finished: asyncio.Task[None]) -> None:
        held.later.discard(finished)
        if not finished.cancelled() and finished.exception() is not None:
            held.purges.setdefault(session.id, set()).add((owner, *found, record))
            _line(env, f"purge_failed session_id={session.id} error={type(finished.exception()).__name__} retry=true")

    task.add_done_callback(done)


async def retry_purges(env: SessionEnv, session: LocalSession) -> None:
    """Decide the purges of `session` a failed task left (`_later`, `Provisions.purges`) as the listener does
    (`_purge_one`: under the session's lock, on the holder, access kinds and record installed now), so a session whose
    holder or record changed meanwhile keeps what it holds now; each is dropped once decided, and one that fails again
    stays for the next run of `refresh_all`."""
    held = provisions(env.context)
    for kept in sorted(held.purges.get(session.id, set()), key=lambda p: (*p[:3], p[3] or "")):
        owner, family, kind, record = kept
        await _purge_one(env.context, env, session, owner, (family, kind), record=record)
        held.purges[session.id].discard(kept)
    if not held.purges.get(session.id, True):
        del held.purges[session.id]


async def _purge_one(
    context: Any,
    env: SessionEnv,
    session: LocalSession,
    owner: str,
    found: tuple[str, str],
    *,
    record: str | None = None,
) -> None:
    """Withdraw the purged credential of `owner` from `session` under its lock (`on_purge`), when its gateway holds it
    now: the session's row is read again under the lock (`_current`: a resume that moved it to another VM may have
    ended meanwhile), the holder and the access kinds from the provisioning installed at this moment (`holding`,
    `Stamp.access`; without a stamp the holder and kind the session's row keeps, `_kinds_now`), the family after them,
    and the withdrawal names the purged kind. A purge bound to a record (`record`) keeps a session that holds another
    record this device still caches (`_other_held`). A binding to the pool (`operator.bound`) never keeps the session:
    an order writes it before its delivery, so only the installed holder decides - a matching or an unknown one
    withdraws. The session counts as withdrawn only
    once the withdrawal ended: one that fails leaves it to a retry and to the renewal (Review 2 of #2375, finding 1)."""
    family, kind = found
    held = provisions(context)
    async with session_lock(context, session.id):
        current = await _current(env, session)
        if current is None or session.id in held.withdrawn or not await _holds(env, current, owner):
            return
        if record is not None and await _other_held(env, current, owner, found, record):
            return
        if kind not in await _kinds_now(env, current) or await family_of_session(env, current) != family:
            return
        now = current if current.model_access == kind else replace(current, model_access=kind)
        await _withdraw_marked(env, now, DELETED)


async def _other_held(env: SessionEnv, session: LocalSession, owner: str, found: tuple[str, str], record: str) -> bool:
    """The gateway of `session` holds another record of `owner` than the purged `record`, by its installed stamp or -
    after a restart of the daemon - by the holder its row keeps, and this device still caches that one. A holder that
    names no record counts as the purged one."""
    stamp = provisions(env.context).stamps.get(session.id)
    other = stamp.record if stamp is not None else access.record_held(await access.held(env, session.id))
    return other not in (None, record) and await _cached_record(env, owner, found, str(other))


async def _cached_record(env: SessionEnv, owner: str, found: tuple[str, str], record: str) -> bool:
    """This device caches the record `record` of `owner` and the family and access kind `found`."""
    async with store_session(env.db) as conn:
        return await program_records.held(conn, owner, provision.credential_kind(*found), record)


async def _kinds_now(env: SessionEnv, session: LocalSession) -> frozenset[str]:
    """The access kinds the gateway of `session` may run on now (the caller holds its lock, `session` read under it):
    its installed stamp's; without one the kind the session's row keeps with its holder (`access.held_access`); when
    that is not known (a delivery of another kind whose outcome is not known, an unknown holder, a session from before
    it) the session's stored kind and, for a subagent - whose gateway switches between the kinds of one route in place
    (`IN_PLACE`, `_other_kind`) - every kind of that route. A main session never switches its kind in place."""
    held = await holding(env, session)
    if held.kind is not None:
        return frozenset({held.kind})
    stored: frozenset[str] = frozenset() if session.model_access is None else frozenset({session.model_access})
    if getattr(session, "depth", 0) > 0 and stored <= IN_PLACE:
        return stored | IN_PLACE
    return stored


def subscribe(context: Any) -> None:
    """Register `on_purge` once per daemon."""
    found = provisions(context)
    if found.subscribed:
        return

    async def listener(owner: str, credential_kind: str, record: str | None) -> None:
        await on_purge(context, owner, credential_kind, record)

    cache.subscribe(context, listener)
    found.subscribed = True


async def _overtaken(context: Any, record_id: str, replaced: Mapping[str, Any]) -> bool:
    """The login a renewal was made of, the sealed record `replaced`, is not the present one any more: the copy by its
    ID is another login, or this device knows of a newer one (`cache.superseded`)."""
    async with store_session(context.pool) as conn:
        copy = await subscriptions.cached(conn, record_id)
        if copy is not None and copy.state != (replaced["header"]["version"], cache.signature(replaced)):
            return True
        return await cache.superseded(conn, replaced)


async def hand_over(
    context: Any,
    record_id: str,
    version: int,
    token: str,
    expires_at: str | None = None,
    *,
    replaced: Mapping[str, Any] | None = None,
) -> None:
    """A renewal of this device (`quota.renewal`, module docstring): the new token of the shared subscription
    `sub-<record_id>` becomes the pool's entry with the identity of the record version that will hold it and its end
    (`expires_at`), and the sessions bound to it are provisioned at once. Without a pool, without that entry, with a
    token the pool would not take, or without the session area nothing happens: the pool reads the record once the hub
    has it. A token that expires within the margin is published to nobody (`operator.renewed`): the end it brings
    stays, so the former token of the entry is not handed out either, and the verified use of the record stays. Every
    hand-over to a pool marks its version (`operator.handed`), whatever its token is and whether the pool holds the
    entry, so no refresh publishes a lower version of the record (Review 2 of #2371 at 3ef3e7ad), unless the record was
    signed later than the login the renewal replaced, the sealed record `replaced`: that one was stored again.

    The hand-over is bound to that login, by its time and signature: once another one took its place on this device
    (`_overtaken`) neither the pool nor a session changes. That is decided under the pool's lock (`Pool.refreshing`), so
    no refresh opens the new login between the decision and the entry."""
    pool = operator.pool_for(context)
    service = running_service(context)
    name = operator.SHARED_PREFIX + record_id
    if pool is None:
        return
    async with pool.refreshing:
        if replaced is not None and await _overtaken(context, record_id, replaced):
            pool.log(f"runner.model hand_over_superseded id={record_id} version={version}")
            return
        operator.handed(pool, name, version, None if replaced is None else str(replaced["header"]["ts"]))
        if service is None or name not in pool.shared or operator.parse_token(token.encode()) is None:
            return
        if not operator.renewed(pool, name, operator.Entry((0, 0, version, 0), token), expires_at):
            return
    env = service.env
    for session in await live_sessions(env, set(service.tasks), RENEWED):
        if pool.bindings.get(session.id) == name:
            await refresh(env, session)


def platform_budget_spent(context: Any, org_id: str) -> bool:
    """The organization's daily platform budget (last desired state) is spent."""
    service = running_service(context)
    desired = None if service is None else service.env.desired
    return provision.budget_exhausted(provision.platform_budget(desired, org_id))


# -- a gateway without credential (guest restart) --------------------------------------------------------------------

REPROVISIONS = "_model_reprovisions"
COOLDOWN_S = 10.0
"""After a provisioning the guest's API process takes the credential with the session's next request; the records of
the requests it refused before (Claude Code retries `503`) are stale and change nothing for this long."""


@dataclass
class Reprovisions:
    """Per daemon: the running provisioning task and the time of the last provisioning of each session."""

    tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    done_at: dict[str, float] = field(default_factory=dict)


def reprovisions(context: Any) -> Reprovisions:
    found = getattr(context, REPROVISIONS, None)
    if isinstance(found, Reprovisions):
        return found
    created = Reprovisions()
    setattr(context, REPROVISIONS, created)
    return created


def credential_missing(env: SessionEnv, session: LocalSession) -> None:
    """The session's gateway reported `guest.error credential_missing` (its API process restarted and lost the
    credential, which lives in its memory only): provision it again at once, in a task of its own - never inside the
    journal's transaction, whose locks the failure path would wait for. One task per session at a time; a record
    within `COOLDOWN_S` of the last provisioning is stale (the guest is untrusted: it cannot force repeated
    decryption and provisioning)."""
    state = reprovisions(env.context)
    last = state.done_at.get(session.id)
    if session.id in state.tasks or (last is not None and env.clock() - last < COOLDOWN_S):
        return
    task = asyncio.ensure_future(reprovision(env, session.id))
    state.tasks[session.id] = task

    def done(finished: asyncio.Task[None]) -> None:
        state.tasks.pop(session.id, None)
        if not finished.cancelled() and finished.exception() is not None:
            _line(env, f"reprovision_failed session_id={session.id} error={type(finished.exception()).__name__}")

    task.add_done_callback(done)


async def reprovision(env: SessionEnv, session_id: str) -> None:
    """Drop the session's stamp and provision the credential it should have now. A deleted credential withdraws the
    session (`model_access_unavailable`); one that cannot be used right now (`KEEP`: platform key unreadable, record
    not opening or not fetched now) and a guest that does not take the same holder now leave the stamp dropped, so the
    next renewal provisions it; a failed delivery of another holder withdraws, as a renewal's does (`_undelivered`).
    Sessions whose start or stop runs, that were withdrawn or that are not in a renewed state are left alone."""
    service = running_service(env.context)
    found = provisions(env.context)
    async with session_lock(env.context, session_id):
        if service is not None and session_id in service.tasks:
            return
        async with env.transaction() as conn:
            session = await records.get(conn, session_id)
        if (
            session_id in found.withdrawn
            or session is None
            or session.state not in RENEWED
            or session.model_access is None
        ):
            return
        # the stamp is dropped, so the credential is delivered again; the holder the session's row keeps stays: a
        # `credential_missing` record proves nothing about what the guest holds now (the guest reports it more than
        # once, and a record older than the last delivery may be handled after it, also one queued behind a renewal),
        # so the last holder the guest may hold stays named, and a failed delivery of another holder withdraws
        # (`_undelivered`), as a renewal's does
        known = found.stamps.pop(session_id, None)
        read = read_order(env, session)
        wanted = await target(env, session, read)
        if session_id in found.withdrawn:
            return  # a purge of the record `target` fetched withdrew it meanwhile (`on_purge` under this lock)
        if wanted is None or (isinstance(wanted, str) and wanted in WITHDRAWALS):
            await _withdraw_marked(env, session, LOST if wanted is None else str(wanted))
            return
        if isinstance(wanted, str):
            await _not_now(env, session, known)
            return
        stamp, body = wanted
        assert body is not None  # no stamp: the body is built
        if await _deliver(env, session, stamp, body):
            found.stamps[session_id] = stamp
            orders.provisioned(env.context, session_id, stamp.operator, env.wall())
            reprovisions(env.context).done_at[session_id] = env.clock()
            note_order(env, await taken(env, session, stamp, read), stamp, read)
            revocation.provisioned(env.context, session_id, env.clock())
            _line(env, f"credential_reprovisioned session_id={session_id} access={stamp.access}")
            return
        await _undelivered(env, session, known, stamp)


async def _not_now(env: SessionEnv, session: LocalSession, known: Stamp | None) -> None:
    """`reprovision` of a session whose credential cannot be delivered now (`KEEP`; the caller holds its lock and
    dropped its stamp, `known`): deferred to the next renewal, unless the holder or the kind it holds is not known."""
    if known is None and await _unknown_holding(env, session):
        # the gateway lost its credential and the holder it may have held is not known (a delivery whose
        # outcome is not known, a session from before the holder was kept): no later renewal may guess it - a
        # further family's own login without an order would keep this state for good (`owner_target`). The
        # access is withdrawn: paused for its order, whose resume provisions under the start protocol, or
        # failed `model_access_unavailable`
        await _withdraw_marked(env, session, HOLDER_UNKNOWN)
        return
    _line(env, f"reprovision_deferred session_id={session.id}")


async def _unknown_holding(env: SessionEnv, session: LocalSession) -> bool:
    """The session's row names no known holder, or - on an owner's or the pool's access - a holder whose access kind
    is not known or is DFX access (`holding`): a renewal without an order keeps such a holder (`_held_session`) and
    never delivers it again, so a lost credential would stay lost for good (Review 2 of #2371 at 24fb8e53)."""
    held = await holding(env, session)
    if held.holder is None:
        return True
    return session.model_access != "platform" and held.kind in (None, "platform")

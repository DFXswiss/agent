"""Copied from src/agent_hub/log/wraps.py.

Wrap rules W1-W3 (04-crypto.md sections 4.2 and 6.3).

Entitlement (who may receive a scope key) is the current read right of the verified log: members of the org scope,
users with access to a workgroup (explicit, or inherited as admin, ADR-058) and devices assigned to it, and for the
`cred` scope of a user the owner plus devices assigned to any workgroup in which the owner has **explicit** access, in
any org in which the owner joined by its own entry, not by `admit` (section 2, ADR-007, ADR-058 section 1: the
inherited read of an admin does not spread credentials; ADR-060: an admission without consent does not either).
Decertified platform devices are passed as `excluded`. The owner's active agents (ADR-082) are credential readers in
every org in which the owner is an active member (consent concerns devices only), unless they are revoked
(`revoked_agents`: superseded by a higher generation of the same user that was added without `alongside`, or
removed by the user, an agent of the user or itself, in any of the verified logs; an agent added `alongside`
supersedes nobody, ADR-432); an org whose user entry (`genesis`/`accept`) was signed by a revoked agent gives no
consent - unless the user confirmed that membership explicitly (`trust`, signed by the user or by any of its agents
that is not revoked; section 9.1 as amended, ADR-432). `unconfirmed` names the orgs that wait for such a
confirmation. The `cred` scope of an **organization** (the org credential key of its company credentials and its
subscriptions, KM-35, ADR-078 as amended by ADR-1892) has as readers every active device assigned to a workgroup of
that org, every active admin of it and every agent of such an admin that is not revoked; a member that is no admin is
none. An active admin of the org wraps it like any reader.

Support (ADR-096): a person of the verifier's support roster is entitled to every epoch `1 <= e <= current` of a
workgroup released to support (`OrgState.support_reads`); the wrapper is a holder of that epoch from the org (support
persons never wrap). The roster is empty by default, so a verifier without it accepts no support recipient.

- W1: a principal may wrap a scope epoch for itself if it holds the key (it is entitled now; e.g. the self-wrap of
  the package keys after `accept`, section 5.2).
- W2: a holder may wrap for any principal that is entitled now. A holder of `(scope, scope_id, e)` is the creator
  of epoch e, a principal that could read the scope while e was current, or a principal entitled now (it may have
  received e by an earlier wrap; older epochs are wrapped "on request", section 5.10).
- W3: the hub stores a wrap only if W1/W2 hold for `wrapped_by` in its log state; recipients re-check and ignore
  violating wraps (`wrap_unauthorized`).

The epoch must exist: `1 <= e <= current`. The wrapper's signature (section 4.2) is checked first
(`signature_invalid`) under its key from an org in which it is active (else, for older wraps, from any org that knows
it); an unknown wrapper is `wrap_unauthorized`, and at the hub (`require_active`) also a removed one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import cast

from agent_runner.crypto import agent as agent_format
from agent_runner.crypto import sessionproof
from agent_runner.crypto import wrap as wrap_format
from agent_runner.crypto.encoding import b64u_decode, require_keys
from agent_runner.crypto.errors import fail
from agent_runner.crypto.log.state import DEVICE, ORG, USER, WG, OrgState, Principal, Roster
from agent_runner.crypto.log.verify import VerifiedLog

CRED = "cred"
WRAP_KEYS = frozenset({"scope", "scope_id", "epoch", "recipient_id", "wrap", "sig"})


@dataclass(frozen=True, order=True)
class WrapSlot:
    """`(scope, scope_id, epoch, recipient)`: the key of a stored wrap."""

    scope: str
    scope_id: str
    epoch: int
    recipient: str

    def to_json(self) -> dict[str, object]:
        """The API form (`GET /v1/orgs/{org}/catch-up`)."""
        return {"scope": self.scope, "scope_id": self.scope_id, "epoch": self.epoch, "recipient_id": self.recipient}


def _org_state(states: Iterable[OrgState], owner: str) -> OrgState | None:
    """The state of the org `owner` when the owner of a `cred` scope is an organization among `states`."""
    return next((state for state in states if state.org == owner), None)


def revoked_agents(states: Iterable[OrgState]) -> frozenset[str]:
    """Agents that are no agent of their user any more (ADR-082 section 9.1), judged over the verified states of
    several logs: superseded (an agent of the same user with a higher generation that was added without `alongside`
    exists in any state; ADR-432: an agent added `alongside` supersedes nobody) or removed by its user, an agent of
    its user or itself in any state. A removal by an admin only ends its membership in that org."""
    agents = [p for state in states for p in state.principals.values() if p.parent is not None]
    newest: dict[str, int] = {}
    for found in agents:
        if not found.alongside:
            newest[cast(str, found.parent)] = max(newest.get(cast(str, found.parent), 0), cast(int, found.gen))
    return frozenset(
        p.id for p in agents if cast(int, p.gen) < newest.get(cast(str, p.parent), 0) or p.removed_by_owner
    )


def require_full_agent(  # noqa: PLR0917 - whose act, by which agent, as of when
    state: OrgState,
    person: str,
    agent_id: str,
    renewal: object,
    now: datetime,
    passkeys: sessionproof.Passkeys,
    others: Iterable[OrgState] = (),
) -> Principal:
    """The agent `agent_id` of `person`, when a verifier that does not trust the hub may take its act as one of an agent
    with full access at `now`, its own clock (ADR-4880). Every such verifier calls this, whatever the hub says:

    - the verified log `state` names it as an active agent of this active person with the kind of access `full` (a log
      that proves no kind never passes), and no log of the person, this one or one of `others`, says it is revoked
      (`revoked_agents`): else `log_rights`;
    - `renewal` is the person's, for this agent and its key, and not over (`agent.require_fresh`): a hub that keeps a
      revocation back gains `agent.FRESH_SECONDS` at most. `passkeys` are those of the person in the verifier's own
      configuration: an agent that holds its person's identity cannot sign a renewal without one of them.

    The caller then checks the agent's signature over the act under the key of the answer."""
    found, user = state.member(agent_id), state.member(person)
    if found is None or user is None or found.parent != person or found.access != agent_format.ACCESS_FULL:
        fail("log_rights")
    if agent_id in revoked_agents([state, *others]):
        fail("log_rights")
    agent_format.require_fresh(
        b64u_decode(user.sig),
        renewal,
        agent_id=agent_id,
        agent_sig=b64u_decode(found.sig),
        gen=found.gen,
        now=now,
        passkeys=passkeys,
        user_id=person,
    )
    return found


def anchored(member: Principal, revoked: frozenset[str]) -> bool:
    """The user's membership gives consent (ADR-082 section 9.1 as amended): joined by its own key, or by an agent that
    is not revoked, or confirmed explicitly by the user (`trust`, its `anchors`: the user, or any of its agents that is
    not revoked - with several agents, ADR-432, one revoked signer does not withdraw the confirmation of another). A
    re-pairing, an agent adding itself or a clean-up never confirms; only the person does, org by org."""
    joined = member.join_agent
    return joined is None or joined not in revoked or any(anchor not in revoked for anchor in member.anchors)


def unconfirmed(states: Iterable[OrgState], owner: str) -> list[str]:
    """The orgs among `states` in which the user `owner` joined by its own entry through an agent that is revoked
    since and has not confirmed its membership (`trust` by the user or by any of its agents that is not revoked, over
    every agent of the user in `states`, ADR-432): their devices are no readers of its `CK` until it does."""
    known = list(states)
    revoked = revoked_agents(known)
    return sorted(
        state.org
        for state in known
        if (member := state.member(owner)) is not None
        and member.kind == USER
        and member.consented
        and not anchored(member, revoked)
    )


def cred_readers(states: Iterable[OrgState], owner: str, excluded: Iterable[str] = ()) -> frozenset[str]:
    """For a user: the owner, its active agents that are not revoked, and every active device assigned to a workgroup
    in which the owner has explicit access, over all orgs in which the owner joined by its own entry (an org that
    admitted the owner without its consent gets no credential key, ADR-060), signed by itself or by an agent that is
    not revoked (ADR-082), or confirmed by the owner since (`anchored`, ADR-082 section 9.1 as amended). For an
    organization among `states`: every active device assigned to a workgroup of it, every active admin of it and every
    agent of such an admin that is not revoked (KM-35 as amended by ADR-1892)."""
    skip, known = set(excluded), list(states)
    org = _org_state(known, owner)
    revoked = revoked_agents(known)
    if org is not None:
        devices = {
            device.id
            for device in org.principals.values()
            if device.kind == DEVICE and device.id not in skip and org.device_wgs(device.id)
        }
        admins = {admin for admin in org.admins() if org.principals[admin].kind == USER}
        agents = {agent.id for admin in admins for agent in org.agents_of(admin) if agent.id not in revoked}
        return frozenset(devices | admins | agents)
    found = {owner}
    for state in known:
        member = state.member(owner)
        if member is None:
            continue
        found.update(agent.id for agent in state.agents_of(owner) if agent.id not in revoked)
        if not member.consented or not anchored(member, revoked):
            continue
        for device in state.principals.values():
            eligible = any(state.explicit_access(owner, wg) is not None for wg in state.device_wgs(device.id))
            if device.kind == DEVICE and device.id not in skip and eligible:
                found.add(device.id)
    return frozenset(found)


def may_wrap(
    log: VerifiedLog, slot: WrapSlot, wrapped_by: str, excluded: Iterable[str] = (), roster: Roster | None = None
) -> bool:
    """W1/W2 for an `org` or `wg` scope of this log; `roster` the support persons (ADR-096)."""
    return wrappable(log, wrapped_by, excluded, roster)(slot)


def wrappable(
    log: VerifiedLog, wrapped_by: str, excluded: Iterable[str] = (), roster: Roster | None = None
) -> Callable[[WrapSlot], bool]:
    """`may_wrap` for many slots of one wrapper: the readers of a scope and the epochs of it the wrapper held are
    worked out once per scope, not once per slot (a new admin lacks every epoch of every workgroup, ADR-1191)."""
    state, skip = log.state, frozenset(excluded)

    @cache
    def readers(scope: str, scope_id: str) -> frozenset[str]:
        return frozenset(state.readers(scope, scope_id, skip))

    @cache
    def held(scope: str, scope_id: str) -> frozenset[int]:
        return log.held_epochs(wrapped_by, scope, scope_id)

    def allowed(slot: WrapSlot) -> bool:
        scope = (slot.scope, slot.scope_id)
        if slot.scope not in (ORG, WG) or not 1 <= slot.epoch <= state.epoch(*scope):
            return False
        member = slot.recipient in readers(*scope)
        if not member and not (slot.scope == WG and state.support_reads(roster or {}, slot.recipient, slot.scope_id)):
            return False
        # W1 only for a reader of the log: a support person never wraps, not even for itself
        if member and wrapped_by == slot.recipient:
            return True
        return wrapped_by in readers(*scope) or slot.epoch in held(*scope)

    return allowed


def may_wrap_cred(
    states: Sequence[OrgState], slot: WrapSlot, wrapped_by: str, current_epoch: int, excluded: Iterable[str] = ()
) -> bool:
    """W1/W2 for the `cred` scope of user or organization `slot.scope_id` (its epochs live outside the membership
    logs); for an organization an active admin of it may wrap as well."""
    readers = cred_readers(states, slot.scope_id, excluded)
    org = _org_state(states, slot.scope_id)
    admin = org is not None and org.is_admin(wrapped_by)
    return (
        slot.scope == CRED
        and 1 <= slot.epoch <= current_epoch
        and slot.recipient in readers
        and (wrapped_by == slot.recipient or wrapped_by in readers or admin)
    )


def _signer(states: Sequence[OrgState], principal: str, require_active: bool) -> bytes:
    """The wrapper's key: from an org in which it is active, else (readers re-checking an older wrap) from any org
    that knows it; `require_active` (the hub storing a new wrap) refuses removed wrappers."""
    active = [state.member(principal) for state in states]
    known = [found for found in active if found is not None]
    if not known and not require_active:
        known = [state.principals[principal] for state in states if principal in state.principals]
    if not known:
        fail("wrap_unauthorized")
    return b64u_decode(known[0].sig)


def _slot_and_signature(wrap: object, wrapped_by: str, states: Sequence[OrgState], require_active: bool) -> WrapSlot:
    data = require_keys(wrap, WRAP_KEYS)
    if not isinstance(data["epoch"], int) or isinstance(data["epoch"], bool):
        fail("header_invalid")
    slot = WrapSlot(
        cast(str, data["scope"]), cast(str, data["scope_id"]), data["epoch"], cast(str, data["recipient_id"])
    )
    signer = _signer(states, wrapped_by, require_active)
    wrap_format.verify_wrap(
        signer,
        scope=slot.scope,
        scope_id=slot.scope_id,
        epoch=slot.epoch,
        recipient=slot.recipient,
        wrap=cast(str, data["wrap"]),
        signature=cast(str, data["sig"]),
    )
    return slot


def check_wrap(
    wrap: object,
    wrapped_by: str,
    log: VerifiedLog,
    excluded: Iterable[str] = (),
    *,
    require_active: bool = False,
    roster: Roster | None = None,
) -> WrapSlot:
    """W3 for an `org`/`wg` wrap `{scope, scope_id, epoch, recipient_id, wrap, sig}` created by `wrapped_by`.

    The hub passes `require_active=True` (a removed principal stores no wraps); recipients re-checking stored wraps
    leave it False, so a wrap stays valid after its wrapper was removed. `roster`: the support persons (ADR-096)."""
    slot = _slot_and_signature(wrap, wrapped_by, [log.state], require_active)
    if not may_wrap(log, slot, wrapped_by, excluded, roster):
        fail("wrap_unauthorized")
    return slot


def check_cred_wrap(
    wrap: object,
    wrapped_by: str,
    logs: Sequence[VerifiedLog],
    current_epoch: int,
    excluded: Iterable[str] = (),
    *,
    require_active: bool = False,
) -> WrapSlot:
    """W3 for a `cred` wrap; `logs` are the verified logs of the owner's orgs (for an organization: its own log),
    `current_epoch` the owner's current `cred` epoch."""
    states = [log.state for log in logs]
    slot = _slot_and_signature(wrap, wrapped_by, states, require_active)
    if not may_wrap_cred(states, slot, wrapped_by, current_epoch, excluded):
        fail("wrap_unauthorized")
    return slot

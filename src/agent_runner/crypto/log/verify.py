"""Copied from src/agent_hub/log/verify.py.

Membership-log verification L1-L10 and the state transition of every entry type (04-crypto.md sections 4.7, 6.1).

After Spike D `keyflow.verify_log`/`_apply`, extended to every entry type of section 4.7. Each entry is checked
against the state **before** it, in this order (the same in every implementation):

1. format (`entries.check_log_entry`: `header_invalid`, `log_type`, `non_ascii`);
2. L1 `seq` gapless from 0 (`log_chain`; the first entry of a hub append: `seq_conflict`), `org` unchanged
   (`log_chain`); L2 `prev` = hash of the previous entry (`log_chain`);
3. L3 `genesis` exactly at `seq` 0 (`log_genesis`), `subject == by`, `pub.sig` = the pinned founder key and `sig`
   valid under it (`log_genesis`);
4. `accept`: the invitation exists (`invite_not_in_log`), is not revoked (`invite_revoked`; one that ended with its
   creator's admin right only with `now`, below), L7 not yet accepted
   (`invite_consumed`), not expired at hub receipt (`invite_expired`, only with `now`), then `by == subject`, kind as
   invited, subject not an active member (a former member of the same kind may rejoin; a user with its earlier
   identity keys), `sig` under `pub.sig` and `inv_sig` under `pk_inv` (`log_accept`);
5. every other type: L4 `by` known and `sig` valid under its key as known before the entry (`log_signature`);
   L8 `by` not removed (`log_rights`);
6. L5 the type rule of section 4.7 (`log_rights`; `last_admin`; `invite_*` for `invite_revoke`);
   L6 `rotate.epoch == current + 1` and `wg_create.epoch == 1` (`log_epoch`). `admit` (ADR-060): by an admin, every
   workgroup writable and not the default one (`log_rights`), then the subject not an active principal (a former user
   with the same identity keys may be admitted again), the subject's identity anchored at `platform_seq` with
   `id_sig` and the admitting admin's identity (its keys in the state before the entry) at `by_platform_seq` with
   `by_id_sig` (`PlatformState.identity_anchored`; without platform state refused) (`log_admit`). The admitted user
   has not consented (`Principal.consented`): devices of this org are no recipients of its credential key.

An invitation ends with its creator's admin right: `invite` records its creator (`acting(by)`: an agent's user); a
`remove` of that user and a `role` that takes the admin role from it revoke every invitation it created that is still
open (`revoked_seq` = the `seq` of that entry, `creator_ended`). The hub refuses a later `accept` or `invite_revoke` of
it (`invite_revoked`, only with `now`), while a reader replaying a log written before this rule accepts both (history
stays valid): such an `invite_revoke` keeps the `seq` of the end and makes it final as any revocation, so every reader
refuses a later `accept` (`creator_ended` false).

Agents (ADR-082, `log_agent` for the agent rules): `genesis`/`accept` with the member `agent` are signed by the agent's
key (`log_genesis`/`log_accept` otherwise; `inv_sig` unchanged) and add the agent; `agent_add` is signed by its user
(`by == user`, L4/L8 as usual) or by the agent itself (`by == subject`, under `pub.sig` from the body). The agent rule
(`log_agent`): `user` is an active user member; `by` is the user or the subject; the subject is no principal of the
org, except an agent of the same user with the same keys and generation that was removed with its user; `cert` is
valid under the user's signing key in the state before the entry. The generation and the effect depend on
`alongside` (ADR-432):

- without it (the form of ADR-082 before ADR-432): `gen` is greater than the generation of every other agent of the
  user in the log, and every active agent of the user is replaced (removed at the same `seq`); `cert` must be of the
  form of ADR-082 (`v: 1`);
- with `alongside: true`: `gen` differs from the generation of every other agent of the user in the log and is greater
  than the generation of every agent of the user added without `alongside` (an agent such an entry superseded never
  comes back); no other agent is touched, so a user has any number of active agents. `cert` may be of either form
  (`v: 1` or `v: 2`).
- an entry the agent writes itself (`agent_add` with `by == subject`, or the `agent` member of `genesis`/`accept`,
  signed by the agent's key) with `alongside`: `gen` is in addition greater than the generation of every agent of the
  user in the log; an older agent is added only by its user.
- the kind of access (ADR-4880): an entry with `alongside` may state `access` (`full` or `session`); `cert` must then
  be the certificate of that kind (`v: 3`), which is valid in no other entry. `agent_access {subject, access}`, signed
  by the user's own key, states or changes the kind of an active agent (`log_rights` for anybody else, `log_agent` for
  the kind it already has); an agent that comes back needs the kind its user signed last. Without either the log proves
  no kind (`Principal.access` None).
- an agent that another agent confirmed (ADR-5003): an entry with `access` may carry `chain`, the agents between the
  user and the new one (`Principal.via`). `cert` is then the certificate the last of them signed (`v: 4`), and the chain
  leads back to the user's own signature, each agent in it with full access (`_chain_valid`). That last agent may
  write the `agent_add` itself (`by`), like the user. Whoever removes an agent as its owner removes every agent it
  confirmed at the same `seq`, and none of them comes back; a removal by an admin leaves them.

An agent authors every other entry with the rights of its user (`OrgState.acting`); `remove` of a user removes all its
active agents at the same `seq`; an agent is removed by itself (leaving), its user (or one of the user's agents) or an
admin; `remove`/`role` by a principal whose subject is the author's user counts as the user leaving or demoting itself
(`rotation.self_owed`). `trust {subject}` (ADR-082 section 9.1 as amended): the user (or any of its active agents,
`acting(by) == subject`) confirms its membership in this org explicitly; the entry's signer joins the user's `anchors`
(each signer once, in the order of their first `trust`), except that the user's own confirmation already covers
everything (a later `trust` by an agent, e.g. a superseded one still active in this log, changes nothing);
`log_rights` for anybody else, or a subject that is no active user member. Nothing else anchors. With several agents
(ADR-432) the confirmation of each signer counts on its own: the revocation of one of them withdraws only its own.
When a user (or its agent) removes its agent, or an `agent_add` replaces it, the R of that agent is owed by the user
(`OrgState.agent_owed`): the user or any of its active agents may `rotate` those scopes without the admin or write
right; a `rotate` clears the scope from `agent_owed` and from `pending`. The R of a removed agent does not shrink
because other agents of its user stay: it held the keys itself.

Support (ADR-096): `support_grant {wg, access}` by an active admin or a user with effective `write` on the workgroup
(`OrgState.can_release`, an agent with its user's rights), the workgroup writable and the access different from the
active release; `support_revoke {wg}` by the same principals while a release is active (archived workgroups
included). Both `log_rights` otherwise. The revocation owes the rotation of the workgroup (`rotation.lost`).

Platform devices (ADR-471, E-50): a `device_assign_org` with `by == device` by a device that was never a principal of
the org, or that joined it by itself and has lost that assignment since (`device_unassign_org`, also the one an admin
client sends when the org lost platform access; an admin's `remove` keeps it out for good, an admin's assignment ends
`self_joined`), is the device joining by itself (`platform_join`): L4 under the signing key of the certification its
`platform_seq` names in the verifier's platform state (`log_signature` without one); at the hub also platform access
and a still valid certification (`log_rights`). Every other `device_assign_org` stays an admin entry.

`now` (hub receipt time) switches on the checks that only the hub can make at append time: invitation expiry, the
`accept` and the `invite_revoke` of an invitation that ended with its creator's admin right and,
for `device_assign` of a platform device, that the org has platform access (ADR-026, the hub answers
`platform_access_denied` before; here `log_rights` as backstop) and that the certification named by `platform_seq`
is still valid. A reader replaying the log checks neither (history stays valid). L9/L10 are `entries.check_extends`
and `require_lh` below.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast

from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.encoding import b64u_decode, parse_time
from agent_runner.crypto.errors import CryptoError, fail
from agent_runner.crypto.log import rotation
from agent_runner.crypto.log.entries import Head, check_log_entry, entry_hash, log_text, signature_valid
from agent_runner.crypto.log.platform import PlatformState
from agent_runner.crypto.log.state import (
    ADMIN,
    AGENT,
    DEVICE,
    ORG,
    USER,
    WG,
    WRITE,
    Invite,
    OrgState,
    Principal,
    Scope,
    Workgroup,
)

Body = dict[str, object]


def _signer(body: Body, own: str) -> str:
    """The key that signs a `genesis`/`accept`: the agent's when the entry carries an `agent` member."""
    agent = cast(dict[str, dict[str, str]] | None, body.get("agent"))
    return own if agent is None else agent["pub"]["sig"]


def _chain_valid(state: OrgState, parent: Principal, agent: Body) -> bool:
    """The certificate of an agent that another agent confirmed (ADR-5003, `agent.chained_access`) and its chain: the
    entry states the kind the certificate names, and every agent of the chain that this log knows is the same agent of
    the same user, with full access and not revoked. One this log does not know is proven by the chain alone: an agent
    may join an organization its confirming agent was never in."""
    chain = cast(list[dict[str, Any]], agent["chain"])
    for link in chain:
        known = state.principals.get(link["id"])
        if known is None:
            continue
        same = (known.parent, known.gen, known.kem, known.sig) == (
            parent.id,
            link["gen"],
            link["pub"]["kem"],
            link["pub"]["sig"],
        )
        if not same or known.access != agent_format.ACCESS_FULL or known.removed_by_owner:
            return False
    try:
        access = agent_format.chained_access(
            b64u_decode(parent.sig),
            agent["cert"],
            chain,
            agent_id=cast(str, agent["id"]),
            pub=agent["pub"],
            user_id=parent.id,
            gen=agent["gen"],
            stated=chain[0]["id"] in state.principals,  # full access there, as just read
        )
    except CryptoError:
        return False
    return access == agent["access"]


def _cert_valid(user_sig: str, agent: Body, user: str, *, alongside: bool) -> bool:
    """The user's certificate of the agent: a certificate of the current form (`v: 2`, ADR-432) only in an entry that
    adds its agent `alongside`, one of the form of ADR-082 (`v: 1`) in either form of the entry. An entry that states
    a kind of access (ADR-4880) needs the certificate of exactly that kind (`v: 3`), and such a certificate is valid
    only there, so no entry can hide or change the kind the user signed."""
    agent_id, pub, gen, access = cast(str, agent["id"]), agent["pub"], agent["gen"], agent.get("access")
    if access is not None:
        texts = [agent_format.cert_text(agent_id, pub, user, gen, agent_format.CERT_VERSION_ACCESS, access)]
    else:
        versions = agent_format.CERT_VERSIONS if alongside else (agent_format.CERT_VERSION_REPLACING,)
        texts = [agent_format.cert_text(agent_id, pub, user, gen, version) for version in versions]
    return any(signature_valid(b64u_decode(user_sig), agent["cert"], text) for text in texts)


def _add_agent(state: OrgState, user: str, agent: Body, seq: int, *, by_agent: bool) -> OrgState:
    """The agent rule of ADR-082 sections 1 and 9.1 and ADR-432 (`log_agent`): without `alongside` the new agent
    replaces every active agent of the user, with it the user's other agents stay. An entry written by the agent
    itself (`by_agent`: an `agent_add` with `by == subject`, or the `agent` member of `genesis`/`accept`) adds it
    `alongside` only above the generation of every agent of the user in the log; below, only the user or the agent that
    confirmed it (ADR-5003) adds it."""
    agent_id, gen, pub = cast(str, agent["id"]), cast(int, agent["gen"]), cast(dict[str, str], agent["pub"])
    alongside = agent.get("alongside") is True
    parent = state.member(user)
    former = state.principals.get(agent_id)
    # a new agent, or the same agent (keys, generation) coming back after it was removed together with its user
    keys = (pub["kem"], pub["sig"])
    allowed = former is None or (
        former.removed_with_user and former.parent == user and former.gen == gen and (former.kem, former.sig) == keys
    )
    # the kind its user last signed stays (ADR-4880): an older certificate of another kind never brings it back
    access = cast(str | None, agent.get("access"))
    allowed = allowed and (former is None or former.access in (None, access))
    others = [p for p in state.principals.values() if p.parent == user and p.id != agent_id]
    if alongside and not by_agent:  # a generation is never reused and never older than a replacing agent
        ordered = all(gen != p.gen and (p.alongside or gen > cast(int, p.gen)) for p in others)
    else:  # the form of ADR-082, and an agent adding itself: above every other agent of the user in the log
        ordered = all(gen > cast(int, p.gen) for p in others)
    valid = (
        parent is not None
        and parent.kind == USER
        and allowed
        and ordered
        and (
            _chain_valid(state, parent, agent)
            if "chain" in agent
            else _cert_valid(parent.sig, agent, user, alongside=alongside)
        )
    )
    if not valid:
        fail("log_agent")
    principals = dict(state.principals)
    replaced = [] if alongside else state.agents_of(user)
    for found in replaced:
        principals[found.id] = replace(found, removed_seq=seq)
    # an agent that comes back keeps the mark of its first entry: one added in the older form superseded the agents
    # below it, and its return `alongside` does not take that back (ADR-432 section 1, `wraps.revoked_agents`)
    marked = alongside and (former is None or former.alongside)
    principals[agent_id] = Principal(
        agent_id,
        AGENT,
        AGENT,
        pub["kem"],
        pub["sig"],
        seq,
        parent=user,
        gen=gen,
        alongside=marked,
        access=access,
        via=_via(agent),
    )
    after = replace(state, principals=principals)
    owed = frozenset(scope for found in replaced for scope in rotation.required_set(state, after, found.id))
    return _owe(after, owed, user) if owed else after


def _via(agent: Body) -> tuple[str, ...]:
    """The agents between the user and the agent an entry adds (`Principal.via`)."""
    return tuple(link["id"] for link in cast(list[dict[str, Any]], agent.get("chain", [])))


def _owe(state: OrgState, scopes: frozenset[Scope], user: str) -> OrgState:
    """The rotation of `scopes` is owed by `user`, who removed or replaced its agent (ADR-082 section 4)."""
    return replace(state, agent_owed={**state.agent_owed, **dict.fromkeys(scopes, user)})


def _join_agent(state: OrgState, body: Body, seq: int) -> OrgState:
    """The optional `agent` member of `genesis`/`accept`: added, and recorded as the signer of the user's entry."""
    agent = cast(Body | None, body.get("agent"))
    if agent is None:
        return state
    user = cast(str, body["subject"])
    after = _add_agent(state, user, agent, seq, by_agent=True)  # the agent's key signs the entry
    joined = replace(after.principals[user], join_agent=cast(str, agent["id"]))
    return replace(after, principals={**after.principals, user: joined})


def _genesis(body: Body, entry: Body, founder: str) -> OrgState:
    pub = cast(dict[str, str], body["pub"])
    valid = (
        body["subject"] == body["by"]
        and pub["sig"] == founder
        and signature_valid(b64u_decode(_signer(body, founder)), entry["sig"], log_text(body))
    )
    if not valid:
        fail("log_genesis")
    org, wg, user = cast(str, body["org"]), cast(str, body["default_wg"]), cast(str, body["by"])
    state = OrgState(
        org=org,
        founder=founder,
        default_wg=wg,
        private=cast(bool, body["private"]),
        seq=0,
        head="",
        principals={user: Principal(user, USER, ADMIN, pub["kem"], pub["sig"], 0)},
        invites={},
        workgroups={wg: Workgroup(wg, True, 0)},
        access={},
        assignments={},
        epochs={(ORG, org): 1, (WG, wg): 1},
        epoch_authors={(ORG, org, 1): user, (WG, wg, 1): user},
    )
    return _join_agent(state, body, 0)


def _accept(state: OrgState, body: Body, entry: Body, seq: int, now: datetime | None) -> OrgState:
    invite = state.invites.get(cast(str, body["invite_id"]))
    if invite is None:
        fail("invite_not_in_log")
    # an invitation that ended with its creator's admin right: refused at the hub, kept in a replayed history
    if invite.revoked_seq is not None and (now is not None or not invite.creator_ended):
        fail("invite_revoked")
    if invite.accepted_seq is not None:
        fail("invite_consumed")
    if now is not None and now >= parse_time(invite.expires):
        fail("invite_expired")
    subject = cast(str, body["subject"])
    pub = cast(dict[str, str], body["pub"])
    former = state.principals.get(subject)
    text = log_text(body)
    rejoin_valid = former is None or (
        not former.active
        and former.kind == invite.kind
        # a user's identity never changes (section 4.7: `pub` equals the registered identity)
        and (former.kind == DEVICE or (former.kem, former.sig) == (pub["kem"], pub["sig"]))
    )
    valid = (
        body["by"] == subject
        and body["kind"] == invite.kind
        and rejoin_valid
        and signature_valid(b64u_decode(_signer(body, pub["sig"])), entry["sig"], text)
        and signature_valid(b64u_decode(invite.pk_inv), entry["inv_sig"], text)
    )
    if not valid:
        fail("log_accept")
    role = cast(str, invite.role) if invite.kind == USER else DEVICE
    principal = Principal(subject, invite.kind, role, pub["kem"], pub["sig"], seq)
    access, assignments = dict(state.access), dict(state.assignments)
    for wg, level in invite.wgs.items():
        if invite.kind == USER:
            access[(subject, wg)] = level
        else:
            assignments[(subject, wg)] = seq
    after = replace(
        state,
        principals={**state.principals, subject: principal},
        invites={**state.invites, invite.invite_id: replace(invite, accepted_seq=seq)},
        access=access,
        assignments=assignments,
    )
    return _join_agent(after, body, seq)


def _admit(state: OrgState, body: Body, seq: int, ctx: _Context) -> OrgState:
    subject, role, by = cast(str, body["subject"]), cast(str, body["role"]), cast(str, body["by"])
    pub, wgs = cast(dict[str, str], body["pub"]), cast(dict[str, str], body["wgs"])
    _rights(all(state.writable(wg) and wg != state.default_wg for wg in wgs))
    former = state.principals.get(subject)
    rejoin_valid = former is None or (
        not former.active and former.kind == USER and (former.kem, former.sig) == (pub["kem"], pub["sig"])
    )
    author = state.principals[state.acting(by)]  # an agent admits with its user's anchor
    platform, current = ctx.platform, ctx.now is not None
    anchored = platform is not None and (
        platform.identity_anchored(cast(int, body["platform_seq"]), subject, pub, body["id_sig"], current=current)
        and platform.identity_anchored(
            cast(int, body["by_platform_seq"]),
            author.id,
            {"kem": author.kem, "sig": author.sig},
            body["by_id_sig"],
            current=current,
        )
    )
    if not (rejoin_valid and anchored):
        fail("log_admit")
    principal = Principal(subject, USER, role, pub["kem"], pub["sig"], seq, consented=False)
    return replace(
        state,
        principals={**state.principals, subject: principal},
        access={**state.access, **{(subject, wg): level for wg, level in wgs.items()}},
    )


def _rights(allowed: bool) -> None:
    if not allowed:
        fail("log_rights")


def _invite(state: OrgState, body: Body, seq: int) -> OrgState:
    wgs = cast(dict[str, str], body["wgs"])
    user = body["kind"] == USER
    _rights(
        body["invite_id"] not in state.invites
        and all(state.writable(wg) and not (user and wg == state.default_wg) for wg in wgs)
    )
    invite = Invite(
        invite_id=cast(str, body["invite_id"]),
        pk_inv=cast(str, body["pk_inv"]),
        kind=cast(str, body["kind"]),
        role=cast(str | None, body.get("role")),
        wgs=dict(wgs),
        expires=cast(str, body["expires"]),
        seq=seq,
        created_by=state.acting(cast(str, body["by"])),
    )
    return replace(state, invites={**state.invites, invite.invite_id: invite})


def _end_invites(state: OrgState, user: str, seq: int) -> OrgState:
    """`user` lost its admin right at `seq` (`remove`, demotion): every invitation it created that is still open is
    revoked at `seq` (module docstring)."""
    ended = {
        invite.invite_id: replace(invite, revoked_seq=seq, creator_ended=True)
        for invite in state.invites.values()
        if invite.created_by == user and invite.revoked_seq is None and invite.accepted_seq is None
    }
    return replace(state, invites={**state.invites, **ended}) if ended else state


def _invite_revoke(state: OrgState, body: Body, seq: int, now: datetime | None) -> OrgState:
    invite = state.invites.get(cast(str, body["invite_id"]))
    if invite is None:
        fail("invite_not_in_log")
    if invite.accepted_seq is not None:
        fail("invite_consumed")
    if invite.revoked_seq is not None:
        # an invitation that ended with its creator's admin right: refused at the hub; replayed, the revocation makes
        # the end final, so a later accept is refused by every reader (module docstring)
        if now is None and invite.creator_ended:
            return replace(state, invites={**state.invites, invite.invite_id: replace(invite, creator_ended=False)})
        fail("invite_revoked")
    return replace(state, invites={**state.invites, invite.invite_id: replace(invite, revoked_seq=seq)})


def _role(state: OrgState, body: Body, seq: int) -> OrgState:
    principal = state.member(cast(str, body["subject"]))
    if principal is None or principal.kind != USER or principal.role == body["role"]:
        fail("log_rights")
    if principal.role == ADMIN and state.admins() == [principal.id]:
        fail("last_admin")
    after = replace(state, principals={**state.principals, principal.id: replace(principal, role=str(body["role"]))})
    if principal.role == ADMIN:  # a demotion ends the invitations of the former admin
        after = _end_invites(after, principal.id, seq)
    if rotation.self_owed(state, body):
        # self-demotion: like leaving, the subject cannot rotate what it no longer reads (ADR-058 section 3)
        after = replace(after, pending=after.pending | rotation.lost(state, after, body))
    return after


def _wg_create(state: OrgState, body: Body, seq: int) -> OrgState:
    wg, by = cast(str, body["wg"]), cast(str, body["by"])
    _rights(wg not in state.workgroups and wg != state.org)
    if body["epoch"] != 1:
        fail("log_epoch")
    return replace(
        state,
        workgroups={**state.workgroups, wg: Workgroup(wg, False, seq)},
        access={**state.access, (state.acting(by), wg): WRITE},
        epochs={**state.epochs, (WG, wg): 1},
        epoch_authors={**state.epoch_authors, (WG, wg, 1): by},
    )


def _wg_archive(state: OrgState, body: Body, seq: int) -> OrgState:
    wg = cast(str, body["wg"])
    _rights(state.writable(wg) and wg != state.default_wg)
    return replace(state, workgroups={**state.workgroups, wg: replace(state.workgroups[wg], archived_seq=seq)})


def _grant(state: OrgState, body: Body) -> OrgState:
    subject, wg = cast(str, body["subject"]), cast(str, body["wg"])
    found = state.member(subject)
    _rights(
        found is not None
        and found.kind == USER
        and state.writable(wg)
        and wg != state.default_wg
        and state.access.get((subject, wg)) != body["access"]
    )
    return replace(state, access={**state.access, (subject, wg): cast(str, body["access"])})


def _support_grant(state: OrgState, body: Body, seq: int) -> OrgState:
    wg, by, access = cast(str, body["wg"]), cast(str, body["by"]), cast(str, body["access"])
    _rights(state.writable(wg) and state.can_release(by, wg) and state.support_release(wg) != access)
    return replace(state, support={**state.support, wg: (access, seq)})


def _support_revoke(state: OrgState, body: Body) -> OrgState:
    wg, by = cast(str, body["wg"]), cast(str, body["by"])
    _rights(wg in state.support and state.can_release(by, wg))
    return replace(state, support={key: value for key, value in state.support.items() if key != wg})


def _ungrant(state: OrgState, body: Body) -> OrgState:
    key = (cast(str, body["subject"]), cast(str, body["wg"]))
    _rights(state.member(key[0]) is not None and key in state.access)
    access = dict(state.access)
    del access[key]
    return replace(state, access=access)


@dataclass(frozen=True)
class _Context:
    platform: PlatformState | None
    now: datetime | None
    platform_access: bool


def _platform_device(state: OrgState, body: Body, seq: int, ctx: _Context) -> Principal:
    device = cast(str, body["device"])
    cert = None if ctx.platform is None else ctx.platform.certification(cast(int, body["platform_seq"]))
    if cert is None or cert.device != device:
        fail("log_rights")
    # at the hub: the org has platform access (ADR-026) and this certification is still valid
    _rights(ctx.now is None or (ctx.platform_access and cast(PlatformState, ctx.platform).valid(cert.seq)))
    found = state.member(device)
    if found is not None:
        _rights(found.platform_seq == cert.seq)
        # an admin's assignment: the device no longer serves the org only by its own join (ADR-471)
        return replace(found, self_joined=False)
    return Principal(device, DEVICE, DEVICE, cert.kem, cert.sig, seq, platform_seq=cert.seq)


def _assignable(state: OrgState, body: Body, seq: int, ctx: _Context) -> Principal:
    """The device of a `device_assign`/`device_assign_org`: a certified platform device (with `platform_seq`) or an
    active org device."""
    if "platform_seq" in body:
        return _platform_device(state, body, seq, ctx)
    found = state.member(cast(str, body["device"]))
    if found is None or found.kind != DEVICE or found.platform_seq is not None:
        fail("log_rights")
    return found


def _device_assign(state: OrgState, body: Body, seq: int, ctx: _Context) -> OrgState:
    device, wg = cast(str, body["device"]), cast(str, body["wg"])
    _rights(state.writable(wg) and (device, wg) not in state.assignments and device not in state.org_assignments)
    principal = _assignable(state, body, seq, ctx)
    return replace(
        state,
        principals={**state.principals, device: principal},
        assignments={**state.assignments, (device, wg): seq},
    )


def _device_unassign(state: OrgState, body: Body) -> OrgState:
    key = (cast(str, body["device"]), cast(str, body["wg"]))
    _rights(state.member(key[0]) is not None and key in state.assignments)
    assignments = dict(state.assignments)
    del assignments[key]
    return replace(state, assignments=assignments)


def _device_assign_org(state: OrgState, body: Body, seq: int, ctx: _Context) -> OrgState:
    device = cast(str, body["device"])
    _rights(device not in state.org_assignments)
    principal = _assignable(state, body, seq, ctx)
    return replace(
        state,
        principals={**state.principals, device: principal},
        org_assignments={**state.org_assignments, device: seq},
    )


def _device_unassign_org(state: OrgState, body: Body) -> OrgState:
    device = cast(str, body["device"])
    _rights(state.org_assigned(device))
    return replace(state, org_assignments={key: value for key, value in state.org_assignments.items() if key != device})


def _remove(state: OrgState, body: Body, seq: int) -> OrgState:
    subject, by = cast(str, body["subject"]), cast(str, body["by"])
    found = state.member(subject)
    # the subject itself, the user through its agent, the user (or its agent) removing its agent, or an admin
    if found is None or not (state.acting(by) in (subject, found.parent) or state.is_admin(by)):
        fail("log_rights")
    if found.role == ADMIN and state.admins() == [subject]:
        fail("last_admin")
    # an agent removed by its user, the user's agent or itself is revoked in every log (`wraps.revoked_agents`)
    by_owner = found.parent is not None and state.acting(by) == found.parent
    principals = {**state.principals, subject: replace(found, removed_seq=seq, removed_by_owner=by_owner)}
    if by_owner:  # an agent ends with every agent between it and its user (ADR-5003), for good
        for agent in [found for found in principals.values() if subject in found.via]:
            ended = seq if agent.removed_seq is None else agent.removed_seq
            principals[agent.id] = replace(agent, removed_seq=ended, removed_by_owner=True)
    for agent in state.agents_of(subject):  # "with its user" (ADR-082 section 9.2), every one of them (ADR-432)
        principals[agent.id] = replace(agent, removed_seq=seq, removed_with_user=True)
    after = replace(
        state,
        principals=principals,
        access={key: value for key, value in state.access.items() if key[0] != subject},
        assignments={key: value for key, value in state.assignments.items() if key[0] != subject},
        org_assignments={key: value for key, value in state.org_assignments.items() if key != subject},
    )
    after = _end_invites(after, subject, seq)
    if rotation.self_owed(state, body):
        # leaving: the leaver cannot rotate (L8), so the rotation is owed by the remaining holders
        after = replace(after, pending=after.pending | rotation.lost(state, after, body))
    elif by_owner:
        # the user (or its agent) removes its agent: it may rotate what the agent read without admin or write right
        after = _owe(after, rotation.lost(state, after, body), cast(str, found.parent))
    return after


def _rotate(state: OrgState, body: Body) -> OrgState:
    scope = cast(Scope, (body["scope"], body["scope_id"]))
    by = cast(str, body["by"])
    owed = state.agent_owed.get(scope) == state.acting(by)  # the user that removed its agent, or its agent
    if scope[0] == ORG:
        _rights(scope[1] == state.org and (state.is_admin(by) or owed))
    else:
        _rights(scope[1] in state.workgroups and (state.is_admin(by) or owed or state.wg_access(by, scope[1]) == WRITE))
    epoch = state.epoch(*scope) + 1
    if body["epoch"] != epoch:
        fail("log_epoch")
    return replace(
        state,
        epochs={**state.epochs, scope: epoch},
        epoch_authors={**state.epoch_authors, (*scope, epoch): by},
        pending=state.pending - {scope},
        agent_owed={key: user for key, user in state.agent_owed.items() if key != scope},
    )


def platform_join(state: OrgState, body: Body) -> bool:
    """A platform device assigns itself to the organization (ADR-471): `device_assign_org` with `by == device` by a
    device that was never a principal of the org, or that joined it by itself and is no longer assigned to it (an
    admin's `remove` keeps it out for good, an admin's assignment ends `self_joined`)."""
    by = body.get("by")
    if body["type"] != "device_assign_org" or by != body.get("device"):
        return False
    found = state.principals.get(str(by))
    return found is None or (found.self_joined and found.active and found.id not in state.org_assignments)


def _join(state: OrgState, body: Body, entry: Body, seq: int, ctx: _Context) -> OrgState:
    """`platform_join`: L4 under the signing key of the device's certification named by `platform_seq` in the
    verifier's platform state (`log_signature` without one), at the hub also platform access and a still valid
    certification (`log_rights`); the device becomes a principal assigned to the whole organization (a device joining
    again stays the principal it was, and only under the certification it joined with, `log_rights` otherwise)."""
    device = cast(str, body["device"])
    platform_seq = body.get("platform_seq")
    cert = None if ctx.platform is None or platform_seq is None else ctx.platform.certification(cast(int, platform_seq))
    if (
        cert is None
        or cert.device != device
        or not signature_valid(b64u_decode(cert.sig), entry["sig"], log_text(body))
    ):
        fail("log_signature")
    _rights(ctx.now is None or (ctx.platform_access and cast(PlatformState, ctx.platform).valid(cert.seq)))
    found = state.principals.get(device)
    # joining again only under the certification it joined with: a recertification never makes the old keys valid
    # again (`agent_hub.log.platform`), as for an admin's assignment (`_platform_device`)
    _rights(found is None or found.platform_seq == cert.seq)
    principal = found or Principal(
        device, DEVICE, DEVICE, cert.kem, cert.sig, seq, platform_seq=cert.seq, self_joined=True
    )
    return replace(
        state,
        principals={**state.principals, device: principal},
        org_assignments={**state.org_assignments, device: seq},
    )


def _agent_add(state: OrgState, body: Body, entry: Body, seq: int) -> OrgState:
    """`agent_add`: L4 under the user's key (`by == user`), the agent's own key from the body (`by == subject`, the
    agent is no principal yet) or the key of the agent that confirmed it (the last of `chain`, ADR-5003), L8 for an
    author that is a principal, then the agent rule (`log_agent`)."""
    by, subject, user = cast(str, body["by"]), cast(str, body["subject"]), cast(str, body["user"])
    author = state.principals.get(by)
    key = cast(dict[str, str], body["pub"])["sig"] if by == subject else None if author is None else author.sig
    if key is None or not signature_valid(b64u_decode(key), entry["sig"], log_text(body)):
        fail("log_signature")
    _rights(by == subject or cast(Principal, author).active)
    if by not in (user, subject, *_via(body)[-1:]):
        fail("log_agent")
    return _add_agent(
        state,
        user,
        {"id": subject, **{k: body[k] for k in ("pub", "gen", "cert", "alongside", "access", "chain") if k in body}},
        seq,
        by_agent=by == subject,
    )


def _trust(state: OrgState, body: Body) -> OrgState:
    """`trust {subject}`: the user, or one of its active agents acting for it, confirms the user's membership in this
    org (ADR-082 section 9.1 as amended); the signer joins the user's `anchors`. The user's own confirmation covers
    everything, so nothing changes after it: an agent that is still active here although it is superseded elsewhere
    cannot add to it. With several agents (ADR-432) each signer's confirmation counts on its own, so revoking one of
    them later does not withdraw the confirmation of another. The clients write it only after the person confirmed the
    org by name; an `agent_add`, a re-pairing or a clean-up never anchors."""
    by, subject = cast(str, body["by"]), cast(str, body["subject"])
    member = state.member(subject)
    _rights(member is not None and member.kind == USER and state.acting(by) == subject)
    anchors = cast(Principal, member).anchors
    if subject in anchors or by in anchors:
        return state
    confirmed = replace(cast(Principal, member), anchors=(*anchors, by))
    return replace(state, principals={**state.principals, subject: confirmed})


def _agent_access(state: OrgState, body: Body) -> OrgState:
    """`agent_access {subject, access}` (ADR-4880): the user states the kind of access of its active agent, for one
    added before the certificate named it, or to change it. Only the user's own key writes it: an agent never sets the
    kind of itself or of another agent, and an admin never that of a member's agent (`log_rights`). A kind the agent
    already has is `log_agent`. An agent that loses full access takes it from every agent it confirmed (ADR-5003)."""
    subject = cast(str, body["subject"])
    found = state.member(subject)
    if found is None or found.kind != AGENT or found.parent != body["by"]:
        fail("log_rights")
    if found.access == body["access"]:
        fail("log_agent")
    access = cast(str, body["access"])
    principals = {**state.principals, subject: replace(found, access=access)}
    if access != agent_format.ACCESS_FULL:
        principals |= {p.id: replace(p, access=access) for p in state.principals.values() if subject in p.via}
    return replace(state, principals=principals)


Transition = Callable[[OrgState, Body, int, _Context], OrgState]
_ADMIN_ONLY: dict[str, Transition] = {
    "invite": lambda state, body, seq, _c: _invite(state, body, seq),
    "invite_revoke": lambda state, body, seq, ctx: _invite_revoke(state, body, seq, ctx.now),
    "role": lambda state, body, seq, _c: _role(state, body, seq),
    "wg_create": lambda state, body, seq, _c: _wg_create(state, body, seq),
    "wg_archive": lambda state, body, seq, _c: _wg_archive(state, body, seq),
    "grant": lambda state, body, _s, _c: _grant(state, body),
    "ungrant": lambda state, body, _s, _c: _ungrant(state, body),
    "device_assign": _device_assign,
    "device_unassign": lambda state, body, _s, _c: _device_unassign(state, body),
    "admit": _admit,
    "device_assign_org": _device_assign_org,
    "device_unassign_org": lambda state, body, _s, _c: _device_unassign_org(state, body),
}
_OTHERS: dict[str, Transition] = {
    "remove": lambda state, body, seq, _c: _remove(state, body, seq),
    "rotate": lambda state, body, _s, _c: _rotate(state, body),
    "support_grant": lambda state, body, seq, _c: _support_grant(state, body, seq),
    "support_revoke": lambda state, body, _s, _c: _support_revoke(state, body),
    "trust": lambda state, body, _s, _c: _trust(state, body),
    "agent_access": lambda state, body, _s, _c: _agent_access(state, body),
}


def _apply_type(state: OrgState, body: Body, seq: int, ctx: _Context) -> OrgState:
    kind = cast(str, body["type"])
    _rights(kind not in _ADMIN_ONLY or state.is_admin(cast(str, body["by"])))
    return {**_ADMIN_ONLY, **_OTHERS}[kind](state, body, seq, ctx)


def apply(
    state: OrgState | None,
    entry: object,
    *,
    founder: str,
    platform: PlatformState | None = None,
    now: datetime | None = None,
    platform_access: bool = False,
    first_of_append: bool = False,
) -> OrgState:
    """The state after one more entry, or a refusal (checks in the order of the module docstring).

    `founder` is the pinned founder signing key (b64u) checked by `genesis`; `platform` the verified platform-log
    state (needed for `device_assign` with `platform_seq`); `now` the hub receipt time (append mode) and
    `platform_access` the org's flag (ADR-026; only read in append mode, fail-closed).
    """
    body = check_log_entry(entry)
    data = cast(Body, entry)
    seq = 0 if state is None else state.seq + 1
    if body["seq"] != seq:
        fail("seq_conflict" if first_of_append else "log_chain")
    if state is not None and body["org"] != state.org:
        fail("log_chain")
    if body["prev"] != ("" if state is None else state.head):
        fail("log_chain")
    if (state is None) != (body["type"] == "genesis"):
        fail("log_genesis")
    if state is None:
        after = _genesis(body, data, founder)
    elif body["type"] == "accept":
        after = _accept(state, body, data, seq, now)
    elif body["type"] == "agent_add":
        after = _agent_add(state, body, data, seq)
    elif platform_join(state, body):
        after = _join(state, body, data, seq, _Context(platform, now, platform_access))
    else:
        author = state.principals.get(cast(str, body["by"]))
        if author is None or not signature_valid(b64u_decode(author.sig), data["sig"], log_text(body)):
            fail("log_signature")
        _rights(author.active)
        after = _apply_type(state, body, seq, _Context(platform, now, platform_access))
    return replace(after, seq=seq, head=entry_hash(data))


@dataclass(frozen=True)
class VerifiedLog:
    """A verified membership log: its entries and the state after each entry (`states[seq]`)."""

    entries: tuple[Body, ...]
    states: tuple[OrgState, ...]

    @property
    def state(self) -> OrgState:
        """The state at the head."""
        return self.states[-1]

    @property
    def head(self) -> Head:
        """`(seq, hash)` of the last entry."""
        return Head(self.state.seq, self.state.head)

    def state_at(self, seq: int) -> OrgState:
        """The state after entry `seq` (E5 "right at `lh`"); `seq` beyond the head is `log_fork` (L10)."""
        require_lh(self, seq)
        return self.states[seq]

    def epoch_holders(self, scope: str, scope_id: str, epoch: int) -> frozenset[str]:
        """Principals that held the key of `(scope, scope_id, epoch)` by the log: its creator and every principal
        that could read the scope in some state in which this epoch was current."""
        holders = {
            principal
            for state in self.states
            if state.epoch(scope, scope_id) == epoch
            for principal in state.principals
            if state.can_read(principal, scope, scope_id)
        }
        author = self.state.epoch_authors.get((scope, scope_id, epoch))
        return frozenset(holders | ({author} if author is not None else set()))

    def held_epochs(self, principal: str, scope: str, scope_id: str) -> frozenset[int]:
        """The epochs of `(scope, scope_id)` whose `epoch_holders` name `principal`, in one pass over the log."""
        authors = self.state.epoch_authors.items()
        held = {epoch for (*found, epoch), author in authors if found == [scope, scope_id] and author == principal}
        for state in self.states:
            epoch = state.epoch(scope, scope_id)
            if epoch not in held and state.can_read(principal, scope, scope_id):
                held.add(epoch)
        return frozenset(held)


def append_entries(
    log: VerifiedLog | None,
    entries: Sequence[object],
    *,
    founder: str,
    platform: PlatformState | None = None,
    now: datetime | None = None,
    platform_access: bool = False,
) -> VerifiedLog:
    """Append entries to a verified log (a wrong first `seq` is `seq_conflict`). For a new org `log` is None and
    `founder` the creator's registered signing key; otherwise the log's pinned founder is used. `now` and
    `platform_access` as in `apply`."""
    states = list(() if log is None else log.states)
    added = list(() if log is None else log.entries)
    pinned = founder if log is None else log.state.founder
    for index, entry in enumerate(entries):
        previous = states[-1] if states else None
        states.append(
            apply(
                previous,
                entry,
                founder=pinned,
                platform=platform,
                now=now,
                platform_access=platform_access,
                first_of_append=index == 0,
            )
        )
        added.append(cast(Body, entry))
    if not states:
        fail("log_empty")
    return VerifiedLog(tuple(added), tuple(states))


def verify_log(entries: Sequence[object], founder: str, *, platform: PlatformState | None = None) -> VerifiedLog:
    """Verify a whole log from `seq` 0 against the pinned founder key (L1-L8); `log_empty` for no entries."""
    if not entries:
        fail("log_empty")
    states: list[OrgState] = []
    for entry in entries:
        states.append(apply(states[-1] if states else None, entry, founder=founder, platform=platform))
    return VerifiedLog(tuple(cast(Body, e) for e in entries), tuple(states))


def needs_refresh(log: VerifiedLog, lh: int) -> bool:
    """L10, first half: an event names a head beyond the verified one, so the reader refreshes the log."""
    return lh > log.head.seq


def require_lh(log: VerifiedLog, lh: int) -> None:
    """L10, second half: after the refresh the log must contain `lh` (`log_fork` otherwise)."""
    if needs_refresh(log, lh):
        fail("log_fork")

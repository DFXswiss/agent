// Membership-log verification L1-L10 and the state transition of every entry type (04-crypto.md sections 4.7,
// 6.1). TypeScript twin of `agent_hub.log.verify`. Each entry is checked against the state before it, in this order
// (the same in every implementation):
// 1. format (`checkLogEntry`: `header_invalid`, `log_type`, `non_ascii`);
// 2. L1 `seq` gapless from 0 (`log_chain`; the first entry of a hub append: `seq_conflict`), `org` unchanged
//    (`log_chain`); L2 `prev` = hash of the previous entry (`log_chain`);
// 3. L3 `genesis` exactly at `seq` 0 (`log_genesis`), `subject == by`, `pub.sig` = the pinned founder key and `sig`
//    valid under it (`log_genesis`);
// 4. `accept`: the invitation exists (`invite_not_in_log`), is not revoked (`invite_revoked`; one that ended with its
//    creator's admin right only with `now`, below), L7 not yet accepted
//    (`invite_consumed`), not expired at hub receipt (`invite_expired`, only with `now`), then `by == subject`, kind
//    as invited, subject not an active member (a former member of the same kind may rejoin; a user with its earlier
//    identity keys), `sig` under `pub.sig` and `inv_sig` under `pk_inv` (`log_accept`);
// 5. every other type: L4 `by` known and `sig` valid under its key as known before the entry (`log_signature`);
//    L8 `by` not removed (`log_rights`);
// 6. L5 the type rule of section 4.7 (`log_rights`; `last_admin`; `invite_*` for `invite_revoke`);
//    L6 `rotate.epoch == current + 1` and `wg_create.epoch == 1` (`log_epoch`). `admit` (ADR-060): by an admin,
//    every workgroup writable and not the default one (`log_rights`), then the subject not an active principal (a
//    former user with the same identity keys may be admitted again), the subject's identity anchored at
//    `platform_seq` with `id_sig` and the admitting admin's identity (its keys in the state before the entry) at
//    `by_platform_seq` with `by_id_sig` (`PlatformState.identityAnchored`; without platform state refused)
//    (`log_admit`). The admitted user has not consented (`Principal.consented`): devices of this org are no
//    recipients of its credential key.
//    An invitation ends with its creator's admin right: `invite` records its creator (`acting(by)`: an agent's
//    user); a `remove` of that user and a `role` that takes the admin role from it revoke every invitation it created
//    that is still open (`revokedSeq` = the `seq` of that entry, `creatorEnded`). The hub refuses a later `accept` or
//    `invite_revoke` of it (`invite_revoked`, only with `now`), while a reader replaying a log written before this rule
//    accepts both (history stays valid): such an `invite_revoke` keeps the `seq` of the end and makes it final as any
//    revocation, so every reader refuses a later `accept` (`creatorEnded` false).
//    `agent_add` (ADR-082 sections 1 and 9): L4 with `by == subject` checks `sig` under `body.pub.sig` (the agent is
//    not yet a principal; L8 does not apply), with `by == user` under the user's key. L5 (`log_agent`): `user` an
//    active user member, `by` the user or the agent, the subject never a principal (except the same agent coming
//    back with its own `gen` and keys after it was removed together with its user), `cert` valid under the user's key.
//    Without `alongside`: `gen` above the generation of every other agent of the user in the log, and every active
//    agent of the user is replaced (removed at the same `seq`). With `alongside: true` (ADR-432): `gen` differs
//    from every other agent's of the user and is above that of every agent added without `alongside`; no other agent
//    is touched. The `agent` member of `genesis`/`accept` (only for a user) adds the agent by the same rule; the
//    entry's `sig` is then made by the agent's key. A certificate of the current form (`v: 2`) is valid only with
//    `alongside`, one of the form of ADR-082 (`v: 1`) in both forms. An entry the agent writes itself (`by ==
//    subject`, or the `agent` member) with `alongside` needs a `gen` above that of every agent of the user in the log.
//    The kind of access (ADR-4880): an entry with `alongside` may state `access` (`full` or `session`); `cert` must
//    then be the certificate of that kind (`v: 3`), which is valid in no other entry. `agent_access {subject, access}`,
//    signed by the user's own key, states or changes the kind of an active agent (`log_rights` for anybody else,
//    `log_agent` for the kind it already has); an agent that comes back needs the kind its user signed last.
//    An agent that another agent confirmed (ADR-5003): an entry with `access` may carry `chain`, the agents between the
//    user and the new one (`Principal.via`). `cert` is then the certificate the last of them signed (`v: 4`), and the
//    chain leads back to the user's own signature, each agent in it with full access (`chainValid`). That last agent
//    may write the `agent_add` itself (`by`), like the user. Whoever removes an agent as its owner removes every agent
//    it confirmed at the same `seq`, and none of them comes back; a removal by an admin leaves them.
//    Every right of an agent author resolves through `OrgState.acting`; "self" rules (leaving, self-demotion) compare
//    `acting(by)` with the subject. `remove` of a user removes all its active agents at the same `seq`.
//    Support (ADR-096): `support_grant {wg, access}` by an active admin or a user with effective `write` on the
//    workgroup (`OrgState.canRelease`, an agent with its user's rights), the workgroup writable and the access
//    different from the active release; `support_revoke {wg}` by the same principals while a release is active
//    (archived workgroups included). Both `log_rights` otherwise. The revocation owes the rotation of the workgroup
//    (`rotation.lost`).
//    `trust {subject}` (ADR-082 section 9.1 as amended): the user, or any of its active agents (`acting(by) ==
//    subject`), confirms its membership explicitly; the signer joins the user's `anchors` (each signer once), except
//    that the user's own confirmation already covers everything (a later `trust` by an agent changes nothing);
//    `log_rights` otherwise. Nothing else anchors. With several agents (ADR-432) each signer counts on its own.
// Platform devices (ADR-471, E-50): a `device_assign_org` with `by == device` by a device that was never a principal
// of the org, or that joined it by itself and has lost that assignment since (`device_unassign_org`, also the one an
// admin client sends when the org lost platform access; an admin's `remove` keeps it out for good, an admin's
// assignment ends `selfJoined`), is the device joining by itself (`platformJoin`): L4 under the signing key of the
// certification its `platform_seq` names in the verifier's platform state (`log_signature` without one); at the hub
// also platform access and a still valid certification (`log_rights`). Every other `device_assign_org` stays an admin
// entry.
// `now` (hub receipt time, unix ms) switches on the checks only the hub can make at append time (invitation expiry,
// the `accept` and the `invite_revoke` of an invitation that ended with its creator's admin right, platform access
// and a still valid certification for `device_assign` of a platform device). A reader replaying the log checks
// neither. L9 is `checkExtends` (stored heads, `refreshLog`), L10 `needsRefresh`/`requireLh`.
import { parseTime } from '../encoding/time';
import { fail } from '../crypto/errors';
import {
  type Body,
  checkExtends,
  checkLogEntry,
  type Entry,
  entryHash,
  type Head,
  logText,
  signatureValid,
  succeeds,
} from './entries';
import type { PlatformState } from './platform';
import {
  type AgentAccess,
  CERT_VERSION_REPLACING,
  CERT_VERSIONS,
  certNames,
  chainedAccess,
  type ChainLink,
  verifyCert,
} from '../crypto/agent';
import { b64uDecode } from '../encoding/b64u';
import type { AgentMember } from './entries';
import {
  ADMIN,
  AGENT,
  changedPrincipals,
  DEVICE,
  epochKey,
  type Invite,
  ORG,
  OrgState,
  lost,
  pairKey,
  PLAIN,
  type Principal,
  requiredSet,
  selfOwed,
  USER,
  WG,
  withEntry,
  withoutEntry,
  WRITE,
} from './state';

/** Options of `apply`/`appendEntries`: the platform state and the hub's append mode. */
export interface ApplyOptions {
  /** The verified platform-log state (needed for `device_assign` with `platform_seq`). */
  readonly platform?: PlatformState | null;
  /** Hub receipt time (unix ms); switches on the append-mode checks. */
  readonly now?: number | null;
  /** The org's platform access flag (ADR-026; only read in append mode, fail-closed). */
  readonly platformAccess?: boolean;
}

interface Context {
  readonly platform: PlatformState | null;
  readonly now: number | null;
  readonly platformAccess: boolean;
}

const rights = (allowed: boolean): void => {
  if (!allowed) fail('log_rights');
};

/** The agent an entry adds: `agent_add`, or the `agent` member of `genesis`/`accept`. */
interface NewAgent {
  readonly id: string;
  readonly user: string;
  readonly pub: { kem: string; sig: string };
  readonly gen: number;
  readonly cert: string;
  /** ADR-432: added next to the user's other agents. */
  readonly alongside: boolean;
  /** ADR-4880: the kind of access the entry states, null for none. */
  readonly access: AgentAccess | null;
  /** ADR-5003: the agents between the user and this one, null for an agent the user confirmed. */
  readonly chain: readonly ChainLink[] | null;
  /** The entry is written by the agent itself (`agent_add` with `by == subject`, or the `agent` member). */
  readonly byAgent: boolean;
}

const memberOf = (body: Body): AgentMember | undefined => body.agent as AgentMember | undefined;

/** The certificate holds: the current form (`v: 2`, ADR-432) only where the agent is added `alongside`, the form of
 *  ADR-082 (`v: 1`) in either form of the entry. An entry that states a kind of access (ADR-4880) needs the certificate
 *  of exactly that kind (`v: 3`), and such a certificate is valid only there, so no entry can hide or change the kind
 *  the user signed. */
function certValid(state: OrgState, userSig: string, agent: NewAgent): Promise<boolean> {
  if (agent.chain !== null) return chainValid(state, userSig, agent, agent.chain);
  const fields = { ...agent, agent: agent.id };
  if (agent.access !== null) return certNames(b64uDecode(userSig), agent.cert, fields, agent.access);
  const versions = agent.alongside ? CERT_VERSIONS : [CERT_VERSION_REPLACING];
  return succeeds(() => verifyCert(b64uDecode(userSig), agent.cert, fields, versions));
}

/** The certificate of an agent that another agent confirmed (ADR-5003, `chainedAccess`) and its chain: the entry states
 *  the kind the certificate names, and every agent of the chain that this log knows is the same agent of the same user,
 *  with full access and not revoked. One this log does not know is proven by the chain alone: an agent may join an
 *  organization its confirming agent was never in. */
async function chainValid(
  state: OrgState,
  userSig: string,
  agent: NewAgent,
  chain: readonly ChainLink[],
): Promise<boolean> {
  for (const link of chain) {
    const known = state.principals.get(link.id);
    if (known === undefined) continue;
    const same =
      known.parent === agent.user && known.gen === link.gen && known.kem === link.pub.kem && known.sig === link.pub.sig;
    if (!same || known.access !== 'full' || known.removedByOwner) return false;
  }
  const fields = { ...agent, agent: agent.id };
  const stated = state.principals.has(chain[0]!.id); // full access there, as just read
  let access: AgentAccess | null = null;
  const valid = await succeeds(async () => {
    access = await chainedAccess(b64uDecode(userSig), agent.cert, chain, fields, stated);
  });
  return valid && access === agent.access;
}

/**
 * L5 of a new agent (`log_agent`) and the state with it: the user is an active user member, the subject is new (or
 * the same agent returning after its user rejoined) and the certificate holds. Without `alongside` the generation is
 * higher than that of every other agent of the user and every active agent of the user is replaced (removed at this
 * `seq`); with it (ADR-432) the generation differs from every other agent's and is higher than that of every agent
 * of the user added without `alongside`, and no other agent is touched. An agent that writes the entry itself adds
 * itself `alongside` only above the generation of every agent of the user in the log; below, only the user or the agent
 * that confirmed it (ADR-5003) adds it.
 */
async function addAgent(state: OrgState, agent: NewAgent, seq: number): Promise<OrgState> {
  const user = state.member(agent.user);
  const former = state.principals.get(agent.id);
  const returning =
    former === undefined ||
    (former.parent === agent.user &&
      former.removedWithUser &&
      former.gen === agent.gen &&
      former.kem === agent.pub.kem &&
      former.sig === agent.pub.sig &&
      // the kind its user last signed stays (ADR-4880): an older certificate of another kind never brings it back
      ((former.access ?? null) === null || former.access === agent.access));
  const others = state.agentsOf(agent.user).filter((other) => other.id !== agent.id);
  const ordered =
    agent.alongside && !agent.byAgent
      ? others.every((other) => agent.gen !== other.gen && (other.alongside || agent.gen > other.gen!))
      : others.every((other) => agent.gen > other.gen!);
  const valid =
    user !== null && user.kind === USER && returning && ordered && (await certValid(state, user.sig, agent));
  if (!valid) fail('log_agent');
  const replaced = agent.alongside ? [] : state.activeAgents(agent.user);
  let principals = state.principals;
  for (const found of replaced) principals = withEntry(principals, found.id, { ...found, removedSeq: seq });
  principals = withEntry(principals, agent.id, {
    ...PLAIN,
    id: agent.id,
    kind: AGENT,
    role: AGENT,
    kem: agent.pub.kem,
    sig: agent.pub.sig,
    joinedSeq: seq,
    removedSeq: null,
    platformSeq: null,
    consented: true,
    parent: agent.user,
    gen: agent.gen,
    // an agent that comes back keeps the mark of its first entry: one added in the older form superseded the agents
    // below it, and its return `alongside` does not take that back (ADR-432 section 1, `revokedAgents`)
    alongside: agent.alongside && (former === undefined || former.alongside),
    access: agent.access,
    ...(agent.chain === null ? {} : { via: agent.chain.map((link) => link.id) }),
  });
  const after = state.with({ principals });
  const owed = new Set(replaced.flatMap((found) => [...requiredSet(state, after, found.id)]));
  return owed.size === 0 ? after : owe(after, owed, agent.user);
}

/** The rotation of `scopes` is owed by `user`, who removed or replaced its agent (ADR-082 section 4). */
function owe(state: OrgState, scopes: Iterable<string>, user: string): OrgState {
  let agentOwed = state.agentOwed;
  for (const scope of scopes) agentOwed = withEntry(agentOwed, scope, user);
  return state.with({ agentOwed });
}

/** `agent_add`: by the user, by the agent itself or by the agent that confirmed it (the last of `chain`, ADR-5003). */
function agentAdd(state: OrgState, body: Body, seq: number): Promise<OrgState> {
  const chain = (body.chain as readonly ChainLink[] | undefined) ?? null;
  if (body.by !== body.user && body.by !== body.subject && body.by !== chain?.at(-1)!.id) fail('log_agent');
  const agent: NewAgent = {
    id: body.subject as string,
    user: body.user as string,
    pub: body.pub as { kem: string; sig: string },
    gen: body.gen as number,
    cert: body.cert as string,
    alongside: body.alongside === true,
    access: (body.access as AgentAccess | undefined) ?? null,
    chain,
    byAgent: body.by === body.subject,
  };
  return addAgent(state, agent, seq);
}

/**
 * `trust {subject}`: the user, or one of its active agents acting for it, confirms the user's membership in this org
 * (ADR-082 section 9.1 as amended); the signer joins the user's `anchors`. The user's own confirmation covers
 * everything, so nothing changes after it: an agent that is still active here although it is superseded elsewhere
 * cannot add to it. With several agents (ADR-432) each signer's confirmation counts on its own, so revoking one of them
 * later does not withdraw the confirmation of another. The clients write it only after the person confirmed the org
 * by name; an `agent_add`, a re-pairing or a clean-up never anchors.
 */
function trust(state: OrgState, body: Body): OrgState {
  const subject = body.subject as string;
  const by = body.by as string;
  const member = state.member(subject);
  rights(member !== null && member.kind === USER && state.acting(by) === subject);
  const { anchors } = member!;
  if (anchors.includes(subject) || anchors.includes(by)) return state;
  return state.with({ principals: withEntry(state.principals, subject, { ...member!, anchors: [...anchors, by] }) });
}

/** The agent of the `agent` member of a user's `genesis`/`accept`. */
const joiningAgent = (body: Body, member: AgentMember): NewAgent => ({
  id: member.id,
  pub: member.pub,
  gen: member.gen,
  cert: member.cert,
  user: body.subject as string,
  alongside: member.alongside === true,
  access: member.access ?? null,
  chain: member.chain ?? null,
  byAgent: true, // the agent's key signs the entry
});

/**
 * `agent_access {subject, access}` (ADR-4880): the user states the kind of access of its active agent, for one added
 * before the certificate named it, or to change it. Only the user's own key writes it: an agent never sets the kind of
 * itself or of another agent, and an admin never that of a member's agent (`log_rights`). A kind the agent already has
 * is `log_agent`. An agent that loses full access takes it from every agent it confirmed (ADR-5003).
 */
function agentAccess(state: OrgState, body: Body): OrgState {
  const found = state.member(body.subject as string);
  if (found === null || found.kind !== AGENT || found.parent !== body.by) fail('log_rights');
  const access = body.access as AgentAccess;
  if (found.access === access) fail('log_agent');
  let principals = withEntry(state.principals, found.id, { ...found, access });
  if (access !== 'full')
    for (const agent of state.confirmedBy(found.id)) principals = withEntry(principals, agent.id, { ...agent, access });
  return state.with({ principals });
}

async function genesis(body: Body, entry: Body, founder: string): Promise<OrgState> {
  const pub = body.pub as { kem: string; sig: string };
  const member = memberOf(body);
  const signer = member?.pub.sig ?? founder;
  const valid =
    body.subject === body.by && pub.sig === founder && (await signatureValid(signer, entry.sig, logText(body)));
  if (!valid) fail('log_genesis');
  const org = body.org as string;
  const wg = body.default_wg as string;
  const user = body.by as string;
  const founderPrincipal: Principal = {
    id: user,
    kind: USER,
    role: ADMIN,
    kem: pub.kem,
    sig: pub.sig,
    joinedSeq: 0,
    removedSeq: null,
    platformSeq: null,
    consented: true,
    ...PLAIN,
    joinAgent: member?.id ?? null,
  };
  const state = new OrgState({
    org,
    founder,
    defaultWg: wg,
    private: body.private as boolean,
    seq: 0,
    head: '',
    principals: new Map([[user, founderPrincipal]]),
    invites: new Map(),
    workgroups: new Map([[wg, { id: wg, isDefault: true, createdSeq: 0, archivedSeq: null }]]),
    access: new Map(),
    assignments: new Map(),
    orgAssignments: new Map(),
    epochs: new Map([
      [pairKey(ORG, org), 1],
      [pairKey(WG, wg), 1],
    ]),
    epochAuthors: new Map([
      [epochKey(ORG, org, 1), user],
      [epochKey(WG, wg, 1), user],
    ]),
    pending: new Set(),
    agentOwed: new Map(),
    support: new Map(),
  });
  return member === undefined ? state : addAgent(state, joiningAgent(body, member), 0);
}

async function accept(state: OrgState, body: Body, entry: Body, seq: number, now: number | null): Promise<OrgState> {
  const invite = state.invites.get(body.invite_id as string);
  if (invite === undefined) fail('invite_not_in_log');
  // an invitation that ended with its creator's admin right: refused at the hub, kept in a replayed history
  if (invite.revokedSeq !== null && (now !== null || !invite.creatorEnded)) fail('invite_revoked');
  if (invite.acceptedSeq !== null) fail('invite_consumed');
  if (now !== null && now >= parseTime(invite.expires)) fail('invite_expired');
  const subject = body.subject as string;
  const pub = body.pub as { kem: string; sig: string };
  const member = memberOf(body);
  const former = state.principals.get(subject);
  const message = logText(body);
  const rejoinValid =
    former === undefined ||
    (former.removedSeq !== null &&
      former.kind === invite.kind &&
      // a user's identity never changes (section 4.7: `pub` equals the registered identity)
      (former.kind === DEVICE || (former.kem === pub.kem && former.sig === pub.sig)));
  const valid =
    body.by === subject &&
    body.kind === invite.kind &&
    rejoinValid &&
    (await signatureValid(member?.pub.sig ?? pub.sig, entry.sig, message)) &&
    (await signatureValid(invite.pkInv, entry.inv_sig, message));
  if (!valid) fail('log_accept');
  const principal: Principal = {
    id: subject,
    kind: invite.kind,
    role: invite.kind === USER ? invite.role! : DEVICE,
    kem: pub.kem,
    sig: pub.sig,
    joinedSeq: seq,
    removedSeq: null,
    platformSeq: null,
    consented: true,
    ...PLAIN,
    joinAgent: member?.id ?? null,
  };
  let access = state.access;
  let assignments = state.assignments;
  for (const [wg, level] of Object.entries(invite.wgs)) {
    if (invite.kind === USER) access = withEntry(access, pairKey(subject, wg), level);
    else assignments = withEntry(assignments, pairKey(subject, wg), seq);
  }
  const after = state.with({
    principals: withEntry(state.principals, subject, principal),
    invites: withEntry(state.invites, invite.inviteId, { ...invite, acceptedSeq: seq }),
    access,
    assignments,
  });
  return member === undefined ? after : addAgent(after, joiningAgent(body, member), seq);
}

function inviteEntry(state: OrgState, body: Body, seq: number): OrgState {
  const wgs = body.wgs as Record<string, string>;
  const user = body.kind === USER;
  rights(
    !state.invites.has(body.invite_id as string) &&
      Object.keys(wgs).every((wg) => state.writable(wg) && !(user && wg === state.defaultWg)),
  );
  const invite: Invite = {
    inviteId: body.invite_id as string,
    pkInv: body.pk_inv as string,
    kind: body.kind as string,
    role: (body.role as string | undefined) ?? null,
    wgs: { ...wgs },
    expires: body.expires as string,
    seq,
    revokedSeq: null,
    acceptedSeq: null,
    createdBy: state.acting(body.by as string),
    creatorEnded: false,
  };
  return state.with({ invites: withEntry(state.invites, invite.inviteId, invite) });
}

/**
 * `user` lost its admin right at `seq` (`remove`, demotion): every invitation it created that is still open is
 * revoked at `seq` (module comment).
 */
function endInvites(state: OrgState, user: string, seq: number): OrgState {
  let invites = state.invites;
  for (const invite of state.invites.values()) {
    if (invite.createdBy === user && invite.revokedSeq === null && invite.acceptedSeq === null) {
      invites = withEntry(invites, invite.inviteId, { ...invite, revokedSeq: seq, creatorEnded: true });
    }
  }
  return invites === state.invites ? state : state.with({ invites });
}

function inviteRevoke(state: OrgState, body: Body, seq: number, now: number | null): OrgState {
  const invite = state.invites.get(body.invite_id as string);
  if (invite === undefined) fail('invite_not_in_log');
  if (invite.acceptedSeq !== null) fail('invite_consumed');
  if (invite.revokedSeq !== null) {
    // an invitation that ended with its creator's admin right: refused at the hub; replayed, the revocation makes the
    // end final, so a later accept is refused by every reader (module comment)
    if (now === null && invite.creatorEnded) {
      return state.with({ invites: withEntry(state.invites, invite.inviteId, { ...invite, creatorEnded: false }) });
    }
    fail('invite_revoked');
  }
  return state.with({ invites: withEntry(state.invites, invite.inviteId, { ...invite, revokedSeq: seq }) });
}

function role(state: OrgState, body: Body, seq: number): OrgState {
  const principal = state.member(body.subject as string);
  if (principal === null || principal.kind !== USER || principal.role === body.role) fail('log_rights');
  if (principal.role === ADMIN && state.admins().length === 1) fail('last_admin');
  let after = state.with({
    principals: withEntry(state.principals, principal.id, { ...principal, role: body.role as string }),
  });
  // a demotion ends the invitations of the former admin
  if (principal.role === ADMIN) after = endInvites(after, principal.id, seq);
  if (selfOwed(state, body)) {
    // self-demotion (also through its agent): like leaving, the subject cannot rotate what it no longer reads
    // (ADR-058 section 3)
    after = after.with({ pending: new Set([...after.pending, ...lost(state, after, body)]) });
  }
  return after;
}

function wgCreate(state: OrgState, body: Body, seq: number): OrgState {
  const wg = body.wg as string;
  const by = body.by as string;
  rights(!state.workgroups.has(wg) && wg !== state.org);
  if (body.epoch !== 1) fail('log_epoch');
  return state.with({
    workgroups: withEntry(state.workgroups, wg, { id: wg, isDefault: false, createdSeq: seq, archivedSeq: null }),
    access: withEntry(state.access, pairKey(state.acting(by), wg), WRITE),
    epochs: withEntry(state.epochs, pairKey(WG, wg), 1),
    epochAuthors: withEntry(state.epochAuthors, epochKey(WG, wg, 1), by),
  });
}

function wgArchive(state: OrgState, body: Body, seq: number): OrgState {
  const wg = body.wg as string;
  rights(state.writable(wg) && wg !== state.defaultWg);
  const archived = { ...state.workgroups.get(wg)!, archivedSeq: seq };
  return state.with({ workgroups: withEntry(state.workgroups, wg, archived) });
}

function grant(state: OrgState, body: Body): OrgState {
  const subject = body.subject as string;
  const wg = body.wg as string;
  const found = state.member(subject);
  rights(
    found !== null &&
      found.kind === USER &&
      state.writable(wg) &&
      wg !== state.defaultWg &&
      state.access.get(pairKey(subject, wg)) !== body.access,
  );
  return state.with({ access: withEntry(state.access, pairKey(subject, wg), body.access as string) });
}

function supportGrant(state: OrgState, body: Body, seq: number): OrgState {
  const wg = body.wg as string;
  const access = body.access as string;
  rights(state.writable(wg) && state.canRelease(body.by as string, wg) && state.supportRelease(wg) !== access);
  return state.with({ support: withEntry(state.support, wg, [access, seq] as const) });
}

function supportRevoke(state: OrgState, body: Body): OrgState {
  const wg = body.wg as string;
  rights(state.support.has(wg) && state.canRelease(body.by as string, wg));
  return state.with({ support: withoutEntry(state.support, wg) });
}

function ungrant(state: OrgState, body: Body): OrgState {
  const subject = body.subject as string;
  const key = pairKey(subject, body.wg as string);
  rights(state.member(subject) !== null && state.access.has(key));
  return state.with({ access: withoutEntry(state.access, key) });
}

function platformDevice(state: OrgState, body: Body, seq: number, ctx: Context): Principal {
  const device = body.device as string;
  const cert = ctx.platform?.certification(body.platform_seq as number) ?? null;
  if (cert === null || cert.device !== device) fail('log_rights');
  // at the hub: the org has platform access (ADR-026) and this certification is still valid
  rights(ctx.now === null || (ctx.platformAccess && ctx.platform!.valid(cert.seq)));
  const found = state.member(device);
  if (found !== null) {
    rights(found.platformSeq === cert.seq);
    // an admin's assignment: the device no longer serves the org only by its own join (ADR-471)
    return found.selfJoined === true ? { ...found, selfJoined: false } : found;
  }
  return {
    id: device,
    kind: DEVICE,
    role: DEVICE,
    kem: cert.kem,
    sig: cert.sig,
    joinedSeq: seq,
    removedSeq: null,
    platformSeq: cert.seq,
    consented: true,
    ...PLAIN,
  };
}

/** The device of a `device_assign`/`device_assign_org`: a certified platform device (with `platform_seq`) or an
 * active org device. */
function assignable(state: OrgState, body: Body, seq: number, ctx: Context): Principal {
  if (Object.hasOwn(body, 'platform_seq')) return platformDevice(state, body, seq, ctx);
  const found = state.member(body.device as string);
  if (found === null || found.kind !== DEVICE || found.platformSeq !== null) fail('log_rights');
  return found;
}

function deviceAssign(state: OrgState, body: Body, seq: number, ctx: Context): OrgState {
  const device = body.device as string;
  const wg = body.wg as string;
  rights(state.writable(wg) && !state.assignments.has(pairKey(device, wg)) && !state.orgAssignments.has(device));
  const principal = assignable(state, body, seq, ctx);
  return state.with({
    principals: withEntry(state.principals, device, principal),
    assignments: withEntry(state.assignments, pairKey(device, wg), seq),
  });
}

function deviceUnassign(state: OrgState, body: Body): OrgState {
  const key = pairKey(body.device as string, body.wg as string);
  // only an explicit assignment can be undone here (one through the organization is `device_unassign_org`)
  rights(state.member(body.device as string) !== null && state.assignments.has(key));
  return state.with({ assignments: withoutEntry(state.assignments, key) });
}

async function admit(state: OrgState, body: Body, seq: number, ctx: Context): Promise<OrgState> {
  const subject = body.subject as string;
  const by = body.by as string;
  const pub = body.pub as { kem: string; sig: string };
  const wgs = body.wgs as Record<string, string>;
  rights(Object.keys(wgs).every((wg) => state.writable(wg) && wg !== state.defaultWg));
  const former = state.principals.get(subject);
  const rejoinValid =
    former === undefined ||
    (former.removedSeq !== null && former.kind === USER && former.kem === pub.kem && former.sig === pub.sig);
  // an agent admits with its user's anchored identity
  const anchor = state.acting(by);
  const author = state.principals.get(anchor)!;
  const { platform } = ctx;
  const current = ctx.now !== null;
  const anchored =
    platform !== null &&
    (await platform.identityAnchored(body.platform_seq as number, subject, pub, body.id_sig, current)) &&
    (await platform.identityAnchored(
      body.by_platform_seq as number,
      anchor,
      { kem: author.kem, sig: author.sig },
      body.by_id_sig,
      current,
    ));
  if (!(rejoinValid && anchored)) fail('log_admit');
  const principal: Principal = {
    id: subject,
    kind: USER,
    role: body.role as string,
    kem: pub.kem,
    sig: pub.sig,
    joinedSeq: seq,
    removedSeq: null,
    platformSeq: null,
    consented: false,
    ...PLAIN,
  };
  let access = state.access;
  for (const [wg, level] of Object.entries(wgs)) access = withEntry(access, pairKey(subject, wg), level);
  return state.with({ principals: withEntry(state.principals, subject, principal), access });
}

function deviceAssignOrg(state: OrgState, body: Body, seq: number, ctx: Context): OrgState {
  const device = body.device as string;
  rights(!state.orgAssignments.has(device));
  const principal = assignable(state, body, seq, ctx);
  return state.with({
    principals: withEntry(state.principals, device, principal),
    orgAssignments: withEntry(state.orgAssignments, device, seq),
  });
}

/** A platform device assigns itself to the organization (ADR-471): `device_assign_org` with `by == device` by a
 * device that was never a principal of the org, or that joined it by itself and is no longer assigned to it (an
 * admin's `remove` keeps it out for good, an admin's assignment ends `selfJoined`). */
export function platformJoin(state: OrgState, body: Body): boolean {
  if (body.type !== 'device_assign_org' || body.by !== body.device || typeof body.by !== 'string') return false;
  const found = state.principals.get(body.by);
  return (
    found === undefined ||
    (found.selfJoined === true && found.removedSeq === null && !state.orgAssignments.has(found.id))
  );
}

/** `platformJoin`: L4 under the signing key of the certification `platform_seq` names in the verifier's platform
 * state (`log_signature` without one), at the hub platform access and a valid certification (`log_rights`); a device
 * joining again stays the principal it was, and only under the certification it joined with (`log_rights`). */
async function join(state: OrgState, body: Body, entry: Body, seq: number, ctx: Context): Promise<OrgState> {
  const device = body.device as string;
  const cert = Object.hasOwn(body, 'platform_seq')
    ? (ctx.platform?.certification(body.platform_seq as number) ?? null)
    : null;
  if (cert === null || cert.device !== device || !(await signatureValid(cert.sig, entry.sig, logText(body))))
    fail('log_signature');
  rights(ctx.now === null || (ctx.platformAccess && ctx.platform!.valid(cert.seq)));
  const found = state.principals.get(device);
  // joining again only under the certification it joined with: a recertification never makes the old keys valid again
  rights(found === undefined || found.platformSeq === cert.seq);
  const principal: Principal =
    found === undefined
      ? {
          id: device,
          kind: DEVICE,
          role: DEVICE,
          kem: cert.kem,
          sig: cert.sig,
          joinedSeq: seq,
          removedSeq: null,
          platformSeq: cert.seq,
          consented: true,
          ...PLAIN,
          selfJoined: true,
        }
      : found;
  return state.with({
    principals: withEntry(state.principals, device, principal),
    orgAssignments: withEntry(state.orgAssignments, device, seq),
  });
}

function deviceUnassignOrg(state: OrgState, body: Body): OrgState {
  const device = body.device as string;
  rights(state.orgAssigned(device));
  return state.with({ orgAssignments: withoutEntry(state.orgAssignments, device) });
}

function without<T>(map: ReadonlyMap<string, T>, principal: string): ReadonlyMap<string, T> {
  let out = map;
  for (const key of map.keys()) if (key.startsWith(`${principal} `)) out = withoutEntry(out, key);
  return out;
}

function remove(state: OrgState, body: Body, seq: number): OrgState {
  const subject = body.subject as string;
  const by = body.by as string;
  const found = state.member(subject);
  // the subject itself, the user through its agent, the user (or its agent) removing its agent, or an admin
  const acting = state.acting(by);
  if (found === null || !(acting === subject || acting === found.parent || state.isAdmin(by))) fail('log_rights');
  if (found.role === ADMIN && state.admins().length === 1) fail('last_admin');
  // an agent removed by its user, the user's agent or itself is revoked in every log (`wraps.revokedAgents`)
  const byOwner = found.parent !== null && acting === found.parent;
  let principals = withEntry(state.principals, subject, { ...found, removedSeq: seq, removedByOwner: byOwner });
  // an agent ends with every agent between it and its user (ADR-5003), for good
  for (const agent of byOwner ? state.confirmedBy(subject) : [])
    principals = withEntry(principals, agent.id, {
      ...agent,
      removedSeq: agent.removedSeq ?? seq,
      removedByOwner: true,
    });
  // "with its user" (ADR-082 section 9.2), every one of them (ADR-432): an agent may come back when the user rejoins
  for (const agent of state.activeAgents(subject))
    principals = withEntry(principals, agent.id, { ...agent, removedSeq: seq, removedWithUser: true });
  let after = state.with({
    principals,
    access: without(state.access, subject),
    assignments: without(state.assignments, subject),
    orgAssignments: withoutEntry(state.orgAssignments, subject),
  });
  after = endInvites(after, subject, seq);
  if (selfOwed(state, body)) {
    // leaving: the leaver cannot rotate (L8), so the rotation is owed by the remaining holders
    after = after.with({ pending: new Set([...after.pending, ...lost(state, after, body)]) });
  } else if (byOwner) {
    // the user (or its agent) removes its agent: it may rotate what the agent read without admin or write right
    after = owe(after, lost(state, after, body), found.parent!);
  }
  return after;
}

function rotate(state: OrgState, body: Body): OrgState {
  const scope = body.scope as string;
  const scopeId = body.scope_id as string;
  const by = body.by as string;
  // the user that removed its agent (or its active agent) rotates what that agent read
  const owed = state.agentOwed.get(pairKey(scope, scopeId)) === state.acting(by);
  if (scope === ORG) rights(scopeId === state.org && (state.isAdmin(by) || owed));
  else rights(state.workgroups.has(scopeId) && (state.isAdmin(by) || owed || state.wgAccess(by, scopeId) === WRITE));
  const epoch = state.epoch(scope, scopeId) + 1;
  if (body.epoch !== epoch) fail('log_epoch');
  const pending = new Set(state.pending);
  pending.delete(pairKey(scope, scopeId));
  return state.with({
    epochs: withEntry(state.epochs, pairKey(scope, scopeId), epoch),
    epochAuthors: withEntry(state.epochAuthors, epochKey(scope, scopeId, epoch), by),
    pending,
    agentOwed: withoutEntry(state.agentOwed, pairKey(scope, scopeId)),
  });
}

type Transition = (state: OrgState, body: Body, seq: number, ctx: Context) => OrgState | Promise<OrgState>;
const ADMIN_ONLY: Record<string, Transition> = {
  invite: (state, body, seq) => inviteEntry(state, body, seq),
  invite_revoke: (state, body, seq, ctx) => inviteRevoke(state, body, seq, ctx.now),
  role: (state, body, seq) => role(state, body, seq),
  wg_create: (state, body, seq) => wgCreate(state, body, seq),
  wg_archive: (state, body, seq) => wgArchive(state, body, seq),
  grant: (state, body) => grant(state, body),
  ungrant: (state, body) => ungrant(state, body),
  device_assign: deviceAssign,
  device_unassign: (state, body) => deviceUnassign(state, body),
  admit,
  device_assign_org: deviceAssignOrg,
  device_unassign_org: (state, body) => deviceUnassignOrg(state, body),
};
const OTHERS: Record<string, Transition> = {
  remove: (state, body, seq) => remove(state, body, seq),
  rotate: (state, body) => rotate(state, body),
  agent_add: (state, body, seq) => agentAdd(state, body, seq),
  support_grant: (state, body, seq) => supportGrant(state, body, seq),
  support_revoke: (state, body) => supportRevoke(state, body),
  trust: (state, body) => trust(state, body),
  agent_access: (state, body) => agentAccess(state, body),
};

function applyType(state: OrgState, body: Body, seq: number, ctx: Context): OrgState | Promise<OrgState> {
  const type = body.type as string;
  const adminOnly = Object.hasOwn(ADMIN_ONLY, type);
  rights(!adminOnly || state.isAdmin(body.by as string));
  return (adminOnly ? ADMIN_ONLY : OTHERS)[type]!(state, body, seq, ctx);
}

/**
 * The state after one more entry, or a refusal (checks in the order of the module comment). `founder` is the
 * pinned founder signing key (b64u) checked by `genesis`.
 */
export async function apply(
  state: OrgState | null,
  entry: unknown,
  founder: string,
  options: ApplyOptions = {},
  firstOfAppend = false,
): Promise<OrgState> {
  const body = checkLogEntry(entry);
  const data = entry as Body;
  const seq = state === null ? 0 : state.seq + 1;
  if (body.seq !== seq) fail(firstOfAppend ? 'seq_conflict' : 'log_chain');
  if (state !== null && body.org !== state.org) fail('log_chain');
  if (body.prev !== (state === null ? '' : state.head)) fail('log_chain');
  if ((state === null) !== (body.type === 'genesis')) fail('log_genesis');
  let after: OrgState;
  if (state === null) {
    after = await genesis(body, data, founder);
  } else if (body.type === 'accept') {
    after = await accept(state, body, data, seq, options.now ?? null);
  } else if (platformJoin(state, body)) {
    const ctx = {
      platform: options.platform ?? null,
      now: options.now ?? null,
      platformAccess: !!options.platformAccess,
    };
    after = await join(state, body, data, seq, ctx);
  } else {
    // an agent adding itself is not a principal yet: its key is the one it brings (L8 does not apply)
    const self = body.type === 'agent_add' && body.by === body.subject;
    const key = self ? (body.pub as { sig: string }).sig : state.principals.get(body.by as string)?.sig;
    if (key === undefined || !(await signatureValid(key, data.sig, logText(body)))) fail('log_signature');
    rights(self || state.member(body.by as string) !== null);
    const ctx = {
      platform: options.platform ?? null,
      now: options.now ?? null,
      platformAccess: !!options.platformAccess,
    };
    after = await applyType(state, body, seq, ctx);
  }
  return after.with({ seq, head: await entryHash(data) });
}

/** Sets sealed against changes (`HolderSet`). */
const sealed = new WeakSet<Set<string>>();

/**
 * The cached answer of `epochHolders`: a set that refuses changes once built, so no caller can alter what the log
 * answers the next caller (KOR-35).
 */
class HolderSet extends Set<string> {
  constructor(items: Iterable<string>) {
    super(items);
    sealed.add(this);
  }

  override add(value: string): this {
    if (sealed.has(this)) throw new TypeError('epoch holders are read-only');
    return super.add(value);
  }

  override delete(): boolean {
    throw new TypeError('epoch holders are read-only');
  }

  override clear(): void {
    throw new TypeError('epoch holders are read-only');
  }
}

/** A verified membership log: its entries and the state after each entry (`states[seq]`). */
export class VerifiedLog {
  /** `epochHolders` per epoch key (the log is immutable, so each answer is computed once). */
  readonly #holders = new Map<string, ReadonlySet<string>>();

  constructor(
    readonly entries: readonly Entry[],
    readonly states: readonly OrgState[],
  ) {}

  /** The state at the head. */
  get state(): OrgState {
    return this.states[this.states.length - 1]!;
  }

  /** `(seq, hash)` of the last entry. */
  get head(): Head {
    return { seq: this.state.seq, hash: this.state.head };
  }

  /** The state after entry `seq` (E5 "right at `lh`"); `seq` beyond the head is `log_fork` (L10). */
  stateAt(seq: number): OrgState {
    requireLh(this, seq);
    return this.states[seq]!;
  }

  /**
   * Principals that held the key of `(scope, scope_id, epoch)` by the log: its creator and every principal that
   * could read the scope in some state in which this epoch was current. Computed once per epoch; after the first
   * state of the epoch only the principals whose rights may have changed are asked (`changedPrincipals`), and a
   * principal already found is not asked again.
   */
  epochHolders(scope: string, scopeId: string, epoch: number): ReadonlySet<string> {
    const key = epochKey(scope, scopeId, epoch);
    const known = this.#holders.get(key);
    if (known !== undefined) return known;
    const holders = new Set<string>();
    let asked: OrgState | null = null;
    for (const state of this.states) {
      if (state.epoch(scope, scopeId) !== epoch) continue;
      const candidates = (asked === null ? null : changedPrincipals(asked, state)) ?? state.principals.keys();
      asked = state;
      for (const principal of candidates) {
        if (!holders.has(principal) && state.canRead(principal, scope, scopeId)) holders.add(principal);
      }
    }
    const author = this.state.epochAuthors.get(key);
    if (author !== undefined) holders.add(author);
    const answer = new HolderSet(holders);
    this.#holders.set(key, answer);
    return answer;
  }
}

/**
 * Appends entries to a verified log (hub append semantics: a wrong first `seq` is `seq_conflict`). For a new org
 * `log` is null and `founder` the creator's registered signing key; otherwise the log's pinned founder is used.
 */
export async function appendEntries(
  log: VerifiedLog | null,
  entries: readonly unknown[],
  founder: string,
  options: ApplyOptions = {},
): Promise<VerifiedLog> {
  const states = [...(log?.states ?? [])];
  const added = [...(log?.entries ?? [])];
  const pinned = log === null ? founder : log.state.founder;
  for (const [index, entry] of entries.entries()) {
    states.push(await apply(states[states.length - 1] ?? null, entry, pinned, options, index === 0));
    added.push(entry as Entry);
  }
  if (states.length === 0) fail('log_empty');
  return new VerifiedLog(added, states);
}

/** Verifies a whole log from `seq` 0 against the pinned founder key (L1-L8); `log_empty` for no entries. */
export async function verifyLog(
  entries: readonly unknown[],
  founder: string,
  platform: PlatformState | null = null,
): Promise<VerifiedLog> {
  if (entries.length === 0) fail('log_empty');
  const states: OrgState[] = [];
  for (const entry of entries)
    states.push(await apply(states[states.length - 1] ?? null, entry, founder, { platform }));
  return new VerifiedLog(entries as Entry[], states);
}

/**
 * The reader's incremental verification: the entries after the verified head (a page of `GET /v1/orgs/{org}/log
 * ?after=`) checked against the state at the head, exactly as a full verification would (a gap is `log_chain`).
 */
export async function extendLog(
  log: VerifiedLog,
  entries: readonly unknown[],
  platform: PlatformState | null = null,
): Promise<VerifiedLog> {
  const states = [...log.states];
  for (const entry of entries)
    states.push(await apply(states[states.length - 1]!, entry, log.state.founder, { platform }));
  return new VerifiedLog([...log.entries, ...(entries as Entry[])], states);
}

/** L10, first half: an event names a head beyond the verified one, so the reader refreshes the log. */
export function needsRefresh(log: VerifiedLog, lh: number): boolean {
  return lh > log.head.seq;
}

/** L10, second half: after the refresh the log must contain `lh` (`log_fork` otherwise). */
export function requireLh(log: VerifiedLog, lh: number): void {
  if (needsRefresh(log, lh)) fail('log_fork');
}

/** What the client keeps per org between sessions (L3 founder key, L9 head). */
export interface Pinned {
  readonly founder: string;
  readonly head: Head | null;
}

/**
 * Log verification job (06-web.md section 11, job 1): the complete log as served by the hub, checked to extend the
 * stored head (L9, `log_rollback`) and verified from `seq` 0 against the pinned founder key (L1-L8). The caller
 * stores the returned log's head; any refusal blocks the org.
 */
export async function refreshLog(
  pinned: Pinned,
  entries: readonly unknown[],
  platform: PlatformState | null = null,
): Promise<VerifiedLog> {
  await checkExtends(pinned.head, entries);
  return verifyLog(entries, pinned.founder, platform);
}

/**
 * L10 for an event with head `lh`: if `lh` is beyond the verified head, `refresh` fetches and verifies the log again
 * (`refreshLog`); the refreshed log must contain `lh` (`log_fork`). Returns the log to check the event against.
 */
export async function resolveLh(
  log: VerifiedLog,
  lh: number,
  refresh: () => Promise<VerifiedLog>,
): Promise<VerifiedLog> {
  if (!needsRefresh(log, lh)) return log;
  const refreshed = await refresh();
  requireLh(refreshed, lh);
  return refreshed;
}

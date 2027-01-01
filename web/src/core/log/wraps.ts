// Wrap rules W1-W3 (04-crypto.md sections 4.2 and 6.3). TypeScript twin of `agent_hub.log.wraps`.
//
// Entitlement (who may receive a scope key) is the current read right of the verified log: members of the org
// scope, users with access to a workgroup (explicit, or inherited as admin, ADR-058) and devices assigned to it, and
// for the `cred` scope of a user the owner plus devices assigned to any workgroup in which the owner has **explicit**
// access, in any org in which the owner joined by its own entry, not by `admit` (section 2, ADR-007, ADR-058 section
// 1: the inherited read of an admin does not spread credentials; ADR-060: an admission without consent does not
// either). Decertified platform devices are passed as `excluded`. Every active agent of the owner (ADR-082, ADR-432)
// is a reader of the credential key too, unless it is revoked (`revokedAgents`); an org whose `genesis`/`accept` of
// the owner was signed by a revoked agent gives no consent.
// - W1: a principal may wrap a scope epoch for itself if it holds the key (it is entitled now).
// - W2: a holder may wrap for any principal that is entitled now. A holder of `(scope, scope_id, e)` is the creator
//   of epoch e, a principal that could read the scope while e was current, or a principal entitled now.
// - W3: the hub stores a wrap only if W1/W2 hold for `wrapped_by` in its log state; recipients re-check and ignore
//   violating wraps (`wrap_unauthorized`).
// The epoch must exist: `1 <= e <= current`. The wrapper's signature (section 4.2) is checked first
// (`signature_invalid`) under its key from an org in which it is active (else, for older wraps, from any org that
// knows it); an unknown wrapper is `wrap_unauthorized`, and with `requireActive` (hub) also a removed one.
// Support (ADR-096): a person of the verifier's support roster is entitled to every epoch `1 <= e <= current` of a
// workgroup released to support (`OrgState.supportReads`); the wrapper is a holder of that epoch from the org (support
// persons never wrap). The roster is empty by default, so a verifier without it accepts no support recipient.
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { parseTime } from '../encoding/time';
import { actTarget, actText, verifyText } from '../crypto/agent';
import { fail } from '../crypto/errors';
import * as F from '../crypto/fields';
import { verifyWrap } from '../crypto/wrap';
import { refusalCode } from './entries';
import {
  AGENT,
  compareText,
  DEVICE,
  NO_ROSTER,
  ORG,
  type OrgState,
  type Principal,
  type Roster,
  USER,
  WG,
} from './state';
import type { VerifiedLog } from './verify';

export const CRED = 'cred';
export const WRAP_KEYS = ['scope', 'scope_id', 'epoch', 'recipient_id', 'wrap', 'sig'];

/** `(scope, scope_id, epoch, recipient)`: the key of a stored wrap (and the target of `wrapKey`). */
export interface WrapSlot {
  readonly scope: string;
  readonly scope_id: string;
  readonly epoch: number;
  readonly recipient: string;
}

/** A wrap as sent to and stored by the hub (`contracts/common.json` `wrap`). */
export interface WrapRecord {
  readonly scope: string;
  readonly scope_id: string;
  readonly epoch: number;
  readonly recipient_id: string;
  readonly wrap: string;
  readonly sig: string;
}

/** A comparable key of a slot. */
export const slotKey = (slot: WrapSlot): string => `${slot.scope} ${slot.scope_id} ${slot.epoch} ${slot.recipient}`;

/** Orders slots by scope, scope ID, epoch (numerically) and recipient. */
export function compareSlots(a: WrapSlot, b: WrapSlot): number {
  return (
    compareText(a.scope, b.scope) ||
    compareText(a.scope_id, b.scope_id) ||
    a.epoch - b.epoch ||
    compareText(a.recipient, b.recipient)
  );
}

/** The API form (`GET /v1/orgs/{org}/catch-up`). */
export function slotJson(slot: WrapSlot): { scope: string; scope_id: string; epoch: number; recipient_id: string } {
  return { scope: slot.scope, scope_id: slot.scope_id, epoch: slot.epoch, recipient_id: slot.recipient };
}

/** A slot from its API form. */
export function slotOf(value: { scope: string; scope_id: string; epoch: number; recipient_id: string }): WrapSlot {
  return { scope: value.scope, scope_id: value.scope_id, epoch: value.epoch, recipient: value.recipient_id };
}

/**
 * The agents that are revoked across the verified states of a user's logs (ADR-082 section 9.1): superseded (an agent
 * of the same user with a higher generation that was added without `alongside` exists in any state; ADR-432: an agent
 * added `alongside` supersedes nobody) or removed by its user, an agent of its user or itself in any state. A removal
 * by an admin only ends its membership in that org. An agent that another agent confirmed (`Principal.via`, ADR-5003)
 * ends with every agent between it and the user.
 */
export function revokedAgents(states: Iterable<OrgState>): Set<string> {
  const agents = [...states].flatMap((state) => [...state.principals.values()].filter((p) => p.kind === AGENT));
  const newest = new Map<string, number>();
  for (const agent of agents) {
    if (agent.alongside) continue;
    newest.set(agent.parent!, Math.max(newest.get(agent.parent!) ?? 0, agent.gen!));
  }
  const ended = new Set(
    agents
      .filter((agent) => agent.removedByOwner || agent.gen! < (newest.get(agent.parent!) ?? 0))
      .map((agent) => agent.id),
  );
  const confirmed = agents.filter((agent) => agent.via?.some((id) => ended.has(id)) === true);
  return new Set([...ended, ...confirmed.map((agent) => agent.id)]);
}

/**
 * The agent `agentId` of `person`, when a verifier that reads the log itself may take its act as one of an agent with
 * full access (ADR-4880). `org` is the one organization the verifier decides for, from its own configuration: `state`
 * is the verified log of exactly that organization and names the agent as an active agent of this active person with
 * the kind of access `full`, and no log of the person, this one or one of `others`, says it is revoked (else
 * `log_rights`). The log of another organization never stands in for `state`; the logs in `others` only ever take an
 * agent away. A revocation ends the agent here as soon as a verified log shows it; nothing else ends it, no time and
 * no sign-in of the person. `requireFullAct` then checks the agent's signature over the act.
 */
export function requireFullAgent(
  state: OrgState,
  org: string,
  person: string,
  agentId: string,
  others: Iterable<OrgState> = [],
): Principal {
  const [found, user] = [state.member(agentId), state.member(person)];
  if (state.org !== org) fail('log_rights');
  if (found === null || user === null || found.parent !== person || found.access !== 'full') fail('log_rights');
  if (revokedAgents([state, ...others]).has(agentId)) fail('log_rights');
  return found;
}

/**
 * The longest time before its end at which a verifier takes a signed act, in milliseconds, and the most a verifier may
 * choose as its own: the time the hub gives a challenge.
 */
export const ACT_WINDOW_MS = 300_000;

/**
 * What an agent hands a verifier for one act: the fields of `actText`, with `name` what follows the organization in
 * the target (`actTarget`), and the agent's signature.
 */
export interface SignedAct {
  readonly act: string;
  readonly name: string;
  readonly content: Uint8Array;
  readonly person: string;
  readonly agentId: string;
  readonly challenge: Uint8Array;
  readonly expires: string;
  readonly signature: string;
}

/**
 * The challenges a verifier has taken, each kept until its statement ends; from then on the time refuses it. They live
 * in memory: a verifier that restarts keeps them elsewhere, or takes no act for `ACT_WINDOW_MS` after its start.
 */
export class UsedChallenges {
  readonly #until = new Map<string, number>();

  /** Whether `challenge` is taken for the first time; it is then kept until `until` (Unix milliseconds). */
  readonly firstUse = (challenge: Uint8Array, until: number): boolean => {
    const ended = until - ACT_WINDOW_MS; // a statement is taken only within the window of its end, so these are over
    for (const [known, end] of [...this.#until]) if (end <= ended) this.#until.delete(known);
    const key = b64uEncode(challenge);
    if (this.#until.has(key)) return false;
    this.#until.set(key, until);
    return true;
  };
}

/** The verifier's own facts for `requireFullAct`: its clock, its memory of challenges and its maximum. */
export interface ActFacts {
  /** The verifier's clock, Unix milliseconds. */
  readonly now: number;
  /** True once per challenge, which is then kept until `end` (`UsedChallenges.firstUse`). */
  readonly firstUse: (challenge: Uint8Array, end: number) => boolean;
  /** The verifier's own maximum in milliseconds, at most `ACT_WINDOW_MS` (the default). */
  readonly windowMs?: number;
  readonly others?: Iterable<OrgState>;
}

/**
 * The agent whose act `signed` a verifier outside the hub may carry out in the organization `org` (ADR-4880): an agent
 * with full access by `requireFullAgent`, and its signature over the statement the verifier builds itself. Everything
 * that bounds the signature is the verifier's own: the organization (the target is `actTarget(org, signed.name)`, so a
 * signature made for another organization does not verify), the time (the statement counts only while
 * `now < expires <= now + windowMs`, whatever end the signer wrote) and the use (`firstUse` answers true once per
 * challenge). What this function cannot know stays with the caller: it compares the act, the name, the content and the
 * person of `signed` with its own values before it carries the act out, and the key of the person in `state` with the
 * one it has pinned. `log_rights` for the agent or the organization, `signature_invalid` for the signature, the time or
 * a second use.
 */
export async function requireFullAct(
  state: OrgState,
  org: string,
  signed: SignedAct,
  facts: ActFacts,
): Promise<Principal> {
  const found = requireFullAgent(state, org, signed.person, signed.agentId, facts.others ?? []);
  const [end, windowMs] = [parseTime(signed.expires), facts.windowMs ?? ACT_WINDOW_MS];
  if (!(windowMs > 0 && windowMs <= ACT_WINDOW_MS) || !(facts.now < end && end <= facts.now + windowMs))
    fail('signature_invalid');
  const text = actText({
    act: signed.act,
    agentId: signed.agentId,
    challenge: signed.challenge,
    content: signed.content,
    expires: signed.expires,
    person: signed.person,
    target: actTarget(org, signed.name),
  });
  await verifyText(b64uDecode(found.sig), signed.signature, text);
  if (!facts.firstUse(signed.challenge, end)) fail('signature_invalid');
  return found;
}

/**
 * The user's membership gives consent (ADR-082 section 9.1 as amended): joined by its own key, or by an agent that is
 * not revoked, or confirmed explicitly by the user (`trust`, its `anchors`: the user, or any of its agents that is not
 * revoked - with several agents, ADR-432, one revoked signer does not withdraw the confirmation of another). A
 * re-pairing, an agent adding itself or a clean-up never confirms; only the person does, org by org.
 */
export function anchored(member: Principal, revoked: Set<string>): boolean {
  const { joinAgent, anchors } = member;
  return joinAgent === null || !revoked.has(joinAgent) || anchors.some((anchor) => !revoked.has(anchor));
}

/**
 * The orgs among `states` in which the user `owner` joined by its own entry through an agent that is revoked since and
 * has not confirmed its membership (`trust` by the user or by any of its agents that is not revoked, over every agent
 * of the user in `states`, ADR-432): their devices are no readers of its `CK` until it does.
 */
export function unconfirmed(states: Iterable<OrgState>, owner: string): string[] {
  const list = [...states];
  const revoked = revokedAgents(list);
  return list
    .filter((state) => {
      const member = state.member(owner);
      return member !== null && member.kind === USER && member.consented && !anchored(member, revoked);
    })
    .map((state) => state.org)
    .sort(compareText);
}

/**
 * For a user: the owner, its active agents that are not revoked, and every active device assigned to a workgroup in
 * which the owner has explicit access, over all orgs in which the owner joined by its own entry (an org that admitted
 * the owner without its consent gets no credential key, ADR-060; neither does one whose join of the owner a revoked
 * agent signed, ADR-082, unless the owner confirmed that membership since, `anchored`). For an organization among `states` (the credential key of its company accounts and
 * its subscriptions, KM-35, ADR-078 as amended by ADR-1892): every active device assigned to a workgroup of it, every
 * active admin of it and every agent of such an admin that is not revoked.
 */
export function credReaders(states: Iterable<OrgState>, owner: string, excluded: Iterable<string> = []): Set<string> {
  const skip = new Set(excluded);
  const list = [...states];
  const revoked = revokedAgents(list);
  const org = list.find((state) => state.org === owner);
  if (org !== undefined) {
    const readers = new Set(
      [...org.principals.keys()].filter((device) => !skip.has(device) && credDevice(org, owner, device)),
    );
    for (const [id, principal] of org.principals) {
      if (principal.kind !== USER || org.member(id) === null || !org.isAdmin(id)) continue; // active admins (ADR-1892)
      readers.add(id);
      for (const agent of org.activeAgents(id)) if (!revoked.has(agent.id)) readers.add(agent.id);
    }
    return readers;
  }
  const found = new Set([owner]);
  for (const state of list) {
    const user = state.member(owner);
    if (user === null) continue;
    for (const agent of state.activeAgents(owner)) if (!revoked.has(agent.id)) found.add(agent.id);
    if (!user.consented || !anchored(user, revoked)) continue;
    for (const device of state.principals.keys()) {
      if (!skip.has(device) && credDevice(state, owner, device)) found.add(device);
    }
  }
  return found;
}

/**
 * The device test of `credReaders` for one principal in one state, without the owner's own conditions and without
 * exclusions: a device of the state assigned to a workgroup in which the owner (a user) has explicit access, or for an
 * organization `owner` (`state.org`) assigned to any workgroup.
 */
export function credDevice(state: OrgState, owner: string, principal: string): boolean {
  if (state.principals.get(principal)?.kind !== DEVICE) return false;
  const wgs = state.deviceWgs(principal);
  return state.org === owner ? wgs.length > 0 : wgs.some((wg) => state.explicitAccess(owner, wg) !== null);
}

/** W1/W2 for an `org` or `wg` scope of this log; `roster` the support persons (ADR-096). */
export function mayWrap(
  log: VerifiedLog,
  slot: WrapSlot,
  wrappedBy: string,
  excluded: Iterable<string> = [],
  roster: Roster = NO_ROSTER,
): boolean {
  const state = log.state;
  if (!(slot.scope === ORG || slot.scope === WG)) return false;
  if (!(slot.epoch >= 1 && slot.epoch <= state.epoch(slot.scope, slot.scope_id))) return false;
  // `state.readers(…).includes(p)`, without listing and sorting every reader per slot
  const skip = new Set(excluded);
  const reader = (principal: string) => !skip.has(principal) && state.canRead(principal, slot.scope, slot.scope_id);
  const member = reader(slot.recipient);
  if (!member && !(slot.scope === WG && state.supportReads(roster, slot.recipient, slot.scope_id))) return false;
  // W1 only for a reader of the log: a support person never wraps, not even for itself
  if (member && wrappedBy === slot.recipient) return true;
  return reader(wrappedBy) || log.epochHolders(slot.scope, slot.scope_id, slot.epoch).has(wrappedBy);
}

/**
 * W1/W2 for the `cred` scope of user or organization `slot.scope_id` (its epochs live outside the membership logs); for
 * an organization an active admin of it may wrap as well (it creates each epoch with the company record it seals).
 */
export function mayWrapCred(
  states: readonly OrgState[],
  slot: WrapSlot,
  wrappedBy: string,
  currentEpoch: number,
  excluded: Iterable<string> = [],
): boolean {
  const readers = credReaders(states, slot.scope_id, excluded);
  const admin = states.some((state) => state.org === slot.scope_id && state.isAdmin(wrappedBy));
  return (
    slot.scope === CRED &&
    slot.epoch >= 1 &&
    slot.epoch <= currentEpoch &&
    readers.has(slot.recipient) &&
    (wrappedBy === slot.recipient || readers.has(wrappedBy) || admin)
  );
}

/**
 * The wrapper's key: from an org in which it is active, else (readers re-checking an older wrap) from any org that
 * knows it; `requireActive` (the hub storing a new wrap) refuses removed wrappers.
 */
function signer(states: readonly OrgState[], principal: string, requireActive: boolean): string {
  let known: Principal[] = states.flatMap((state) => state.member(principal) ?? []);
  if (known.length === 0 && !requireActive) known = states.flatMap((state) => state.principals.get(principal) ?? []);
  if (known.length === 0) fail('wrap_unauthorized');
  return known[0]!.sig;
}

async function slotAndSignature(
  wrap: unknown,
  wrappedBy: string,
  states: readonly OrgState[],
  requireActive: boolean,
): Promise<WrapSlot> {
  const data = F.requireKeys(wrap, WRAP_KEYS);
  if (!Number.isInteger(data.epoch)) fail('header_invalid');
  const slot = {
    scope: data.scope as string,
    scope_id: data.scope_id as string,
    epoch: data.epoch as number,
    recipient: data.recipient_id as string,
  };
  const key = signer(states, wrappedBy, requireActive);
  await verifyWrap(b64uDecode(key), slot, data.wrap as string, data.sig);
  return slot;
}

/**
 * W3 for an `org`/`wg` wrap `{scope, scope_id, epoch, recipient_id, wrap, sig}` created by `wrappedBy`. The hub
 * passes `requireActive` (a removed principal stores no wraps); recipients re-checking stored wraps leave it false,
 * so a wrap stays valid after its wrapper was removed. `roster`: the support persons (ADR-096).
 */
export async function checkWrap(
  wrap: unknown,
  wrappedBy: string,
  log: VerifiedLog,
  excluded: Iterable<string> = [],
  requireActive = false,
  roster: Roster = NO_ROSTER,
): Promise<WrapSlot> {
  const skip = [...excluded];
  const slot = await slotAndSignature(wrap, wrappedBy, [log.state], requireActive);
  if (!mayWrap(log, slot, wrappedBy, skip, roster)) fail('wrap_unauthorized');
  return slot;
}

/** W3 for a `cred` wrap; `logs` are the verified logs of the owner's orgs, `currentEpoch` the owner's CK epoch. */
export async function checkCredWrap(
  wrap: unknown,
  wrappedBy: string,
  logs: readonly VerifiedLog[],
  currentEpoch: number,
  excluded: Iterable<string> = [],
  requireActive = false,
): Promise<WrapSlot> {
  const skip = [...excluded];
  const states = logs.map((log) => log.state);
  const slot = await slotAndSignature(wrap, wrappedBy, states, requireActive);
  if (!mayWrapCred(states, slot, wrappedBy, currentEpoch, skip)) fail('wrap_unauthorized');
  return slot;
}

/** A fetched wrap (`GET /v1/wraps`, `GET /v1/device/wraps`) with the principal that created it. */
export interface FetchedWrap {
  readonly wrap: unknown;
  readonly wrappedBy: string;
}

/** The outcome of the wrap verification job: the accepted wraps and the refused ones with their codes. */
export interface WrapCheck {
  readonly accepted: { readonly slot: WrapSlot; readonly wrap: WrapRecord }[];
  readonly ignored: { readonly wrap: unknown; readonly code: string }[];
}

/**
 * Wrap verification job (06-web.md section 11, job 2): every fetched `org`/`wg` wrap is checked (signature, W1-W2);
 * violations are ignored and counted, never used.
 */
export async function verifyWraps(
  fetched: readonly FetchedWrap[],
  log: VerifiedLog,
  excluded: Iterable<string> = [],
): Promise<WrapCheck> {
  const skip = [...excluded];
  const result: { accepted: WrapCheck['accepted'][number][]; ignored: WrapCheck['ignored'][number][] } = {
    accepted: [],
    ignored: [],
  };
  for (const item of fetched) {
    try {
      const slot = await checkWrap(item.wrap, item.wrappedBy, log, skip);
      result.accepted.push({ slot, wrap: item.wrap as WrapRecord });
    } catch (error) {
      result.ignored.push({ wrap: item.wrap, code: refusalCode(error) });
    }
  }
  return result;
}

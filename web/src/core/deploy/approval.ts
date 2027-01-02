// The approval page of one production deploy request, `/deploy/<target>/<request ID>` (ADR-849 section 7): everything
// it reads, checks, counts and signs, through the Agent API only.
//
// - `loadApproval`: the target (`GET /v1/deploy-targets/{id}`; the hub answers a person who does not read its workgroup
//   `not_found`, which the page shows as `forbidden`), found in the organization whose verified log holds its workgroup
//   and opened with the workgroup key (`targets.ts`); beside it its mailbox (`mailbox.ts`) from the newest entry
//   back, ten at a time, until everything of the request is read (`covers`), opened with the reader key; `readOn` adds
//   what came since.
// - `assemble` (pure but for WebCrypto, the unit tests' entry point): the proposal of the request - opened, the device's
//   signature checked against the target's device key in `dfx-deploy-proposal`, `meta` matching the text, the text
//   parsed with the gate's rules (`request.ts`), its repository, environment, branch and target those of the target -,
//   the newest status the device signed, and the signatures of the request. Signing is refused, each with its reason,
//   when the target is retired, the request is not in the mailbox, its box does not open, the device's signature does
//   not verify, its `meta` names another text, the gate's parser refuses the text, it names another target, it expired,
//   a newer proposal the device signed superseded it, the device's newest status names it deployed, or the read of the
//   mailbox stopped before it had everything of the request (`cut`).
// - Counting follows the gate's T7 as far as the page sees it: distinct fingerprints of the signatures that verify over
//   exactly the text (a passkey with WebCrypto, an Ed25519 key of the agent tool); the same key twice is one, two keys of
//   one person are two. The number is "signatures on the platform"; what the device counted against its own list is in
//   its status. The own key of an agent counts only for an active agent with full access that the verified logs of the
//   person in front of the page prove (`Agents`, `agentsOf`; ADR-5312 section 9), read here and never taken from an
//   answer of the hub; while a log the answer needs is not verified, the signature is not counted and the reason names
//   the missing log (`log_unavailable`), never the agent (`agent_unproven`).
// - `sign`: the person's gesture with one of their keys (a passkey they sign in with, or a dedicated one) that has not
//   signed, over exactly the shown text (the options of `release/releaseApproval.ts`: the signed-data blob, that one
//   credential, user verification required, no extensions), wrapped unchanged and verified here (P-256 with
//   WebCrypto), sealed to the device and the reader. `store` posts the kept entry
//   (`POST .../signatures`); a retry after a lost reply sends the same bytes, so the mailbox answers the same `seq`
//   and no key is counted twice.
import { meOrgs } from '../account/session';
import { getAssertion, type Credentials } from '../account/ceremony';
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { sha256 } from '../crypto/subtle';
import { bytesOf, equalBytes, toHex, utf8 } from '../encoding/bytes';
import { isPlainObject } from '../encoding/json';
import { WG } from '../log/state';
import { requireFullAgent } from '../log/wraps';
import { HubError } from '../net/signedFetch';
import type { ApprovalKey } from '../release/approvalKeys';
import { approvalOptions } from '../release/releaseApproval';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import {
  type Entry,
  type Listed,
  type Mailbox,
  openEntry,
  postSignature,
  readEntries,
  readNewest,
  signatureEntry,
} from './mailbox';
import {
  checkTime,
  type DeployRequest,
  type DeviceStatus,
  parseRequest,
  parseStatus,
  type RequestReason,
  type RequestRefused,
} from './request';
import {
  NS_PROPOSAL,
  NS_STATUS,
  parseSshsig,
  skKeyOf,
  verifyApproval,
  verifyDeviceSignature,
  wrapAssertion,
} from './sshsig';
import { type DeployTarget, openTarget } from './targets';

/** The signatures one deploy needs on the device (the gate's `REQUIRED_KEYS`). */
export const REQUIRED = 2;
/** The entries one read of the page asks the hub for (ADR-796 C3). */
const PAGE = 10;
/** How far ahead of its receipt the hub lets a proposal expire (ADR-849 section 3.4: 24 hours and 5 minutes). */
export const PROPOSAL_AHEAD_MS = (24 * 60 + 5) * 60_000;
const REQUEST_ID = /^[0-9a-f]{64}$/;
const UUID7 = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/** Why signing is not offered, each with its own words on the page. */
export type Refusal =
  | { readonly kind: 'retired' }
  | { readonly kind: 'not_found' }
  | { readonly kind: 'unreadable' }
  | { readonly kind: 'device_signature' }
  | { readonly kind: 'meta' }
  | { readonly kind: 'text'; readonly reason: RequestReason }
  | { readonly kind: 'target_mismatch' }
  | { readonly kind: 'expired' }
  | { readonly kind: 'superseded' }
  | { readonly kind: 'deployed' }
  | { readonly kind: 'cut' };

/** The proposal of the request, as far as it opened. */
export interface ProposalView {
  readonly seq: number;
  /** The text, only once the device's signature over it verified. */
  readonly text: string | null;
  /** The parsed request, only for a text the gate's parser takes. */
  readonly request: DeployRequest | null;
}

/** One signature entry of the request. */
export interface SignatureView {
  readonly seq: number;
  /** The fingerprint of the key that verified, or null for one that did not. */
  readonly fingerprint: string | null;
  /** The fingerprint `meta` names (what the entry claims). */
  readonly claimed: string;
  /** Why a signature that verified is not counted: the reader's logs do not prove the agent whose key it is
   *  (`agent_unproven`), or a log the answer needs could not be read (`log_unavailable`); else null. */
  readonly reason: 'agent_unproven' | 'log_unavailable' | null;
}

/**
 * What the reader's own verified logs say of an Ed25519 key that signed (ADR-5312 section 9, the twin of `Agents` in
 * `agent_hub/deploy/approval.py`): `none` when it is the key of no agent, `proven` for the own key of an active agent
 * with full access that no log of the reader revokes (`requireFullAgent`), `unproven` for the key of any other agent,
 * and `unread` while a log the answer needs is not verified here. Only `none` and `proven` count; `unread` names the
 * missing log and never the agent, because what could not be read proves nothing against anybody.
 */
export type Standing = 'none' | 'proven' | 'unproven' | 'unread';
export type Agents = (raw: Uint8Array) => Promise<Standing>;

/** The device's newest status that verified, with its lines about this request. */
export interface StatusView {
  readonly seq: number;
  /** The signed text itself; the records of a release's rollout are lines of it (`release/rollout.ts`). */
  readonly text: string;
  readonly status: DeviceStatus;
  readonly results: DeviceStatus['results'];
}

/** Everything the page shows. */
export interface ApprovalView {
  readonly target: DeployTarget;
  readonly requestId: string;
  readonly proposal: ProposalView | null;
  /** Empty: signing is offered. */
  readonly refusals: readonly Refusal[];
  readonly signatures: readonly SignatureView[];
  /** Distinct fingerprints of the verified signatures (module comment). */
  readonly fingerprints: readonly string[];
  readonly status: StatusView | null;
  /** More entries exist than one read follows. */
  readonly cut: boolean;
}

const kindOf = (item: Listed): unknown =>
  isPlainObject(item.entry) && isPlainObject(item.entry.header) ? item.entry.header.kind : undefined;

const requestOf = (item: Listed): unknown =>
  isPlainObject(item.entry) && isPlainObject(item.entry.header) && isPlainObject(item.entry.header.meta)
    ? item.entry.header.meta.request
    : undefined;

/** The request ID of a text: the lower-case hex SHA-256 of its bytes, as the gate computes it. */
const textIdOf = async (text: string): Promise<string> => toHex(await sha256(utf8(text)));

type Opened =
  | { readonly ok: true; readonly text: string; readonly sig: string; readonly meta: Readonly<Record<string, string>> }
  | { readonly ok: false; readonly refusal: Refusal };

/** One proposal opened and its device signature checked (ADR-849 section 3.4, "Checks of a reader after opening"). */
async function openProposal(target: DeployTarget, item: Listed): Promise<Opened> {
  let opened;
  try {
    opened = await openEntry(item.entry, 'proposal', target.id, 'reader', target.reader!);
  } catch {
    return { ok: false, refusal: { kind: 'unreadable' } };
  }
  const text = opened.body.text!;
  try {
    await verifyDeviceSignature(opened.body.sig, utf8(text), NS_PROPOSAL, target.deviceKey);
  } catch {
    return { ok: false, refusal: { kind: 'device_signature' } };
  }
  return { ok: true, text, sig: opened.body.sig, meta: opened.header.meta };
}

/** The checks of the text of a verified proposal: `meta`, the gate's parser, the target, the time. */
async function checkText(
  target: DeployTarget,
  opened: Extract<Opened, { ok: true }>,
  requestId: string,
  now: number,
): Promise<{ request: DeployRequest | null; refusals: Refusal[] }> {
  let request: DeployRequest;
  try {
    request = await parseRequest(opened.text);
  } catch (caught) {
    // `parseRequest` throws nothing but `RequestRefused`
    return { request: null, refusals: [{ kind: 'text', reason: (caught as RequestRefused).reason }] };
  }
  const notAfter = request.lines.find(([name]) => name === 'not-after')![1];
  if (request.requestId !== requestId || opened.meta.request !== requestId || opened.meta.not_after !== notAfter) {
    return { request: null, refusals: [{ kind: 'meta' }] };
  }
  const refusals: Refusal[] = [];
  const secret = target.secret!;
  if (
    request.repository !== secret.repository ||
    request.environment !== secret.environment ||
    request.branch !== secret.branch ||
    request.target !== secret.target
  ) {
    refusals.push({ kind: 'target_mismatch' });
  }
  try {
    checkTime(request, now);
  } catch (caught) {
    // `checkTime` throws nothing but `RequestRefused`
    const { reason } = caught as RequestRefused;
    refusals.push(reason === 'expired' ? { kind: 'expired' } : { kind: 'text', reason });
  }
  return { request, refusals };
}

/** The device's newest status that verifies and names the target. */
export async function newestStatus(target: DeployTarget, entries: readonly Listed[]): Promise<StatusView | null> {
  const statuses = entries.filter((item) => kindOf(item) === 'status').reverse();
  for (const item of statuses) {
    try {
      const { body } = await openEntry(item.entry, 'status', target.id, 'reader', target.reader!);
      await verifyDeviceSignature(body.sig, utf8(body.text!), NS_STATUS, target.deviceKey);
      const status = parseStatus(body.text!);
      if (status.target !== target.secret!.target) continue;
      return { seq: item.seq, text: body.text!, status, results: [] };
    } catch {
      // a status that does not open or verify is no status of the device
    }
  }
  return null;
}

/** The reader of the logs of the person in front of the page: the organization `org` of the target, whose verified log
 *  says whose key an Ed25519 key is, and every other log of the person, which may revoke an agent (`Agents`). A log
 *  that is not verified yet is asked for once, and only when a key of an agent signed. */
export function agentsOf(context: Pick<TasksContext, 'store' | 'refreshLog'>, org: string): Agents {
  return async (raw) => {
    const entryOf = (id: string) => orgEntry(context.store.getState().orgs, id);
    const unread = (id: string) => entryOf(id).log === null || entryOf(id).blocked !== null;
    if (unread(org)) return 'unread';
    const { state } = entryOf(org).log!;
    const key = b64uEncode(raw);
    const owners = [...state.principals.values()].filter((found) => found.parent !== null && found.sig === key);
    if (owners.length === 0) return 'none';
    const rest = meOrgs(context.store.getState().me.profile)
      .map((item) => item.org_id)
      .filter((id) => id !== org);
    for (const id of rest) {
      if (entryOf(id).log === null && entryOf(id).blocked === null) await context.refreshLog(id).catch(() => false);
    }
    if (rest.some(unread)) return 'unread';
    const others = rest.map((id) => entryOf(id).log!.state);
    const proven = owners.some((found) => {
      try {
        requireFullAgent(state, org, found.parent!, found.id, others);
        return true;
      } catch {
        return false;
      }
    });
    return proven ? 'proven' : 'unproven';
  };
}

/** Why a signature that verified does not count, from what the reader's logs say of its key. */
const UNCOUNTED = { unproven: 'agent_unproven', unread: 'log_unavailable' } as const;

/** The signatures of the request, each verified over exactly `text` (null: nothing can be verified); the key of an
 *  agent counts only as `agents` says (`Agents`). */
async function signaturesOf(
  target: DeployTarget,
  entries: readonly Listed[],
  requestId: string,
  text: string | null,
  origin: string,
  agents: Agents,
): Promise<SignatureView[]> {
  const out: SignatureView[] = [];
  for (const item of entries) {
    if (kindOf(item) !== 'signature' || requestOf(item) !== requestId) continue;
    let claimed = '';
    let fingerprint: string | null = null;
    let reason: SignatureView['reason'] = null;
    try {
      const { header, body } = await openEntry(item.entry, 'signature', target.id, 'reader', target.reader!);
      claimed = header.meta.fingerprint!;
      if (text !== null) {
        const verified = await verifyApproval(body.sig, utf8(text), origin);
        // `meta.fingerprint` is the fingerprint of the key inside the signature (section 3.4)
        if (verified === claimed) {
          // a key that verified and is no passkey is an Ed25519 key: the last 32 bytes of its blob (`verifyApproval`)
          const { keyBlob } = parseSshsig(body.sig);
          const standing = skKeyOf(keyBlob) === null ? await agents(keyBlob.slice(-32)) : 'none';
          if (standing === 'unproven' || standing === 'unread') reason = UNCOUNTED[standing];
          else fingerprint = verified;
        }
      }
    } catch {
      fingerprint = null;
    }
    out.push({ seq: item.seq, fingerprint, claimed, reason });
  }
  return out;
}

/** The page of request `requestId` of an opened `target` from its mailbox `entries` at `now` (module comment). */
export async function assemble(
  target: DeployTarget,
  entries: readonly Listed[],
  requestId: string,
  now: number,
  origin: string,
  agents: Agents,
  cut = false,
): Promise<ApprovalView> {
  const refusals: Refusal[] = [];
  if (target.retiredAt !== null) refusals.push({ kind: 'retired' });
  // every proposal that opens and verifies, with the request ID of its text: the header is the hub's and checked
  // against the body before it counts (section 3.4)
  type Verified = { item: Listed; opened: Extract<Opened, { ok: true }>; textId: string };
  const verified: Verified[] = [];
  let failed: Refusal | null = null;
  let failedSeq: number | null = null;
  for (const item of entries) {
    if (kindOf(item) !== 'proposal') continue;
    const opened = await openProposal(target, item);
    if (opened.ok) verified.push({ item, opened, textId: await textIdOf(opened.text) });
    else if (requestOf(item) === requestId) [failed, failedSeq] = [opened.refusal, item.seq];
  }
  // the newest whose text is the request and whose header names it; else the newest whose text or header is the request
  // (refused for its `meta`); without one, the reason of the newest that names it
  const newestOf = (test: (item: Verified) => boolean) => verified.filter(test).at(-1) ?? null;
  const names = (item: Verified) => requestOf(item.item) === requestId;
  const found =
    newestOf((item) => item.textId === requestId && names(item)) ??
    newestOf((item) => item.textId === requestId || names(item));
  let proposal: ProposalView | null = null;
  if (found === null) {
    refusals.push(failed ?? { kind: 'not_found' });
    if (failedSeq !== null) proposal = { seq: failedSeq, text: null, request: null };
  } else {
    const checked = await checkText(target, found.opened, requestId, now);
    proposal = { seq: found.item.seq, text: found.opened.text, request: checked.request };
    refusals.push(...checked.refusals);
    // a newer proposal of another request of this target supersedes this one (section 3.7 step 4), counted only once
    // it passes the checks of section 3.4: the device's signature, the gate's parser, its header against its text and
    // the target's fields
    for (const other of verified) {
      // a later box of this same text passes no check below that `found` did not: it supersedes nothing
      if (other.item.seq <= found.item.seq || other.textId === requestId) continue;
      const own = await checkText(target, other.opened, other.textId, now);
      if (own.request !== null && !own.refusals.some((item) => item.kind === 'target_mismatch')) {
        refusals.push({ kind: 'superseded' });
        break;
      }
    }
  }
  const newest = await newestStatus(target, entries);
  const status =
    newest === null ? null : { ...newest, results: newest.status.results.filter((line) => line.request === requestId) };
  if (status !== null && status.status.request === requestId) refusals.push({ kind: 'deployed' });
  // the read stopped before it had everything of the request: a proposal, status or signature may be among the rest
  if (cut) refusals.push({ kind: 'cut' });
  const verifiedText = proposal?.request !== null && proposal?.request !== undefined ? proposal.text : null;
  const signatures = await signaturesOf(target, entries, requestId, verifiedText, origin, agents);
  const fingerprints = [
    ...new Set(signatures.flatMap((item) => (item.fingerprint === null ? [] : [item.fingerprint]))),
  ];
  return { target, requestId, proposal, refusals, signatures, fingerprints, status, cut };
}

/** Where the target lives: its organization and workgroup. */
export interface Place {
  readonly org: string;
  readonly wg: string;
}

const refused = (code: string, status = 403): never => {
  throw new HubError(code, status);
};

/** The organization of the user whose verified log holds `wg` and in which the user reads it, else `forbidden`. */
async function placeOf(context: TasksContext, wg: string): Promise<Place> {
  const { userId, profile } = context.store.getState().me;
  for (const { org_id: org } of meOrgs(profile)) {
    const known = () => orgEntry(context.store.getState().orgs, org);
    if (known().log === null && known().blocked === null) await context.refreshLog(org);
    const log = known().log;
    if (log === null || !log.state.workgroups.has(wg)) continue;
    if (userId === null || !log.state.canRead(userId, WG, wg)) return refused('forbidden');
    return { org, wg };
  }
  return refused('forbidden');
}

/** The hub answers a person who does not read the target's workgroup `not_found` on the target and its mailbox, so that
 *  a stranger learns nothing of it; on this page that person gets `forbidden` (ADR-849 section 7). */
const hidden = (caught: unknown): never => {
  if (caught instanceof HubError && caught.code === 'not_found') return refused('forbidden');
  throw caught;
};

/** Whether a route's parameters name a target and a request (a UUIDv7 and 64 lower-case hex characters). */
export const validAddress = (target: unknown, request: unknown): boolean =>
  typeof target === 'string' && UUID7.test(target) && typeof request === 'string' && REQUEST_ID.test(request);

/** Whether the entries read so far, the newest first and more of them at each call, hold everything of request
 *  `requestId`: its proposal (so every newer one too), a status of the device, and every entry since the request can
 *  first have been proposed - the hub takes no proposal that expires more than `PROPOSAL_AHEAD_MS` after it, and a
 *  signature follows its proposal. Only a proposal and a status that verify count, as in `assemble`: behind one that
 *  does not, an older one may. The target `opening` is waited for only once the headers name both. */
export function covers(requestId: string, opening: Promise<DeployTarget>) {
  let checked = 0;
  let notAfter: string | null = null;
  let status = false;
  return async (newestFirst: readonly Listed[]): Promise<boolean> => {
    const own = (item: Listed) => kindOf(item) === 'proposal' && requestOf(item) === requestId;
    if (!newestFirst.some(own) || !newestFirst.some((item) => kindOf(item) === 'status')) return false;
    const target = await opening;
    const fresh = newestFirst.slice(checked);
    checked = newestFirst.length;
    for (const item of fresh) {
      if (notAfter === null && own(item)) {
        const opened = await openProposal(target, item);
        if (opened.ok && (await textIdOf(opened.text)) === requestId) notAfter = opened.meta.not_after!;
      } else if (!status && kindOf(item) === 'status') {
        status = (await newestStatus(target, [item])) !== null;
      }
    }
    if (notAfter === null || !status) return false;
    return Date.parse(newestFirst.at(-1)!.received) < Date.parse(notAfter) - PROPOSAL_AHEAD_MS;
  };
}

/** The page of `/deploy/<target>/<request>` (module comment); the hub's `not_found` is `forbidden` (`hidden`), and a
 *  target that does not open is refused with its code. */
export async function loadApproval(
  context: TasksContext,
  targetId: string,
  requestId: string,
  origin: string,
): Promise<{ readonly place: Place; readonly view: ApprovalView; readonly mailbox: Mailbox }> {
  if (!validAddress(targetId, requestId)) return refused('not_found', 404);
  // the mailbox read needs only the target ID: it runs side by side with the target read (06-web.md section 12.2a);
  // a target that does not open refuses with its own code and drops the entries unread
  const opening = openPlaced(context, targetId);
  const opened = opening.then(({ target }) => target);
  opened.catch(() => undefined);
  const reading = readNewest(context, targetId, PAGE, covers(requestId, opened)).catch(hidden);
  reading.catch(() => undefined);
  const { place, target } = await opening;
  const mailbox = await reading;
  const agents = agentsOf(context, place.org);
  const view = await assemble(target, mailbox.entries, requestId, context.now(), origin, agents, mailbox.cut);
  return { place, view, mailbox };
}

/** The target `targetId` opened, and where it lives. */
async function openPlaced(
  context: TasksContext,
  targetId: string,
): Promise<{ readonly place: Place; readonly target: DeployTarget }> {
  const answer = await context.client
    .request('GET', `/v1/deploy-targets/${encodeURIComponent(targetId)}`)
    .catch(hidden);
  const row = isPlainObject(answer) ? answer.target : undefined;
  const wg = isPlainObject(row) && typeof row.wg === 'string' ? row.wg : refused('unavailable', 200);
  const place = await placeOf(context, wg);
  const target = await openTarget(context, place.org, wg, row);
  if (target.id !== targetId) return refused('unavailable', 200);
  // a record that does not open leaves `secret` and `reader` null with its code (`openTarget`)
  if (target.secret === null) return refused(target.code!, 200);
  return { place, target };
}

/** `mailbox` with the entries added since it was read: only those are asked for, so the reads of one signature stay few
 *  (the hub answers 60 entry reads of a target per minute). */
export async function readOn(
  context: Pick<TasksContext, 'client'>,
  target: string,
  mailbox: Mailbox,
): Promise<Mailbox> {
  const { entries, cut } = await readEntries(context, target, mailbox.entries.at(-1)?.seq ?? 0, PAGE);
  return { entries: [...mailbox.entries, ...entries], cut: mailbox.cut || cut };
}

/** The approval keys of the person that have not signed (by the fingerprints that verified), in their order. */
export const unsignedKeys = (keys: readonly ApprovalKey[], view: ApprovalView): ApprovalKey[] =>
  keys.filter((key) => !view.fingerprints.includes(key.fingerprint));

/** Whether signing is offered: no refusal and a parsed request. */
export const offered = (view: ApprovalView): boolean => view.refusals.length === 0 && view.proposal?.request != null;

/** One signature kept in memory after the gesture: every retry sends exactly this entry again (module comment). */
export interface Kept {
  readonly key: ApprovalKey;
  readonly signature: string;
  readonly entry: Entry;
}

/** The person's gesture over exactly the shown text with exactly `key`, wrapped, verified and sealed; nothing is sent.
 *  A cancelled gesture rejects with `CeremonyCancelled`. */
export async function sign(
  context: Pick<TasksContext, 'now'>,
  credentials: Credentials,
  view: ApprovalView,
  key: ApprovalKey,
  rpId: string,
  origin: string,
): Promise<Kept> {
  const request = view.proposal?.request;
  if (!offered(view) || request == null || view.fingerprints.includes(key.fingerprint)) {
    return refused('forbidden');
  }
  // the view may be older than the request's expiry: the time is checked again at the gesture (`RequestRefused`)
  try {
    checkTime(request, context.now());
  } catch {
    return refused('forbidden');
  }
  const assertion = await getAssertion(credentials, await approvalOptions(request.text, key, rpId));
  // the ceremony may take minutes: the time is checked once more after it
  try {
    checkTime(request, context.now());
  } catch {
    return refused('forbidden');
  }
  if (!equalBytes(bytesOf(assertion.rawId), b64uDecode(key.credentialId))) refused('credential_invalid', 400);
  // `wrapAssertion` refuses what OpenSSH or the gate would refuse and verifies the P-256 signature (WebCrypto)
  const signature = await wrapAssertion(
    { message: utf8(request.text), point: key.point, application: rpId, origin },
    {
      authenticatorData: bytesOf(assertion.response.authenticatorData),
      clientDataJSON: bytesOf(assertion.response.clientDataJSON),
      signature: bytesOf(assertion.response.signature),
    },
  );
  // and the wrapped signature verifies as the page counts it, under exactly this key
  if ((await verifyApproval(signature, utf8(request.text), origin)) !== key.fingerprint) refused('signature_invalid');
  const entry = await signatureEntry(view.target, view.requestId, key.fingerprint, signature, context.now());
  return { key, signature, entry };
}

/** Stores a kept signature (`POST /v1/deploy-targets/{id}/signatures`); answers its `seq`. */
export function store(context: Pick<TasksContext, 'client'>, kept: Kept): Promise<number> {
  return postSignature(context, kept.entry);
}

// The one release action of the one-step production release of DFXswiss/agent (ADR-1821, on ADR-849's mailbox): what
// the pull request page reads and does for a release pull request `staging` -> `main`, all through the Agent API.
//
// - `loadReleasePull`: the pull request as the hub's own reader keeps it (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{n}`):
//   its base, head branch, head and state. `isReleasePull`: DFXswiss/agent, `main` <- `staging` (open or not).
// - `findProposal`: the workgroup's target of `agent-core/agent-hub` (a record that opened, not retired), its entries,
//   and the newest proposal the device signed: opened with the reader key, the device's Ed25519 SSHSIG checked in the
//   namespace `dfx-deploy-proposal` (`sshsig.ts`), the text parsed strictly as `dfx-agent-release-v1`
//   (`releaseText.ts`), `meta` matching the text, and the gate's time rules at `now` - an expired one is kept and
//   marked `expired`, so the page shows it invalid instead of hiding it. A newer proposal of the target supersedes the
//   older ones, so a newest proposal of another kind or another pull request means none for this one.
// - `listApprovals`, `approvalOf`: `GET /v1/workgroups/{wg}/release-approvals?repo=&number=` and its strict form, with
//   what the hub says of the canary tasks (`canaryOf`, ADR-1821 section 13; `canary.ts` creates one).
// - `approve`: one approval, the person's gesture with one of their keys (a passkey they sign in with, or a dedicated
//   one) that has not signed this request, asked in the same way for both kinds - the challenge is
//   the SSHSIG signed-data blob of exactly the shown text (`signedData`), `allowCredentials` that one key,
//   `userVerification: "required"`, no extensions -, wrapped unchanged (`wrapAssertion`), sealed and stored for the
//   device (`POST /v1/deploy-targets/{id}/signatures`), then given to the hub (`POST
//   /v1/workgroups/{wg}/release-approvals`), which verifies everything again; the valid approval is the merge
//   order. Nothing here signs by itself, and a sign-in is never an approval: its challenge is 32 bytes and never begins
//   with `SSHSIG` (`requestOptions` in `../passkey/options.ts`), while an approval's is the longer blob built here.
import { getAssertion, type Credentials } from '../account/ceremony';
import { b64uDecode } from '../encoding/b64u';
import { bytesOf, equalBytes, utf8 } from '../encoding/bytes';
import { isPlainObject } from '../encoding/json';
import { mergeErrorReason } from '../merges/api';
import { isMergeRequest, type MergeRequest } from '../merges/model';
import { HubError } from '../net/signedFetch';
import { TIMEOUT_MS } from '../passkey/options';
import type { RequestsContext } from '../requests/client';
import { type Entry, type Listed, openEntry, postSignature, readEntries, signatureEntry } from '../deploy/mailbox';
import { NS_PROPOSAL, signedData, verifyDeviceSignature, wrapAssertion } from '../deploy/sshsig';
import type { DeployTarget } from '../deploy/targets';
import type { Envelope } from '../crypto/request';
import { ACT_FAILURES } from '../personacts/acts';
import { hubPullPath } from '../pulls/address';
import type { ApprovalKey } from './approvalKeys';
import { type ExceptedCheck, isWhole } from './overview';
import { type GithubApproval, githubApprovalOf } from './releaseReview';
import {
  checkTime,
  parseRelease,
  RELEASE_LINE,
  RELEASE_REPOSITORY,
  type ReleaseRequest,
  type TextRefused,
} from './releaseText';

type Context = Pick<RequestsContext, 'client' | 'now'>;
const enc = encodeURIComponent;
const invalid = (): never => {
  throw new HubError('unavailable', 200);
};

/** The pull request as the hub keeps it, as far as the release action reads it. */
export interface ReleasePull {
  readonly repo: string;
  readonly number: number;
  readonly base: string;
  readonly head: string;
  readonly headSha: string;
  readonly state: string;
}

export async function loadReleasePull(
  context: Context,
  org: string,
  repo: string,
  number: number,
): Promise<ReleasePull> {
  const row = await context.client.request('GET', hubPullPath(org, repo, number));
  if (
    !isPlainObject(row) ||
    typeof row.repo !== 'string' ||
    row.repo.toLowerCase() !== repo.toLowerCase() ||
    row.number !== number ||
    typeof row.base !== 'string' ||
    typeof row.head !== 'string' ||
    typeof row.head_sha !== 'string' ||
    typeof row.state !== 'string'
  ) {
    return invalid();
  }
  return { repo: row.repo, number, base: row.base, head: row.head, headSha: row.head_sha, state: row.state };
}

/** Whether the one-step release serves this pull request: DFXswiss/agent, `staging` into `main`, in any state - a
 *  closed one keeps showing its requests, invalid (ADR-1821 section 6). */
export const isReleasePull = (pull: ReleasePull): boolean =>
  pull.repo.toLowerCase() === RELEASE_REPOSITORY.toLowerCase() && pull.base === 'main' && pull.head === 'staging';

/** Whether a target of the workgroup is the one of the one-step release: opened, not retired, and marked `release` in
 *  its sealed record (which the record allows only for agent-core/agent-hub of DFXswiss/agent). */
export const isReleaseTarget = (target: DeployTarget): boolean =>
  target.retiredAt === null && target.secret?.release === true;

/** The proposal of the release of one pull request, verified. */
export interface Proposal {
  readonly target: DeployTarget;
  /** The proposal's mailbox `seq`. */
  readonly seq: number;
  readonly request: ReleaseRequest;
  /** The device's armored SSHSIG of the text (namespace `dfx-deploy-proposal`). */
  readonly sig: string;
  /** Its `not-after` passed: shown as invalid (ADR-1821 section 6), never offered for an approval. */
  readonly expired: boolean;
}

/** Why no proposal is offered: none for this pull request (`none`), more entries than one read follows (`cut`), or the
 *  newest proposal's text refused by the gate's rules (its `TextReason`). */
export type ProposalFinding =
  | { readonly kind: 'found'; readonly proposal: Proposal }
  | { readonly kind: 'none'; readonly cut: boolean }
  | { readonly kind: 'refused'; readonly reason: string };

const kindOf = (item: Listed): unknown =>
  isPlainObject(item.entry) && isPlainObject(item.entry.header) ? item.entry.header.kind : undefined;

/** Opens one proposal and checks the device's signature over it; null for one that does not verify. */
async function verified(
  target: DeployTarget,
  item: Listed,
): Promise<{ text: string; sig: string; notAfter: string; request: string } | null> {
  try {
    const { header, body } = await openEntry(item.entry, 'proposal', target.id, 'reader', target.reader!);
    await verifyDeviceSignature(body.sig, utf8(body.text!), NS_PROPOSAL, target.deviceKey);
    return { text: body.text!, sig: body.sig, notAfter: header.meta.not_after!, request: header.meta.request! };
  } catch {
    return null;
  }
}

/** The newest proposal of `target` the device signed, as a release request of pull request `number` (module comment). */
export async function findProposal(context: Context, target: DeployTarget, number: number): Promise<ProposalFinding> {
  const { entries, cut } = await readEntries(context, target.id);
  const proposals = entries.filter((item) => kindOf(item) === 'proposal').reverse();
  for (const item of proposals) {
    const opened = await verified(target, item);
    if (opened === null) continue;
    if (!opened.text.startsWith(`${RELEASE_LINE}\n`)) return { kind: 'none', cut };
    try {
      const request = await parseRelease(opened.text);
      const notAfter = request.lines.find(([field]) => field === 'not-after')![1];
      if (request.requestId !== opened.request || notAfter !== opened.notAfter) {
        return { kind: 'refused', reason: 'meta' };
      }
      if (request.pull !== number) return { kind: 'none', cut };
      // an expired request is still the newest one: the page shows it invalid with its reason (ADR-1821 section 6)
      // until the device proposes a new one; every other fault of its time is a text the gate refuses
      let expired = false;
      try {
        checkTime(request, context.now());
      } catch (late) {
        if ((late as TextRefused).reason !== 'expired') throw late;
        expired = true;
      }
      return { kind: 'found', proposal: { target, seq: item.seq, request, sig: opened.sig, expired } };
    } catch (caught) {
      // `parseRelease` and `checkTime` refuse only with `TextRefused`
      return { kind: 'refused', reason: (caught as TextRefused).reason };
    }
  }
  return { kind: 'none', cut };
}

// --- the hub's release approvals (ADR-1821) ---

export const APPROVAL_STATES = ['open', 'ordered', 'void'] as const;
export type ApprovalState = (typeof APPROVAL_STATES)[number];
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const FINGERPRINT = /^SHA256:[A-Za-z0-9+/]{43}$/;
const REQUEST_ID = /^[0-9a-f]{64}$/;

/** One approval the hub counted. */
export interface Approval {
  readonly fingerprint: string;
  readonly personId: string;
  readonly at: string;
}

/** One release approval request as the hub answers it. */
export interface ApprovalRequest {
  readonly requestId: string;
  readonly pull: number;
  readonly approvals: readonly Approval[];
  readonly count: number;
  readonly state: ApprovalState;
  readonly mergeRequest: MergeRequest | null;
  /** The GitHub approval the ordering approval released (ADR-1821 section 7); null without one. */
  readonly githubApproval: GithubApproval | null;
  /** The person's own GitHub account merges the release, or merged it before the approval (ADR-3726). */
  readonly ownAct: boolean;
  /** Why the hub counts fewer approvals than it stored, or why the request is void (for example a key withdrawn
   *  from the target's allowlist after its approval); null when the hub names none. */
  readonly reason: string | null;
}

/** The strict form of one request; `unavailable` for any other form. */
export function approvalOf(value: unknown): ApprovalRequest {
  if (!isPlainObject(value)) return invalid();
  const { request_id: id, pull, approvals, count, state } = value;
  const merge = value.merge_request ?? null;
  const reason = value.reason ?? null;
  const github = githubApprovalOf(value.github_approval);
  const own = value.own_act ?? false;
  if (github === undefined || typeof own !== 'boolean') return invalid();
  if (!(reason === null || (typeof reason === 'string' && /^[a-z_]{1,40}$/.test(reason)))) return invalid();
  if (typeof id !== 'string' || !REQUEST_ID.test(id) || !Number.isSafeInteger(pull) || (pull as number) < 1) {
    return invalid();
  }
  // the hub counts the stored approvals whose keys still count, never more than it stored
  if (
    !Array.isArray(approvals) ||
    !Number.isSafeInteger(count) ||
    (count as number) < 0 ||
    (count as number) > approvals.length
  ) {
    return invalid();
  }
  if (!(APPROVAL_STATES as readonly unknown[]).includes(state)) return invalid();
  if (!(merge === null || isMergeRequest(merge))) return invalid();
  const list: Approval[] = approvals.map((item: unknown) => {
    if (!isPlainObject(item)) return invalid();
    const { fingerprint, person_id: person, at } = item;
    if (typeof fingerprint !== 'string' || !FINGERPRINT.test(fingerprint)) return invalid();
    if (typeof person !== 'string' || !UUID.test(person) || typeof at !== 'string' || !TIME.test(at)) return invalid();
    return { fingerprint, personId: person, at };
  });
  // the hub counts distinct keys: one key twice is never two approvals
  if (new Set(list.map((item) => item.fingerprint)).size !== list.length) return invalid();
  return {
    requestId: id,
    pull: pull as number,
    approvals: list,
    count: count as number,
    state: state as ApprovalState,
    mergeRequest: merge as MergeRequest | null,
    githubApproval: github,
    ownAct: own,
    reason: reason as string | null,
  };
}

const approvalsPath = (wg: string): string => `/v1/workgroups/${enc(wg)}/release-approvals`;

/** What the hub says of the canary tasks of the requests it answered (ADR-1821 section 13). */
export interface CanaryFacts {
  /** Whether a canary task the person creates now has a model access to run on. */
  readonly modelAccess: boolean;
  /** The IDs of the answered requests that have their canary. */
  readonly created: readonly string[];
}

/** The strict form of `canary`; null from an older hub, which takes no canary; `unavailable` for any other form. */
export function canaryOf(value: unknown): CanaryFacts | null {
  if (value === undefined) return null;
  if (!isPlainObject(value) || typeof value.model_access !== 'boolean' || !Array.isArray(value.created))
    return invalid();
  const created: readonly unknown[] = value.created;
  if (!created.every((id): id is string => typeof id === 'string' && REQUEST_ID.test(id))) return invalid();
  return { modelAccess: value.model_access, created };
}

/** The approval requests of one pull request, and what the hub says of their canaries. */
export interface Approvals {
  readonly requests: readonly ApprovalRequest[];
  readonly canary: CanaryFacts | null;
}

/** The approval requests of one pull request of DFXswiss/agent in `wg`. */
export async function listApprovals(context: Context, wg: string, number: number): Promise<Approvals> {
  const query = new URLSearchParams({ repo: RELEASE_REPOSITORY, number: String(number) });
  const answer = await context.client.request('GET', `${approvalsPath(wg)}?${query.toString()}`);
  if (!isPlainObject(answer) || !Array.isArray(answer.requests)) return invalid();
  const requests = answer.requests.map(approvalOf).filter((item) => item.pull === number);
  return { requests, canary: canaryOf(answer.canary) };
}

/** The approval keys of the person that have not signed `approval` (by fingerprint), in their order. */
export const unusedKeys = (keys: readonly ApprovalKey[], approval: ApprovalRequest | null): ApprovalKey[] =>
  keys.filter((key) => !(approval?.approvals ?? []).some((item) => item.fingerprint === key.fingerprint));

/** The person's own act that goes with the approval in place of the hub's merge (ADR-3726): the merge through their
 *  GitHub account, or the rollout of a release merged on GitHub, past exactly the conditions they confirmed. */
export interface OwnAct {
  readonly act: 'merge' | 'rollout';
  readonly conditions: readonly string[];
  /** How many there are, beside a list the page read in part, which `sign` and `send` refuse. */
  readonly conditions_total?: number;
  /** The pull request's node ID a merge signs: the one draft the executor may mark ready. */
  readonly node_id: string | null;
  /** The right the page showed, with the number of the account that writes. */
  readonly right: { readonly account_id: number | null };
}

/** What one approval needs of the page. */
export interface ApproveInput {
  readonly wg: string;
  readonly proposal: Proposal;
  readonly key: ApprovalKey;
  readonly rpId: string;
  readonly origin: string;
  /** The open checks the person excepted, as the hub names them, each in the state the page showed (`overview.ts`,
   *  ADR-1821 section 12). */
  readonly exception?: readonly ExceptedCheck[];
  /** Never beside `exception`. */
  readonly own?: OwnAct;
}

/** The person's own act as an approval takes it: every condition it passes over is named, for the hub takes one check for
 *  all of them and would not notice the rest. */
const confirmed = (own: OwnAct | undefined): OwnAct | undefined =>
  own === undefined || isWhole(own) ? own : invalid();

/** The request options of the approval gesture: exactly the shown text's signed-data blob, exactly one key, personal
 *  user verification, no extensions. */
export async function approvalOptions(
  text: string,
  key: ApprovalKey,
  rpId: string,
): Promise<PublicKeyCredentialRequestOptions> {
  return {
    challenge: await signedData(utf8(text)),
    rpId,
    allowCredentials: [{ type: 'public-key', id: b64uDecode(key.credentialId) }],
    userVerification: 'required',
    timeout: TIMEOUT_MS,
  };
}

/** One signed approval kept in memory after the gesture: the wrapped signature and the sealed entry with its ID.
 *  Every retry after a lost reply sends exactly these bytes again - no new gesture, no new seal - so the mailbox
 *  answers the same `seq` and the hub never counts the key twice. `stored` is the entry's `seq` once the hub took it. */
export interface Signed {
  readonly wg: string;
  readonly proposal: Proposal;
  readonly key: ApprovalKey;
  readonly signature: string;
  readonly entry: Entry;
  readonly stored: number | null;
  readonly exception?: readonly ExceptedCheck[];
  /** Never beside `exception`. */
  readonly own?: OwnAct;
}

/** The person's gesture over exactly the shown text with exactly `input.key`, wrapped and sealed (module comment).
 *  A cancelled gesture rejects with `CeremonyCancelled`; with an own act that names only some of its conditions no
 *  gesture is asked for. Nothing is sent here. */
export async function sign(context: Context, credentials: Credentials, input: ApproveInput): Promise<Signed> {
  const { proposal, key, exception } = input;
  const own = confirmed(input.own);
  const { text, requestId } = proposal.request;
  const assertion = await getAssertion(credentials, await approvalOptions(text, key, input.rpId));
  if (!equalBytes(bytesOf(assertion.rawId), b64uDecode(key.credentialId)))
    throw new HubError('credential_invalid', 400);
  const signature = await wrapAssertion(
    { message: utf8(text), point: key.point, application: input.rpId, origin: input.origin },
    {
      authenticatorData: bytesOf(assertion.response.authenticatorData),
      clientDataJSON: bytesOf(assertion.response.clientDataJSON),
      signature: bytesOf(assertion.response.signature),
    },
  );
  const entry = await signatureEntry(proposal.target, requestId, key.fingerprint, signature, context.now());
  return {
    wg: input.wg,
    proposal,
    key,
    signature,
    entry,
    stored: null,
    ...(exception !== undefined && { exception }),
    ...(own !== undefined && { own }),
  };
}

/** A send of a kept approval that did not finish: `signed` holds what the hub took so far (the entry's `seq`), and
 *  `cause` why it stopped. Sending `signed` again repeats only what is still missing, with the same bytes. */
export class SendFailed extends Error {
  readonly signed: Signed;
  readonly failure: unknown;

  constructor(signed: Signed, cause: unknown) {
    super('send_failed');
    this.name = 'SendFailed';
    this.signed = signed;
    this.failure = cause;
  }
}

/** The hub's refusal of an approval whose sealed signature entry the device's mailbox does not hold (device first,
 *  ADR-1821): the same approval is sent again, its same entry posted to the mailbox first. */
export const UNDELIVERED = 'signature_undelivered';

/** The reasons of a refused merge request after which the hub takes a new approval of the same release text
 *  (`agent_hub.release.review.RENEWABLE`, ADR-1821 section 7): the GitHub approval was missing, or the head did not pass
 *  the merge assessment - a check, an exception that no longer held, or GitHub's own word on the merge. */
export const RENEWABLE: readonly string[] = [
  'review_not_connected',
  'review_no_access',
  'review_refused',
  'review_stale',
  'review_invalid',
  'review_unreachable',
  'review_facts_missing',
  'review_unanswered',
  'approvals_missing',
  'assessment_failed',
  'checks_not_green',
  // the merge of the person's own account did not happen (ADR-3726)
  ...ACT_FAILURES,
];

/** Whether the ordered request may be approved again: its merge request was refused for a reason of `RENEWABLE`. */
export const renewable = (request: ApprovalRequest | null): boolean => {
  const merge = request?.mergeRequest ?? null;
  return merge !== null && merge.state === 'refused' && merge.reason !== null && RENEWABLE.includes(merge.reason);
};

/** The key that approves again: the one the person chose (`chosen`, its credential ID) while it is among `keys`, else one
 *  that counts for the request already, so its count stays, else one that does not. */
export const againKey = (
  keys: readonly ApprovalKey[],
  request: ApprovalRequest,
  chosen: string | null = null,
): ApprovalKey | null => {
  const unused = unusedKeys(keys, request);
  return (
    keys.find((key) => key.credentialId === chosen) ?? keys.find((key) => !unused.includes(key)) ?? unused[0] ?? null
  );
};

/** Sends a kept approval: the sealed entry to the device's mailbox (`POST .../signatures`, skipped once stored), then
 *  the same signature to the hub (`POST release-approvals`). Answers the hub's request; any failure rejects with
 *  `SendFailed` carrying what was stored - after `signature_undelivered` the entry counts as not stored, so the next
 *  send posts the same entry again (the mailbox answers a repeat with its `seq`). `seal` seals the GitHub approval of
 *  the same act (`releaseReview.sealReview`, null without a central executor), anew on every try: a sealed request is
 *  valid for minutes only, and the hub releases one for the approval that orders the merge, never a second one. A
 *  `seal` that fails (the device list does not read, a hub before this purpose) never holds the approval up: it goes
 *  without the GitHub approval, and `unsealed` tells the page, which says so. With the person's own act `seal` seals
 *  that merge (`releaseOwn.sealRelease`), and the approval never goes without it: a failure stops the send. */
export async function send(
  context: Context,
  signed: Signed,
  seal: (signed: Signed) => Promise<Envelope | null> = () => Promise.resolve(null),
  unsealed: () => void = () => undefined,
): Promise<ApprovalRequest> {
  let current = signed;
  try {
    const own = confirmed(signed.own);
    if (current.stored === null) current = { ...current, stored: await postSignature(context, current.entry) };
    const { proposal, key, signature, exception } = current;
    const sealed = await seal(current).catch((failure: unknown) => {
      if (own !== undefined) throw failure;
      unsealed();
      return null;
    });
    const answer = await context.client.request('POST', approvalsPath(current.wg), {
      body: {
        target: proposal.target.id,
        seq: proposal.seq,
        text: proposal.request.text,
        proposal_sig: proposal.sig,
        credential_id: key.credentialId,
        signature,
        ...(own !== undefined
          ? {
              act: {
                passed_over: own.conditions,
                request: sealed,
                // a rollout writes nothing on GitHub, so it names no account
                ...(own.act === 'merge' && own.right.account_id !== null && { account_id: own.right.account_id }),
              },
            }
          : { ...(exception !== undefined && { exception }), ...(sealed && { review: sealed }) }),
      },
    });
    const request = approvalOf(isPlainObject(answer) && 'request' in answer ? answer.request : answer);
    if (request.requestId !== proposal.request.requestId) return invalid();
    return request;
  } catch (caught) {
    throw new SendFailed(mergeErrorReason(caught) === UNDELIVERED ? { ...current, stored: null } : current, caught);
  }
}

/** Whether the hub counted the key of a kept approval for its request (then nothing needs to be sent again). A request
 *  that may be approved again holds the key of its first approval, so there it did not take this one yet; a rollout
 *  is taken once its merge request is merged. */
export const counted = (signed: Signed, request: ApprovalRequest | null): boolean =>
  request !== null &&
  request.requestId === signed.proposal.request.requestId &&
  !renewable(request) &&
  (signed.own?.act !== 'rollout' || request.mergeRequest?.state === 'merged') &&
  request.approvals.some((item) => item.fingerprint === signed.key.fingerprint);

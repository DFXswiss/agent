// The GitHub approval that goes with a release approval (ADR-1821 section 7): the request `github.release_review`, sealed
// to the platform's central executor (ADR-538), which submits the review of exactly the released commit through the
// platform's GitHub App, in the name of the person who approved. It holds the release text, the approval's signature and
// the approval key's point - what the executor verifies itself before it writes. The person needs no GitHub account. It is
// never posted on its own:
// `releaseApproval.send` hands the envelope in with the approval, and the hub releases it only with the approval that
// orders the merge.
import { b64uEncode } from '../encoding/b64u';
import type { Envelope } from '../crypto/request';
import { isRecord } from '../registry';
import { keysAre, LOGIN_RE, matches, registerKind } from '../requests/bodies';
import { deviceKeys, devicesFor, prepareRequest, type RequestsContext } from '../requests/client';
import type { Signed } from './releaseApproval';

export const RELEASE_REVIEW = 'github.release_review';

/** What came of the review (`contracts/requests/github.release_review.response.json`). */
export const REVIEW_OUTCOMES = [
  'given',
  'review_not_connected',
  'review_no_access',
  'review_refused',
  'review_stale',
  'review_invalid',
  'review_unreachable',
  'review_facts_missing',
] as const;

registerKind(RELEASE_REVIEW, {
  request: (body, followUp) =>
    !followUp &&
    keysAre(body, ['text', 'signature', 'key']) &&
    matches(body.text, /^[ -~\n]+$/, 1024) &&
    matches(body.signature, /^[ -~\n]+$/, 16384) &&
    matches(body.key, /^[A-Za-z0-9_-]{87}$/),
  response: (body) =>
    body.step === 'done' &&
    keysAre(body, ['step', 'outcome'], ['login']) &&
    (REVIEW_OUTCOMES as readonly unknown[]).includes(body.outcome) &&
    (body.login === undefined || matches(body.login, LOGIN_RE)),
});

/** The sealed request for a signed approval, to the central executor the hub prefers, if the verified logs confirm its
 *  keys; null when none is online. Never to another device the hub lists: no runner device gives the GitHub approval,
 *  and a device that is no central executor refuses the request itself. */
export async function sealReview(context: RequestsContext, signed: Signed): Promise<Envelope | null> {
  const { preferred: device } = await devicesFor(context, 'release_review', { wg: signed.wg });
  if (device === null || deviceKeys(context.store, device) === null) return null;
  const body = {
    text: signed.proposal.request.text,
    signature: signed.signature,
    key: b64uEncode(signed.key.point),
  };
  return (await prepareRequest(context, { device, kind: RELEASE_REVIEW, body })).envelope;
}

export const GITHUB_STATES = ['waiting', 'given', 'refused'] as const;

/** The GitHub approval of an ordered release as the hub answers it (`github_approval`). */
export interface GithubApproval {
  readonly state: (typeof GITHUB_STATES)[number];
  /** Why it was not given; null unless refused. */
  readonly reason: string | null;
  /** When the central executor answered; null while it did not. */
  readonly at: string | null;
}

/** The strict form of `github_approval`; undefined for any other form. */
export function githubApprovalOf(value: unknown): GithubApproval | null | undefined {
  if (value === null || value === undefined) return null;
  if (!isRecord(value) || !(GITHUB_STATES as readonly unknown[]).includes(value.state)) return undefined;
  const { state, reason, at } = value;
  const timed = typeof at === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(at);
  if (!(at === null || timed) || (state === 'given' && !timed)) return undefined;
  if (state === 'refused' ? !matches(reason, /^[a-z_]{1,40}$/) : reason !== null) return undefined;
  return { state, reason, at } as GithubApproval;
}

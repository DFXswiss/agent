// The attention records of open deploy requests (ADR-849 section 7, an amendment of ADR-076): for every open request
// the hub keeps one record per person to ask, `needs_decision/approval` with the reference
// `deploy:<target>:<request ID>`, and lists the signed-in person's own records of an organization with
// `GET /v1/orgs/{org}/deploy-attention` (longest waiting first, `next_before` for the next page), the twin of
// `agent_hub.deploy.attention.list_mine`. The hub counts them in `needs_decision` and `needs_decision_mine` of the
// organization's counters ("Waiting for me", rule E-58); the client counts nothing itself and shows each with the link
// the hub names, the approval page `/deploy/<target>/<request ID>`. A row of another form is left out; an answer of
// another form (no list of `items`, a `next_before` that is neither text nor null, no `total`) fails the read.
import { isUuid7 } from '../encoding/ids';
import { isPlainObject } from '../encoding/json';
import { HubError } from '../net/signedFetch';
import type { RequestsContext } from '../requests/client';

/** One record of an open deploy request that waits for the signed-in person. */
export interface DeployApproval {
  readonly target: string;
  readonly request: string;
  readonly wg: string;
  /** The approval page of the request, as the hub names it. */
  readonly link: string;
  /** Unix ms since the record waits. */
  readonly since: number;
  /** Unix ms of the request's expiry. */
  readonly notAfter: number;
}

/** Records per page (the hub's default) and the most pages one read of the full list follows. */
export const DEPLOY_PAGE = 50;
export const DEPLOY_PAGES = 4;
/** The records an overview reads: one page of the ten it shows (ADR-796). */
export const DEPLOY_OVERVIEW = 10;
/** The bound of the hub's count: a `total` above it says "more than that", which is no number of the list. */
export const DEPLOY_TOTAL_MAX = 10_000;
const REQUEST_RE = /^[0-9a-f]{64}$/;

/** The path of the approval page of a request (ADR-849 section 7). */
export function approvalPath(target: string, request: string): string {
  return `/deploy/${encodeURIComponent(target)}/${encodeURIComponent(request)}`;
}

/** A row of the hub's answer as a record, null for a row of another form. */
export function deployApproval(row: unknown): DeployApproval | null {
  if (!isPlainObject(row)) return null;
  const { target, request, wg, link, category, reason, since, not_after: notAfter } = row;
  if (typeof target !== 'string' || !isUuid7(target) || typeof wg !== 'string' || !isUuid7(wg)) return null;
  if (typeof request !== 'string' || !REQUEST_RE.test(request) || category !== 'needs_decision') return null;
  if (reason !== 'approval' || link !== approvalPath(target, request)) return null;
  const sinceMs = typeof since === 'string' ? Date.parse(since) : Number.NaN;
  const notAfterMs = typeof notAfter === 'string' ? Date.parse(notAfter) : Number.NaN;
  if (!Number.isFinite(sinceMs) || !Number.isFinite(notAfterMs)) return null;
  return { target, request, wg, link, since: sinceMs, notAfter: notAfterMs };
}

/** The records read, and the size of the whole list as the hub counts it (null: past the bound of its count). */
export interface DeployApprovals {
  readonly records: readonly DeployApproval[];
  readonly total: number | null;
}

/** The signed-in person's records of the organization, longest waiting first: the first `DEPLOY_OVERVIEW` for an
 *  `overview`, else the full list (at most `DEPLOY_PAGES` pages). */
export async function loadDeployApprovals(
  context: RequestsContext,
  org: string,
  overview: boolean,
): Promise<DeployApprovals> {
  const found: DeployApproval[] = [];
  const limit = overview ? DEPLOY_OVERVIEW : DEPLOY_PAGE;
  let total: number | null = null;
  let before: string | null = null;
  for (let page = 0; page < (overview ? 1 : DEPLOY_PAGES); page += 1) {
    const query = new URLSearchParams({ limit: String(limit), ...(before !== null && { before }) });
    const answer = await context.client.request(
      'GET',
      `/v1/orgs/${encodeURIComponent(org)}/deploy-attention?${query.toString()}`,
    );
    // an answer of another form is a failed read, never an empty or partial list
    if (!isPlainObject(answer) || !Array.isArray(answer.items)) throw new HubError('unavailable', 200);
    if (answer.next_before !== null && typeof answer.next_before !== 'string') throw new HubError('unavailable', 200);
    if (!Number.isSafeInteger(answer.total)) throw new HubError('unavailable', 200);
    const counted = answer.total as number;
    total = counted > DEPLOY_TOTAL_MAX ? null : counted;
    for (const row of answer.items) {
      const record = deployApproval(row);
      if (record !== null) found.push(record);
    }
    before = answer.next_before;
    if (before === null) break;
  }
  return { records: found, total };
}

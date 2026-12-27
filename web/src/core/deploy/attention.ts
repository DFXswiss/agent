// The attention records of open deploy requests (ADR-849 section 7, an amendment of ADR-076): for every open request
// the hub keeps one record per person to ask, `needs_decision/approval` with the reference
// `deploy:<target>:<request ID>`, and lists the signed-in person's own records of an organization with
// `GET /v1/orgs/{org}/deploy-attention` (longest waiting first, `next_before` for the next page), the twin of
// `agent_hub.deploy.attention.list_mine`. The hub counts them in `needs_decision` and `needs_decision_mine` of the
// organization's counters ("Waiting for me", rule E-58); the client counts nothing itself and shows each with the link
// the hub names, the approval page `/deploy/<target>/<request ID>`. A row of another form is left out; an answer of
// another form (no list of `items`, a `next_before` that is neither text nor null, a `total` that is no number) fails
// the read.
// `total` is the hub's number of all of them: what a preview's link names.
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

/** Records per page of the full list (the hub's default), which reads the next one as it is scrolled. */
export const DEPLOY_PAGE = 50;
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

/** The most records the hub counts exactly (`agent_hub.deploy.attention.MINE_TOTAL_MAX`): one more says that there are
 *  more. */
export const DEPLOYS_COUNTED = 10_000;

/** One page of the records: the rows of a known form, the hub's place of the next page and its number of all. */
export interface DeployApprovals {
  readonly records: readonly DeployApproval[];
  readonly next: string | null;
  /** The hub's number of all of them; above `DEPLOYS_COUNTED` it says "more than" that bound. */
  readonly total: number;
}

/** One page of the signed-in person's records of the organization, longest waiting first: `limit` rows after `before`
 *  (null: the first ones). */
export async function loadDeployApprovals(
  context: RequestsContext,
  org: string,
  limit: number,
  before: string | null = null,
): Promise<DeployApprovals> {
  const query = new URLSearchParams({ limit: String(limit), ...(before !== null && { before }) });
  const answer = await context.client.request(
    'GET',
    `/v1/orgs/${encodeURIComponent(org)}/deploy-attention?${query.toString()}`,
  );
  // an answer of another form is a failed read, never an empty or partial list
  if (!isPlainObject(answer) || !Array.isArray(answer.items)) throw new HubError('unavailable', 200);
  const { next_before: next, total } = answer;
  if (next !== null && typeof next !== 'string') throw new HubError('unavailable', 200);
  if (!Number.isSafeInteger(total) || (total as number) < 0) throw new HubError('unavailable', 200);
  const records = answer.items.map(deployApproval).filter((record) => record !== null);
  return { records, next, total: total as number };
}

/** The records from the first one on, as many as `rows` or the whole list: pages of `limit`, one after the other. So a
 *  list that was read on while it was scrolled is read again to where it stands. */
export async function reloadDeployApprovals(
  context: RequestsContext,
  org: string,
  limit: number,
  rows: number,
): Promise<DeployApprovals> {
  let page = await loadDeployApprovals(context, org, limit);
  const records = [...page.records];
  while (page.next !== null && records.length < rows) {
    page = await loadDeployApprovals(context, org, limit, page.next);
    records.push(...page.records);
  }
  return { ...page, records };
}

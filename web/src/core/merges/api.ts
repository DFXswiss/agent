// The hub calls of merge requests, merge grants and the merge freeze (ADR-1660; contracts/changes/HUB-MERGE-REQUESTS.md;
// the twin of `agent_platform/mergerequests.py`). Every call is one signed request to the Agent API: nothing here reads
// GitHub, merges, or keeps an answer across loads.
//
// - `loadTarget`: the pull request as the hub's own reader keeps it (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`,
//   ADR-1137): its base, head, state and draft - what a person confirms.
// - `requestMerge`: `POST /v1/workgroups/{wg}/merge-requests {repo, number, base, head_sha, idempotency_key}` with the
//   target the person confirmed, never another one; the hub checks it again and pins the request.
// - `listRequests`, `showRequest` (with its decision history), `cancelRequest`.
// - `listGrants`, `setGrant`, `revokeGrant`, `loadFreeze`, `setFreeze`.
// - `mergeErrorReason`: the reason of a refusal (`409 conflict` or `403 forbidden` with `detail.reason`), else null.
import { uuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import {
  isBranch,
  isMergeEvent,
  isMergeFreeze,
  isMergeGrant,
  isMergeRequest,
  isReleaseBase,
  isSha,
  KEY,
  type MergeEvent,
  type MergeFreeze,
  type MergeGrant,
  type MergeRequest,
} from './model';

type Client = Pick<TasksContext, 'client' | 'now'>;

/** The pull request a person confirms (module comment). */
export interface MergeTarget {
  readonly org: string;
  readonly wg: string;
  readonly repo: string;
  readonly number: number;
  readonly base: string;
  readonly headSha: string;
  readonly state: 'open' | 'merged' | 'closed';
  readonly draft: boolean;
  readonly readAt: string | null;
  /** Whether the base is a release base: the person confirms it as a release (ADR-1660 section 1). */
  readonly release: boolean;
}

const invalid = (): never => {
  throw new HubError('unavailable', 200);
};
const enc = encodeURIComponent;
const requests = (wg: string): string => `/v1/workgroups/${enc(wg)}/merge-requests`;
const grants = (wg: string): string => `/v1/workgroups/${enc(wg)}/merge-grants`;

/** The object of an answer under `key`, or the answer itself (the hub's schemas of ADR-1660 are not final). */
const under = (answer: unknown, key: string): unknown => (isRecord(answer) && key in answer ? answer[key] : answer);

export async function loadTarget(
  context: Client,
  org: string,
  wg: string,
  repo: string,
  number: number,
): Promise<MergeTarget> {
  const [owner, name] = repo.split('/') as [string, string];
  const row = await context.client.request('GET', `/v1/orgs/${enc(org)}/pulls/${enc(owner)}/${enc(name)}/${number}`);
  if (
    !isRecord(row) ||
    typeof row.repo !== 'string' ||
    row.repo.toLowerCase() !== repo.toLowerCase() ||
    row.number !== number ||
    !isBranch(row.base) ||
    !isSha(row.head_sha) ||
    !(row.state === 'open' || row.state === 'merged' || row.state === 'closed') ||
    typeof row.draft !== 'boolean' ||
    !(row.read_at === undefined || row.read_at === null || typeof row.read_at === 'string')
  ) {
    return invalid();
  }
  return {
    org,
    wg,
    repo: row.repo,
    number,
    base: row.base,
    headSha: row.head_sha,
    state: row.state,
    draft: row.draft,
    readAt: (row.read_at as string | null | undefined) ?? null,
    release: isReleaseBase(row.base),
  };
}

/** Asks the hub to merge exactly the confirmed target; `key` repeats an earlier request (a retry), else a new one. */
export async function requestMerge(context: Client, target: MergeTarget, key?: string): Promise<MergeRequest> {
  const idempotencyKey = key ?? uuid7(context.now());
  if (!KEY.test(idempotencyKey)) throw new HubError('request_invalid', 400);
  const answer = await context.client.request('POST', requests(target.wg), {
    body: {
      repo: target.repo,
      number: target.number,
      base: target.base,
      head_sha: target.headSha,
      idempotency_key: idempotencyKey,
    },
  });
  const found = under(answer, 'request');
  if (!isMergeRequest(found)) return invalid();
  // the hub answered another target than the one confirmed: never taken as this request
  if (
    found.repo.toLowerCase() !== target.repo.toLowerCase() ||
    found.number !== target.number ||
    found.base !== target.base ||
    found.head_sha !== target.headSha
  ) {
    return invalid();
  }
  return found;
}

export interface RequestList {
  readonly requests: readonly MergeRequest[];
  readonly cut: boolean;
}

export async function listRequests(context: Client, wg: string): Promise<RequestList> {
  const answer = await context.client.request('GET', requests(wg));
  if (!isRecord(answer) || !Array.isArray(answer.requests) || typeof answer.cut !== 'boolean') return invalid();
  if (!answer.requests.every(isMergeRequest)) return invalid();
  return { requests: answer.requests, cut: answer.cut };
}

export interface RequestDetail {
  readonly request: MergeRequest;
  /** The decision history, oldest first; null on a hub without the route of one request (ADR-1660 as first built). */
  readonly history: readonly MergeEvent[] | null;
}

/** One request with its decision history; on a hub without the route of one request (`404 not_found`), the request
 *  from the workgroup's list and no history. */
export async function showRequest(context: Client, wg: string, id: string): Promise<RequestDetail> {
  let answer: unknown;
  try {
    answer = await context.client.request('GET', `${requests(wg)}/${enc(id)}`);
  } catch (caught) {
    if (!(caught instanceof HubError) || caught.code !== 'not_found') throw caught;
    const listed = (await listRequests(context, wg)).requests.find((item) => item.id === id);
    if (listed === undefined) throw caught;
    return { request: listed, history: null };
  }
  if (!isRecord(answer) || !isMergeRequest(answer.request) || answer.request.id !== id) return invalid();
  if (!Array.isArray(answer.history) || !answer.history.every(isMergeEvent)) return invalid();
  return { request: answer.request, history: answer.history };
}

export async function cancelRequest(context: Client, wg: string, id: string): Promise<MergeRequest> {
  const answer = await context.client.request('POST', `${requests(wg)}/${enc(id)}/cancel`, { body: {} });
  const found = under(answer, 'request');
  if (!isMergeRequest(found) || found.id !== id) return invalid();
  return found;
}

export interface GrantList {
  readonly grants: readonly MergeGrant[];
  readonly cut: boolean;
}

export async function listGrants(context: Client, wg: string): Promise<GrantList> {
  const answer = await context.client.request('GET', grants(wg));
  if (!isRecord(answer) || !Array.isArray(answer.grants) || typeof answer.cut !== 'boolean') return invalid();
  if (!answer.grants.every(isMergeGrant)) return invalid();
  return { grants: answer.grants, cut: answer.cut };
}

export interface GrantDraft {
  readonly personId: string;
  readonly repo: string;
  readonly base: string;
  readonly until: string | null;
}

export async function setGrant(context: Client, wg: string, draft: GrantDraft): Promise<MergeGrant> {
  const answer = await context.client.request('POST', grants(wg), {
    body: {
      person_id: draft.personId,
      repo: draft.repo.toLowerCase(),
      base: draft.base,
      release: isReleaseBase(draft.base),
      ...(draft.until !== null && { until: draft.until }),
    },
  });
  const found = under(answer, 'grant');
  return isMergeGrant(found) ? found : invalid();
}

export async function revokeGrant(context: Client, wg: string, id: string): Promise<MergeGrant> {
  const answer = await context.client.request('POST', `${grants(wg)}/${enc(id)}/revoke`, { body: {} });
  const found = under(answer, 'grant');
  return isMergeGrant(found) && found.id === id ? found : invalid();
}

export async function loadFreeze(context: Client, org: string): Promise<MergeFreeze> {
  const answer = await context.client.request('GET', `/v1/orgs/${enc(org)}/merge-freeze`);
  return isMergeFreeze(answer) ? answer : invalid();
}

export async function setFreeze(
  context: Client,
  org: string,
  frozen: boolean,
  reason: string | null,
): Promise<MergeFreeze> {
  const answer = await context.client.request('PUT', `/v1/orgs/${enc(org)}/merge-freeze`, {
    body: { frozen, ...(reason !== null && reason !== '' && { reason }) },
  });
  return isMergeFreeze(answer) ? answer : invalid();
}

/** The reason of a refusal the hub names (`detail.reason` of a `409 conflict` or `403 forbidden`), else null. */
export function mergeErrorReason(error: unknown): string | null {
  if (!(error instanceof HubError) || !(error.code === 'conflict' || error.code === 'forbidden')) return null;
  const reason = isRecord(error.detail) ? error.detail.reason : undefined;
  return typeof reason === 'string' && /^[a-z][a-z0-9_]{0,39}$/.test(reason) ? reason : null;
}

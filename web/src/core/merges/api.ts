// The hub calls of merge requests, merge grants and the merge freeze (ADR-1660; contracts/changes/HUB-MERGE-REQUESTS.md;
// the twin of `agent_platform/mergerequests.py`). Every call is one signed request to the Agent API: nothing here reads
// GitHub, merges, or keeps an answer across loads.
//
// - `loadTarget`: the pull request as the hub's own reader keeps it (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`,
//   ADR-1137): its base, head, state, draft, merge time and the stored decision of its head.
// - `loadConditions`: every condition of its merge (`GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-
//   conditions`, `tree.ts`).
// - `requestMerge`: `POST /v1/workgroups/{wg}/merge-requests {repo, number, base, head_sha, idempotency_key}` with the
//   target the person confirmed, never another one; the hub checks it again and pins the request. The page sends it
//   only as a person's approval of a release into `main`.
// - `listRequests`, `findRequest` (one request from the list: ADR-1660 has no route of one request), `cancelRequest`.
// - `loadHistory`: the decision history of a request from the audit the hub writes for every transition
//   (`GET /v1/orgs/{org}/audit?action=pr.merge_request&wg=`), or why the reader may not see it.
// - `listGrants`, `setGrant`, `revokeGrant`, `loadFreeze`, `setFreeze`: set by a merge manager, a dedicated right (the
//   owner's decision of 2026-12-18); the hub says with `can_manage` whether the reader is one.
// - `listManagers`, `setManager`, `endManager`: the merge managers of the organization, appointed and ended by an
//   admin.
// - `mergeErrorReason`: the reason of a refusal (`409 conflict` or `403 forbidden` with `detail.reason`), else null.
import { uuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import { type Decision, isDecision } from '../records/model';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import {
  AUDIT_ACTION,
  eventOfAuditRow,
  isBranch,
  isCanManage,
  isMergeFreeze,
  isMergeGrant,
  isMergeManager,
  isMergeRequest,
  isReleaseBase,
  isSha,
  KEY,
  type MergeEvent,
  type MergeFreeze,
  type MergeGrant,
  type MergeManager,
  type MergeRequest,
} from './model';
import { type ConditionTree, treeOf } from './tree';

type Client = Pick<TasksContext, 'client' | 'now'>;

/** The pull request the card shows (module comment). */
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
  /** Whether the base is a release base (ADR-1660 section 1), whose conditions are those of a release. */
  readonly release: boolean;
  /** When it was merged, null while it is not or the hub does not say. */
  readonly mergedAt: string | null;
  /** The hub's stored decision of exactly this head, null without one (`conditions.ts`). */
  readonly decision: Decision | null;
}

const invalid = (): never => {
  throw new HubError('unavailable', 200);
};
const enc = encodeURIComponent;

/** A request with every optional field the hub may leave out set as the views read it (null, `cancel_requested`
 *  false), so a missing field reads as null in the web client as in the agent tool. */
const requestOf = (value: MergeRequest): MergeRequest => ({
  ...value,
  actor_id: value.actor_id ?? null,
  reason: value.reason ?? null,
  cancel_requested: value.cancel_requested ?? false,
  merge_sha: value.merge_sha ?? null,
});

/** A grant with its optional fields set to null when the hub leaves them out. */
const grantOf = (value: MergeGrant): MergeGrant => ({
  ...value,
  until: value.until ?? null,
  revoked_by: value.revoked_by ?? null,
  revoked_at: value.revoked_at ?? null,
});

/** The freeze with its optional fields set to null when the hub leaves them out. */
const freezeOf = (value: MergeFreeze): MergeFreeze => ({
  ...value,
  set_by: value.set_by ?? null,
  set_at: value.set_at ?? null,
});
const requests = (wg: string): string => `/v1/workgroups/${enc(wg)}/merge-requests`;
const grants = (wg: string): string => `/v1/workgroups/${enc(wg)}/merge-grants`;

/** The object of an answer under `key`, or the answer itself (the hub of ADR-1660 answers the object itself). */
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
    !(row.read_at === undefined || row.read_at === null || typeof row.read_at === 'string') ||
    !(row.merged_at === undefined || row.merged_at === null || typeof row.merged_at === 'string')
  ) {
    return invalid();
  }
  const decision = row.decision ?? null;
  if (decision !== null && !isDecision(decision)) return invalid();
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
    mergedAt: (row.merged_at as string | null | undefined) ?? null,
    // a decision of another head is not this head's decision
    decision: decision !== null && decision.on_head && decision.head_sha === row.head_sha ? decision : null,
  };
}

/** Every condition of the hub's merge of the pull request, from its stored assessment. */
export async function loadConditions(
  context: Client,
  wg: string,
  repo: string,
  number: number,
): Promise<ConditionTree> {
  const [owner, name] = repo.split('/') as [string, string];
  const path = `/v1/workgroups/${enc(wg)}/pulls/${enc(owner)}/${enc(name)}/${number}/merge-conditions`;
  return treeOf(await context.client.request('GET', path), repo, number) ?? invalid();
}

/** A person's approval of the release of exactly the confirmed target, which has the hub merge it once the rest holds;
 *  `key` repeats an earlier approval (a retry), else a new one. */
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
  return requestOf(found);
}

export interface RequestList {
  readonly requests: readonly MergeRequest[];
  readonly cut: boolean;
}

export async function listRequests(context: Client, wg: string): Promise<RequestList> {
  const answer = await context.client.request('GET', requests(wg));
  if (!isRecord(answer) || !Array.isArray(answer.requests) || typeof answer.cut !== 'boolean') return invalid();
  if (!answer.requests.every(isMergeRequest)) return invalid();
  return { requests: answer.requests.map(requestOf), cut: answer.cut };
}

/** One request from the workgroup's list (ADR-1660 has no route of one request); `not_found` when the list has none. */
export async function findRequest(context: Client, wg: string, id: string): Promise<MergeRequest> {
  const found = (await listRequests(context, wg)).requests.find((item) => item.id === id);
  if (found === undefined) throw new HubError('not_found', 404);
  return found;
}

/** The audit rows of one page of a history: the hub's most (`q_limit_list`). */
export const HISTORY_ROWS = 200;
/** The pages a history reads at most; beyond them it says that older transitions are left out (`cut`). */
export const HISTORY_PAGES = 5;

/** A request's decision history, or why it is not shown. */
export type History =
  /** `cut`: the window since the request was created held more rows than `HISTORY_PAGES` pages. */
  | { readonly kind: 'events'; readonly events: readonly MergeEvent[]; readonly cut: boolean }
  /** The audit refused the reader (`forbidden`) or is not there (`not_found`): the request stays shown. */
  | { readonly kind: 'refused'; readonly code: string };

/** The decision history of a request, oldest first: the audit rows `pr.merge_request` of the workgroup since the
 *  request was created that name it (`GET /v1/orgs/{org}/audit?action=&wg=&target=&from=`, the audit the hub writes
 *  for every transition, filtered by the hub to the request), page by page along `next_before`, at most
 *  `HISTORY_PAGES` pages; a row of another request is left out here as well. */
export async function loadHistory(
  context: Client,
  org: string,
  wg: string,
  request: Pick<MergeRequest, 'id' | 'created_at'>,
): Promise<History> {
  const rows: unknown[] = [];
  let before: string | null = null;
  for (let page = 0; page < HISTORY_PAGES; page += 1) {
    const query = new URLSearchParams({
      action: AUDIT_ACTION,
      wg,
      target: request.id,
      from: request.created_at,
      limit: String(HISTORY_ROWS),
      ...(before !== null && { before }),
    });
    let answer: unknown;
    try {
      answer = await context.client.request('GET', `/v1/orgs/${enc(org)}/audit?${query.toString()}`);
    } catch (caught) {
      if (caught instanceof HubError && (caught.code === 'forbidden' || caught.code === 'not_found')) {
        return { kind: 'refused', code: caught.code };
      }
      throw caught;
    }
    if (!isRecord(answer) || !Array.isArray(answer.rows)) return invalid();
    const after = answer.next_before ?? null;
    if (!(after === null || (typeof after === 'string' && after.length > 0 && after.length <= 256))) return invalid();
    rows.push(...answer.rows);
    before = after;
    if (before === null) break;
  }
  const mine = rows.filter((row) => isRecord(row) && row.target_id === request.id).map(eventOfAuditRow);
  if (mine.some((event) => event === null)) return invalid();
  const events = (mine as MergeEvent[]).sort((a, b) => a.at.localeCompare(b.at));
  return { kind: 'events', events, cut: before !== null };
}

export async function cancelRequest(context: Client, wg: string, id: string): Promise<MergeRequest> {
  const answer = await context.client.request('POST', `${requests(wg)}/${enc(id)}/cancel`, { body: {} });
  const found = under(answer, 'request');
  if (!isMergeRequest(found) || found.id !== id) return invalid();
  return requestOf(found);
}

export interface GrantList {
  readonly grants: readonly MergeGrant[];
  readonly cut: boolean;
  /** Whether the reader is a merge manager who sets and revokes grants: the hub's `can_manage`, false without it. */
  readonly canManage: boolean;
}

export async function listGrants(context: Client, wg: string): Promise<GrantList> {
  const answer = await context.client.request('GET', grants(wg));
  if (!isRecord(answer) || !Array.isArray(answer.grants) || typeof answer.cut !== 'boolean') return invalid();
  if (!answer.grants.every(isMergeGrant) || !isCanManage(answer.can_manage)) return invalid();
  return { grants: answer.grants.map(grantOf), cut: answer.cut, canManage: answer.can_manage === true };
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
  return isMergeGrant(found) ? grantOf(found) : invalid();
}

export async function revokeGrant(context: Client, wg: string, id: string): Promise<MergeGrant> {
  const answer = await context.client.request('POST', `${grants(wg)}/${enc(id)}/revoke`, { body: {} });
  const found = under(answer, 'grant');
  return isMergeGrant(found) && found.id === id ? grantOf(found) : invalid();
}

export async function loadFreeze(context: Client, org: string): Promise<MergeFreeze> {
  const answer = await context.client.request('GET', `/v1/orgs/${enc(org)}/merge-freeze`);
  return isMergeFreeze(answer) ? freezeOf(answer) : invalid();
}

/** Freezes or thaws every merge of the organization; the freeze holds no text (ADR-1660 section 6). */
export async function setFreeze(context: Client, org: string, frozen: boolean): Promise<MergeFreeze> {
  const answer = await context.client.request('PUT', `/v1/orgs/${enc(org)}/merge-freeze`, { body: { frozen } });
  return isMergeFreeze(answer) ? freezeOf(answer) : invalid();
}

export interface ManagerList {
  readonly managers: readonly MergeManager[];
  readonly cut: boolean;
  /** Whether the reader is a live merge manager (the hub's `can_manage`). */
  readonly canManage: boolean;
}

const managers = (org: string): string => `/v1/orgs/${enc(org)}/merge-managers`;

/** A merge manager with its optional fields set to null when the hub leaves them out. */
const managerOf = (value: MergeManager): MergeManager => ({
  ...value,
  ended_by: value.ended_by ?? null,
  ended_at: value.ended_at ?? null,
});

/** The merge managers of an organization: every live one and the newest ended ones. */
export async function listManagers(context: Client, org: string): Promise<ManagerList> {
  const answer = await context.client.request('GET', managers(org));
  if (!isRecord(answer) || !Array.isArray(answer.managers) || typeof answer.cut !== 'boolean') return invalid();
  if (!answer.managers.every(isMergeManager) || !isCanManage(answer.can_manage)) return invalid();
  return { managers: answer.managers.map(managerOf), cut: answer.cut, canManage: answer.can_manage === true };
}

/** Makes one person a merge manager (an admin of the organization, as the hub allows). */
export async function setManager(context: Client, org: string, personId: string): Promise<MergeManager> {
  const answer = await context.client.request('POST', managers(org), { body: { person_id: personId } });
  const found = under(answer, 'manager');
  return isMergeManager(found) && found.person_id === personId ? managerOf(found) : invalid();
}

/** Ends a merge manager's right; ended, never deleted. */
export async function endManager(context: Client, org: string, id: string): Promise<MergeManager> {
  const answer = await context.client.request('POST', `${managers(org)}/${enc(id)}/end`, { body: {} });
  const found = under(answer, 'manager');
  return isMergeManager(found) && found.id === id ? managerOf(found) : invalid();
}

/** The reason of a refusal the hub names (`detail.reason` of a `409 conflict` or `403 forbidden`), else null. */
export function mergeErrorReason(error: unknown): string | null {
  if (!(error instanceof HubError) || !(error.code === 'conflict' || error.code === 'forbidden')) return null;
  const reason = isRecord(error.detail) ? error.detail.reason : undefined;
  return typeof reason === 'string' && /^[a-z][a-z0-9_]{0,39}$/.test(reason) ? reason : null;
}

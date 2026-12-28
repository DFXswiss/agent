// The hub calls of merge requests, merge grants and the merge freeze (ADR-1660; contracts/changes/HUB-MERGE-REQUESTS.md;
// the twin of `agent_platform/mergerequests.py`). Every call is one signed request to the Agent API: nothing here reads
// GitHub, merges, or keeps an answer across loads.
//
// - `loadTarget`: the pull request as the hub's own reader keeps it (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`,
//   ADR-1137): its base, head, state, draft and merge time.
// - `loadConditions`: every condition of its merge (`GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-
//   conditions`, `tree.ts`).
// - `requestMerge`: `POST /v1/workgroups/{wg}/merge-requests {repo, number, base, head_sha, idempotency_key}` with the
//   target the person confirmed, never another one; the hub checks it again and pins the request. The page sends it
//   only as a person's approval of a release into `main`.
// - `newestRequest`: the newest request of one pull request, the only one a view of it shows; `cancelRequest`. The
//   decision history of a request is `history.ts`.
// - `listGrants`, `setGrant`, `revokeGrant`, `loadFreeze`, `setFreeze`: set by a merge manager, a dedicated right (the
//   owner's decision of 2026-12-18); the hub says with `can_manage` whether the reader is one. `holdsGrant`: whether
//   one person holds an open grant the caller looks for.
// - `listManagers`, `setManager`, `endManager`: the merge managers of the organization, appointed and ended by an
//   admin.
// - The grants and the managers come as pages, newest first, with the hub's total on the first one
//   (contracts/changes/LISTS-MERGES.md).
// - `mergeErrorReason`: the reason of a refusal (`409 conflict` or `403 forbidden` with `detail.reason`), else null.
import { uuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import {
  isBranch,
  isCanManage,
  isMergeFreeze,
  isMergeGrant,
  isMergeManager,
  isMergeRequest,
  isReleaseBase,
  isSha,
  KEY,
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

/** What a page of a merge list asks for: its state, the most rows and the place behind which it begins. */
export interface Paged<S extends string> {
  /** Only the rows of this state; null for every row. */
  readonly state: S | null;
  readonly limit: number;
  readonly before?: string | null;
}

/** The most rows the hub counts exactly (contracts/changes/LISTS-MERGES.md): one more says that there are more. */
export const ROWS_COUNTED = 10_000;

/** The end of a page: the hub's place of the next one, null at the end of the list, and on the first page its number of
 *  all rows of the filter, null on every other page; above `ROWS_COUNTED` it says "more than" that bound. */
export interface PageEnd {
  readonly next: string | null;
  readonly total: number | null;
}

/** The parameters of a page (`Paged`). */
const pageQuery = (page: Paged<string>): string =>
  new URLSearchParams({
    ...(page.state !== null && { state: page.state }),
    limit: String(page.limit),
    ...(page.before !== undefined && page.before !== null && { before: page.before }),
  }).toString();

/** The hub's place of the next page of `answer`, null at the end; `unavailable` for another form. */
export function nextOf(answer: Readonly<Record<string, unknown>>): string | null {
  const next = answer.next_before ?? null;
  return next === null || (typeof next === 'string' && next.length > 0 && next.length <= 256) ? next : invalid();
}

/** The hub's number of all rows in `answer`, null where it names none; `unavailable` for another form. */
export function totalOf(answer: Readonly<Record<string, unknown>>): number | null {
  const total = answer.total ?? null;
  if (!(total === null || (Number.isSafeInteger(total) && (total as number) >= 0))) return invalid();
  return total as number | null;
}

/** The end of the page `answer`; `unavailable` for another form. */
const endOf = (answer: Readonly<Record<string, unknown>>): PageEnd => ({
  next: nextOf(answer),
  total: totalOf(answer),
});

/** The newest request of one pull request in the workgroup, null when it has none. At most one request of a pull
 *  request waits or runs and a new one is refused meanwhile (ADR-1660 section 2), so a live one is the newest. */
export async function newestRequest(
  context: Client,
  wg: string,
  repo: string,
  number: number,
): Promise<MergeRequest | null> {
  const query = new URLSearchParams({ repo: repo.toLowerCase(), number: String(number), limit: '1' });
  const answer = await context.client.request('GET', `${requests(wg)}?${query.toString()}`);
  if (!isRecord(answer) || !Array.isArray(answer.requests) || !answer.requests.every(isMergeRequest)) return invalid();
  const [found] = answer.requests;
  if (found === undefined) return null;
  // the hub answered another pull request than the one asked for: never taken as this one's
  if (found.repo.toLowerCase() !== repo.toLowerCase() || found.number !== number) return invalid();
  return requestOf(found);
}

export async function cancelRequest(context: Client, wg: string, id: string): Promise<MergeRequest> {
  const answer = await context.client.request('POST', `${requests(wg)}/${enc(id)}/cancel`, { body: {} });
  const found = under(answer, 'request');
  if (!isMergeRequest(found) || found.id !== id) return invalid();
  return requestOf(found);
}

/** The states of the grants the hub filters by: a grant whose end passed is open until somebody revokes it. */
export type GrantState = 'open' | 'revoked';

export interface GrantList extends PageEnd {
  readonly grants: readonly MergeGrant[];
  /** Whether the reader is a merge manager who sets and revokes grants: the hub's `can_manage`, false without it. */
  readonly canManage: boolean;
}

async function readGrants(context: Client, wg: string, query: string): Promise<GrantList> {
  const answer = await context.client.request('GET', `${grants(wg)}?${query}`);
  if (!isRecord(answer) || !Array.isArray(answer.grants) || !answer.grants.every(isMergeGrant)) return invalid();
  if (!isCanManage(answer.can_manage)) return invalid();
  return { grants: answer.grants.map(grantOf), canManage: answer.can_manage === true, ...endOf(answer) };
}

/** One page of the grants of a workgroup, newest first. */
export const listGrants = (context: Client, wg: string, page: Paged<GrantState>): Promise<GrantList> =>
  readGrants(context, wg, pageQuery(page));

/** Whether `person` holds an open grant in the workgroup that `fits`: the hub's pages of the person's own open grants
 *  until one does. */
export async function holdsGrant(
  context: Client,
  wg: string,
  person: string,
  fits: (grant: MergeGrant) => boolean,
): Promise<boolean> {
  let before: string | null = null;
  do {
    const query = new URLSearchParams({ state: 'open', person, ...(before !== null && { before }) });
    const page: GrantList = await readGrants(context, wg, query.toString());
    if (page.grants.some(fits)) return true;
    before = page.next;
  } while (before !== null);
  return false;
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

/** The states of the merge managers the hub filters by. */
export type ManagerState = 'live' | 'ended';

export interface ManagerList extends PageEnd {
  readonly managers: readonly MergeManager[];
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

/** One page of the merge managers of an organization, newest first. */
export async function listManagers(context: Client, org: string, page: Paged<ManagerState>): Promise<ManagerList> {
  const answer = await context.client.request('GET', `${managers(org)}?${pageQuery(page)}`);
  if (!isRecord(answer) || !Array.isArray(answer.managers) || !answer.managers.every(isMergeManager)) return invalid();
  if (!isCanManage(answer.can_manage)) return invalid();
  return { managers: answer.managers.map(managerOf), canManage: answer.can_manage === true, ...endOf(answer) };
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

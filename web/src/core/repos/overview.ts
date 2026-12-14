// The central repository overview of an organization (ADR-1035 sections 7 and 8; twin of `agent_platform.repos`):
//
// - `loadOverview`: `GET /v1/orgs/{org}/repo-overview` (with `watch` and `pulls=1` one repository's pull requests, with
//   `release=1` its release pull requests instead) - the hub's figures as they are (owner rule 2026-12-10: the page
//   shows what the database holds, it counts nothing itself) - and every name and body opened with the workgroup key of
//   the row's epoch. A row whose key the browser does not hold is `locked` (no name, no pull requests); a name or body
//   that does not open is left out of what is named (`unverified`), never guessed.
// - `loadWatches`, `addWatch`, `removeWatch`: the watched list of the manage page of an org admin; a new entry gets an
//   ID made here and its name sealed under the workgroup's current epoch, bound to that ID.
// - `ignorePull`, `unignorePull`: the user's own ignore list (ADR-1035 amendment 1). The hub leaves the pull requests
//   the user ignores out of the user's pull requests and counts and names how many (`ignored`); `ignored: true` of the
//   query lists only them. A pull request is named to the hub by its entry and opaque tag, as the hub sent it.
//
// The page reads again on the live frame `repo_overview` of the org (`store/slices/repos.ts`).
import { openPull, openWatch, repoKeys, repoName, sealWatch, type PullBody, type RepoKeys } from '../crypto/repos';
import type { Secret } from '../crypto/secret';
import { isUuid7, uuid7 } from '../encoding/ids';
import { epochKey, WG } from '../log/state';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { Store } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { SendError } from '../tasks/send';

export const BRANCHES = ['develop', 'staging', 'main'] as const;
export type Branch = (typeof BRANCHES)[number];
export const COUNTS = ['open', 'draft', 'conflict', 'red', 'ready', 'superseded', 'open_issues'] as const;
export type Count = (typeof COUNTS)[number];
export const CLASSES = ['ready', 'draft', 'conflict', 'red', 'superseded', 'waiting', 'release'] as const;
export type PullClass = (typeof CLASSES)[number];
export type CiState = 'success' | 'failure' | 'pending' | 'none';

export interface RepoTask {
  readonly id: string;
  readonly number: number | null;
  readonly state: string;
  readonly living: boolean;
}

export interface RepoPull {
  readonly tag: string;
  readonly number: number;
  readonly title: string;
  readonly author: string;
  readonly head: string;
  readonly base: string;
  readonly updatedAt: string;
  readonly url: string;
  readonly cls: PullClass;
  readonly draft: boolean;
  readonly ci: CiState;
  readonly mergeable: 'clean' | 'conflict' | 'unknown';
  readonly review: 'approved' | 'changes_requested' | 'review_required' | 'none';
  readonly task: RepoTask | null;
  /** The user ignores it (only in the list of `ignored: true`). */
  readonly ignored: boolean;
}

export interface RepoRow {
  readonly id: string;
  readonly wgId: string;
  /** The repository, null while the browser holds no key of the row's epoch (`locked`). */
  readonly repo: string | null;
  readonly readAt: string | null;
  readonly readError: string | null;
  readonly private: boolean | null;
  readonly blocked: boolean;
  readonly branches: Readonly<Record<Branch, CiState | null>>;
  readonly counts: Readonly<Record<Count, number>>;
  /** The open pull requests the user ignores, left out of `counts` and of `pulls` (0 from a hub without the list). */
  readonly ignored: number;
  /** Only with `pulls`: the pull requests that opened. */
  readonly pulls: readonly RepoPull[] | null;
}

export interface RepoOverview {
  readonly repos: readonly RepoRow[];
  readonly totals: Readonly<Record<Count, number>>;
  readonly blocked: number;
}

export interface WatchRow {
  readonly id: string;
  readonly wgId: string;
  readonly repo: string | null;
  readonly readAt: string | null;
  readonly readError: string | null;
}

/** A refused answer: the hub sent something outside the API form. */
export class OverviewError extends Error {
  constructor(readonly code: string) {
    super(code);
    this.name = 'OverviewError';
  }
}

function invalid(): never {
  throw new OverviewError('response_invalid');
}

const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;
const CI = new Set(['success', 'failure', 'pending', 'none']);

function counts(value: unknown): Record<Count, number> {
  if (!isRecord(value) || !COUNTS.every((name) => isCount(value[name]))) invalid();
  return Object.fromEntries(COUNTS.map((name) => [name, value[name]])) as Record<Count, number>;
}

function branches(value: unknown): Record<Branch, CiState | null> {
  if (!isRecord(value)) invalid();
  return Object.fromEntries(
    BRANCHES.map((name) => {
      const found = value[name];
      if (found !== null && !CI.has(found as string)) invalid();
      return [name, found];
    }),
  ) as Record<Branch, CiState | null>;
}

function keyOf(store: Store, org: string, wg: string, epoch: number): Secret | null {
  return orgEntry(store.getState().orgs, org).keys.get(epochKey(WG, wg, epoch)) ?? null;
}

async function keysOf(store: Store, org: string, wg: string, epoch: number): Promise<RepoKeys | null> {
  const key = keyOf(store, org, wg, epoch);
  return key === null ? null : repoKeys(key);
}

async function opened(
  keys: RepoKeys | null,
  binding: { org: string; wg: string; epoch: number; watchId: string },
  sealed: unknown,
): Promise<string | null> {
  if (keys === null) return null;
  try {
    return await openWatch(keys.watch, binding, sealed);
  } catch {
    return null; // a name that does not open is not named
  }
}

function task(value: unknown): RepoTask | null {
  if (value === null || value === undefined) return null;
  if (!isRecord(value) || !isUuid7(value.id) || typeof value.state !== 'string' || typeof value.living !== 'boolean') {
    invalid();
  }
  return {
    id: value.id as string,
    number: typeof value.number === 'number' ? value.number : null,
    state: value.state,
    living: value.living,
  };
}

async function pull(keys: RepoKeys, watch: string, item: unknown): Promise<RepoPull | null> {
  if (!isRecord(item) || typeof item.tag !== 'string' || typeof item.epoch !== 'number') invalid();
  let body: PullBody;
  try {
    body = await openPull(keys, watch, item.epoch, item.tag, item.sealed);
  } catch {
    return null;
  }
  return {
    tag: item.tag,
    number: body.number,
    title: body.title,
    author: body.author,
    head: body.head,
    base: body.base,
    updatedAt: body.updated_at,
    url: `https://github.com/${body.repo}/pull/${body.number}`,
    cls: item.class as PullClass,
    draft: item.draft === true,
    ci: item.ci as CiState,
    mergeable: item.mergeable as RepoPull['mergeable'],
    review: item.review as RepoPull['review'],
    task: task(item.task),
    ignored: item.ignored === true,
  };
}

async function row(store: Store, org: string, value: unknown): Promise<RepoRow> {
  if (!isRecord(value) || !isUuid7(value.id) || !isUuid7(value.wg_id) || typeof value.epoch !== 'number') invalid();
  const id = value.id as string;
  const wg = value.wg_id as string;
  const keys = await keysOf(store, org, wg, value.epoch);
  const repo = await opened(keys, { org, wg, epoch: value.epoch, watchId: id }, value.sealed);
  let pulls: RepoPull[] | null = null;
  if (Array.isArray(value.pulls)) {
    pulls = [];
    if (keys !== null && repo !== null) {
      for (const item of value.pulls) {
        const found = await pull(keys, id, item);
        if (found !== null) pulls.push(found);
      }
    }
  }
  return {
    id,
    wgId: wg,
    repo,
    readAt: typeof value.read_at === 'string' ? value.read_at : null,
    readError: typeof value.read_error === 'string' ? value.read_error : null,
    private: typeof value.private === 'boolean' ? value.private : null,
    blocked: value.blocked === true,
    branches: branches(value.branches),
    counts: counts(value.counts),
    ignored: isCount(value.ignored) ? value.ignored : 0,
    pulls,
  };
}

export interface OverviewQuery {
  /** One repository with its pull requests. */
  readonly watch?: string | undefined;
  /** Its release pull requests instead (head branch `develop` or `staging`). */
  readonly release?: boolean | undefined;
  /** Only the pull requests the user ignores (release or not). */
  readonly ignored?: boolean | undefined;
}

/** The overview of `org` (module comment). */
export async function loadOverview(
  context: TasksContext,
  org: string,
  query: OverviewQuery = {},
): Promise<RepoOverview> {
  const params = new URLSearchParams();
  if (query.watch !== undefined) {
    params.set('watch', query.watch);
    params.set('pulls', '1');
    if (query.release === true) params.set('release', '1');
    if (query.ignored === true) params.set('ignored', '1');
  }
  const path = `/v1/orgs/${encodeURIComponent(org)}/repo-overview`;
  const body = await context.client.request('GET', params.size > 0 ? `${path}?${params.toString()}` : path);
  if (!isRecord(body) || !Array.isArray(body.repos) || !isCount(body.blocked)) invalid();
  const repos: RepoRow[] = [];
  for (const value of body.repos) repos.push(await row(context.store, org, value));
  return { repos, totals: counts(body.totals), blocked: body.blocked };
}

/** The watched list of `org` with the names the browser opens. */
export async function loadWatches(context: TasksContext, org: string): Promise<WatchRow[]> {
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/repo-watches`);
  if (!isRecord(body) || !Array.isArray(body.watches)) invalid();
  const found: WatchRow[] = [];
  for (const value of body.watches) {
    if (!isRecord(value) || !isUuid7(value.id) || !isUuid7(value.wg_id) || typeof value.epoch !== 'number') invalid();
    const id = value.id as string;
    const wg = value.wg_id as string;
    const keys = await keysOf(context.store, org, wg, value.epoch);
    found.push({
      id,
      wgId: wg,
      repo: await opened(keys, { org, wg, epoch: value.epoch, watchId: id }, value.sealed),
      readAt: typeof value.read_at === 'string' ? value.read_at : null,
      readError: typeof value.read_error === 'string' ? value.read_error : null,
    });
  }
  return found;
}

/** Adds `repo` to the watched list of `org` in workgroup `wg` (an org admin; `listed` when it is listed already). */
export async function addWatch(
  context: TasksContext,
  org: string,
  wg: string,
  repo: string,
  listed: readonly WatchRow[],
): Promise<'added' | 'listed'> {
  const name = repoName(repo.trim());
  if (listed.some((item) => item.repo?.toLowerCase() === name.toLowerCase())) return 'listed';
  const state = orgEntry(context.store.getState().orgs, org).log?.state;
  if (state === undefined) throw new OverviewError('not_loaded');
  const epoch = state.epoch(WG, wg);
  const key = keyOf(context.store, org, wg, epoch);
  if (key === null) throw new SendError('epoch_stale');
  const id = uuid7();
  const sealed = await sealWatch((await repoKeys(key)).watch, { org, wg, epoch, watchId: id }, name);
  await context.client.request('POST', `/v1/orgs/${encodeURIComponent(org)}/repo-watches`, {
    body: { id, wg_id: wg, epoch, sealed },
  });
  return 'added';
}

/** Removes an entry of the watched list (an org admin). */
export async function removeWatch(context: TasksContext, org: string, watch: string): Promise<void> {
  await context.client.request(
    'POST',
    `/v1/orgs/${encodeURIComponent(org)}/repo-watches/${encodeURIComponent(watch)}/remove`,
    { body: {} },
  );
}

/** The user ignores pull request `tag` of the entry `watch` in their own overview. */
export async function ignorePull(context: TasksContext, org: string, watch: string, tag: string): Promise<void> {
  await context.client.request('POST', `/v1/orgs/${encodeURIComponent(org)}/repo-ignores`, {
    body: { watch_id: watch, tag },
  });
}

/** The user no longer ignores pull request `tag` of the entry `watch` (ends the user's row of it; none: nothing). */
export async function unignorePull(context: TasksContext, org: string, watch: string, tag: string): Promise<void> {
  const path = `/v1/orgs/${encodeURIComponent(org)}/repo-ignores`;
  const body = await context.client.request('GET', path);
  if (!isRecord(body) || !Array.isArray(body.ignores)) invalid();
  for (const row of body.ignores) {
    if (!isRecord(row) || !isUuid7(row.id)) invalid();
    if (row.watch_id === watch && row.tag === tag) {
      await context.client.request('POST', `${path}/${encodeURIComponent(row.id as string)}/remove`, { body: {} });
    }
  }
}

/** The pull requests of a repository that pass the page's filters (filters of what the hub sent; figures stay the
 *  hub's). */
export function filterPulls(
  pulls: readonly RepoPull[],
  filters: {
    readonly cls?: string | undefined;
    readonly author?: string | undefined;
    readonly withoutTask?: boolean | undefined;
  },
): RepoPull[] {
  return pulls.filter(
    (item) =>
      (filters.cls === undefined || filters.cls === '' || item.cls === filters.cls) &&
      (filters.author === undefined ||
        filters.author === '' ||
        item.author.toLowerCase() === filters.author.toLowerCase()) &&
      (filters.withoutTask !== true || item.task === null || !item.task.living),
  );
}

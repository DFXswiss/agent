// The repository overview of an organization (ADR-1035 section 7 as ADR-1137 sections 7 and 9 replace its read; twin
// of `agent_platform.repos`): the hub keeps the pull requests of the core repositories in the clear and counts them
// (rule E-58), so the page opens nothing and computes no figure.
//
// - `loadSummary`: `GET /v1/orgs/{org}/pulls/summary` - per core repository and in total the counts, the CI of the
//   listed branches and the hub's verdict on each (`light.ts`), `blocked`, the newest read and the reader's state (`ok`,
//   `throttled` until a time, `not_configured`). A page that shows only the first repositories asks for them
//   (`SummaryView`, contracts/changes/LISTS-REPOSITORIES.md): the hub filters and orders, and every figure stays that
//   of all of them.
// - `loadPulls`: `GET /v1/orgs/{org}/pulls?repo=…` - one repository's pull requests with the filters the route offers
//   (class, author, `task=none`, `release=1`, `ignored=1`, or `counted_as`: exactly the pull requests behind a count of
//   the overview page of a GitHub owner, ADR-2895), one page of `limit` (at most 50), the next one after `next`; the
//   first page names the number of all of them when asked (`total`).
// - `ignorePull`, `unignorePull`: the caller's own ignore list (ADR-1035 amendment 1 as ADR-1137 re-keys it):
//   `POST /v1/orgs/{org}/pulls/ignores {repo, number}`, `GET …/pulls/ignores` and `POST …/ignores/{id}/remove`.
//
// The pages read again on the live frame `pulls` of the org (`store/slices/repos.ts`).
import { isUuid7 } from '../encoding/ids';
import { PULL_STATES } from '../github/owner';
import { holdOf, type MergeHold } from '../merges/tree';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { type Light, lightOf } from './light';

export const BRANCHES = ['develop', 'staging', 'main'] as const;
export type Branch = (typeof BRANCHES)[number];
export const COUNTS = [
  'open',
  'draft',
  'conflict',
  'red',
  'merge_ready',
  'superseded',
  'release',
  'open_issues',
] as const;
export type Count = (typeof COUNTS)[number];
/** The classes of a pull request in the hub's order (ADR-1137 section 5). */
export const CLASSES = ['release', 'superseded', 'draft', 'conflict', 'red', 'merge_ready', 'waiting'] as const;
export type PullClass = (typeof CLASSES)[number];
/** The counts of a repository's open pull requests on the overview page of its GitHub owner. */
export const COUNTED_AS = ['open', ...PULL_STATES] as const;
export type CountedAs = (typeof COUNTED_AS)[number];
export type CiState = 'success' | 'failure' | 'pending' | 'none';
export type ReaderState = 'ok' | 'throttled' | 'not_configured';
export type Review = 'approved' | 'changes_requested' | 'review_required' | 'none';

export interface Reader {
  readonly state: ReaderState;
  /** Until when GitHub holds the reader back (`throttled`), else null. */
  readonly resetAt: string | null;
}

/** The hub's counts of a repository: `open_issues` is null while it was never read, every other count is a number. */
export type RepoCounts = Readonly<Record<Exclude<Count, 'open_issues'>, number> & { open_issues: number | null }>;

export interface RepoRow {
  readonly id: string;
  /** `owner/name`, null while the hub has not mapped the alias to a repository yet. */
  readonly repo: string | null;
  readonly alias: string | null;
  readonly readAt: string | null;
  readonly readError: string | null;
  readonly private: boolean | null;
  readonly reader: Reader;
  readonly blocked: boolean;
  readonly branches: Readonly<Record<Branch, CiState | null>>;
  /** The hub's verdict on each of these branches that has one, with the causes of a red one (ADR-4679). */
  readonly lights: readonly Light[];
  readonly counts: RepoCounts;
  /** Open pull requests of the caller's ignore list the counts leave out. */
  readonly ignored: number;
}

export interface RepoSummary {
  /** The repositories the read asked for (`SummaryView`), all of them without one. */
  readonly repos: readonly RepoRow[];
  /** How many repositories the filter of the read holds before its `limit`; null for a read without one, whose `repos`
   *  are all of them. */
  readonly total: number | null;
  readonly totals: Readonly<Record<Count, number>>;
  readonly blocked: number;
  /** The first ten names of the `blocked` repositories, only for a read with a `limit`. */
  readonly blockedNames: readonly string[];
  /** The state of the first repository whose reader does not read, null when all do. */
  readonly reader: Reader | null;
  readonly ignored: number;
}

/** What the overview can show alone: the blocked repositories, or those with superseded pull requests. */
export const SHOWS = ['blocked', 'superseded'] as const;
export type RepoShow = (typeof SHOWS)[number];
/** The orders of the summary's repositories: the name or a count, in both directions. */
export type RepoSortName = 'name' | Exclude<Count, 'superseded' | 'release'>;
export type RepoSort = `${RepoSortName}_${'asc' | 'desc'}`;

/** What a page shows of the summary's repositories; none of it changes a figure. The text a person searches for is
 *  none of it: the hub takes none, so it stays in the browser. */
export interface SummaryView {
  readonly show?: RepoShow | undefined;
  /** Only this repository (`owner/name`). */
  readonly repo?: string | undefined;
  readonly sort?: RepoSort | undefined;
  /** At most so many repositories (1 to 50). */
  readonly limit?: number | undefined;
  /** Everything behind a red branch instead of the first ten of each list (`light.ts`). */
  readonly evidence?: boolean | undefined;
}

export interface RepoTask {
  readonly id: string;
  readonly number: number | null;
  readonly living: boolean;
}

export interface RepoPull {
  readonly id: string;
  readonly repo: string;
  readonly number: number;
  readonly title: string;
  readonly author: string;
  readonly head: string;
  readonly base: string;
  readonly updatedAt: string;
  readonly url: string;
  readonly cls: PullClass;
  /** What the hub's merge waits for although the reviews, the checks and the merge state are clean, else null. */
  readonly mergeHold: MergeHold | null;
  readonly draft: boolean;
  readonly ci: CiState;
  readonly mergeable: 'clean' | 'conflict' | null;
  readonly review: Review;
  readonly ignored: boolean;
  /** The responsible task where the hub joins one (optional: an older hub answers none). */
  readonly task: RepoTask | null;
}

export interface PullPage {
  readonly pulls: readonly RepoPull[];
  /** The ID to read the next page after, null at the end. */
  readonly next: string | null;
  /** How many pull requests the filters hold, on the first page of a read with `total`: at most `PULLS_COUNTED` + 1,
   *  which says more than `PULLS_COUNTED`; null on every other page. */
  readonly total: number | null;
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
const text = (value: unknown): string | null => (typeof value === 'string' ? value : null);
const CI = new Set<unknown>(['success', 'failure', 'pending', 'none']);
const READERS = new Set<unknown>(['ok', 'throttled', 'not_configured']);
const CLASS_SET = new Set<unknown>(CLASSES);
const REVIEWS: Readonly<Record<string, Review>> = {
  APPROVED: 'approved',
  CHANGES_REQUESTED: 'changes_requested',
  REVIEW_REQUIRED: 'review_required',
};

function totals(value: unknown): Record<Count, number> {
  if (!isRecord(value) || !COUNTS.every((name) => isCount(value[name]))) invalid();
  return Object.fromEntries(COUNTS.map((name) => [name, value[name]])) as Record<Count, number>;
}

function counts(value: unknown): RepoCounts {
  if (!isRecord(value)) invalid();
  const found = Object.fromEntries(
    COUNTS.map((name) => {
      const count = value[name];
      if (!isCount(count) && !(name === 'open_issues' && count === null)) invalid();
      return [name, count];
    }),
  );
  return found as RepoCounts;
}

function branches(value: unknown): Record<Branch, CiState | null> {
  if (!Array.isArray(value)) invalid();
  const found: Record<Branch, CiState | null> = { develop: null, staging: null, main: null };
  for (const item of value) {
    if (!isRecord(item) || typeof item.name !== 'string' || !CI.has(item.ci)) invalid();
    if ((BRANCHES as readonly string[]).includes(item.name)) found[item.name as Branch] = item.ci as CiState;
  }
  return found;
}

/** The one state of a branch: the hub's verdict where there is one, else the CI of its newest commit; null for a branch
 *  the hub does not list. Never both: while a new commit is checked the two differ. */
export function branchState(row: Pick<RepoRow, 'branches' | 'lights'>, branch: Branch): CiState | null {
  const light = row.lights.find((found) => found.branch === branch);
  if (light === undefined) return row.branches[branch];
  return light.red ? 'failure' : 'success';
}

/** The hub's verdict on each branch the page shows that has one, in the order of `BRANCHES`. */
function lights(value: readonly unknown[]): readonly Light[] {
  return BRANCHES.flatMap((name) => {
    const item = value.find((found) => isRecord(found) && found.name === name);
    const light = isRecord(item) ? lightOf(name, item.light) : null;
    if (light === undefined) invalid();
    return light === null ? [] : [light];
  });
}

function reader(value: unknown): Reader {
  if (!isRecord(value) || !READERS.has(value.state)) invalid();
  return { state: value.state as ReaderState, resetAt: text(value.reset_at) };
}

function row(value: unknown): RepoRow {
  if (!isRecord(value) || !isUuid7(value.id) || !isCount(value.ignored)) invalid();
  return {
    id: value.id as string,
    repo: text(value.repo),
    alias: text(value.alias),
    readAt: text(value.read_at),
    readError: text(value.read_error),
    private: typeof value.private === 'boolean' ? value.private : null,
    reader: reader(value.reader),
    blocked: value.blocked === true,
    branches: branches(value.branches),
    lights: lights(value.branches as readonly unknown[]),
    counts: counts(value.counts),
    ignored: value.ignored,
  };
}

const orgPath = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/pulls`;

const names = (value: unknown): readonly string[] => {
  if (!Array.isArray(value) || !value.every((name) => typeof name === 'string')) invalid();
  return value as readonly string[];
};

/** The query of the summary for `view` (only what it names). */
export function summaryParams(view: SummaryView): URLSearchParams {
  const params = new URLSearchParams();
  if (view.show !== undefined) params.set('show', view.show);
  if (view.repo !== undefined) params.set('repo', view.repo);
  if (view.sort !== undefined) params.set('sort', view.sort);
  if (view.limit !== undefined) params.set('limit', String(view.limit));
  if (view.evidence === true) params.set('evidence', 'all');
  return params;
}

/** The summary of `org` (module comment), its repositories as `view` asks for them. */
export async function loadSummary(context: TasksContext, org: string, view: SummaryView = {}): Promise<RepoSummary> {
  const query = summaryParams(view).toString();
  const body = await context.client.request('GET', `${orgPath(org)}/summary${query === '' ? '' : `?${query}`}`);
  if (!isRecord(body) || !Array.isArray(body.repos) || !isCount(body.blocked) || !isCount(body.ignored)) invalid();
  const repos = body.repos.map(row);
  const all = { repos, totals: totals(body.totals), blocked: body.blocked, ignored: body.ignored };
  if (view.limit === undefined) {
    // every repository is here: the first whose reader does not read names it
    const held = repos.find((found) => found.reader.state !== 'ok');
    return { ...all, total: null, blockedNames: [], reader: held?.reader ?? null };
  }
  if (!isCount(body.repos_total)) invalid();
  return {
    ...all,
    total: body.repos_total,
    blockedNames: names(body.blocked_repos),
    reader: body.reader === null ? null : reader(body.reader),
  };
}

function task(value: unknown): RepoTask | null {
  if (value === null || value === undefined) return null;
  if (!isRecord(value) || !isUuid7(value.id) || typeof value.living !== 'boolean') invalid();
  return { id: value.id as string, number: isCount(value.number) ? value.number : null, living: value.living };
}

function pull(value: unknown): RepoPull {
  if (
    !isRecord(value) ||
    !isUuid7(value.id) ||
    typeof value.repo !== 'string' ||
    !isCount(value.number) ||
    typeof value.title !== 'string' ||
    typeof value.author !== 'string' ||
    typeof value.head !== 'string' ||
    typeof value.base !== 'string' ||
    typeof value.updated_at !== 'string' ||
    !CLASS_SET.has(value.class) ||
    !CI.has(value.ci)
  ) {
    invalid();
  }
  const mergeHold = holdOf(value.merge_hold);
  if (mergeHold === undefined) invalid();
  return {
    id: value.id as string,
    repo: value.repo,
    number: value.number,
    title: value.title,
    author: value.author,
    head: value.head,
    base: value.base,
    updatedAt: value.updated_at,
    url: `https://github.com/${value.repo}/pull/${value.number}`,
    cls: value.class as PullClass,
    mergeHold,
    draft: value.draft === true,
    ci: value.ci as CiState,
    mergeable: value.mergeable === 'clean' || value.mergeable === 'conflict' ? value.mergeable : null,
    review: REVIEWS[text(value.review_decision) ?? ''] ?? 'none',
    ignored: value.ignored === true,
    task: task(value.task),
  };
}

/** The most pull requests of one page of the list (`agent_hub.pulls.read.ROWS_MAX`). */
export const PULL_PAGE = 50;
/** The hub counts the pull requests of a filter up to here; one more says that there are more. */
export const PULLS_COUNTED = 1000;

export interface PullQuery {
  /** `owner/name` of the repository. */
  readonly repo: string;
  readonly cls?: string | undefined;
  readonly author?: string | undefined;
  /** Only the pull requests without a task (`task=none`). */
  readonly withoutTask?: boolean | undefined;
  /** The release pull requests instead. */
  readonly release?: boolean | undefined;
  /** Only the pull requests the caller ignores. */
  readonly ignored?: boolean | undefined;
  /** Only those this count of the overview page counts, ignored ones too: it takes the place of `release` and
   *  `ignored`. */
  readonly countedAs?: CountedAs | undefined;
  /** The page after this pull request. */
  readonly after?: string | undefined;
  /** The pull requests of the page (1 to `PULL_PAGE`). */
  readonly limit?: number | undefined;
  /** The number of all of them on the first page, only with `limit`. */
  readonly total?: boolean | undefined;
}

/** The query of `GET /v1/orgs/{org}/pulls` for `query` (only the values the route takes). */
export function pullParams(query: PullQuery): URLSearchParams {
  const params = new URLSearchParams({ repo: query.repo });
  if (query.cls !== undefined && CLASS_SET.has(query.cls)) params.set('class', query.cls);
  if (query.author !== undefined && query.author !== '') params.set('author', query.author);
  if (query.withoutTask === true) params.set('task', 'none');
  if (query.countedAs !== undefined) params.set('counted_as', query.countedAs);
  else {
    if (query.release === true) params.set('release', '1');
    if (query.ignored === true) params.set('ignored', '1');
  }
  if (query.after !== undefined) params.set('after', query.after);
  if (query.limit !== undefined) params.set('limit', String(query.limit));
  if (query.total === true) params.set('total', 'true');
  return params;
}

/** One page of a repository's pull requests (module comment). */
export async function loadPulls(context: TasksContext, org: string, query: PullQuery): Promise<PullPage> {
  const body = await context.client.request('GET', `${orgPath(org)}?${pullParams(query).toString()}`);
  if (!isRecord(body) || !Array.isArray(body.pulls) || typeof body.more !== 'boolean') invalid();
  const next = body.more && isUuid7(body.next) ? (body.next as string) : null;
  const total = body.total ?? null;
  if (total !== null && !isCount(total)) invalid();
  return { pulls: body.pulls.map(pull), next, total };
}

/** Puts a pull request on the caller's ignore list; false when it was there already. */
export async function ignorePull(context: TasksContext, org: string, repo: string, number: number): Promise<boolean> {
  const body = await context.client.request('POST', `${orgPath(org)}/ignores`, { body: { repo, number } });
  if (!isRecord(body) || typeof body.added !== 'boolean') invalid();
  return body.added;
}

/** Takes a pull request off the caller's ignore list (its row found by the pull request's ID); false when the list
 *  holds no row of it. */
export async function unignorePull(context: TasksContext, org: string, pullId: string): Promise<boolean> {
  const body = await context.client.request('GET', `${orgPath(org)}/ignores`);
  if (!isRecord(body) || !Array.isArray(body.ignores)) invalid();
  const found = body.ignores.find((item: unknown) => isRecord(item) && item.pull_id === pullId);
  if (!isRecord(found) || !isUuid7(found.id)) return false;
  await context.client.request('POST', `${orgPath(org)}/ignores/${encodeURIComponent(found.id as string)}/remove`, {
    body: {},
  });
  return true;
}

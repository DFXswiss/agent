// The open pull request overview of an organization (ADR-1516): the hub counts, the page shows (rule E-58), and the
// list of repositories is the organization's setting, never a list of the client.
//
// - `loadOpenCounts`: `GET /v1/orgs/{org}/pulls/open-counts` - per repository of the setting, in its order, the pull
//   requests GitHub lists as open; null where the hub holds no current read (the page shows a dash, never a zero); and
//   the two figures of the page's summary as the hub computes them: the sum of the counts it holds (null while it holds
//   none) and how many repositories have no count; and the hub's stored figures (`figures`): the open pull requests by
//   kind, state, next actor and without a responsible task, each equal to the total of the list with that filter
//   (contracts/changes/PULLS-OVERVIEW-FIGURES.md), with the time they were counted. After the setting's repositories
//   follow every core repository and every other repository of a GitHub owner with an active webhook into the hub. The
//   ones of such an owner the hub cannot read are in none of these figures: `unreadableTotal` says how many,
//   `unreadable` names them to an admin. Neither are the ones it has not read completely yet (`pendingTotal`),
//   which `pending` names to an admin the same way, each with the reason.
// - `loadOpenList`: `GET /v1/orgs/{org}/pulls/open-list` - one page of the open pull requests of one repository of the
//   setting, exactly the ones its count counts (owner decision of 2026-12-19 on the one entry "Pull Requests").
// - `loadOverviewSetting`, `saveOverviewSetting`: `GET` and `PUT /v1/orgs/{org}/pull-overview` - the setting as the
//   hub stores it (an admin saves the whole list).
//
// The page reads again on the live frame `pulls` of the org (`store/slices/repos.ts`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { KINDS, NEXT, type NextActor, type OpenKind, STATES } from './openAll';
import { OverviewError } from './overview';

export interface OpenCount {
  /** `owner/name` as the setting names it. */
  readonly repo: string;
  /** The open pull requests, null while the hub holds no current read of them. */
  readonly open: number | null;
}

/** A repository the hub counts nothing of, with the hub's reason (`archived`, `not_installed`, `forbidden`). */
export interface UnreadableRepo {
  readonly name: string;
  readonly reason: string;
}

/** One bar of the page "Pull Requests" (`personOpen`). */
export interface PersonOpen {
  readonly person: string;
  readonly open: number;
}

/** The hub's stored figures of one kind of open pull requests. */
export interface KindFigures {
  readonly open: number;
  readonly states: Readonly<Record<(typeof STATES)[number], number>>;
  readonly next: Readonly<Record<NextActor, number>>;
  /** Those without a responsible task. */
  readonly noTask: number;
}

export type OpenFigures = Readonly<Record<OpenKind, KindFigures>>;

/** The answer of `GET /v1/orgs/{org}/pulls/open-counts` (module comment). */
export interface OpenCounts {
  readonly repos: readonly OpenCount[];
  /** The sum of the counts the hub holds, null while it holds none (a dash, never a false zero). */
  readonly total: number | null;
  /** The repositories without a current count. */
  readonly uncounted: number;
  /** The number of all repositories, only in an answer that was asked for the first ones (`limit`). */
  readonly reposTotal?: number;
  /** Only in an answer that was asked for the repositories without a current count (`uncounted`): whether the hub's
   *  stored state names them. False while it does not, so `repos` is empty and says nothing about them. Null when the
   *  answer does not say it - a hub from before this field, which can answer an empty `repos` beside an `uncounted`
   *  above 0: then nobody knows whether an empty list means that every repository has its count (Review 2 of #5365). */
  readonly uncountedNamed?: boolean | null;
  /** The repositories outside every figure above (0 of a hub that does not name them). */
  readonly unreadableTotal: number;
  /** Those repositories by name, only for an admin of the organization; empty for every other member. */
  readonly unreadable: readonly UnreadableRepo[];
  /** The repositories the hub has not read completely yet, outside every figure as well (0 of a hub that does not name
   *  them). */
  readonly pendingTotal: number;
  /** Those repositories by name, each with the hub's reason (`not_read_yet`, `read_failing`, `budget_pause`), only for
   *  an admin of the organization; empty for every other member. */
  readonly pending: readonly UnreadableRepo[];
  /** The stored figures of exactly the person and the age asked for, null before the hub's first count. */
  readonly figures: OpenFigures | null;
  /** The open pull requests per responsible person, the largest first, together exactly `total`; null while the hub
   *  has not counted them for the workgroups the reader reads (ADR-1516 section 16). */
  readonly people: readonly PersonOpen[] | null;
  /** When the hub counted them (ISO 8601), null before its first count. */
  readonly countedAt: string | null;
}

export interface OverviewSetting {
  readonly repos: readonly string[];
  /** When the setting was changed last, null while the organization has none. */
  readonly setAt: string | null;
}

function invalid(): never {
  throw new OverviewError('response_invalid');
}

const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;
const isText = (value: unknown): value is string | null => value === null || typeof value === 'string';
const path = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}`;

function count(value: unknown): OpenCount {
  if (!isRecord(value) || typeof value.repo !== 'string' || !(value.open === null || isCount(value.open))) invalid();
  return { repo: value.repo, open: value.open };
}

function unreadableRepo(value: unknown): UnreadableRepo {
  if (!isRecord(value) || typeof value.name !== 'string' || typeof value.reason !== 'string') invalid();
  return { name: value.name, reason: value.reason };
}

/** `value` as one count for each of `keys`. */
function countsOf<K extends string>(value: unknown, keys: readonly K[]): Readonly<Record<K, number>> {
  if (!isRecord(value) || !keys.every((key) => isCount(value[key]))) invalid();
  return Object.fromEntries(keys.map((key) => [key, value[key]])) as Record<K, number>;
}

function kindFigures(value: unknown): KindFigures {
  if (!isRecord(value) || !isCount(value.open) || !isCount(value.no_task)) invalid();
  return {
    open: value.open,
    states: countsOf(value.states, STATES),
    next: countsOf(value.next, NEXT),
    noTask: value.no_task,
  };
}

/** `figures` of the answer; a hub that has not counted yet names none. */
function figuresOf(value: unknown): OpenFigures | null {
  if (value === null || value === undefined) return null;
  if (!isRecord(value)) invalid();
  return Object.fromEntries(KINDS.map((kind) => [kind, kindFigures(value[kind])])) as Record<OpenKind, KindFigures>;
}

/** One bar of `people`: a user ID, or one of the two groups without a person this reader may know
 *  (`core/pulls/filters.ts` `NOBODY`, `HIDDEN`), and their open pull requests. */
function personOpen(value: unknown): PersonOpen {
  if (!isRecord(value) || typeof value.person !== 'string' || !isCount(value.open)) invalid();
  return { person: value.person, open: value.open };
}

/** The form of the answers this client reads (`agent_hub.pulls.every.FORM`): a person counts in every workgroup the
 *  reader reads. */
export const FORM = '3';
/** The form in which a person counts within one workgroup (`agent_hub.pulls.every.FORM_WG`): that of `open-all` without a
 *  person, where both forms mean the same. */
export const FORM_WG = '2';

/** The query of `open-counts`, and of the address of the page of the repositories, that asks for the repositories
 *  without a current count alone (`agent_hub.pulls.routes.SHOW_COUNTS`). */
export const SHOW_KEY = 'show';
export const SHOW_UNCOUNTED = 'uncounted';

/** Sets the person a read counts for, in every workgroup the reader reads (ADR-1516 section 16). `form` says that this
 *  client means exactly that: a hub from before refuses it, and no figure of one workgroup stands under the filter. */
export function setPerson(query: URLSearchParams, person: string | null): void {
  if (person === null) return;
  query.set('person', person);
  query.set('form', FORM);
}

/** Whether a hub from before #4386 refused the query for a parameter it does not know: it names no pointer for one,
 *  while each refusal of a value names it. */
export function unknownParameter(error: unknown): boolean {
  if (!(error instanceof HubError) || error.code !== 'request_invalid') return false;
  return !isRecord(error.detail) || error.detail.pointers === undefined;
}

/** The answer to `target`, which counts for `person` (null: for everybody). A hub from before #4386 refuses the query
 *  `form`, and its answer lacks the field `counted_at` of the present one. Neither is what the page asked for, so the
 *  read fails as for any answer in another form and the page shows no other figure. */
async function readFor(context: TasksContext, target: string, person: string | null): Promise<unknown> {
  const body = await context.client.request('GET', target).catch((error: unknown) => {
    if (person !== null && unknownParameter(error)) invalid();
    throw error;
  });
  if (person !== null && isRecord(body) && body.counted_at === undefined) invalid();
  return body;
}

/** The open pull requests of the setting's repositories (module comment); with `person` (a user ID, `NOBODY` or
 *  `HIDDEN`) only those of that bar, in every workgroup the reader reads (ADR-1516 sections 6 and 16); with `age`
 *  (`24h`, `3d`, `7d`, the feature `pulls_age_filter`) only those older than it (ADR-1516 section 11); with `limit` only
 *  the first repositories of the setting, while every figure stays that of all of them (ADR-1516 section 12); with
 *  `uncounted` the hub names only the repositories without a current count, exactly the ones its figure `uncounted`
 *  counts (contracts/changes/PULLS-UNCOUNTED-REPOS.md): the hub selects them, the client filters none; the hub also
 *  says whether its stored state names them at all (`uncountedNamed`, null when the answer does not say it). */
export async function loadOpenCounts(
  context: TasksContext,
  org: string,
  person: string | null = null,
  age: string | null = null,
  limit: number | null = null,
  uncounted = false,
): Promise<OpenCounts> {
  const params = new URLSearchParams();
  setPerson(params, person);
  if (age !== null) params.set('age', age);
  if (limit !== null) params.set('limit', String(limit));
  if (uncounted) params.set(SHOW_KEY, SHOW_UNCOUNTED);
  const query = params.size === 0 ? '' : `?${params.toString()}`;
  const body = await readFor(context, `${path(org)}/pulls/open-counts${query}`, person);
  if (!isRecord(body)) invalid();
  // a hub from before these fields sends none of them
  const { unreadable_total: unreadableTotal = 0, unreadable = null, pending_total: pendingTotal = 0 } = body;
  const pending = body.pending ?? null;
  const people = body.people ?? null;
  if (
    !(people === null || Array.isArray(people)) ||
    !Array.isArray(body.repos) ||
    !(body.total === null || isCount(body.total)) ||
    !isCount(body.uncounted) ||
    !isCount(unreadableTotal) ||
    !isCount(pendingTotal) ||
    !(unreadable === null || Array.isArray(unreadable)) ||
    !(pending === null || Array.isArray(pending)) ||
    (limit !== null && !isCount(body.repos_total)) ||
    !(body.uncounted_named === undefined || typeof body.uncounted_named === 'boolean') ||
    !(body.counted_at === undefined || isText(body.counted_at))
  ) {
    invalid();
  }
  return {
    repos: body.repos.map(count),
    total: body.total,
    uncounted: body.uncounted,
    ...(limit !== null && { reposTotal: body.repos_total as number }),
    // a missing field is no statement: never read as true (Review 2 of #5365)
    ...(uncounted && { uncountedNamed: body.uncounted_named ?? null }),
    unreadableTotal,
    unreadable: (unreadable ?? []).map(unreadableRepo),
    pendingTotal,
    pending: (pending ?? []).map(unreadableRepo),
    figures: figuresOf(body.figures),
    people: people === null ? null : people.map(personOpen),
    countedAt: body.counted_at ?? null,
  };
}

/** One open pull request of a repository of the setting: GitHub's facts as the hub stores them (no task, workgroup or
 *  review), and whether the reader ignores it. */
export interface OpenPull {
  readonly number: number;
  readonly title: string;
  readonly author: string | null;
  readonly draft: boolean;
  readonly base: string | null;
  readonly release: boolean;
  readonly createdAt: string | null;
  readonly updatedAt: string | null;
  readonly ignored: boolean;
}

/** The answer of `GET /v1/orgs/{org}/pulls/open-list`: one page of exactly the pull requests the count of the
 *  repository counts, newest number first; `open` null (and no row) while the hub holds no current read. */
export interface OpenList {
  readonly repo: string;
  readonly open: number | null;
  readonly pulls: readonly OpenPull[];
  /** The number to pass as `after` for the next page, null on the last. */
  readonly next: number | null;
}

function openPull(value: unknown): OpenPull {
  if (
    !isRecord(value) ||
    !isCount(value.number) ||
    typeof value.title !== 'string' ||
    !isText(value.author) ||
    typeof value.draft !== 'boolean' ||
    !isText(value.base) ||
    typeof value.release !== 'boolean' ||
    !isText(value.created_at) ||
    !isText(value.updated_at) ||
    typeof value.ignored !== 'boolean'
  ) {
    invalid();
  }
  return {
    number: value.number,
    title: value.title,
    author: value.author,
    draft: value.draft,
    base: value.base,
    release: value.release,
    createdAt: value.created_at,
    updatedAt: value.updated_at,
    ignored: value.ignored,
  };
}

/** One page of the open pull requests of `repo` (`owner/name`), after the pull request number `after` (null: the
 *  first page); `person` and `age` as `loadOpenCounts`. An entry the setting does not name is `not_found` of the
 *  hub. */
export async function loadOpenList(
  context: TasksContext,
  org: string,
  repo: string,
  after: number | null,
  person: string | null = null,
  age: string | null = null,
): Promise<OpenList> {
  const query = new URLSearchParams({ repo });
  if (after !== null) query.set('after', String(after));
  setPerson(query, person);
  if (age !== null) query.set('age', age);
  const body = await readFor(context, `${path(org)}/pulls/open-list?${query.toString()}`, person);
  if (
    !isRecord(body) ||
    typeof body.repo !== 'string' ||
    !(body.open === null || isCount(body.open)) ||
    !Array.isArray(body.pulls) ||
    typeof body.more !== 'boolean' ||
    !(body.next === null || isCount(body.next))
  ) {
    invalid();
  }
  return { repo: body.repo, open: body.open, pulls: body.pulls.map(openPull), next: body.more ? body.next : null };
}

function setting(body: unknown): OverviewSetting {
  if (
    !isRecord(body) ||
    !Array.isArray(body.repos) ||
    !body.repos.every((item: unknown) => typeof item === 'string') ||
    !(body.set_at === null || typeof body.set_at === 'string')
  ) {
    invalid();
  }
  return { repos: body.repos as string[], setAt: body.set_at };
}

/** The organization's setting (module comment). */
export async function loadOverviewSetting(context: TasksContext, org: string): Promise<OverviewSetting> {
  return setting(await context.client.request('GET', `${path(org)}/pull-overview`));
}

/** Saves the whole list (an admin); the setting as the hub stored it. */
export async function saveOverviewSetting(
  context: TasksContext,
  org: string,
  repos: readonly string[],
): Promise<OverviewSetting> {
  return setting(await context.client.request('PUT', `${path(org)}/pull-overview`, { body: { repos } }));
}

/** The entries a refused save points at (`detail.pointers` `/repos/<index>` of `params_invalid`), as 1-based numbers
 *  of the saved list, in order; empty for any other refusal. */
export function refusedEntries(error: unknown): number[] {
  if (!(error instanceof HubError) || !isRecord(error.detail) || !Array.isArray(error.detail.pointers)) return [];
  return error.detail.pointers.flatMap((pointer: unknown) => {
    const found = typeof pointer === 'string' ? /^\/repos\/(\d+)$/.exec(pointer) : null;
    return found === null ? [] : [Number(found[1]) + 1];
  });
}

/** The lines of the settings field as the list to save: one repository per line, blank lines and spaces dropped. */
export function parseRepos(text: string): string[] {
  return parseLines(text).repos;
}

/** The list to save (`parseRepos`) with, per entry, the 1-based line of the field it stands on, so a refused entry is
 *  named by the line the person sees, also when blank lines stand before it. */
export function parseLines(text: string): { readonly repos: string[]; readonly lines: number[] } {
  const repos: string[] = [];
  const lines: number[] = [];
  text.split('\n').forEach((line, index) => {
    const repo = line.trim();
    if (repo === '') return;
    repos.push(repo);
    lines.push(index + 1);
  });
  return { repos, lines };
}

/** The lines of the field a refused save points at: the entries of `refusedEntries` mapped through `lines` of
 *  `parseLines`. */
export function refusedLines(error: unknown, lines: readonly number[]): number[] {
  return refusedEntries(error).flatMap((entry) => {
    const line = lines[entry - 1];
    return line === undefined ? [] : [line];
  });
}

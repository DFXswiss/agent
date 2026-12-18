// The open pull request overview of an organization (ADR-1516): the hub counts, the page shows (rule E-58), and the
// list of repositories is the organization's setting, never a list of the client.
//
// - `loadOpenCounts`: `GET /v1/orgs/{org}/pulls/open-counts` - per repository of the setting, in its order, the pull
//   requests GitHub lists as open; null where the hub holds no current read (the page shows a dash, never a zero); and
//   the two figures of the page's summary as the hub computes them: the sum of the counts it holds (null while it holds
//   none) and how many repositories have no count.
// - `loadOverviewSetting`, `saveOverviewSetting`: `GET` and `PUT /v1/orgs/{org}/pull-overview` - the setting as the
//   hub stores it (an admin saves the whole list).
//
// The page reads again on the live frame `pulls` of the org (`store/slices/repos.ts`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { OverviewError } from './overview';

export interface OpenCount {
  /** `owner/name` as the setting names it. */
  readonly repo: string;
  /** The open pull requests, null while the hub holds no current read of them. */
  readonly open: number | null;
}

/** The answer of `GET /v1/orgs/{org}/pulls/open-counts` (module comment). */
export interface OpenCounts {
  readonly repos: readonly OpenCount[];
  /** The sum of the counts the hub holds, null while it holds none (a dash, never a false zero). */
  readonly total: number | null;
  /** The repositories without a current count. */
  readonly uncounted: number;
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
const path = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}`;

function count(value: unknown): OpenCount {
  if (!isRecord(value) || typeof value.repo !== 'string' || !(value.open === null || isCount(value.open))) invalid();
  return { repo: value.repo, open: value.open };
}

/** The open pull requests of the setting's repositories (module comment). */
export async function loadOpenCounts(context: TasksContext, org: string): Promise<OpenCounts> {
  const body = await context.client.request('GET', `${path(org)}/pulls/open-counts`);
  if (
    !isRecord(body) ||
    !Array.isArray(body.repos) ||
    !(body.total === null || isCount(body.total)) ||
    !isCount(body.uncounted)
  ) {
    invalid();
  }
  return { repos: body.repos.map(count), total: body.total, uncounted: body.uncounted };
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

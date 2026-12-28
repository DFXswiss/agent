// The overview page of a GitHub owner (ADR-2895): its two reads of the Agent API, the only source of the page. The hub
// counts, judges and orders everything (rule E-58); this module checks the form of an answer and computes no figure.
//
// - `readOwner`: the page of `owner` in one organization of the user (`GET /v1/orgs/{org}/github/{owner}`), each asked
//   for itself. The hub answers `not_found` for an owner the organization has no repository of and for whoever is no
//   member of it, so the page cannot tell the two apart and says one sentence for both. An organization whose read
//   fails otherwise is named with its code, and the others are still shown.
// - `loadEntries`: one page of the rows behind a figure (`GET /v1/orgs/{org}/github/{owner}/entries`).
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';

export const TESTS = 'test-results';
export const TIMES = 'response-times';
export const LISTS = [TESTS, TIMES] as const;
export type ListName = (typeof LISTS)[number];
export const LIST_BRANCHES = ['develop', 'staging'] as const;
export type ListBranch = (typeof LIST_BRANCHES)[number];
export const PULL_STATES = ['ready', 'review', 'red', 'conflict', 'progress'] as const;
export type PullState = (typeof PULL_STATES)[number];
/** The values of the filter by state, in the order the page offers them. */
export const ENTRY_FILTERS = ['red', 'due', 'never', 'fresh', 'ignored', 'expiring', 'slow', 'invalid'] as const;
export type EntryFilter = (typeof ENTRY_FILTERS)[number];
/** Every ignored test: the ignored test runs of `develop` and the tests the code skips by a marker (ADR-3234). */
export const SKIPPED = 'skipped';

export type CiState = 'success' | 'failure' | 'pending' | 'none';
export type EntryState = 'red' | 'due' | 'fresh' | 'ignored';
export type FileState = 'none' | 'unread' | 'current' | 'failed' | 'waiting' | 'refused' | 'gone';
export type EntryCounts = Readonly<Record<EntryFilter | 'total', number>>;

/** A list of a repository on one branch; `counts` is null while the hub holds no row of it. */
export interface ListFile {
  readonly state: FileState;
  readonly reason: string | null;
  readonly seenAt: string | null;
  readonly writtenAt: string | null;
  readonly counts: EntryCounts | null;
}

export type CellState = 'none' | 'unread' | 'running' | 'waiting' | 'failed' | 'current';

/** How many entries of one kind a repository ignores: `none` where it keeps nothing that could be ignored, `count` null
 *  while the hub knows none, else that of `readAt`. */
export interface IgnoredCell {
  readonly state: CellState;
  readonly count: number | null;
  readonly readAt: string | null;
}

/** One row of the table of the ignored, which the hub orders. */
export interface IgnoredRow {
  readonly repo: string;
  readonly measurements: IgnoredCell;
  readonly tests: IgnoredCell;
}

export const MARKERS = ['skip', 'todo', 'fixme', 'failing'] as const;
export interface Marker {
  readonly line: number;
  readonly kind: (typeof MARKERS)[number];
}

export type Target =
  | { readonly kind: 'pull'; readonly repo: string; readonly number: number }
  /** `taskId` null: a task of a workgroup the user does not read. */
  | { readonly kind: 'task'; readonly taskId: string | null };

export interface Entry {
  readonly repo: string;
  readonly branch: string;
  readonly list: ListName;
  /** The name of the row, or the file of a test the code skips (`marker`). */
  readonly entry: string;
  readonly state: EntryState;
  readonly reason: string | null;
  readonly at: string | null;
  readonly duration: number | null;
  readonly result: 'pass' | 'fail' | null;
  readonly slow: boolean;
  readonly invalid: boolean;
  readonly ignoredUntil: string | null;
  readonly dueAt: string | null;
  readonly target: Target | null;
  readonly marker: Marker | null;
}

export type Hold =
  | { readonly kind: 'conflict' | 'merge_state' | 'draft' }
  | { readonly kind: 'checks'; readonly red: number; readonly running: number }
  | { readonly kind: 'list'; readonly list: ListName; readonly state: string }
  | {
      readonly kind: 'entries';
      readonly list: ListName;
      readonly red: number;
      readonly due: number;
      readonly never: number;
      readonly invalid: number;
    }
  | { readonly kind: 'gate'; readonly item: string; readonly state: string };

export interface Release {
  readonly number: number;
  readonly title: string;
  readonly head: string;
  readonly base: string;
  readonly holds: readonly Hold[];
}

export interface OwnerBranch {
  readonly name: string;
  readonly ci: CiState;
  /** When the hub read it last, null while it never did: `ci` says nothing then. */
  readonly readAt: string | null;
}

/** What a repository's facts say about their age: `problem` is why they are not current, null when they are. */
export interface ReadFacts {
  readonly repo: string;
  readonly readAt: string | null;
  readonly problem: string | null;
}

export interface OwnerRepo extends ReadFacts {
  readonly private: boolean | null;
  readonly pulls: Readonly<Record<PullState | 'open', number>> | null;
  readonly branches: readonly OwnerBranch[];
  readonly releases: readonly Release[];
  readonly lists: Readonly<Record<ListBranch, Readonly<Record<ListName, ListFile>>>>;
}

export const TOTALS = ['repos', 'pulls', 'ignored', 'tests_red', 'tests_due', 'times_due', 'times_slow'] as const;
export type Total = (typeof TOTALS)[number];
export const MISSING = ['repos', 'pulls', TESTS, TIMES] as const;

export interface OwnerPage {
  readonly org: string;
  readonly owner: string;
  readonly now: string;
  /** Null for a figure no repository has data for. */
  readonly totals: Readonly<Record<Total, number | null>>;
  /** How many repositories each kind of data is absent or not current for. */
  readonly missing: Readonly<Record<(typeof MISSING)[number], number>>;
  readonly ignored: readonly Entry[];
  readonly ignoredByRepo: readonly IgnoredRow[];
  readonly repos: readonly OwnerRepo[];
}

/** What one read of an organization brought: its page, null where it does not know the owner, or why the read failed. */
export type OwnerOutcome = { readonly page: OwnerPage | null } | { readonly code: string };

export interface EntryQuery {
  readonly list?: string | undefined;
  /** The name of the repository without its owner. */
  readonly repo?: string | undefined;
  readonly branch?: string | undefined;
  readonly state?: string | undefined;
  readonly after?: number | undefined;
}

export interface EntryPage {
  readonly branch: ListBranch;
  readonly now: string;
  readonly repos: readonly (ReadFacts & {
    readonly lists: Readonly<Partial<Record<ListName, ListFile>>>;
    /** The tests the code skips; null unless `SKIPPED` was asked for. */
    readonly markers: IgnoredCell | null;
  })[];
  /** Null while the hub holds none of the lists asked for. */
  readonly total: number | null;
  readonly entries: readonly Entry[];
  readonly next: number | null;
}

/** A refused answer: the hub sent something outside the API form. */
export class OwnerError extends Error {
  constructor(readonly code: string) {
    super(code);
    this.name = 'OwnerError';
  }
}

function invalid(): never {
  throw new OwnerError('response_invalid');
}

type Json = Readonly<Record<string, unknown>>;

const record = (value: unknown): Json => (isRecord(value) ? value : invalid());
const list = (value: unknown): readonly unknown[] => (Array.isArray(value) ? value : invalid());
const str = (value: unknown): string => (typeof value === 'string' ? value : invalid());
const count = (value: unknown): number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : invalid();
const orNull = <T>(value: unknown, read: (value: unknown) => T): T | null => (value === null ? null : read(value));

function oneOf<T extends string>(allowed: readonly T[]): (value: unknown) => T {
  return (value) => ((allowed as readonly unknown[]).includes(value) ? (value as T) : invalid());
}

function counts<K extends string>(value: unknown, names: readonly K[]): Record<K, number> {
  const found = record(value);
  return Object.fromEntries(names.map((name) => [name, count(found[name])])) as Record<K, number>;
}

const listName = oneOf(LISTS);
const listBranch = oneOf(LIST_BRANCHES);
const ciState = oneOf<CiState>(['success', 'failure', 'pending', 'none']);
const entryState = oneOf<EntryState>(['red', 'due', 'fresh', 'ignored']);
const fileState = oneOf<FileState>(['none', 'unread', 'current', 'failed', 'waiting', 'refused', 'gone']);

function file(value: unknown): ListFile {
  const found = record(value);
  return {
    state: fileState(found.state),
    reason: orNull(found.reason, str),
    seenAt: orNull(found.seen_at, str),
    writtenAt: orNull(found.written_at, str),
    counts: orNull(found.counts, (item) => counts(item, ['total', ...ENTRY_FILTERS])),
  };
}

const cellState = oneOf<CellState>(['none', 'unread', 'running', 'waiting', 'failed', 'current']);

function cell(value: unknown): IgnoredCell {
  const found = record(value);
  return { state: cellState(found.state), count: orNull(found.count, count), readAt: orNull(found.read_at, str) };
}

function ignoredRow(value: unknown): IgnoredRow {
  const found = record(value);
  return { repo: str(found.repo), measurements: cell(found.measurements), tests: cell(found.tests) };
}

function marker(value: unknown): Marker {
  const found = record(value);
  return { line: count(found.line), kind: oneOf(MARKERS)(found.kind) };
}

function target(value: unknown): Target {
  const found = record(value);
  if (found.kind === 'pull') return { kind: 'pull', repo: str(found.repo), number: count(found.number) };
  return found.kind === 'task' ? { kind: 'task', taskId: orNull(found.task_id, str) } : invalid();
}

function entry(value: unknown): Entry {
  const found = record(value);
  return {
    repo: str(found.repo),
    branch: str(found.branch),
    list: listName(found.list),
    entry: str(found.entry),
    state: entryState(found.state),
    reason: orNull(found.reason, str),
    at: orNull(found.at, str),
    duration: typeof found.duration === 'number' ? found.duration : null,
    result: orNull(found.result, oneOf<'pass' | 'fail'>(['pass', 'fail'])),
    slow: found.slow === true,
    invalid: found.invalid === true,
    ignoredUntil: orNull(found.ignored_until, str),
    dueAt: orNull(found.due_at, str),
    target: orNull(found.target, target),
    marker: orNull(found.marker, marker),
  };
}

function hold(value: unknown): Hold {
  const found = record(value);
  switch (found.kind) {
    case 'conflict':
    case 'merge_state':
    case 'draft':
      return { kind: found.kind };
    case 'checks':
      return { kind: 'checks', ...counts(found, ['red', 'running']) };
    case 'list':
      return { kind: 'list', list: listName(found.list), state: str(found.state) };
    case 'entries':
      return { kind: 'entries', list: listName(found.list), ...counts(found, ['red', 'due', 'never', 'invalid']) };
    case 'gate':
      return { kind: 'gate', item: str(found.item), state: str(found.state) };
    default:
      return invalid();
  }
}

function release(value: unknown): Release {
  const found = record(value);
  return {
    number: count(found.number),
    title: str(found.title),
    head: str(found.head),
    base: str(found.base),
    holds: list(found.holds).map(hold),
  };
}

const facts = (found: Json): ReadFacts => ({
  repo: str(found.repo),
  readAt: orNull(found.read_at, str),
  problem: orNull(found.problem, str),
});

function repo(value: unknown): OwnerRepo {
  const found = record(value);
  const lists = record(found.lists);
  const files = (branch: ListBranch) => {
    const both = record(lists[branch]);
    return { [TESTS]: file(both[TESTS]), [TIMES]: file(both[TIMES]) };
  };
  return {
    ...facts(found),
    private: typeof found.private === 'boolean' ? found.private : null,
    pulls: orNull(found.pulls, (item) => counts(item, ['open', ...PULL_STATES])),
    branches: list(found.branches).map((item) => {
      const branch = record(item);
      return { name: str(branch.name), ci: ciState(branch.ci), readAt: orNull(branch.read_at, str) };
    }),
    releases: list(found.releases).map(release),
    lists: { develop: files('develop'), staging: files('staging') },
  };
}

const path = (org: string, owner: string): string =>
  `/v1/orgs/${encodeURIComponent(org)}/github/${encodeURIComponent(owner)}`;

/** The page of `owner` in one organization, with at most `rows` repositories in the table of the ignored (every one
 *  without it). */
export async function loadOwner(context: TasksContext, org: string, owner: string, rows?: number): Promise<OwnerPage> {
  const query = rows === undefined ? '' : `?limit=${rows}`;
  const body = record(await context.client.request('GET', `${path(org, owner)}${query}`));
  const totals = record(body.totals);
  return {
    org,
    owner: str(body.owner),
    now: str(body.now),
    totals: Object.fromEntries(TOTALS.map((name) => [name, orNull(totals[name], count)])) as OwnerPage['totals'],
    missing: counts(body.missing, MISSING),
    ignored: list(body.ignored).map(entry),
    ignoredByRepo: list(body.ignored_by_repo).map(ignoredRow),
    repos: list(body.repos).map(repo),
  };
}

/** What a read of `owner` in one organization brought (module comment). */
export async function readOwner(
  context: TasksContext,
  org: string,
  owner: string,
  rows?: number,
): Promise<OwnerOutcome> {
  try {
    return { page: await loadOwner(context, org, owner, rows) };
  } catch (error) {
    const code = sendErrorCode(error);
    return code === 'not_found' ? { page: null } : { code };
  }
}

/** The query of `loadEntries`: only the values the route takes, so a hand-made address never fails the read. */
export function entryParams(query: EntryQuery): URLSearchParams {
  const params = new URLSearchParams();
  const put = (name: string, value: string | undefined, allowed: readonly string[]) => {
    if (value !== undefined && allowed.includes(value)) params.set(name, value);
  };
  put('list', query.list, LISTS);
  put('branch', query.branch, LIST_BRANCHES);
  put('state', query.state, [...ENTRY_FILTERS, SKIPPED]);
  if (query.repo !== undefined && /^[A-Za-z0-9._-]{1,100}$/.test(query.repo)) params.set('repo', query.repo);
  if (query.after !== undefined) params.set('after', String(query.after));
  return params;
}

/** One page of the rows behind a figure (module comment). */
export async function loadEntries(
  context: TasksContext,
  org: string,
  owner: string,
  query: EntryQuery,
): Promise<EntryPage> {
  const params = entryParams(query).toString();
  const body = record(
    await context.client.request('GET', `${path(org, owner)}/entries${params === '' ? '' : `?${params}`}`),
  );
  return {
    branch: listBranch(body.branch),
    now: str(body.now),
    repos: list(body.repos).map((value) => {
      const found = record(value);
      const lists = record(found.lists);
      return {
        ...facts(found),
        lists: Object.fromEntries(LISTS.filter((name) => name in lists).map((name) => [name, file(lists[name])])),
        markers: orNull(found.markers, cell),
      };
    }),
    total: orNull(body.total, count),
    entries: list(body.entries).map(entry),
    next: orNull(body.next, count),
  };
}

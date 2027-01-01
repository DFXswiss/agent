// The tree of every condition of the hub's merge of one pull request (contracts/changes/HUB-MERGE-REQUESTS.md, "The tree
// of the merge conditions"; `agent_hub.mergepolicy.tree`): the form of the hub's answer and what the card reads from it.
//
// Nothing is judged here: every entry has the state the hub gave it, also a group. The words of an entry are the texts
// `merge.tree.kind.<kind>`, `merge.tree.asked.<kind>` and `merge.tree.found.<code>`; a test of the hub fails when an
// entry or a finding has none.
import { isRecord } from '../registry';
import { isBranch, isSha } from './model';

export const STATES = ['met', 'open', 'running', 'unknown', 'not_needed'] as const;
export type EntryState = (typeof STATES)[number];
const PULL_STATES = ['open', 'closed', 'merged'] as const;
const LINKS = ['pull', 'files', 'checks', 'run', 'review', 'settings'] as const;

/** The most levels, and the most entries of one level. */
export const LEVELS = 3;
export const WIDTH = 10;

export interface EntryLink {
  readonly kind: (typeof LINKS)[number];
  /** The check run on GitHub (`run`). */
  readonly id: number | null;
  /** The run of the review (`review`). */
  readonly run: number | null;
}

export interface Entry {
  readonly key: string;
  readonly kind: string;
  readonly state: EntryState;
  /** A name of its own (a check), else null. */
  readonly name: string | null;
  readonly found: { readonly code: string; readonly values: Readonly<Record<string, string>> };
  readonly readAt: string | null;
  /** What it says is of facts the hub reads again now, as the hub stored it: it is never met then. Never of a group. */
  readonly refreshing: boolean;
  readonly link: EntryLink | null;
  readonly children: readonly Entry[];
}

export interface ConditionTree {
  /** The head and the base the tree is of: the card shows it for no other ones. */
  readonly headSha: string;
  readonly base: string;
  /** Whether the hub's stored decision judges exactly this head for this base. */
  readonly judged: boolean;
  /** Whether the hub ever read facts of this head for this base. */
  readonly read: boolean;
  /** When the facts shown were read, as the hub stored it; null while it never read any, or for a hub that names none. */
  readonly factsAt: string | null;
  /** Whether the hub reads these facts again, as it stored it with them. */
  readonly outdated: boolean;
  /** Whether the pull request is closed or merged, by the stored state: what is shown is its last state then. */
  readonly ended: boolean;
  /** The points that are met or need nothing, as the hub counted them. */
  readonly done: number;
  readonly points: readonly Entry[];
}

const CODE = /^[a-z][a-z0-9_]{0,63}$/;
const KEY = /^[a-z0-9_-]{1,64}$/;
const isTime = (value: unknown): value is string | null =>
  value === null || (typeof value === 'string' && !Number.isNaN(Date.parse(value)));
const isId = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 1;
const oneOf = <T extends string>(list: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && (list as readonly string[]).includes(value);

function linkOf(value: unknown): EntryLink | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !oneOf(LINKS, value.kind)) return undefined;
  const id = value.id ?? null;
  const run = value.run ?? null;
  if (!(id === null || isId(id)) || !(run === null || run === 1 || run === 2)) return undefined;
  if ((value.kind === 'run' && id === null) || (value.kind === 'review' && run === null)) return undefined;
  return { kind: value.kind, id, run };
}

function valuesOf(value: unknown): Record<string, string> | null {
  if (!isRecord(value)) return null;
  const entries = Object.entries(value);
  if (!entries.every(([, item]) => typeof item === 'string' || Number.isSafeInteger(item))) return null;
  return Object.fromEntries(entries.map(([key, item]) => [key, String(item)]));
}

function entriesOf(value: unknown, level: number): Entry[] | null {
  if (!Array.isArray(value) || value.length > WIDTH || (value.length > 0 && level > LEVELS)) return null;
  const found: Entry[] = [];
  for (const item of value as unknown[]) {
    if (!isRecord(item) || !isRecord(item.found)) return null;
    const { key, kind, state, name, read_at: readAt } = item;
    const refreshing = item.refreshing ?? false; // a hub from before the field names none
    const link = linkOf(item.link);
    const values = valuesOf(item.found.values);
    const children = entriesOf(item.children, level + 1);
    if (
      typeof key !== 'string' ||
      !KEY.test(key) ||
      typeof kind !== 'string' ||
      !CODE.test(kind) ||
      !oneOf(STATES, state) ||
      !(name === null || typeof name === 'string') ||
      typeof item.found.code !== 'string' ||
      !CODE.test(item.found.code) ||
      !isTime(readAt) ||
      typeof refreshing !== 'boolean' ||
      link === undefined ||
      values === null ||
      children === null
    )
      return null;
    found.push({
      key,
      kind,
      state,
      name,
      found: { code: item.found.code, values },
      readAt,
      refreshing,
      link,
      children,
    });
  }
  return found;
}

/** The tree of an answer, null for one out of form or of another pull request. */
export function treeOf(answer: unknown, repo: string, number: number): ConditionTree | null {
  if (!isRecord(answer) || typeof answer.repo !== 'string' || answer.repo.toLowerCase() !== repo.toLowerCase())
    return null;
  const points = entriesOf(answer.points, 1);
  const { done, judged, base, head_sha: headSha } = answer;
  // a hub from before these fields says neither: then the judged head alone tells whether it was read
  const { facts_built_at: factsAt = judged === true ? undefined : null, facts_outdated: outdated = false } = answer;
  if (
    !(factsAt === undefined || isTime(factsAt)) ||
    typeof outdated !== 'boolean' ||
    !oneOf(PULL_STATES, answer.state) ||
    answer.number !== number ||
    !isSha(headSha) ||
    !isBranch(base) ||
    typeof judged !== 'boolean' ||
    points === null ||
    points.length === 0 ||
    !Number.isSafeInteger(done) ||
    (done as number) < 0 ||
    (done as number) > points.length
  )
    return null;
  return {
    headSha,
    base,
    judged,
    read: factsAt !== null,
    factsAt: factsAt ?? null,
    outdated,
    ended: answer.state !== 'open',
    done: done as number,
    points,
  };
}

/** The one condition of the tree that holds a pull request whose reviews, checks and merge state are clean
 *  (`agent_hub.pulls.review_source.held_by`), as the lists of pull requests carry it (`merge_hold`). */
export type MergeHold = Pick<Entry, 'kind' | 'found'>;

/** The `merge_hold` of an answer: null while nothing holds the pull request and for a hub from before the field,
 *  undefined for one out of form. */
export function holdOf(value: unknown): MergeHold | null | undefined {
  if (value === null || value === undefined) return null;
  if (!isRecord(value) || !isRecord(value.found)) return undefined;
  const { kind } = value;
  const { code } = value.found;
  const values = valuesOf(value.found.values);
  if (typeof kind !== 'string' || !CODE.test(kind) || typeof code !== 'string' || !CODE.test(code) || values === null)
    return undefined;
  return { kind, found: { code, values } };
}

/** Whether the entry counts as fulfilled: met, or without a meaning for this pull request. */
export const isDone = (entry: Pick<Entry, 'state'>): boolean => entry.state === 'met' || entry.state === 'not_needed';

/** The place of an entry in the address: its keys from the first level on. */
export const pathOf = (above: string, entry: Entry): string => (above === '' ? entry.key : `${above}.${entry.key}`);

/** A place with every place above it (`a.b.c`: `a`, `a.b`, `a.b.c`); nothing for an empty one. */
export function withParents(path: string): readonly string[] {
  const keys = path.split('.').filter((key) => key !== '');
  return keys.map((_, index) => keys.slice(0, index + 1).join('.'));
}

/** The state of every entry by its place. */
export function statesOf(tree: ConditionTree): ReadonlyMap<string, EntryState> {
  const states = new Map<string, EntryState>();
  const walk = (entries: readonly Entry[], above: string) => {
    for (const entry of entries) {
      const path = pathOf(above, entry);
      states.set(path, entry.state);
      walk(entry.children, path);
    }
  };
  walk(tree.points, '');
  return states;
}

/** The places whose state differs between two answers; a place only one of them has is no change. */
export function changedPlaces(
  before: ReadonlyMap<string, EntryState>,
  after: ReadonlyMap<string, EntryState>,
): ReadonlySet<string> {
  return new Set([...after].filter(([path, state]) => (before.get(path) ?? state) !== state).map(([path]) => path));
}

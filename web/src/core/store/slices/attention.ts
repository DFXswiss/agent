// Slice `attention` (06-web.md section 4.0, 03-api.md sections 4.6 and 4.6.0, ADR-076): the attention records of the
// situation view as the hub derives them (one per task: category, reason, the object the next action refers to, since
// when, the occasion counter and the subagent counters), the four groups of an org as windowed lists paged by the hub
// (`GET /v1/orgs/{org}/attention?category=…`), and the counters (`GET /v1/orgs/{org}/attention/summary`, and over
// every org of the user `GET /v1/me/attention/summary`, summed by the hub: HOME-TOTALS).
//
// - Order of a group: `needs_decision` longest waiting first (`since` ascending, then `task_id` ascending), the other
//   groups newest first (`since` descending, then `task_id` descending) – the hub's order and tie-breaker.
// - A record that changes (a page, a live `attention` frame) leaves every group of another category and enters the
//   loaded group of its category when it sorts before that group's last loaded record (or the group has no further
//   page); otherwise the next page brings it, so paging never shows a record twice or in the wrong place.
// - A record older than the stored one (by `updated_at`, then `seq`) is ignored: an answer overtaken by a frame.
// - Live frames are applied in batches: at most one store update per `FRAME_MS` (HOT-05); each batch counts
//   `changes`, which the counters follow (refetched at most once per second, `core/attention/load.ts`).
// - A group may be narrowed by a `GroupFilter` (the lists behind the counters: "Waiting for me" is the decisions of the
//   user's own tasks, "Finished today" the tasks closed since local midnight, list `closed`). A narrowed group is a group of its
//   own; a changed record enters it only when it matches the filter (its owner known from a page and the same, its
//   `since` not before the bound) and leaves it otherwise.
//
// - The start page's overview of the open tasks (`OVERVIEWS`, contracts/changes/HOME-COUNTS.md): the counters carry
//   its three numbers, and the list `no_agent` (`GET …/attention?overview=no_agent`) is a group like a category's,
//   ordered newest first; a record belongs to it by `overviewOf` (frames move it in and out like between categories).
//   The start page's tiles are the situations (HOT-53, `SITUATIONS`): the list `situation:<name>` is a group as well,
//   a record belongs to it by `situationOf`.
//
// The slice also exports `frames` (the live-channel frames it applies, `core/net/frames.ts`).
import { parseTime } from '../../encoding/time';
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

/** The categories in the order of the view (`contracts/enums/attention.json`). */
export const CATEGORIES = ['needs_decision', 'blocked', 'working', 'done'] as const;
export type Category = (typeof CATEGORIES)[number];

/**
 * The overview of the open tasks on the start page (contracts/changes/HOME-COUNTS.md; the hub counts them,
 * `agent_hub.attention.derive.OVERVIEW`): "Running" are the records of `working`, "Needs a decision" those of
 * `needs_decision`, "No agent" those of `blocked` and `done` except `done/closed` (a closed task is not open).
 */
export const OVERVIEWS = ['working', 'waiting', 'no_agent'] as const;
export type Overview = (typeof OVERVIEWS)[number];
export const OVERVIEW_CATEGORIES: Readonly<Record<Overview, readonly Category[]>> = {
  working: ['working'],
  waiting: ['needs_decision'],
  no_agent: ['blocked', 'done'],
};

/** The overview a record counts in; null for a closed task (and a category this release does not know). */
export function overviewOf(row: Pick<AttentionRow, 'category' | 'reason'>): Overview | null {
  if (row.category === 'done' && row.reason === 'closed') return null;
  return OVERVIEWS.find((name) => OVERVIEW_CATEGORIES[name].includes(row.category as Category)) ?? null;
}

/**
 * The situation of an open task (HOT-53; the hub counts them, `agent_hub.attention.derive.SITUATIONS`): what really is
 * the matter, one per record – a question or approval waits for its person (`answer`), a task assigned to a person who
 * has not begun (`person`), a pull request waits for the merge (`merge`), another decision of a person (`decision`),
 * stuck (`stuck`, every other `blocked` record), it waits for model quota (`paused`, `blocked/quota_wait`), the
 * agent's result is ready and nobody booked it done (`result`,
 * `done/idle`), nobody started an agent on it (`todo`, `done/unstarted`), an agent works (`working`). In the order of the start page's tiles.
 */
export const SITUATIONS = [
  'answer',
  'person',
  'merge',
  'decision',
  'stuck',
  'paused',
  'result',
  'todo',
  'working',
] as const;
export type Situation = (typeof SITUATIONS)[number];
/** The reasons of a situation inside its category; null: every other reason of the category. */
const SITUATION_RULES: Readonly<Record<Situation, readonly [Category, readonly string[] | null]>> = {
  answer: ['needs_decision', ['question', 'approval']],
  person: ['needs_decision', ['assigned']],
  merge: ['needs_decision', ['merge']],
  decision: ['needs_decision', null],
  stuck: ['blocked', null],
  paused: ['blocked', ['quota_wait']],
  result: ['done', null],
  todo: ['done', ['unstarted']],
  working: ['working', null],
};

/** The situation a record counts in; null for a closed task and a category this release does not know. */
export function situationOf(row: Pick<AttentionRow, 'category' | 'reason'>): Situation | null {
  if (row.category === 'done' && row.reason === 'closed') return null;
  let fallback: Situation | null = null;
  for (const name of SITUATIONS) {
    const [category, reasons] = SITUATION_RULES[name];
    if (category !== row.category) continue;
    if (reasons === null) fallback = name;
    else if (reasons.includes(row.reason)) return name;
  }
  return fallback;
}

/** The category a situation lies in (its list order). */
export const situationCategory = (situation: Situation): Category => SITUATION_RULES[situation][0];

/**
 * A list of the view: one category, `no_agent` (the open tasks of the overview "No agent"; "In progress" and
 * "Waiting for a person" are the lists of `working` and `needs_decision`, which hold exactly their tasks), one
 * situation (HOT-53, `?situation=`), or `closed` (the closed tasks; "Finished today" with a bound).
 */
export type ListKind = Category | 'no_agent' | `situation:${Situation}` | 'closed';

/** The list of a situation. */
export const situationKind = (situation: Situation): ListKind => `situation:${situation}`;

/** The situation of a list, null for another list. */
export function kindSituation(kind: ListKind): Situation | null {
  return kind.startsWith('situation:') ? (kind.slice('situation:'.length) as Situation) : null;
}

/** The category whose order a list has. */
export function kindCategory(kind: ListKind): Category | 'no_agent' {
  const situation = kindSituation(kind);
  if (situation !== null) return situationCategory(situation);
  return kind === 'closed' ? 'done' : (kind as Category | 'no_agent');
}

/** The list that shows the tasks of an overview number. */
export const OVERVIEW_LIST: Readonly<Record<Overview, ListKind>> = {
  working: 'working',
  waiting: 'needs_decision',
  no_agent: 'no_agent',
};

/** Whether a record belongs to the list `kind`. */
export function inList(kind: ListKind, row: Pick<AttentionRow, 'category' | 'reason'>): boolean {
  if (kind === 'no_agent') return overviewOf(row) === 'no_agent';
  if (kind === 'closed') return row.category === 'done' && row.reason === 'closed';
  const situation = kindSituation(kind);
  return situation === null ? row.category === kind : situationOf(row) === situation;
}

/** `attention_row` of the contracts (03-api.md section 4.6.0). */
export interface AttentionRow {
  readonly task_id: string;
  readonly category: string;
  readonly reason: string;
  /** `user`: the person a task captured for another person waits for (`assigned`, ADR-351). */
  readonly ref_kind: 'operation' | 'session' | 'user' | null;
  readonly ref_id: string | null;
  readonly since: string;
  readonly seq: number;
  readonly subagents_total: number;
  readonly subagents_active: number;
  readonly updated_at: string;
  /** When a `quota_wait` / `quota_choice` / `github_wait` record continues by itself (ADR-081 section 5, HOT-52);
   *  absent otherwise. */
  readonly wait_until?: string | null;
}

/** The counters of `GET /v1/orgs/{org}/attention/summary`. */
export interface AttentionSummary {
  readonly needs_decision: number;
  readonly needs_decision_mine: number;
  readonly blocked: number;
  readonly working: number;
  readonly done_since: number;
  /** The overview of the open tasks: every task that is not closed counts in exactly one of the three. */
  readonly open_working: number;
  readonly open_waiting: number;
  readonly open_no_agent: number;
  /** The closed part of `done_since`: "Finished today", by whoever booked it (HOT-53). */
  readonly closed_since: number;
  /** The situations of the open tasks (HOT-53): every task that is not closed counts in exactly one of them
   * (`open_working` is the situation `working`). */
  readonly open_answer: number;
  readonly open_person: number;
  readonly open_merge: number;
  readonly open_decision: number;
  readonly open_stuck: number;
  readonly open_paused: number;
  readonly open_result: number;
  readonly open_todo: number;
  /** Every open task, the sum of the situations – computed by the hub (HOME-TOTALS, rule E-58). */
  readonly open_total: number;
}

/** One org of `GET /v1/me/attention/summary`. */
export interface AcrossEntry {
  readonly org_id: string;
  readonly summary: AttentionSummary;
}

/** The counters of every org of the user and their sums, `GET /v1/me/attention/summary` (HOME-TOTALS): the hub adds
 *  them up, the client shows them. */
export interface AttentionAcross {
  readonly total: AttentionSummary;
  /** Newest org first, as `GET /v1/me`. */
  readonly orgs: readonly AcrossEntry[];
}

export type GroupStatus = 'idle' | 'loading' | 'ready' | 'error';

/**
 * A narrower list of a category (module comment): only the tasks of `owner`, only the records that entered the
 * category at or after `after` (null: no such bound).
 */
export interface GroupFilter {
  readonly owner: string | null;
  readonly after: string | null;
}

/** Every record of the category. */
export const NO_FILTER: GroupFilter = { owner: null, after: null };

/** One group of an org: task IDs in the group's order and the cursor of the next page. */
export interface AttentionGroup {
  readonly org: string;
  readonly category: ListKind;
  readonly filter: GroupFilter;
  readonly ids: readonly string[];
  readonly nextBefore: string | null;
  readonly status: GroupStatus;
  readonly code: string | null;
}

export interface AttentionState {
  /** Task ID → its newest record. */
  readonly rows: Readonly<Record<string, AttentionRow>>;
  /** Task ID → the org it belongs to (from the page that brought it, else the active org of its frame). */
  readonly orgs: Readonly<Record<string, string>>;
  /** Task ID → its owner (from the pages that brought it; a narrowed group needs it). */
  readonly owners: Readonly<Record<string, string>>;
  /** `groupKey(org, category, filter)` → the group. */
  readonly groups: Readonly<Record<string, AttentionGroup>>;
  /** Org → its counters (null until the first answer). */
  readonly summaries: Readonly<Record<string, AttentionSummary>>;
  /** The counters over every org of the user (null until the first answer). */
  readonly across: AttentionAcross | null;
  /** Counts the applied batches of live frames (the counters follow it). */
  readonly changes: number;
}

declare module '../store' {
  interface StoreState {
    attention: AttentionState;
  }
}

export const slice: Slice<'attention'> = {
  name: 'attention',
  initial: () => ({ rows: {}, orgs: {}, owners: {}, groups: {}, summaries: {}, across: null, changes: 0 }),
};

// --- validation (malformed rows are ignored, never half-applied) ---

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isTime = (value: unknown): value is string => {
  if (typeof value !== 'string') return false;
  try {
    parseTime(value);
    return true;
  } catch {
    return false;
  }
};

export const isCategory = (value: unknown): value is Category => CATEGORIES.includes(value as Category);

export function isAttentionRow(value: unknown): value is AttentionRow {
  return (
    isRecord(value) &&
    isText(value.task_id) &&
    isCategory(value.category) &&
    isText(value.reason) &&
    (value.ref_kind === null ||
      value.ref_kind === 'operation' ||
      value.ref_kind === 'session' ||
      value.ref_kind === 'user') &&
    (value.ref_id === null || isText(value.ref_id)) &&
    isTime(value.since) &&
    isCount(value.seq) &&
    isCount(value.subagents_total) &&
    isCount(value.subagents_active) &&
    isTime(value.updated_at) &&
    (value.wait_until === undefined || value.wait_until === null || isTime(value.wait_until))
  );
}

const SUMMARY_FIELDS = [
  'needs_decision',
  'needs_decision_mine',
  'blocked',
  'working',
  'done_since',
  'open_working',
  'open_waiting',
  'open_no_agent',
  'closed_since',
  'open_answer',
  'open_person',
  'open_merge',
  'open_decision',
  'open_stuck',
  'open_paused',
  'open_result',
  'open_todo',
  'open_total',
] as const;

export function isSummary(value: unknown): value is AttentionSummary {
  return isRecord(value) && SUMMARY_FIELDS.every((field) => isCount(value[field]));
}

const isAcrossEntry = (value: unknown): value is AcrossEntry =>
  isRecord(value) && isText(value.org_id) && isSummary(value.summary);

export function isAcross(value: unknown): value is AttentionAcross {
  return isRecord(value) && isSummary(value.total) && Array.isArray(value.orgs) && value.orgs.every(isAcrossEntry);
}

// --- order ---

export const groupKey = (org: string, category: ListKind, filter: GroupFilter = NO_FILTER): string =>
  [org, category, filter.owner ?? '', filter.after ?? ''].join(' ');

/** The reason of a task captured for another person: it waits for that person, its `ref_id` (ADR-351). */
export const ASSIGNED = 'assigned';

/** Whether `row` waits for `user` (the hub's `mine`): of a task `user` owns, except one captured for another person,
 *  or of a task captured for `user` by another person (ADR-351). */
export function waitsFor(row: AttentionRow, user: string, owners: AttentionState['owners']): boolean {
  if (row.reason === ASSIGNED) return row.ref_id === user;
  return owners[row.task_id] === user;
}

/** Whether `row` belongs into `group` (its list, and its filter with the known `owners`). */
export function matches(group: AttentionGroup, row: AttentionRow, owners: AttentionState['owners']): boolean {
  if (!inList(group.category, row)) return false;
  const { owner, after } = group.filter;
  if (owner !== null && !waitsFor(row, owner, owners)) return false;
  return after === null || parseTime(row.since) >= parseTime(after);
}

/** Whether record `a` comes before record `b` in the group of `category` (module comment). */
export function before(category: ListKind, a: AttentionRow, b: AttentionRow): boolean {
  const delta = parseTime(a.since) - parseTime(b.since);
  const ascending = delta < 0 || (delta === 0 && a.task_id < b.task_id);
  return kindCategory(category) === 'needs_decision' ? ascending : !ascending;
}

function sorted(category: ListKind, rows: AttentionState['rows'], ids: Iterable<string>): string[] {
  return [...new Set(ids)].sort((a, b) => (before(category, rows[a]!, rows[b]!) ? -1 : 1));
}

/** A record older than the stored one (by `updated_at`, then `seq`). */
export function staleRow(known: AttentionRow | undefined, row: AttentionRow): boolean {
  if (known === undefined) return false;
  const delta = parseTime(row.updated_at) - parseTime(known.updated_at);
  return delta < 0 || (delta === 0 && row.seq < known.seq);
}

const emptyGroup = (org: string, category: ListKind, filter: GroupFilter): AttentionGroup => ({
  org,
  category,
  filter,
  ids: [],
  nextBefore: null,
  status: 'idle',
  code: null,
});

const idleGroups = new Map<string, AttentionGroup>();

/** The group of `org`/`category`/`filter` (an idle empty one when not loaded yet, the same object every time). */
export function attentionGroup(
  state: AttentionState,
  org: string,
  category: ListKind,
  filter: GroupFilter = NO_FILTER,
): AttentionGroup {
  const key = groupKey(org, category, filter);
  const found = state.groups[key];
  if (found !== undefined) return found;
  const idle = idleGroups.get(key) ?? emptyGroup(org, category, filter);
  idleGroups.set(key, idle);
  return idle;
}

/** Places changed records into the loaded groups of their org (module comment). */
function place(state: AttentionState, changed: readonly AttentionRow[]): AttentionState['groups'] {
  let groups = state.groups;
  for (const row of changed) {
    const org = state.orgs[row.task_id]!;
    for (const [key, group] of Object.entries(groups)) {
      if (group.org !== org) continue;
      const present = group.ids.includes(row.task_id);
      const own = matches(group, row, state.owners);
      if (!own) {
        if (present) groups = { ...groups, [key]: { ...group, ids: group.ids.filter((id) => id !== row.task_id) } };
        continue;
      }
      const lastId = group.ids.at(-1);
      const reachable =
        group.nextBefore === null || (lastId !== undefined && before(group.category, row, state.rows[lastId]!));
      if (present || reachable) {
        const ids = sorted(group.category, state.rows, [...group.ids, row.task_id]);
        groups = { ...groups, [key]: { ...group, ids } };
      }
    }
  }
  return groups;
}

/**
 * Applies records of `org` (null for live frames: each record's known org, else `fallbackOrg`, the org of the live
 * channel); older ones are ignored, and so are frames when no org is known.
 */
function applyRows(
  state: AttentionState,
  rows: readonly AttentionRow[],
  org: string | null,
  fallbackOrg: string | null,
) {
  const fresh: AttentionRow[] = [];
  let records = state.rows;
  let orgs = state.orgs;
  for (const row of rows) {
    if (staleRow(records[row.task_id], row)) continue;
    const owner = org ?? orgs[row.task_id] ?? fallbackOrg;
    if (owner === null) continue;
    records = { ...records, [row.task_id]: row };
    if (orgs[row.task_id] !== owner) orgs = { ...orgs, [row.task_id]: owner };
    fresh.push(row);
  }
  if (fresh.length === 0) return state;
  const next = { ...state, rows: records, orgs };
  return { ...next, groups: place(next, fresh) };
}

/**
 * The record of one task of `org` from the task's own read (`GET /v1/tasks/{task}`, the task page): stored like a
 * page's record – an older one is ignored – and placed into the loaded groups it belongs to.
 */
export function putAttention(store: Store, org: string, row: AttentionRow): void {
  store.update('attention', (state) => applyRows(state, [row], org, null));
}

/** A group starts loading. */
export function groupLoading(store: Store, org: string, category: ListKind, filter: GroupFilter = NO_FILTER): void {
  store.update('attention', (state) => {
    const key = groupKey(org, category, filter);
    const group = state.groups[key] ?? emptyGroup(org, category, filter);
    return { ...state, groups: { ...state.groups, [key]: { ...group, status: 'loading', code: null } } };
  });
}

/**
 * A loaded page of a group: its records are stored and the group continues with them (`first`: the group starts over
 * with this page; `refresh`: the first page again after a reconnect – records of further pages already loaded that
 * sort after the page stay with their paging position, KOR-11). `owners` names the owners of the page's tasks.
 */
export function groupPage(
  store: Store,
  page: {
    org: string;
    category: ListKind;
    filter?: GroupFilter;
    rows: readonly AttentionRow[];
    owners?: Readonly<Record<string, string>>;
    nextBefore: string | null;
    first: boolean;
    refresh?: boolean;
  },
): void {
  store.update('attention', (state) => {
    const filter = page.filter ?? NO_FILTER;
    const key = groupKey(page.org, page.category, filter);
    const own = page.rows.filter((row) => inList(page.category, row));
    // the owners first: the page's records then also find the narrowed groups they belong to
    const known = { ...state, owners: { ...state.owners, ...page.owners } };
    // the page's records are stored and leave the other groups of the org they were in
    const applied = applyRows(known, own, page.org, null);
    const rows = applied.rows;
    const group = state.groups[key] ?? emptyGroup(page.org, page.category, filter);
    // a record a newer frame moved to another category (or out of the filter) meanwhile stays out
    const ids = own.map((row) => row.task_id).filter((id) => matches(group, rows[id]!, applied.owners));
    const last = own.at(-1);
    let older: string[] = [];
    if (page.refresh && page.nextBefore !== null && last !== undefined) {
      const bound = rows[last.task_id]!;
      older = group.ids.filter((id) => !ids.includes(id) && before(page.category, bound, rows[id]!));
    }
    const kept = page.first ? [...ids, ...older] : [...group.ids, ...ids];
    const merged = sorted(page.category, rows, kept);
    const nextBefore = older.length > 0 ? group.nextBefore : page.nextBefore;
    const updated: AttentionGroup = { ...group, ids: merged, nextBefore, status: 'ready', code: null };
    return { ...applied, groups: { ...applied.groups, [key]: updated } };
  });
}

export function groupFailed(
  store: Store,
  org: string,
  category: ListKind,
  code: string,
  filter: GroupFilter = NO_FILTER,
): void {
  store.update('attention', (state) => {
    const key = groupKey(org, category, filter);
    const group = state.groups[key] ?? emptyGroup(org, category, filter);
    return { ...state, groups: { ...state.groups, [key]: { ...group, status: 'error', code } } };
  });
}

export function putSummary(store: Store, org: string, summary: AttentionSummary): void {
  store.update('attention', (state) => ({ ...state, summaries: { ...state.summaries, [org]: summary } }));
}

/** The counters over every org; each org's own counters as well. */
export function putAcross(store: Store, across: AttentionAcross): void {
  store.update('attention', (state) => ({
    ...state,
    across,
    summaries: { ...state.summaries, ...Object.fromEntries(across.orgs.map((entry) => [entry.org_id, entry.summary])) },
  }));
}

// --- live frames, batched ---

/** At most one store update per frame (16 ms, HOT-05). */
export const FRAME_MS = 16;

interface Pending {
  readonly generation: number;
  readonly rows: AttentionRow[];
}

const pending = new WeakMap<Store, Pending>();

/** Writes the buffered frames of `store` now (the frame timer calls it; tests may too). */
export function flushAttention(store: Store): void {
  const buffered = pending.get(store);
  if (buffered === undefined) return;
  pending.delete(store);
  // frames buffered before a sign-out never reach the next user's store
  if (buffered.generation !== store.generation) return;
  const active = store.getState().session.activeOrg;
  store.update('attention', (state) => {
    const next = applyRows(state, buffered.rows, null, active);
    return { ...next, changes: state.changes + 1 };
  });
}

/** Buffers a frame's record; the first one of a batch starts the frame timer. */
export function queueAttention(store: Store, row: AttentionRow): void {
  const known = pending.get(store);
  if (known !== undefined && known.generation === store.generation) {
    known.rows.push(row);
    return;
  }
  pending.set(store, { generation: store.generation, rows: [row] });
  setTimeout(() => flushAttention(store), FRAME_MS);
}

/** The frames this slice applies (`core/net/frames.ts`): `attention` (an `attention_row`). */
export const frames: Readonly<Record<string, (store: Store, data: unknown, now: number) => void>> = {
  attention: (store, data) => {
    if (isAttentionRow(data)) queueAttention(store, data);
  },
};

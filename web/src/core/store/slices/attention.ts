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
//   own; a changed record enters it only when it matches the filter (the person the hub says it waits for, `waits_for`,
//   is the filter's; its `since` not before the bound) and leaves it otherwise.
//
// - The start page's overview of the open tasks (`OVERVIEWS`, contracts/changes/HOME-COUNTS.md): the counters carry
//   its three numbers, and the list `no_agent` (`GET …/attention?overview=no_agent`) is a group like a category's,
//   ordered newest first; a record belongs to it by the `overview` the hub names on it (frames move it in and out like
//   between categories). The start page's tiles are the situations (HOT-53, `SITUATIONS`): the list
//   `situation:<name>` is a group as well, a record belongs to it by its `situation`. The client derives neither, nor
//   the state word, the next step or the person a record waits for (contracts/changes/ATTENTION-STATE.md).
//
// The slice also exports `frames` (the live-channel frames it applies, `core/net/frames.ts`).
import { parseTime } from '../../encoding/time';
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';
import { frameOrg } from './session';

/** The categories in the order of the view (`contracts/enums/attention.json`). */
export const CATEGORIES = ['needs_decision', 'blocked', 'working', 'pending', 'unknown', 'done'] as const;
export type Category = (typeof CATEGORIES)[number];

/**
 * The overview of the open tasks on the start page (contracts/changes/HOME-COUNTS.md): "Running", "Goes on by itself",
 * "Not known" (ADR-4759), "Needs a decision" and "No agent". The hub names the overview of every record (`overview`,
 * null for a closed task) and counts them.
 */
export const OVERVIEWS = ['working', 'pending', 'unknown', 'waiting', 'no_agent'] as const;
export type Overview = (typeof OVERVIEWS)[number];

/**
 * The situations of the open tasks (HOT-53), in the order of the start page's tiles. The hub names the situation of
 * every record (`situation`, null for a closed task) and counts them.
 */
export const SITUATIONS = [
  'answer',
  'person',
  'merge',
  'decision',
  'stuck',
  'paused',
  // an own pull request lacks something other than a person's merge; the reason names it
  'pull',
  'result',
  'todo',
  // its device does not answer, so the hub cannot see whether it works (ADR-4759)
  'unknown',
  // nothing of it works now and it goes on by itself (ADR-4759)
  'pending',
  'working',
] as const;
export type Situation = (typeof SITUATIONS)[number];

/**
 * The seven task states of the design DFX Work (contracts/changes/DFX-WORK-STATES.md and TASK-WAITS.md), in its order:
 * "Waiting for merge", "Waiting", "Running", "Goes on by itself", "Not known", "No agent" and "Finished". The hub names
 * the state of every record (`work_state`) and counts them (`by_work_state` of the task counters); the client derives
 * none of them.
 */
export const WORK_STATES = ['merge', 'waiting', 'working', 'pending', 'unknown', 'noagent', 'done'] as const;
export type WorkState = (typeof WORK_STATES)[number];

/**
 * The reasons of the situation `pull`: what the own pull request furthest from its merge lacks when it does not wait for
 * a person's merge (`agent_hub.attention.derive.PULL_LACKS`), in the hub's order.
 */
export const PULL_LACKS: readonly string[] = [
  'pull_late_silent',
  'pull_late_change_unread',
  'pull_late_merge_unknown',
  'pull_late_carry_pending',
  'pull_late_light_missing',
  'pull_late_review2_unread',
  'pull_many_rounds',
  'pull_job_again',
  'pull_draft',
  'pull_conflict',
  'pull_checks_red',
  'pull_review_defects',
  'pull_review_missing',
  'pull_checks_missing',
  'pull_checks_running',
  'pull_person',
  'pull_held',
  'pull_undecided',
  'pull_unread',
  'pull_hub_merge',
];

/** The situations whose list is ordered like `needs_decision` (longest waiting first; the hub's list order). */
const WAITING_SITUATIONS: ReadonlySet<Situation> = new Set(['answer', 'person', 'merge', 'decision']);

/** The category whose list order a situation's list has. */
export const situationCategory = (situation: Situation): Category | 'no_agent' =>
  WAITING_SITUATIONS.has(situation) ? 'needs_decision' : 'no_agent';

/**
 * The one state word of a task (06-web.md section 4.0, "One state per card"), derived by the hub
 * (`agent_hub.attention.derive.AGENT_STATES`); the words are the client's (`attention.state.*`).
 */
export const AGENT_STATES = [
  'working',
  // a wait that ends by itself and a device that does not answer (ADR-4759)
  'waits',
  'unknown',
  'result',
  'question',
  'merge',
  'pull',
  'assigned',
  'starting',
  'failed',
  'paused',
  'closed',
  'none',
] as const;
export type AgentState = (typeof AGENT_STATES)[number];

/** The words of the "since" line of a state (`attention.since.*`): `done` and `none` name a time, the others a
 *  duration. */
export const SINCE_KINDS = [
  'working',
  'waits',
  'unknown',
  'done',
  'needs_decision',
  'pull',
  'starting',
  'blocked',
  'paused',
  'none',
] as const;
export type SinceKind = (typeof SINCE_KINDS)[number];

/** The next step a person may take on a record (ADR-076 section 8; `agent_hub.attention.derive.next_action`). */
export const NEXT_ACTIONS = [
  'answer',
  'approve',
  'connect',
  'assign',
  'model',
  'continue',
  'consent',
  'automatic',
  'retry',
  // raise the urgency of a task held by its urgency (ADR-1148 section 7)
  'urgency',
] as const;
export type NextAction = (typeof NEXT_ACTIONS)[number];

/** What the hub does next with an open task (ADR-4783; `agent_hub.attention.derive.HUB_NEXT`). */
export const HUB_NEXT = ['works', 'continues', 'person', 'merges', 'watches_pull', 'nothing', 'unknown'] as const;
export type HubNext = (typeof HUB_NEXT)[number];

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
  pending: 'pending',
  unknown: 'unknown',
  waiting: 'needs_decision',
  no_agent: 'no_agent',
};

/** Whether a record belongs to the list `kind` (by the overview and the situation the hub names on it). */
export function inList(
  kind: ListKind,
  row: Pick<AttentionRow, 'category' | 'reason' | 'overview' | 'situation'>,
): boolean {
  if (kind === 'no_agent') return row.overview === 'no_agent';
  if (kind === 'closed') return row.category === 'done' && row.reason === 'closed';
  const situation = kindSituation(kind);
  return situation === null ? row.category === kind : row.situation === situation;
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
  /** When a `quota_wait` / `quota_choice` / `model_retry` record continues by itself, or a `github_wait` record is
   *  checked again (ADR-081 section 5, HOT-52, FIX-02 amendment 2026-12-11, ADR-1051 addendum of 2026-12-21);
   *  absent otherwise. */
  readonly wait_until?: string | null;
  /** On the record of a failed task, beside the reason of its failure: the hub used up its wakes for an open pull
   *  request of the task (ADR-1517 section 10); absent otherwise. */
  readonly pulls_unfinished?: true;
  /** What the hub derives of the record for every client (contracts/changes/ATTENTION-STATE.md): the one state word,
   *  the words of its "since" line, the overview and the situation of an open task (null for a closed one), the next
   *  step (null: none; the entry's title links to the task) and the person the record waits for (the filter "mine"). */
  readonly agent_state: AgentState;
  readonly since_kind: SinceKind;
  readonly overview: Overview | null;
  readonly situation: Situation | null;
  /** The task state of the design DFX Work (null: a category the hub does not know); absent from an older hub. */
  readonly work_state?: WorkState | null;
  readonly next_action: NextAction | null;
  /** What the hub does next, stored with the record (ADR-4783); null for a closed task, absent from an older hub. */
  readonly hub_next?: HubNext | null;
  /** Since when nothing of the task has worked, stored with the record (ADR-4783); null while something works, absent
   *  from an older hub. */
  readonly stands_since?: string | null;
  readonly waits_for: string | null;
}

/** The counters of `GET /v1/orgs/{org}/attention/summary`. */
export interface AttentionSummary {
  readonly needs_decision: number;
  readonly needs_decision_mine: number;
  readonly blocked: number;
  readonly working: number;
  readonly done_since: number;
  /** The overview of the open tasks: every task that is not closed counts in exactly one of the five. */
  readonly open_working: number;
  /** The tasks that wait and go on by themselves, and those whose device does not answer (ADR-4759); absent from an
   *  older hub, which names no such task. */
  readonly open_pending?: number;
  readonly open_unknown?: number;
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
  readonly open_pull: number;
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
  /** How many of the user's subscriptions ask their owner to act, counted by the hub (owner rule 2026-12-10); absent
   *  from an older hub. */
  readonly subscription_requests?: number;
  /** The part of `subscription_requests` that belongs to the organizations the user is an admin of (ADR-1892), as the
   *  hub counts it (SUB-OVERVIEW-COUNTS); absent from an older hub: then it is not known, and nothing derives it. */
  readonly org_subscription_requests?: number;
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
  /** The number of the read the group started over with last (`core/lists/reads.ts`), 0 before the first one. */
  readonly read: number;
  /** That read has not answered or failed: the records held are those of an earlier one. */
  readonly stale: boolean;
  readonly status: GroupStatus;
  readonly code: string | null;
}

export interface AttentionState {
  /** Task ID → its newest record. */
  readonly rows: Readonly<Record<string, AttentionRow>>;
  /** Task ID → the org it belongs to (from the page that brought it, else the active org of its frame). */
  readonly orgs: Readonly<Record<string, string>>;
  /** `groupKey(org, category, filter)` → the group. */
  readonly groups: Readonly<Record<string, AttentionGroup>>;
  /** Org → its counters (null until the first answer). */
  readonly summaries: Readonly<Record<string, AttentionSummary>>;
  /** The counters over every org of the user (null until the first answer). */
  readonly across: AttentionAcross | null;
  /** The newest read of `across` failed, so it holds the counters of an earlier one (false again with the next answer). */
  readonly acrossFailed: boolean;
  /** Why that read failed (its error code), null while the newest one answered. */
  readonly acrossCode: string | null;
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
  initial: () => ({
    rows: {},
    orgs: {},
    groups: {},
    summaries: {},
    across: null,
    acrossFailed: false,
    acrossCode: null,
    changes: 0,
  }),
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
    (value.wait_until === undefined || value.wait_until === null || isTime(value.wait_until)) &&
    (value.pulls_unfinished === undefined || value.pulls_unfinished === true) &&
    oneOf(AGENT_STATES, value.agent_state) &&
    oneOf(SINCE_KINDS, value.since_kind) &&
    (value.overview === null || oneOf(OVERVIEWS, value.overview)) &&
    (value.situation === null || oneOf(SITUATIONS, value.situation)) &&
    (value.work_state === undefined || value.work_state === null || oneOf(WORK_STATES, value.work_state)) &&
    (value.next_action === null || oneOf(NEXT_ACTIONS, value.next_action)) &&
    (value.hub_next === undefined || value.hub_next === null || oneOf(HUB_NEXT, value.hub_next)) &&
    (value.stands_since === undefined || value.stands_since === null || isTime(value.stands_since)) &&
    (value.waits_for === null || isText(value.waits_for))
  );
}

const oneOf = (values: readonly string[], value: unknown): boolean => values.includes(value as string);

/** `value`, or `unknown` for a word of a newer hub this client does not have. */
const knownWord = (values: readonly string[], value: unknown): unknown =>
  isText(value) && !oneOf(values, value) ? 'unknown' : value;

/**
 * The record a hub sent, null for a malformed one. A word of a newer hub than this client is no malformed record
 * (ADR-4759 section 7): its state reads "Not known" (`unknown`), and a next step or a reference this client does not
 * have is none, so one such record never makes a list unreadable, and none is shown as work or as finished.
 */
export function attentionRow(value: unknown): AttentionRow | null {
  if (isAttentionRow(value)) return value;
  if (!isRecord(value)) return null;
  const strange = isText(value.ref_kind) && !oneOf(['operation', 'session', 'user'], value.ref_kind);
  const row: unknown = {
    ...value,
    category: knownWord(CATEGORIES, value.category),
    agent_state: knownWord(AGENT_STATES, value.agent_state),
    since_kind: knownWord(SINCE_KINDS, value.since_kind),
    overview: knownWord(OVERVIEWS, value.overview),
    situation: knownWord(SITUATIONS, value.situation),
    work_state: knownWord(WORK_STATES, value.work_state),
    next_action: isText(value.next_action) && !oneOf(NEXT_ACTIONS, value.next_action) ? null : value.next_action,
    ...(isText(value.hub_next) && !oneOf(HUB_NEXT, value.hub_next) && { hub_next: null }),
    ...(strange && { ref_kind: null, ref_id: null }),
  };
  return isAttentionRow(row) ? row : null;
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
  'open_pull',
  'open_result',
  'open_todo',
  'open_total',
] as const;

/** The counters an older hub does not name (ADR-4759). */
const NEWER_FIELDS = ['open_pending', 'open_unknown'] as const;

export function isSummary(value: unknown): value is AttentionSummary {
  return (
    isRecord(value) &&
    SUMMARY_FIELDS.every((field) => isCount(value[field])) &&
    NEWER_FIELDS.every((field) => value[field] === undefined || isCount(value[field]))
  );
}

const isAcrossEntry = (value: unknown): value is AcrossEntry =>
  isRecord(value) && isText(value.org_id) && isSummary(value.summary);

export function isAcross(value: unknown): value is AttentionAcross {
  return (
    isRecord(value) &&
    isSummary(value.total) &&
    Array.isArray(value.orgs) &&
    value.orgs.every(isAcrossEntry) &&
    (value.subscription_requests === undefined || isCount(value.subscription_requests)) &&
    (value.org_subscription_requests === undefined || isCount(value.org_subscription_requests))
  );
}

// --- order ---

export const groupKey = (org: string, category: ListKind, filter: GroupFilter = NO_FILTER): string =>
  [org, category, filter.owner ?? '', filter.after ?? ''].join(' ');

/** The reason of a task captured for another person: it waits for that person, its `ref_id` (ADR-351). */
export const ASSIGNED = 'assigned';

/** Whether `row` belongs into `group` (its list, and its filter: the person the hub names as the one the record waits
 *  for, the filter "mine"). */
export function matches(group: AttentionGroup, row: AttentionRow): boolean {
  if (!inList(group.category, row)) return false;
  const { owner, after } = group.filter;
  if (owner !== null && row.waits_for !== owner) return false;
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
  read: 0,
  stale: false,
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
      const own = matches(group, row);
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
  putAttentionRows(store, org, [row]);
}

/** The records of a page of a task list of `org` (each row carries its record): one store update for the page. */
export function putAttentionRows(store: Store, org: string, rows: readonly AttentionRow[]): void {
  store.update('attention', (state) => applyRows(state, rows, org, null));
}

/** A group starts loading: a further page, or with `start`, the number of that read, its first page again. */
export function groupLoading(
  store: Store,
  org: string,
  category: ListKind,
  filter: GroupFilter = NO_FILTER,
  start: number | null = null,
): void {
  store.update('attention', (state) => {
    const key = groupKey(org, category, filter);
    const group = state.groups[key] ?? emptyGroup(org, category, filter);
    const over = start !== null && { read: start, stale: true };
    return { ...state, groups: { ...state.groups, [key]: { ...group, ...over, status: 'loading', code: null } } };
  });
}

/**
 * A loaded page of a group: its records are stored and the group continues with them (`first`: the group starts over
 * with this page; `refresh`: the first page again after a reconnect – records of further pages already loaded that
 * sort after the page stay with their paging position, KOR-11).
 */
export function groupPage(
  store: Store,
  page: {
    org: string;
    category: ListKind;
    filter?: GroupFilter;
    rows: readonly AttentionRow[];
    nextBefore: string | null;
    first: boolean;
    refresh?: boolean;
    /** The number of the read the group now stands at (default: the one it has). */
    read?: number;
  },
): void {
  store.update('attention', (state) => {
    const filter = page.filter ?? NO_FILTER;
    const key = groupKey(page.org, page.category, filter);
    const own = page.rows.filter((row) => inList(page.category, row));
    // the page's records are stored and leave the other groups of the org they were in
    const applied = applyRows(state, own, page.org, null);
    const rows = applied.rows;
    const group = state.groups[key] ?? emptyGroup(page.org, page.category, filter);
    // a record a newer frame moved to another category (or out of the filter) meanwhile stays out
    const ids = own.map((row) => row.task_id).filter((id) => matches(group, rows[id]!));
    const last = own.at(-1);
    let older: string[] = [];
    if (page.refresh && page.nextBefore !== null && last !== undefined) {
      const bound = rows[last.task_id]!;
      older = group.ids.filter((id) => !ids.includes(id) && before(page.category, bound, rows[id]!));
    }
    const kept = page.first ? [...ids, ...older] : [...group.ids, ...ids];
    const merged = sorted(page.category, rows, kept);
    const nextBefore = older.length > 0 ? group.nextBefore : page.nextBefore;
    const { read = group.read } = page;
    const over = { read, stale: false, status: 'ready', code: null } as const;
    const updated: AttentionGroup = { ...group, ids: merged, nextBefore, ...over };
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
    acrossFailed: false,
    acrossCode: null,
    summaries: { ...state.summaries, ...Object.fromEntries(across.orgs.map((entry) => [entry.org_id, entry.summary])) },
  }));
}

/** A read of the counters over every org failed: they stay as they were, marked as those of an earlier read. */
export function failAcross(store: Store, code: string): void {
  store.update('attention', (state) =>
    state.acrossFailed && state.acrossCode === code ? state : { ...state, acrossFailed: true, acrossCode: code },
  );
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
  // the frames came from the live channel: they belong to its org, also while a page shows an org that is not active
  const active = frameOrg(store.getState());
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
    const row = attentionRow(data);
    if (row !== null) queueAttention(store, row);
  },
};

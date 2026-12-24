// The history of a task (ADR-455 section 1, tab "History"): not a store of its own but the join of two verified
// sources, oldest → newest.
//
// 1. The audit rows of the task (`GET /v1/orgs/{org}/audit?task=&action=task`, the task's own actions; members read the
//    rows of the workgroups they read),
//    paged back to the start – at most `HISTORY_PAGES` pages of `HISTORY_LIMIT` rows (`loadHistory` says whether it
//    reached the start). Used: `task.create` (created, captured or imported, with the initial urgency, person and topic
//    a newer hub records; without them those are "not recorded"), `task.fields` (status, urgency, person, topic: the new
//    value; the old one is the previous value in the history), `task.close` (the status becomes completed; a later
//    other status reads as a reopen), `task.link` and `task.unlink`.
// 2. The task's signed `task.meta` and `task.fields` events (`GET /v1/scopes/{wg}/events?kinds=…&task=`, each kind on
//    its own: an older hub that does not know `task.fields` still gives the rest), verified and
//    opened by the event reader like every event. Consecutive bodies are compared field by field: title, description,
//    GitHub organisation and repository (a body without a field leaves it unchanged, as a device's title does), every
//    custom value and the labels. An event the reader holds no key for shows as `locked`, never as empty, and the next
//    readable event of its kind names `locked` as the old value of everything it holds (not the value before the lock).
// 3. The other task of a link row that is not in the store is looked up once (`GET /v1/tasks/{task}`): one the hub
//    refuses is named "a task you cannot read".
//
// Who: the audit row's actor or the event's signed author; `byAgent` marks the request of a user's agent, an agent
// session and an agent principal.
import { NEWEST, PAGE_MAX } from '../net/pages';
import { HubError } from '../net/signedFetch';
import { type AuditRow, parseAuditPage } from '../monitoring/audit';
import { isRecord } from '../registry';
import type { EventEntry } from '../store/slices/events';
import { memoize } from '../store/selectors';
import type { ScopeEvents } from '../store/slices/events';
import { show } from '../store/focus';
import { setPage } from '../store/slices/pages';
import type { Store, StoreState } from '../store/store';
import { TITLE_KIND } from './directory';
import { type FieldValue, parseSet, setComplete, TASK_FIELDS_KIND, type TaskFieldSet } from './fields';
import { type LinkChoice, linkSide, LINK_KINDS, type LinkKind } from './links';
import { ruleOfDetail } from '../work/task-automation';
import { pagesKey } from './paged-list';
import { readEvents } from './org-events';
import type { TasksContext } from './pull';
import { loadTask, SendError, sendErrorCode } from './send';

/** Audit pages read at most, and rows per page (the hub's largest page). */
export const HISTORY_PAGES = 20;
export const HISTORY_LIMIT = 200;
/** Event pages of the task read at most. */
export const EVENT_PAGES = 20;

/** The event kinds of the history, each read on its own (module comment). */
export const HISTORY_KINDS = [TITLE_KIND, TASK_FIELDS_KIND] as const;

/**
 * The key of the paged list of one kind of the task's history events in the `pages` slice (`slices/pages.ts`):
 * `loadHistory` records how far it read, and the tab registers the keys while it is shown (`core/store/focus.ts`), so
 * the bounded event store keeps those events before everything else – else title pages pulled for other views evict
 * them and the shown history empties (ADR-086 section 1).
 */
export const historyKey = (wg: string, task: string, kind: string): string =>
  // a key of its own: the same query is the task's field list of `fields.ts` (`taskFieldsList`), whose `before: null`
  // means "read to the start" there (`knownTaskFields`); the store keeps events by a list's query, not by its key
  `history ${pagesKey({ org: '', scope: wg, query: { kinds: [kind], task } })}`;

/**
 * The shown tab's paged lists of the task's history events (`historyKey`): created and registered by key while the tab
 * is shown (`core/store/focus.ts`; by key only, the task's bulk events stay skipped); the returned function ends the
 * registrations and removes the lists. Only the tab creates them: `loadHistory` records its reads into lists that
 * exist, so a reading that ends after the tab closed leaves none behind.
 */
export function showHistory(store: Store, wg: string, task: string): () => void {
  const keys = HISTORY_KINDS.map((kind) => historyKey(wg, task, kind));
  HISTORY_KINDS.forEach((kind, index) =>
    setPage(store, keys[index]!, {
      status: 'ready',
      code: null,
      before: null,
      list: { scope: wg, query: { kinds: [kind], task } },
    }),
  );
  const releases = keys.map((key) => show(store, { scope: wg, key }));
  return () => {
    for (const release of releases) release();
    store.update('pages', (pages) => {
      const rest = { ...pages };
      for (const key of keys) delete rest[key];
      return rest;
    });
  };
}

export type HistoryValue =
  | { readonly type: 'none' }
  | { readonly type: 'unrecorded' }
  | { readonly type: 'locked' }
  /** A code; a status may carry the own status of its workflow (`status_id`, work management; ADR-906 section 3). */
  | { readonly type: 'code'; readonly value: string; readonly statusId?: string }
  | { readonly type: 'person'; readonly id: string }
  | { readonly type: 'topic'; readonly id: string }
  | { readonly type: 'text'; readonly text: string }
  | { readonly type: 'value'; readonly field: string; readonly value: FieldValue }
  | { readonly type: 'labels'; readonly ids: readonly string[] }
  | { readonly type: 'link'; readonly side: LinkChoice; readonly other: string };

const NONE: HistoryValue = { type: 'none' };
const UNRECORDED: HistoryValue = { type: 'unrecorded' };
const COMPLETED: HistoryValue = { type: 'code', value: 'completed' };
const LOCKED: HistoryValue = { type: 'locked' };

/** What changed: an event of the task (`created`, `captured`, `imported`, `closed`, `reopened`, `linked`,
 * `unlinked`, `sealed` for a locked event, `earliest` for the oldest event a partial reading holds), a hub field, a
 * sealed field, `labels`, or `field:<id>`. */
export type HistoryField = string;

export interface HistoryEntry {
  readonly key: string;
  /** Unix ms. */
  readonly at: number;
  readonly actor: string | null;
  /** The audit actor kind (`user`, `device`, `main_agent`, …) or the event author's principal kind. */
  readonly actorKind: string;
  /** For an agent's audit row: the person whose instruction it followed (`on_behalf_of`), when the hub names one. */
  readonly onBehalfOf?: string | null;
  readonly byAgent: boolean;
  /** The automation rule whose run made the change (an audit row of the hub that names it, `ruleOfDetail`; ADR-906
   *  section 8, WM-15b), absent for every other entry. */
  readonly rule?: string;
  readonly field: HistoryField;
  readonly old: HistoryValue;
  readonly new: HistoryValue;
  readonly source: 'audit' | 'event';
  /** An entry of the creation's audit row (the creation and its initial values): first in the history. */
  readonly creation?: boolean;
}

/** What the join needs to know of the org: an author's principal kind and whether a principal is an agent. */
export interface HistoryPeople {
  readonly kindOf: (id: string) => string;
  readonly isAgent: (id: string) => boolean;
}

const HUB_FIELDS = [
  ['status', 'status'],
  ['urgency', 'urgency'],
  ['assignee_id', 'person'],
  ['topic_id', 'topic'],
] as const;
const META_FIELDS = ['title', 'description', 'github_org', 'github_repo'] as const;
const AGENT_KINDS = new Set(['main_agent', 'subagent']);

const hubValue = (field: string, value: unknown): HistoryValue => {
  if (typeof value !== 'string') return NONE;
  if (field === 'person') return { type: 'person', id: value };
  if (field === 'topic') return { type: 'topic', id: value };
  return { type: 'code', value };
};

/** The entries of the audit rows (oldest first). */
function auditEntries(rows: readonly AuditRow[], people: HistoryPeople): HistoryEntry[] {
  const previous = new Map<string, HistoryValue>([
    ['status', UNRECORDED],
    ['urgency', UNRECORDED],
    ['person', UNRECORDED],
    ['topic', UNRECORDED],
  ]);
  const out: HistoryEntry[] = [];
  for (const row of rows) {
    const { detail } = row;
    const rule = ruleOfDetail(detail, row.actor_id);
    const base = {
      ...(rule !== null && { rule }),
      at: Date.parse(row.at),
      actor: row.actor_id,
      actorKind: row.actor_kind,
      // an agent's row names the person whose instruction it followed (ADR-095 section 4), as the agent tool shows it
      onBehalfOf: AGENT_KINDS.has(row.actor_kind) ? (row.on_behalf_of ?? null) : null,
      byAgent:
        row.agent_id !== undefined ||
        AGENT_KINDS.has(row.actor_kind) ||
        (row.actor_id !== null && people.isAgent(row.actor_id)),
      source: 'audit' as const,
      // the creation and the initial values it records open the history together (`historyEntries`)
      creation: row.action === 'task.create',
    };
    const add = (field: string, old: HistoryValue, next: HistoryValue) =>
      out.push({ ...base, key: `a${row.seq} ${field}`, field, old, new: next });
    if (row.action === 'task.create') {
      const captured = detail.captured === true || detail.imported === true;
      add(detail.imported === true ? 'imported' : captured ? 'captured' : 'created', NONE, NONE);
      // the initial status: a captured task starts as todo, a task with an agent as inProgress
      const status: HistoryValue = { type: 'code', value: captured ? 'todo' : 'inProgress' };
      add('status', NONE, status);
      previous.set('status', status);
      // a newer hub records the initial codes (the urgency always): absent person or topic is none
      if (typeof detail.urgency !== 'string') continue;
      for (const [name, field] of HUB_FIELDS.slice(1)) {
        const value = hubValue(field, detail[name]);
        previous.set(field, value);
        if (value.type !== 'none') add(field, NONE, value);
      }
    } else if (row.action === 'task.fields') {
      for (const [name, field] of HUB_FIELDS) {
        // a move between two own statuses of one category records the status ID alone (work management)
        const statusId = field === 'status' && typeof detail.status_id === 'string' ? detail.status_id : null;
        const sameCategory = statusId !== null && !Object.hasOwn(detail, name);
        if (!Object.hasOwn(detail, name) && !sameCategory) continue;
        let value = sameCategory ? previous.get(field)! : hubValue(field, detail[name]);
        if (statusId !== null && value.type === 'code') value = { ...value, statusId };
        const old = previous.get(field)!;
        // a value equal to the one before is no change (the hub records `task.fields {status: completed}` right after
        // `task.close`, which made the status completed already, and a move to another topic that keeps the own status
        // names its unchanged `status_id`, ADR-906 section 7; as the agent tool's history)
        if (JSON.stringify(old) === JSON.stringify(value)) continue;
        add(field, old, value);
        if (
          field === 'status' &&
          !sameCategory &&
          old.type === 'code' &&
          old.value === 'completed' &&
          detail[name] !== 'completed'
        ) {
          add('reopened', NONE, NONE);
        }
        previous.set(field, value);
      }
    } else if (row.action === 'task.close') {
      // a closed task is completed (ADR-107): its status becomes completed unless a status change said so already,
      // so a later status other than completed reads as a reopen
      add('closed', NONE, NONE);
      const status = previous.get('status')!;
      if (status.type !== 'code' || status.value !== 'completed') {
        add('status', status, COMPLETED);
        previous.set('status', COMPLETED);
      }
    } else if (row.action === 'task.link' || row.action === 'task.unlink') {
      const kind = detail.kind;
      const other = detail.other_task_id;
      const direction = detail.direction;
      if (!(LINK_KINDS as readonly unknown[]).includes(kind) || typeof other !== 'string') continue;
      if (direction !== 'out' && direction !== 'in') continue;
      const link: HistoryValue = { type: 'link', side: linkSide({ kind: kind as LinkKind, direction }), other };
      if (row.action === 'task.link') add('linked', NONE, link);
      else add('unlinked', link, NONE);
    }
  }
  return out;
}

const text = (value: string): HistoryValue => (value === '' ? NONE : { type: 'text', text: value });
const fieldValue = (field: string, value: FieldValue | undefined): HistoryValue =>
  value === undefined ? NONE : { type: 'value', field, value };

/**
 * The entries of the task's `task.meta` and `task.fields` events in `scope_seq` order. `partial`: the kinds whose older
 * events were not read (`true`: both) – the oldest read event of such a kind is the first known state (`earliest`),
 * never a change from empty; a kind read to its start shows its first event as the change it was.
 */
function eventEntries(
  entries: readonly EventEntry[],
  people: HistoryPeople,
  partial: boolean | readonly string[],
  unverified: readonly UnverifiedEvent[],
): HistoryEntry[] {
  // the events that failed verification, in `scope_seq` order: what they changed is unknown, as after a locked one
  const failed = [...unverified].sort((a, b) => a.scopeSeq - b.scopeSeq);
  let nextFailed = 0;
  const meta = new Map<string, string>();
  let set: TaskFieldSet = { values: {}, labels: [] };
  // the kinds whose newest event so far was locked
  const lockedKinds = new Set<string>();
  // the kinds whose first known state is still to come (a partial read)
  const unknownKinds = new Set<string>(partial === true ? KINDS : partial === false ? [] : partial);
  const out: HistoryEntry[] = [];
  for (const entry of entries) {
    // an event of the kind that did not verify before this one: the next readable event of its kind starts from
    // `locked` (a kind whose first known state is still to come keeps it: that state is no change either way)
    while (nextFailed < failed.length && failed[nextFailed]!.scopeSeq < entry.scopeSeq) {
      lockedKinds.add(failed[nextFailed++]!.kind);
    }
    const header = entry.header!;
    const author = header.author as string;
    const base = {
      at: Date.parse(header.ts as string),
      actor: author,
      actorKind: people.kindOf(author),
      byAgent: people.isAgent(author),
      source: 'event' as const,
    };
    const add = (field: string, old: HistoryValue, next: HistoryValue) =>
      out.push({ ...base, key: `e${entry.scopeSeq} ${field}`, field, old, new: next });
    // a `task.fields` body that does not fit the contract whole (`setComplete`) is as unknown as a locked one: its
    // values are never shown as lost (empty), and the next event's change is never credited to its author
    if (entry.status === 'locked' || (header.kind === TASK_FIELDS_KIND && !setComplete(entry.body))) {
      add('sealed', NONE, LOCKED);
      // what the locked event changed is unknown: the next readable event of its kind starts from `locked`
      lockedKinds.add(header.kind as string);
      unknownKinds.delete(header.kind as string);
      continue;
    }
    const afterLock = lockedKinds.delete(header.kind as string);
    if (unknownKinds.delete(header.kind as string)) {
      // the oldest event read of a partial reading: its state is the first one known, not a change
      add('earliest', NONE, NONE);
      if (header.kind === TITLE_KIND) {
        for (const field of META_FIELDS) {
          const value = isRecord(entry.body) ? entry.body[field] : undefined;
          if (typeof value === 'string') meta.set(field, value);
        }
      } else {
        set = parseSet(entry.body);
      }
      continue;
    }
    if (header.kind === TITLE_KIND) {
      for (const field of META_FIELDS) {
        const value = isRecord(entry.body) ? entry.body[field] : undefined;
        if (typeof value !== 'string' || (!afterLock && value === (meta.get(field) ?? ''))) continue;
        // after a locked event an empty field names no change ("locked → none" says nothing), as the custom fields
        // and the tool; it is still the field's text, so a later change back to an earlier text is one
        if (afterLock && value === '') {
          meta.set(field, value);
          continue;
        }
        add(field, afterLock ? LOCKED : text(meta.get(field) ?? ''), text(value));
        meta.set(field, value);
      }
      continue;
    }
    const next = parseSet(entry.body);
    for (const field of new Set([...Object.keys(set.values), ...Object.keys(next.values)])) {
      const [old, value] = [set.values[field], next.values[field]];
      if (!afterLock && JSON.stringify(old) === JSON.stringify(value)) continue;
      // after a locked event a field without a value names no change ("locked → none" says nothing), as the tool
      if (afterLock && value === undefined) continue;
      add(`field:${field}`, afterLock ? LOCKED : fieldValue(field, old), fieldValue(field, value));
    }
    // labels change when their set changes (not their order); after a lock only when the task has some – the tool's rule
    const sameLabels = set.labels.length === next.labels.length && set.labels.every((id) => next.labels.includes(id));
    if (afterLock ? next.labels.length > 0 : !sameLabels) {
      add('labels', afterLock ? LOCKED : { type: 'labels', ids: set.labels }, { type: 'labels', ids: next.labels });
    }
    set = next;
  }
  return out;
}

/**
 * The history entries of the task, oldest first (audit rows newest first as the hub sends them; events in `scope_seq`
 * order). The events keep the hub's order among themselves – the client's `ts` of an event can be off – and the audit
 * rows go in between them by time. `partialEvents`: the kinds whose older events were not read (`true`: both;
 * `HistorySource.partialKinds`, `eventEntries`). `unverified`: the
 * task's events that failed verification (`loadHistory`); none of them is shown, the next readable event of its kind
 * starts from `locked`.
 */
export function historyEntries(
  auditRows: readonly AuditRow[],
  events: readonly EventEntry[],
  people: HistoryPeople,
  partialEvents: boolean | readonly string[] = false,
  unverified: readonly UnverifiedEvent[] = [],
): HistoryEntry[] {
  // the creation opens the history with the initial values its row records (the agent tool's `creation`): the first
  // task.meta is sealed by the client before the hub records the creation
  const at = (entry: HistoryEntry) => (entry.creation === true ? Number.NEGATIVE_INFINITY : entry.at);
  const audit = auditEntries([...auditRows].reverse(), people).sort((a, b) => at(a) - at(b));
  const sealed = eventEntries(events, people, partialEvents, unverified);
  const out: HistoryEntry[] = [];
  let next = 0;
  for (const entry of sealed) {
    while (next < audit.length && at(audit[next]!) <= entry.at) out.push(audit[next++]!);
    out.push(entry);
  }
  return [...out, ...audit.slice(next)];
}

const KINDS = [TITLE_KIND, TASK_FIELDS_KIND];
const NO_EVENTS: readonly EventEntry[] = [];

const taskEventsOf = memoize((scope: ScopeEvents): ReadonlyMap<string, readonly EventEntry[]> => {
  const found = new Map<string, EventEntry[]>();
  const entries = [...scope.entries.values()]
    .filter(
      (entry) =>
        (entry.status === 'verified' || entry.status === 'locked') && KINDS.includes(entry.header!.kind as string),
    )
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    const task = entry.header!.task as string;
    const list = found.get(task);
    if (list === undefined) found.set(task, [entry]);
    else list.push(entry);
  }
  return found;
});

/** The task's verified or locked `task.meta` and `task.fields` entries in `scope_seq` order. */
export const selectHistoryEvents =
  (wg: string, task: string) =>
  (state: StoreState): readonly EventEntry[] => {
    const scope = state.events[wg];
    return scope === undefined ? NO_EVENTS : (taskEventsOf(scope).get(task) ?? NO_EVENTS);
  };

/** A `task.meta` / `task.fields` event of the task that failed verification (the event reader's `unverifiable`). */
export interface UnverifiedEvent {
  readonly scopeSeq: number;
  readonly kind: string;
}

/** What `loadHistory` read. */
export interface HistorySource {
  /** The audit rows of the task, newest first. */
  readonly rows: readonly AuditRow[];
  /** The audit rows were read to their start (else only the newest `HISTORY_PAGES` pages). */
  readonly auditComplete: boolean;
  /** The task's `task.meta` / `task.fields` events read (the newest `EVENT_PAGES` pages at most). */
  readonly events: number;
  /** The events were read to their start. */
  readonly eventsComplete: boolean;
  /** The kinds (`task.meta`, `task.fields`) whose events were not read to their start (`historyEntries`). */
  readonly partialKinds: readonly string[];
  /** How many of the events read failed verification (left out of the history; the agent tool's `unverified`). */
  readonly unverified: number;
  /** Those events, for `historyEntries`. */
  readonly unverifiedEvents: readonly UnverifiedEvent[];
  /** The linked tasks the reader cannot read (the hub answered `not_found` or `forbidden`). */
  readonly unreadable: readonly string[];
}

/** Other tasks of link rows looked up at most (one `GET /v1/tasks/{task}` each). */
export const LINKED_MAX = 50;

/**
 * The other tasks of the link rows that are not in the store, looked up once (at most `LINKED_MAX`): those the hub
 * refuses are unreadable ("a task you cannot read"); any other failure leaves the task unnamed.
 */
async function unreadableOthers(context: TasksContext, rows: readonly AuditRow[]): Promise<string[]> {
  const others = new Set(
    rows.flatMap((row) =>
      (row.action === 'task.link' || row.action === 'task.unlink') && typeof row.detail.other_task_id === 'string'
        ? [row.detail.other_task_id]
        : [],
    ),
  );
  const missing = [...others].filter((id) => context.store.getState().tasks.tasks[id] === undefined);
  const unreadable: string[] = [];
  for (const id of missing.slice(0, LINKED_MAX)) {
    try {
      await loadTask(context, id);
    } catch (failure) {
      if (failure instanceof HubError && (failure.code === 'not_found' || failure.code === 'forbidden')) {
        unreadable.push(id);
      }
    }
  }
  return unreadable;
}

/**
 * `GET /v1/orgs/{org}/audit?task=&action=task` for a page: only the task's own actions (`task.*`; the content changes
 * come from the events), so a task with thousands of other rows still reads its history in a page or two.
 */
export function historyTarget(org: string, task: string, before: string | null): string {
  const query = new URLSearchParams({ task, action: 'task', limit: String(HISTORY_LIMIT) });
  if (before !== null) query.set('before', before);
  return `/v1/orgs/${encodeURIComponent(org)}/audit?${query.toString()}`;
}

/**
 * Reads both sources of the history of `task` (module comment); the events enter the store (not after a sign-out: an
 * answer after it enters nothing and is `unauthorized`, the history would be read from the next person's store).
 */
export async function loadHistory(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
): Promise<HistorySource> {
  const generation = context.store.generation;
  // an answer after a sign-out writes nothing into the next person's store
  const signedIn = () => {
    if (context.store.generation !== generation) throw new SendError('unauthorized');
  };
  const rows: AuditRow[] = [];
  let next: string | null = null;
  for (let page = 0; page < HISTORY_PAGES && (page === 0 || next !== null); page += 1) {
    const read = parseAuditPage(await context.client.request('GET', historyTarget(org, task, next)));
    rows.push(...read.rows);
    next = read.next;
  }
  // each kind on its own: a hub that does not know `task.fields` (ADR-455 section 9) still gives the title's history
  const unverifiedEvents: UnverifiedEvent[] = [];
  const readKind = async (kind: string) => {
    const key = historyKey(wg, task, kind);
    // the read is the shown tab's paged list (`showHistory`) from the start of its first page on: the event store keeps
    // its events, and raises its boundary when it still drops one (no silent gap, ADR-086 section 1); without a shown
    // tab there is no list, and none is created
    signedIn();
    if (context.store.getState().pages[key] !== undefined) setPage(context.store, key, { before: null });
    let before: number | null = NEWEST;
    let count = 0;
    for (let page = 0; page < EVENT_PAGES && before !== null; page += 1) {
      const read = await readEvents(context, wg, { kinds: [kind], task }, before, PAGE_MAX);
      signedIn();
      await context.ingest(org, wg, read.events);
      signedIn();
      // the events of the page that failed verification are never shown: counted, so the tab can say so
      const scope = context.store.getState().events[wg];
      for (const { scope_seq: scopeSeq } of read.events) {
        if (scope?.entries.get(scopeSeq)?.status === 'unverifiable') unverifiedEvents.push({ scopeSeq, kind });
      }
      count += read.events.length;
      before = read.nextBefore;
    }
    // the boundary: where the read stopped (null: at the start), or above an event the store dropped meanwhile (the
    // boundary it raised), whichever is higher; a list the closed tab removed is not written again
    const known = context.store.getState().pages[key];
    if (known === undefined) return { count, complete: before === null };
    const raised = known.before;
    const boundary = before === null ? raised : raised === null ? before : Math.max(before, raised);
    setPage(context.store, key, { before: boundary });
    return { count, complete: boundary === null };
  };
  const meta = await readKind(TITLE_KIND);
  let values = { count: 0, complete: true };
  try {
    values = await readKind(TASK_FIELDS_KIND);
  } catch (failure) {
    // an older hub has no `task.fields`: the history holds none of them
    if (sendErrorCode(failure) !== 'ticketing_unsupported') throw failure;
  }
  const unreadable = await unreadableOthers(context, rows);
  const events = meta.count + values.count;
  return {
    rows,
    auditComplete: next === null,
    events,
    eventsComplete: meta.complete && values.complete,
    partialKinds: [...(meta.complete ? [] : [TITLE_KIND]), ...(values.complete ? [] : [TASK_FIELDS_KIND])],
    unverified: unverifiedEvents.length,
    unverifiedEvents,
    unreadable,
  };
}

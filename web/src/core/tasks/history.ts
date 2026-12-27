// The history of a task (ADR-455 section 1, tab "History"): the hub joins the task's audit rows and its signed
// `task.meta` and `task.fields` events and answers them in pages, newest first, with the number of all entries
// (`GET /v1/tasks/{task}/history`). An entry is one audit row or one event; it may change several fields, and an event
// may change none. Each comes with what it needs to name the values before it, so no page needs another one.
//
// 1. An audit row carries the values before it (`old`): `task.create` (created, captured or imported, with the initial
//    urgency, person and topic a newer hub records), `task.fields` (status, urgency, person, topic), `task.close` (the
//    status becomes completed), `task.link` and `task.unlink`. A value the audit never recorded is "not recorded".
// 2. An event comes with the event of its kind before it (`previous`). The hub can open neither: both are verified and
//    opened by the event reader like every event, then compared field by field - title, description, GitHub
//    organisation and repository, every custom value and the labels. A field an event does not name is unchanged by it
//    (a device's title names the title alone); a field the event before did not name was "not recorded" there. An event
//    the reader holds no key for shows as `sealed`, one that failed verification as `unverified`, never as empty, and
//    the entry after it names `locked` as the old value of everything it holds.
// 3. The other task of a link row that is not in the store is looked up once (`GET /v1/tasks/{task}`): one the hub
//    refuses is named "a task you cannot read".
//
// Who: the audit row's actor or the event's signed author; `byAgent` marks the request of a user's agent, an agent
// session and an agent principal.
import { type AuditRow, isAuditRow } from '../monitoring/audit';
import { isStored } from '../net/pages';
import { HubError } from '../net/signedFetch';
import type { StoredEvent } from '../net/sse';
import { type ListPage, readHubPage } from '../org/pages';
import { isRecord } from '../registry';
import type { EventEntry, ScopeEvents } from '../store/slices/events';
import { ruleOfDetail } from '../work/task-automation';
import { TITLE_KIND } from './directory';
import { type FieldValue, parseSet, setComplete, TASK_FIELDS_KIND } from './fields';
import { LINK_KINDS, type LinkChoice, type LinkKind, linkSide } from './links';
import type { TasksContext } from './pull';
import { loadTask, SendError } from './send';

/** The hub counts the entries exactly up to this number; a larger total means more than that. */
export const HISTORY_TOTAL_MAX = 10_000;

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
 * `unlinked`, `sealed` for a locked event, `unverified` for one that failed verification, `unchanged` for an entry
 * that changes nothing), a hub field, a sealed field, `labels`, or `field:<id>`. */
export type HistoryField = string;

/** One change of an entry. */
export interface HistoryChange {
  readonly field: HistoryField;
  readonly old: HistoryValue;
  readonly new: HistoryValue;
}

export interface HistoryEntry {
  readonly key: string;
  /** Unix ms. */
  readonly at: number;
  readonly actor: string | null;
  /** The audit actor kind (`user`, `device`, `main_agent`, …) or the event author's principal kind; null: an event
   *  whose author is not known, because it did not verify. */
  readonly actorKind: string | null;
  /** For an agent's audit row: the person whose instruction it followed (`on_behalf_of`), when the hub names one. */
  readonly onBehalfOf: string | null;
  readonly byAgent: boolean;
  /** The automation rule whose run made the change (an audit row of the hub that names it, `ruleOfDetail`; ADR-906
   *  section 8, WM-15b), absent for every other entry. */
  readonly rule?: string;
  readonly source: 'audit' | 'event';
  /** What it changed, at least one. */
  readonly changes: readonly HistoryChange[];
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

/** An entry as the hub answers it (module comment). */
export type HistoryRecord =
  | {
      readonly id: string;
      readonly at: number;
      readonly source: 'audit';
      readonly row: AuditRow;
      /** The values before the row, by the names of `row.detail`; one never recorded is absent. */
      readonly old: Readonly<Record<string, unknown>>;
      /** The hub refused to show the other task of the row. */
      readonly unreadable: boolean;
    }
  | {
      readonly id: string;
      readonly at: number;
      readonly source: 'event';
      readonly event: number;
      /** The event of the same kind before it, null for the first one. */
      readonly previous: number | null;
      /** Both as the event reader settled them when the page was read: the store may drop them later. */
      readonly read: ReadonlyMap<number, EventEntry>;
    };

/** The changes of an audit row. */
function auditChanges({ action, detail }: AuditRow, old: Readonly<Record<string, unknown>>): HistoryChange[] {
  const out: HistoryChange[] = [];
  const add = (field: string, before: HistoryValue, next: HistoryValue) => out.push({ field, old: before, new: next });
  const before = (name: string, field: string): HistoryValue => {
    if (!Object.hasOwn(old, name)) return UNRECORDED;
    const value = hubValue(field, old[name]);
    // the own status of the workflow it had (work management)
    return field === 'status' && value.type === 'code' && typeof old.status_id === 'string'
      ? { ...value, statusId: old.status_id }
      : value;
  };
  if (action === 'task.create') {
    const captured = detail.captured === true || detail.imported === true;
    add(detail.imported === true ? 'imported' : captured ? 'captured' : 'created', NONE, NONE);
    // the initial status: a captured task starts as todo, a task with an agent as inProgress
    add('status', NONE, { type: 'code', value: captured ? 'todo' : 'inProgress' });
    // a newer hub records the initial codes (the urgency always): absent person or topic is none
    if (typeof detail.urgency === 'string')
      for (const [name, field] of HUB_FIELDS.slice(1)) {
        const value = hubValue(field, detail[name]);
        if (value.type !== 'none') add(field, NONE, value);
      }
  } else if (action === 'task.fields') {
    for (const [name, field] of HUB_FIELDS) {
      // a move between two own statuses of one category records the status ID alone (work management)
      const statusId = field === 'status' && typeof detail.status_id === 'string' ? detail.status_id : null;
      const sameCategory = statusId !== null && !Object.hasOwn(detail, name);
      if (!Object.hasOwn(detail, name) && !sameCategory) continue;
      const was = before(name, field);
      let value = sameCategory ? was : hubValue(field, detail[name]);
      if (statusId !== null && value.type === 'code') value = { ...value, statusId };
      // a value equal to the one before is no change (the hub records `task.fields {status: completed}` right after
      // `task.close`, which made the status completed already, and a move to another topic that keeps the own status
      // names its unchanged `status_id`, ADR-906 section 7; as the agent tool's history)
      if (JSON.stringify(was) === JSON.stringify(value)) continue;
      add(field, was, value);
      const left = field === 'status' && !sameCategory && was.type === 'code' && was.value === 'completed';
      if (left && detail[name] !== 'completed') add('reopened', NONE, NONE);
    }
  } else if (action === 'task.close') {
    // a closed task is completed (ADR-107): its status becomes completed unless it was already
    add('closed', NONE, NONE);
    const was = before('status', 'status');
    if (was.type !== 'code' || was.value !== 'completed') add('status', was, COMPLETED);
  } else if (action === 'task.link' || action === 'task.unlink') {
    const { kind, other_task_id: other, direction } = detail;
    if (!(LINK_KINDS as readonly unknown[]).includes(kind) || typeof other !== 'string') return out;
    if (direction !== 'out' && direction !== 'in') return out;
    const link: HistoryValue = { type: 'link', side: linkSide({ kind: kind as LinkKind, direction }), other };
    if (action === 'task.link') add('linked', NONE, link);
    else add('unlinked', link, NONE);
  }
  return out;
}

const text = (value: string): HistoryValue => (value === '' ? NONE : { type: 'text', text: value });
const fieldValue = (field: string, value: FieldValue | undefined): HistoryValue =>
  value === undefined ? NONE : { type: 'value', field, value };

/** Whether what `entry` says is known: opened and, for the custom values, whole by the contract (`setComplete`) - its
 *  values are never shown as lost (empty), and the next event's change is never credited to its author. */
const known = (entry: EventEntry): boolean =>
  entry.status === 'verified' && (entry.header!.kind !== TASK_FIELDS_KIND || setComplete(entry.body));

/** The changes of an event whose content is known, from the one before it: null the first of its kind, `locked` one
 *  whose content is not known. */
function eventChanges(entry: EventEntry, before: EventEntry | null | 'locked'): HistoryChange[] {
  const out: HistoryChange[] = [];
  const add = (field: string, old: HistoryValue, next: HistoryValue) => out.push({ field, old, new: next });
  const locked = before === 'locked';
  const was = before === 'locked' ? null : before;
  if (entry.header!.kind === TITLE_KIND) {
    const body = isRecord(entry.body) ? entry.body : {};
    const old = was !== null && isRecord(was.body) ? was.body : {};
    for (const field of META_FIELDS) {
      const value = body[field];
      const last = old[field];
      if (typeof value !== 'string' || value === (typeof last === 'string' ? last : '')) continue;
      if (typeof last === 'string') add(field, text(last), text(value));
      else add(field, locked ? LOCKED : was === null ? NONE : UNRECORDED, text(value));
    }
    return out;
  }
  const next = parseSet(entry.body);
  const set = was === null ? { values: {}, labels: [] } : parseSet(was.body);
  for (const field of new Set([...Object.keys(set.values), ...Object.keys(next.values)])) {
    const [old, value] = [set.values[field], next.values[field]];
    // after a locked event only the values the task has are named ("locked → none" says nothing), as the tool
    if (!locked && JSON.stringify(old) === JSON.stringify(value)) continue;
    add(`field:${field}`, locked ? LOCKED : fieldValue(field, old), fieldValue(field, value));
  }
  // labels change when their set changes (not their order); after a lock only when the task has some – the tool's rule
  const sameLabels = set.labels.length === next.labels.length && set.labels.every((id) => next.labels.includes(id));
  if (!sameLabels)
    add('labels', locked ? LOCKED : { type: 'labels', ids: set.labels }, { type: 'labels', ids: next.labels });
  return out;
}

const UNCHANGED: HistoryChange = { field: 'unchanged', old: NONE, new: NONE };

/** The entry of `record`; `stored` gives the event of a `scope_seq` as the store holds it now (a key may have arrived
 *  since the page was read). */
export function historyEntry(
  record: HistoryRecord,
  stored: (scopeSeq: number) => EventEntry | undefined,
  people: HistoryPeople,
): HistoryEntry {
  const base = { key: record.id, at: record.at };
  if (record.source === 'audit') {
    const { row, old } = record;
    const rule = ruleOfDetail(row.detail, row.actor_id);
    const changes = auditChanges(row, old);
    return {
      ...base,
      ...(rule !== null && { rule }),
      actor: row.actor_id,
      actorKind: row.actor_kind,
      // an agent's row names the person whose instruction it followed (ADR-095 section 4), as the agent tool shows it
      onBehalfOf: AGENT_KINDS.has(row.actor_kind) ? (row.on_behalf_of ?? null) : null,
      byAgent:
        row.agent_id !== undefined ||
        AGENT_KINDS.has(row.actor_kind) ||
        (row.actor_id !== null && people.isAgent(row.actor_id)),
      source: 'audit',
      changes: changes.length === 0 ? [UNCHANGED] : changes,
    };
  }
  const settled = (seq: number) => stored(seq) ?? record.read.get(seq);
  const entry = settled(record.event);
  const event = { ...base, onBehalfOf: null, source: 'event' as const };
  if (entry === undefined || entry.header === null || (entry.status !== 'verified' && entry.status !== 'locked'))
    return {
      ...event,
      actor: null,
      actorKind: null,
      byAgent: false,
      changes: [{ field: 'unverified', old: NONE, new: LOCKED }],
    };
  const author = entry.header.author as string;
  const signed = { ...event, actor: author, actorKind: people.kindOf(author), byAgent: people.isAgent(author) };
  if (!known(entry)) return { ...signed, changes: [{ field: 'sealed', old: NONE, new: LOCKED }] };
  const last = record.previous === null ? null : settled(record.previous);
  const changes = eventChanges(entry, last === null ? null : last !== undefined && known(last) ? last : 'locked');
  return { ...signed, changes: changes.length === 0 ? [UNCHANGED] : changes };
}

/** The event `scopeSeq` as the workgroup's events hold it, when it is one of the history of `task`. */
export function historyEvent(scope: ScopeEvents | undefined, task: string, scopeSeq: number): EventEntry | undefined {
  const entry = scope?.entries.get(scopeSeq);
  if (entry === undefined || entry.header === null) return undefined;
  const { kind } = entry.header;
  return entry.header.task === task && (kind === TITLE_KIND || kind === TASK_FIELDS_KIND) ? entry : undefined;
}

/** A page of the history with the number of all its entries. */
export interface HistoryPage extends ListPage<HistoryRecord> {
  /** Exact up to `HISTORY_TOTAL_MAX`. */
  readonly total: number;
}

type Raw =
  | { id: string; at: number; source: 'audit'; row: AuditRow; old: Record<string, unknown> }
  | { id: string; at: number; source: 'event'; event: StoredEvent; previous: StoredEvent | null };

/** An entry of the answer, null when it is malformed. */
function rawEntry(value: unknown): Raw | null {
  if (!isRecord(value) || typeof value.id !== 'string' || typeof value.at !== 'string') return null;
  const base = { id: value.id, at: Date.parse(value.at) };
  if (Number.isNaN(base.at)) return null;
  if (value.source === 'audit')
    return isAuditRow(value.row) && isRecord(value.old)
      ? { ...base, source: 'audit', row: value.row, old: value.old }
      : null;
  if (value.source !== 'event' || !isStored(value.event)) return null;
  if (value.previous !== null && !isStored(value.previous)) return null;
  return { ...base, source: 'event', event: value.event, previous: value.previous };
}

/** The other task of a link row, null for any other row. */
const otherOf = ({ action, detail }: AuditRow): string | null =>
  (action === 'task.link' || action === 'task.unlink') && typeof detail.other_task_id === 'string'
    ? detail.other_task_id
    : null;

/**
 * The other tasks of the link rows of a page that are not in the store, looked up once: those the hub refuses are
 * unreadable ("a task you cannot read"); any other failure leaves the task unnamed.
 */
async function unreadableOthers(context: TasksContext, raw: readonly Raw[]): Promise<ReadonlySet<string>> {
  const others = new Set(raw.flatMap((entry) => (entry.source === 'audit' ? (otherOf(entry.row) ?? []) : [])));
  const unreadable = new Set<string>();
  for (const id of others) {
    if (context.store.getState().tasks.tasks[id] !== undefined) continue;
    try {
      await loadTask(context, id);
    } catch (failure) {
      if (failure instanceof HubError && (failure.code === 'not_found' || failure.code === 'forbidden'))
        unreadable.add(id);
    }
  }
  return unreadable;
}

/**
 * Reads the page of the history of `task` below `before` (null: the newest), at most `limit` entries, with the events
 * it names entered into the store (not after a sign-out: an answer after it enters nothing and is `unauthorized`).
 */
export async function loadHistoryPage(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  before: string | null,
  limit: number,
): Promise<HistoryPage> {
  const generation = context.store.generation;
  const signedIn = () => {
    if (context.store.generation !== generation) throw new SendError('unauthorized');
  };
  const path = `/v1/tasks/${encodeURIComponent(task)}/history`;
  const page = await readHubPage(context.client, path, 'entries', before, limit);
  signedIn();
  const { total } = page.body;
  const raw = page.items.map(rawEntry);
  if (raw.includes(null) || !Number.isSafeInteger(total) || (total as number) < 0)
    throw new HubError('unavailable', 200);
  const entries = raw as Raw[];
  const events = new Map<number, StoredEvent>();
  for (const entry of entries)
    if (entry.source === 'event')
      for (const event of [entry.event, entry.previous]) if (event !== null) events.set(event.scope_seq, event);
  if (events.size > 0) {
    // in the order the hub stored them, as the event reader settles them
    await context.ingest(
      org,
      wg,
      [...events.values()].sort((a, b) => a.scope_seq - b.scope_seq),
    );
    signedIn();
  }
  const read = new Map<number, EventEntry>();
  for (const seq of events.keys()) {
    const entry = historyEvent(context.store.getState().events[wg], task, seq);
    if (entry !== undefined) read.set(seq, entry);
  }
  const unreadable = await unreadableOthers(context, entries);
  signedIn();
  const rows = entries.map((entry): HistoryRecord => {
    if (entry.source === 'audit') return { ...entry, unreadable: unreadable.has(otherOf(entry.row) ?? '') };
    return { ...entry, event: entry.event.scope_seq, previous: entry.previous?.scope_seq ?? null, read };
  });
  return { rows, nextBefore: page.nextBefore, truncated: false, total: total as number };
}

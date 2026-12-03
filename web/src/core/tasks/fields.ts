// Custom fields per topic and labels per task (ADR-455 sections 2 and 3).
//
// - Definitions: the org-scope kind `topic.fields` (`ref` = the topic ID, sealed under the org key, any member writes
//   it, `org-events.ts`). The body is the full set `{fields: [...]}`; the newest verified event of a topic wins
//   (`selectFieldDefs`). A field or option is never removed, only `archived`; IDs carry the meaning, so a rename keeps
//   every value. `checkDefs` holds the limits: names 1–60 characters on one line, unique in the topic (any case), at
//   most 50 fields and 100 options per field, option labels 1–60 characters and unique in the field (any case), `min` ≤ `max`.
// - Values and labels of a task: the task-level kind `task.fields` (workgroup scope, the rule of `task.meta`). The body
//   is the full current set `{values: {<field id>: value}, labels: [<label id>]}`; the newest one of a task wins
//   (`selectTaskFields`; a locked newest one leaves the values unknown, `selectFieldsLocked`) and writers send the full
//   set every time. An edit reads the task's own newest `task.fields` first (`editTaskFields`, `readTaskFields`) and
//   writes nothing while it is unknown or locked. The values belong to the task, not to its topic: a value of a field
//   the current topic does not define stays.
// - A value that no longer fits its definition (`valueFits`: a type or a range changed) is kept and shown with a hint;
//   `inputValue` refuses to write a new value that does not fit (`request_invalid`).
// - Unique text (`unique: true`): the hub cannot compare sealed values, so `findHolders` scans every task of the topic
//   in the readable workgroups (hub filter `topic`, every page) and their `task.fields` before a value is written;
//   `checkUnique` refuses a value another task holds and, when the scan could not finish, refuses to write at all.
//   Two writers at the same moment can still collide. "Not unique" is marked in two ways: only while "Only not unique"
//   is on or a unique field is being edited, the topic-wide scan runs (`scanScopes`) and `selectNotUnique` names the
//   tasks as the agent tool counts them – per topic of the rows, over every task of the topic in every workgroup of its
//   organization the user reads, independent of shown columns; otherwise nothing is scanned and `duplicateTasks`
//   compares only the loaded rows.
// - `loadTaskFields` reads the `task.fields` pages of listed rows like the titles (`list.ts` `pullMissing`, bounded);
//   `knownTaskFields` is what they know: a task without any `task.fields` is known as empty once its workgroup's list
//   was read to the start.
import { uuid7 } from '../encoding/ids';
import { eventsBefore, NEWEST, PAGE_MAX } from '../net/pages';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { EventEntry, ScopeEvents } from '../store/slices/events';
import type { TaskRow } from '../store/slices/tasks';
import { taskList } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { filterKey } from './filters';
import { loadTasks, pullMissing, type TitleTarget } from './list';
import { changeOrgEvent, newestByRef, postEvent } from './org-events';
import { readableWorkgroups } from './overview';
import { pagesKey } from './paged-list';
import { orgEntry } from '../store/slices/orgs';
import { pullOnce, type TasksContext } from './pull';
import { sealWg, SendError } from './send';
import { taskTopic, TOPIC_PAGES, writerState } from './tickets';

export const TOPIC_FIELDS_KIND = 'topic.fields';
export const TASK_FIELDS_KIND = 'task.fields';
export const FIELD_TYPES = ['integer', 'single', 'multi', 'text', 'date', 'bool'] as const;
export type FieldType = (typeof FIELD_TYPES)[number];
export const FIELD_NAME_MAX = 60;
export const OPTION_LABEL_MAX = 60;
export const FIELDS_MAX = 50;
export const OPTIONS_MAX = 100;
export const TEXT_MAX = 1000;
export const LABELS_PER_TASK = 20;
/** `task.fields` pages one read takes at most per workgroup (ADR-086: bounded). */
export const FIELD_PAGES = 10;

export interface FieldOption {
  readonly id: string;
  readonly label: string;
  readonly archived?: boolean;
}

export interface FieldDef {
  readonly id: string;
  readonly name: string;
  readonly type: FieldType;
  readonly min?: number;
  readonly max?: number;
  readonly options?: readonly FieldOption[];
  readonly unique?: boolean;
  readonly archived?: boolean;
}

export type FieldValue = number | string | readonly string[] | boolean;

/** The custom values and labels of a task (`task.fields`). */
export interface TaskFieldSet {
  readonly values: Readonly<Record<string, FieldValue>>;
  readonly labels: readonly string[];
}

export const EMPTY_SET: TaskFieldSet = { values: {}, labels: [] };

const isType = (value: unknown): value is FieldType => (FIELD_TYPES as readonly unknown[]).includes(value);
const isText = (value: unknown): value is string => typeof value === 'string';
const optionalFlag = (value: unknown): boolean => value === undefined || typeof value === 'boolean';
const optionalInt = (value: unknown): boolean => value === undefined || Number.isSafeInteger(value);
const oneLine = (text: string, max: number): boolean => text.length >= 1 && text.length <= max && !/[\r\n]/.test(text);
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

function parseOption(value: unknown): FieldOption | null {
  if (!isRecord(value) || !isText(value.id) || !isText(value.label) || !optionalFlag(value.archived)) return null;
  return { id: value.id, label: value.label, ...(value.archived === true && { archived: true }) };
}

/** A field definition of a body, or null when malformed (left out by the reader). */
export function parseField(value: unknown): FieldDef | null {
  if (!isRecord(value) || !isText(value.id) || !isText(value.name) || !isType(value.type)) return null;
  if (!optionalInt(value.min) || !optionalInt(value.max) || !optionalFlag(value.unique)) return null;
  if (!optionalFlag(value.archived)) return null;
  const choice = value.type === 'single' || value.type === 'multi';
  if (choice && !Array.isArray(value.options)) return null;
  return {
    id: value.id,
    name: value.name,
    type: value.type,
    ...(value.type === 'integer' && value.min !== undefined && { min: value.min as number }),
    ...(value.type === 'integer' && value.max !== undefined && { max: value.max as number }),
    ...(choice && { options: (value.options as unknown[]).map(parseOption).filter((o) => o !== null) }),
    ...(value.type === 'text' && value.unique === true && { unique: true }),
    ...(value.archived === true && { archived: true }),
  };
}

/** The definitions of a `topic.fields` body (malformed fields left out). */
export function parseDefs(body: unknown): readonly FieldDef[] {
  if (!isRecord(body) || !Array.isArray(body.fields)) return [];
  return body.fields.map(parseField).filter((field) => field !== null);
}

const defsOfEntry = memoize((entry: EventEntry): readonly FieldDef[] => parseDefs(entry.body));
const NO_DEFS: readonly FieldDef[] = [];

const defsByTopic = memoize(
  (newest: ReadonlyMap<string, EventEntry>): ReadonlyMap<string, readonly FieldDef[]> =>
    new Map([...newest].map(([topic, entry]) => [topic, defsOfEntry(entry)])),
);
const NO_TOPICS: ReadonlyMap<string, readonly FieldDef[]> = new Map();

/** Topic ID → its field definitions in `org` (the newest verified `topic.fields` of each topic). */
export const selectDefsByTopic =
  (org: string) =>
  (state: StoreState): ReadonlyMap<string, readonly FieldDef[]> => {
    const scope = state.events[org];
    return scope === undefined ? NO_TOPICS : defsByTopic(newestByRef(scope, TOPIC_FIELDS_KIND));
  };

/** The field definitions of `topic` in `org` (empty while none is read). */
export const selectFieldDefs =
  (org: string, topic: string) =>
  (state: StoreState): readonly FieldDef[] =>
    selectDefsByTopic(org)(state).get(topic) ?? NO_DEFS;

/** Pulls the field definitions of every topic of `org` once per sign-in (newest pages first). */
export function loadFieldDefs(context: TasksContext, org: string): Promise<number> {
  return pullOnce(context, org, org, { kinds: [TOPIC_FIELDS_KIND], pages: TOPIC_PAGES });
}

function invalid(): never {
  throw new SendError('request_invalid');
}

function checkOption(option: FieldOption): FieldOption {
  const label = option.label.trim();
  if (option.id === '' || !oneLine(label, OPTION_LABEL_MAX)) invalid();
  return { id: option.id, label, ...(option.archived === true && { archived: true }) };
}

/** The definitions as written (trimmed), or `request_invalid` (module comment). */
export function checkDefs(defs: readonly FieldDef[]): FieldDef[] {
  if (defs.length > FIELDS_MAX) invalid();
  const names = new Set<string>();
  const ids = new Set<string>();
  return defs.map((def) => {
    const name = def.name.trim();
    const folded = name.toLocaleLowerCase();
    if (def.id === '' || ids.has(def.id) || !oneLine(name, FIELD_NAME_MAX) || names.has(folded)) invalid();
    if (!isType(def.type)) invalid();
    names.add(folded);
    ids.add(def.id);
    const base = { id: def.id, name, type: def.type, ...(def.archived === true && { archived: true }) };
    if (def.type === 'integer') {
      if (!optionalInt(def.min) || !optionalInt(def.max)) invalid();
      if (def.min !== undefined && def.max !== undefined && def.min > def.max) invalid();
      return {
        ...base,
        ...(def.min !== undefined && { min: def.min }),
        ...(def.max !== undefined && { max: def.max }),
      };
    }
    if (def.type === 'single' || def.type === 'multi') {
      const options = (def.options ?? []).map(checkOption);
      // each option once by ID and by label (any case), as the agent tool holds it
      const labels = new Set(options.map((option) => option.label.toLocaleLowerCase()));
      if (
        options.length > OPTIONS_MAX ||
        new Set(options.map((option) => option.id)).size !== options.length ||
        labels.size !== options.length
      )
        invalid();
      return { ...base, options };
    }
    if (def.type === 'text' && def.unique === true) return { ...base, unique: true };
    return base;
  });
}

/**
 * Writes the full set of definitions of `topic` (a newer `topic.fields`); any member of the org. The topic's newest
 * definitions are read from the hub first (`changeOrgEvent`, never the bounded pull): every stored field stays, with
 * its type (a change would drop its options, range or unique mark) and every one of its options (an option is
 * archived, never removed) – else `request_invalid`.
 */
export async function writeFieldDefs(
  context: TasksContext,
  org: string,
  topic: string,
  defs: readonly FieldDef[],
): Promise<void> {
  const fields = checkDefs(defs);
  const optionIds = (def: FieldDef | undefined) => new Set((def?.options ?? []).map((option) => option.id));
  const kept = (def: FieldDef) => {
    const field = fields.find((item) => item.id === def.id && item.type === def.type);
    const ids = optionIds(field);
    return field !== undefined && [...optionIds(def)].every((id) => ids.has(id));
  };
  await changeOrgEvent(context, org, TOPIC_FIELDS_KIND, topic, (state) => {
    if (!selectFieldDefs(org, topic)(state).every(kept)) invalid();
    return { fields };
  });
}

/** A new field (a new ID). */
export const newField = (now: number, name: string, type: FieldType): FieldDef => ({
  id: uuid7(now),
  name,
  type,
  ...((type === 'single' || type === 'multi') && { options: [] }),
});

/** A new option (a new ID). */
export const newOption = (now: number, label: string): FieldOption => ({ id: uuid7(now), label });

// --- values ---

const isValue = (value: unknown): value is FieldValue =>
  Number.isSafeInteger(value) ||
  typeof value === 'string' ||
  typeof value === 'boolean' ||
  (Array.isArray(value) && value.every(isText));

/** The set of a `task.fields` body (malformed values and labels left out). */
export function parseSet(body: unknown): TaskFieldSet {
  if (!isRecord(body)) return EMPTY_SET;
  const values = isRecord(body.values) ? Object.entries(body.values).filter(([, value]) => isValue(value)) : [];
  const labels = Array.isArray(body.labels) ? body.labels.filter(isText) : [];
  return { values: Object.fromEntries(values) as Record<string, FieldValue>, labels };
}

/** The newest set of a task whose event the reader holds no key for. */
const LOCKED = 'locked';

const setsOf = memoize((scope: ScopeEvents): ReadonlyMap<string, TaskFieldSet | typeof LOCKED> => {
  const found = new Map<string, TaskFieldSet | typeof LOCKED>();
  const entries = [...scope.entries.values()]
    .filter(
      (entry) => (entry.status === 'verified' || entry.status === 'locked') && entry.header!.kind === TASK_FIELDS_KIND,
    )
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    found.set(entry.header!.task as string, entry.status === 'verified' ? parseSet(entry.body) : LOCKED);
  }
  return found;
});

/**
 * The values and labels of `task` in workgroup `wg`; null while no `task.fields` of it was read, and while its newest
 * one is locked (the values are unknown then, `selectFieldsLocked`).
 */
export const selectTaskFields =
  (wg: string, task: string) =>
  (state: StoreState): TaskFieldSet | null => {
    const scope = state.events[wg];
    const found = scope === undefined ? undefined : setsOf(scope).get(task);
    return found === undefined || found === LOCKED ? null : found;
  };

/** Whether the newest `task.fields` of `task` is locked (this browser holds no key for it). */
export const selectFieldsLocked =
  (wg: string, task: string) =>
  (state: StoreState): boolean => {
    const scope = state.events[wg];
    return scope !== undefined && setsOf(scope).get(task) === LOCKED;
  };

/**
 * The current set of `task`, read from the hub before an edit: the task's own `task.fields` (filter `task=`), newest
 * first, until one is found or the start is reached – never the bounded workgroup pull. `fields_locked` when the
 * newest one cannot be opened; any failure to read is passed on, so nothing is written over unknown values.
 */
export async function readTaskFields(context: TasksContext, task: TaskRow): Promise<TaskFieldSet> {
  const query = { kinds: [TASK_FIELDS_KIND], task: task.task_id };
  for (let before: number | null = NEWEST; before !== null;) {
    const read = await eventsBefore(context.client, task.wg_id, query, before, PAGE_MAX);
    await context.ingest(task.org_id, task.wg_id, read.events);
    before = read.events.length > 0 ? null : read.nextBefore;
  }
  const state = context.store.getState();
  if (selectFieldsLocked(task.wg_id, task.task_id)(state)) throw new SendError('fields_locked');
  return selectTaskFields(task.wg_id, task.task_id)(state) ?? EMPTY_SET;
}

/** Changes the set of `task`: reads the current one first (`readTaskFields`), then writes the full changed set. */
export async function editTaskFields(
  context: TasksContext,
  task: TaskRow,
  change: (set: TaskFieldSet) => TaskFieldSet,
): Promise<number> {
  writerState(context, task.org_id, task.wg_id);
  return writeTaskFields(context, task, change(await readTaskFields(context, task)));
}

/** Whether `value` is a valid calendar date `YYYY-MM-DD`. */
export function isDate(value: string): boolean {
  const match = DATE_RE.exec(value);
  if (match === null) return false;
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const date = new Date(Date.UTC(year, month - 1, day));
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
}

/** Whether `value` fits the definition (module comment); an archived option still fits. */
export function valueFits(def: FieldDef, value: FieldValue): boolean {
  const options = new Set((def.options ?? []).map((option) => option.id));
  switch (def.type) {
    case 'integer':
      return (
        typeof value === 'number' &&
        Number.isSafeInteger(value) &&
        (def.min === undefined || value >= def.min) &&
        (def.max === undefined || value <= def.max)
      );
    case 'single':
      return typeof value === 'string' && options.has(value);
    case 'multi':
      return Array.isArray(value) && new Set(value).size === value.length && value.every((id) => options.has(id));
    case 'text':
      return typeof value === 'string' && oneLine(value, TEXT_MAX);
    case 'date':
      return typeof value === 'string' && isDate(value);
    default:
      return typeof value === 'boolean';
  }
}

/**
 * The value of a form input for `def` (null: clear the field, also of an archived field, which takes no new value),
 * or `request_invalid` when it does not fit: an integer
 * in its range, an option ID that is not archived, option IDs, a text of 1–1000 characters on one line, a date, or
 * `true`/`false`. `previous` is the task's current value: an archived option it already holds may stay.
 */
export function inputValue(def: FieldDef, raw: string | readonly string[], previous?: FieldValue): FieldValue | null {
  const kept = (id: string) =>
    (def.options ?? []).some((option) => option.id === id && (option.archived !== true || held(previous, id)));
  // an archived field takes no new value; its value can only be cleared
  if (Array.isArray(raw)) {
    if (def.type !== 'multi') invalid();
    if (raw.length === 0) return null;
    if (def.archived === true) invalid();
    if (!raw.every(kept) || new Set(raw).size !== raw.length) invalid();
    return [...raw];
  }
  const text = (raw as string).trim();
  if (text === '') return null;
  if (def.archived === true) invalid();
  let value: FieldValue = text;
  if (def.type === 'integer') value = /^[+-]?\d+$/.test(text) ? Number(text) : NaN;
  if (def.type === 'bool') value = text === 'true' ? true : text === 'false' ? false : NaN;
  if (def.type === 'multi' || (def.type === 'single' && !kept(text))) invalid();
  if (!valueFits(def, value)) invalid();
  return value;
}

const held = (previous: FieldValue | undefined, id: string): boolean =>
  previous === id || (Array.isArray(previous) && previous.includes(id));

/** `set` with the value of `field` replaced (null removes it). */
export function withValue(set: TaskFieldSet, field: string, value: FieldValue | null): TaskFieldSet {
  const values = Object.fromEntries(Object.entries(set.values).filter(([id]) => id !== field));
  return { values: value === null ? values : { ...values, [field]: value }, labels: set.labels };
}

/** `set` with its labels replaced (each once, in the given order). */
export const withLabels = (set: TaskFieldSet, labels: readonly string[]): TaskFieldSet => ({
  values: set.values,
  labels: [...new Set(labels)],
});

/** Whether two sets are equal (the order of the values does not count, the order of the labels does). */
export function sameSet(a: TaskFieldSet, b: TaskFieldSet): boolean {
  const keys = Object.keys(a.values);
  return (
    keys.length === Object.keys(b.values).length &&
    keys.every((key) => JSON.stringify(a.values[key]) === JSON.stringify(b.values[key])) &&
    a.labels.join() === b.labels.join()
  );
}

/**
 * Writes the full set as a new `task.fields` of `task` (a writer of the workgroup), read into the store at once;
 * returns its `scope_seq`. At most 20 labels; a text of at most 1000 characters on one line.
 */
export async function writeTaskFields(context: TasksContext, task: TaskRow, set: TaskFieldSet): Promise<number> {
  writerState(context, task.org_id, task.wg_id);
  const badText = Object.values(set.values).some((value) => typeof value === 'string' && !oneLine(value, TEXT_MAX));
  if (set.labels.length > LABELS_PER_TASK || new Set(set.labels).size !== set.labels.length || badText) invalid();
  const body = { values: set.values, labels: set.labels };
  const event = await sealWg(context, task.org_id, task.wg_id, task.task_id, TASK_FIELDS_KIND, body);
  const answer = await postEvent(context, TASK_FIELDS_KIND, event);
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : null;
  if (!isRecord(result) || result.scope_id !== task.wg_id || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  const seq = result.scope_seq as number;
  await context.ingest(task.org_id, task.wg_id, [{ scope_seq: seq, received_at: null, event }]);
  return seq;
}

/** The paged list of a workgroup's `task.fields` events. */
export const fieldsList = (org: string, wg: string) => ({ org, scope: wg, query: { kinds: [TASK_FIELDS_KIND] } });

/** A task as the readers of its `task.fields` name it. */
export type FieldsTarget = Pick<TaskRow, 'org_id' | 'wg_id' | 'task_id'>;

/**
 * The known set of a task: its newest `task.fields`; the empty set when it has none – its workgroup's `task.fields`
 * list was read to the start (`pullMissing`) and holds none of it; null while unknown (not read so far, or the newest
 * one locked). The one rule of every reader of the bounded pull (the table, the grouping, `loadTaskFields`, the
 * uniqueness check).
 */
export function knownTaskFields(state: StoreState, row: FieldsTarget): TaskFieldSet | null {
  const found = selectTaskFields(row.wg_id, row.task_id)(state);
  if (found !== null || selectFieldsLocked(row.wg_id, row.task_id)(state)) return found;
  return state.pages[pagesKey(fieldsList(row.org_id, row.wg_id))]?.before === null ? EMPTY_SET : null;
}

/** Reads the `task.fields` of `rows` whose set is not known yet (bounded, `pages` pages per workgroup). */
export function loadTaskFields(
  context: TasksContext,
  rows: readonly TitleTarget[],
  pages: number = FIELD_PAGES,
): Promise<void> {
  return pullMissing(context, rows, fieldsList, (row, state) => knownTaskFields(state, row) === null, pages);
}

/** A text compared for uniqueness: trimmed, any case. */
export const uniqueText = (text: string): string => text.trim().toLocaleLowerCase();

/** What the uniqueness check found: the tasks holding the value, and whether every task of the topic was read. */
export interface Holders {
  readonly tasks: readonly string[];
  readonly complete: boolean;
}

/**
 * Reads every task of `topic` in the workgroups `wgs`: every page of each workgroup's list filtered by the topic (to
 * the end), then their `task.fields`; `complete` is false when a list could not be read to the end.
 */
export async function scanTopic(
  context: TasksContext,
  wgs: readonly string[],
  topic: string,
): Promise<{ readonly rows: readonly TaskRow[]; readonly complete: boolean }> {
  const key = filterKey({ topic });
  const state = () => context.store.getState();
  let complete = true;
  for (const wg of wgs) {
    if (taskList(state().tasks, wg, key).status !== 'ready') await loadTasks(context, wg, key);
    // every page to the end; a page that fails or brings no rows ends the reading (incomplete)
    while (taskList(state().tasks, wg, key).nextBefore !== null) {
      if ((await loadTasks(context, wg, key, true)).length === 0) break;
    }
    const list = taskList(state().tasks, wg, key);
    if (list.status !== 'ready' || list.nextBefore !== null) complete = false;
  }
  const rows = wgs.flatMap((wg) => taskList(state().tasks, wg, key).ids.map((id) => state().tasks.tasks[id]!));
  await loadTaskFields(context, rows, Number.MAX_SAFE_INTEGER);
  return { rows, complete };
}

/** A topic of an organization whose tasks are checked for "not unique". */
export interface TopicScope {
  readonly org: string;
  readonly topic: string;
}

/** The topics of `rows` (each once, in the order of the rows). */
export function topicScopes(rows: readonly TaskRow[]): TopicScope[] {
  const seen = new Map<string, TopicScope>();
  for (const row of rows) {
    const topic = taskTopic(row);
    if (topic !== null) seen.set(`${row.org_id}|${topic}`, { org: row.org_id, topic });
  }
  return [...seen.values()];
}

/** The workgroups of `org` the signed-in user reads (none while its log or the user is unknown). */
export function readableOf(state: StoreState, org: string): string[] {
  const log = orgEntry(state.orgs, org).log;
  const user = state.me.userId;
  return log === null || user === null ? [] : readableWorkgroups(log.state, user);
}

/** The unique text fields of a topic. */
const uniqueFields = (state: StoreState, scope: TopicScope): string[] =>
  (selectDefsByTopic(scope.org)(state).get(scope.topic) ?? [])
    .filter((def) => def.type === 'text' && def.unique === true)
    .map((def) => def.id);

/**
 * The topics of `scopes` that have a unique text field, with the workgroups to scan, as one text (`org|topic|wgs`,
 * `;` between): what `scanScopes` reads; the same text while nothing changed.
 */
export const selectScanKey =
  (scopes: readonly TopicScope[]) =>
  (state: StoreState): string =>
    scopes
      .filter((scope) => uniqueFields(state, scope).length > 0)
      .map((scope) => `${scope.org}|${scope.topic}|${readableOf(state, scope.org).join(',')}`)
      .join(';');

/**
 * Scans every topic of a `selectScanKey` text. Never rejects: `scanTopic` records a list that fails in the list and
 * a `task.fields` page that fails leaves those sets unknown (the scan is then incomplete, never an error).
 */
export async function scanScopes(context: TasksContext, key: string): Promise<void> {
  if (key === '') return;
  for (const part of key.split(';')) {
    const [, topic, wgs] = part.split('|');
    await scanTopic(context, wgs === '' ? [] : wgs!.split(','), topic!);
  }
}

/**
 * A selector of the tasks "not unique" as the agent tool computes them: for each topic of `scopes`, independent of
 * any shown column, per unique text field of the topic, the tasks of the topic in every workgroup of its organization
 * the user reads (the topic's lists in the store, read by `scanScopes`) whose value another task of the topic holds
 * too (trimmed, any case). Field ID → tasks; the same map while the found tasks are the same. Create it once per input.
 */
export function selectNotUnique(
  scopes: readonly TopicScope[],
): (state: StoreState) => ReadonlyMap<string, ReadonlySet<string>> {
  let last: { readonly signature: string; readonly found: ReadonlyMap<string, ReadonlySet<string>> } | null = null;
  return (state) => {
    const found = new Map<string, ReadonlySet<string>>();
    for (const scope of scopes) {
      const key = filterKey({ topic: scope.topic });
      const ids = readableOf(state, scope.org).flatMap((wg) =>
        taskList(state.tasks, wg, key).ids.map((id): [string, string] => [wg, id]),
      );
      for (const field of uniqueFields(state, scope)) {
        found.set(field, duplicateTasks(ids.map(([wg, id]) => [id, selectTaskFields(wg, id)(state)?.values[field]])));
      }
    }
    const signature = [...found].map(([field, tasks]) => `${field}:${[...tasks].sort().join(',')}`).join(';');
    if (last === null || last.signature !== signature) last = { signature, found };
    return last.found;
  };
}

/** Every task of a `selectNotUnique` map (any field). */
export const notUniqueTasks = (found: ReadonlyMap<string, ReadonlySet<string>>): ReadonlySet<string> =>
  new Set([...found.values()].flatMap((tasks) => [...tasks]));

/**
 * The tasks of `topic` in the workgroups `wgs` whose value of `field` equals `value` (trimmed, any case), except
 * `task` (`scanTopic`).
 */
export async function findHolders(
  context: TasksContext,
  query: {
    readonly wgs: readonly string[];
    readonly topic: string;
    readonly field: string;
    readonly value: string;
    readonly task: string | null;
  },
): Promise<Holders> {
  const state = () => context.store.getState();
  const scanned = await scanTopic(context, query.wgs, query.topic);
  let complete = scanned.complete;
  const others = scanned.rows.filter((row) => row.task_id !== query.task);
  // a holder's set that is locked, or unknown while its workgroup's `task.fields` were not read to the end (a page
  // failed), leaves the check incomplete
  if (others.some((row) => knownTaskFields(state(), row) === null)) complete = false;
  const wanted = uniqueText(query.value);
  const tasks = others
    .filter((row) => {
      const value = selectTaskFields(row.wg_id, row.task_id)(state())?.values[query.field];
      return typeof value === 'string' && uniqueText(value) === wanted;
    })
    .map((row) => row.task_id);
  return { tasks, complete };
}

/**
 * The check before a unique text is written: `duplicate` when another task of the topic holds the value,
 * `unique_unchecked` when not every task of the topic could be read (a value is never written unchecked).
 */
export async function checkUnique(context: TasksContext, query: Parameters<typeof findHolders>[1]): Promise<void> {
  const holders = await findHolders(context, query);
  if (holders.tasks.length > 0) throw new SendError('duplicate');
  if (!holders.complete) throw new SendError('unique_unchecked');
}

/** The tasks among `values` (task ID → value) whose text another of them holds too (trimmed, any case). */
export function duplicateTasks(values: Iterable<readonly [string, unknown]>): ReadonlySet<string> {
  const byText = new Map<string, string[]>();
  for (const [task, value] of values) {
    if (typeof value !== 'string' || value.trim() === '') continue;
    const text = uniqueText(value);
    byText.set(text, [...(byText.get(text) ?? []), task]);
  }
  return new Set([...byText.values()].filter((tasks) => tasks.length > 1).flat());
}

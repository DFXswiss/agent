// Custom fields per topic and labels per task (ADR-455 sections 2 and 3).
//
// - Definitions: the org-scope kind `topic.fields` (`ref` = the topic ID, sealed under the org key, any member writes
//   it, `org-events.ts`). The body is the full set `{fields: [...]}`; the newest verified event of a topic wins
//   (`selectFieldDefs`). A field or option is never removed, only `archived`; IDs carry the meaning, so a rename keeps
//   every value. `checkDefs` holds the limits: names 1–60 characters on one line, unique in the topic (any case), at
//   most 50 fields, 50 options per field and 400 in the topic, option labels 1–60 characters and unique in the field (any case), `min` ≤ `max`.
// - Values and labels of a task: the task-level kind `task.fields` (workgroup scope, the rule of `task.meta`). The body
//   is the full current set `{values: {<field id>: value}, labels: [<label id>]}`; the newest one of a task wins
//   (`selectTaskFields`; a locked newest one, or one this client cannot read completely, `setComplete`, leaves the
//   values unknown, `selectFieldsLocked`; newest definitions not read completely refuse a write, `defsComplete`, so
//   nothing of another or newer client is dropped silently) and writers send the full
//   set every time. An edit reads the task's own newest `task.fields` first (`editTaskFields`, `readTaskFields`) and
//   writes nothing while it is unknown or locked; the edits of one task run one at a time, each on a fresh read, and a
//   label edit applies only the user's additions and removals (`withLabelChanges`). Definitions and labels of the
//   organization are changed the same way: only the user's change is applied over the newest version read from the hub
//   (`mergeDefs`, `writeLabel`). The values belong to the task, not to its topic: a value of a field the current topic
//   does not define stays.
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
//   rows still unknown after the bounded pages are read one by one (`task=`); `knownTaskFields` is what they know: a
//   task without any `task.fields` is known as empty once its workgroup's list or its own was read to the start.
import { isUuid7, uuid7 } from '../encoding/ids';
import { NEWEST, PAGE_MAX } from '../net/pages';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { EventEntry, ScopeEvents } from '../store/slices/events';
import type { TaskRow } from '../store/slices/tasks';
import { taskList } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { filterKey } from './filters';
import { loadTasks, pullMissing, type TitleTarget } from './list';
import {
  changeOrgEvent,
  loadKindToStart,
  newestByRef,
  postEvent,
  readEvents,
  readRefs,
  refEntries,
  refLocked,
  settled,
} from './org-events';
import { readableWorkgroups } from './overview';
import { type PagedList, pagesKey } from './paged-list';
import { setPage } from '../store/slices/pages';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from './pull';
import { queued } from './queue';
import { sealWg, SendError } from './send';
import { taskTopic, writerState } from './tickets';

export const TOPIC_FIELDS_KIND = 'topic.fields';
export const TASK_FIELDS_KIND = 'task.fields';
export const FIELD_TYPES = ['integer', 'single', 'multi', 'text', 'date', 'bool'] as const;
export type FieldType = (typeof FIELD_TYPES)[number];
export const FIELD_NAME_MAX = 60;
export const OPTION_LABEL_MAX = 60;
// The bounds keep the largest body below the 256 KiB ciphertext limit of the event kinds (`max_ct_bytes`), with a
// character escaped as `\u0001` (6 bytes) the worst case: a `topic.fields` of 50 fields and 400 options about 197 000
// bytes, a `task.fields` of 50 texts of 500 characters about 153 000 bytes (TICKETS decision 2; the agent tool's
// `customfields.py` has the same numbers).
export const FIELDS_MAX = 50;
export const OPTIONS_MAX = 50;
/** At most this many options in all fields of a topic together (a rule of the clients, `options_too_many`). */
export const TOPIC_OPTIONS_MAX = 400;
export const TEXT_MAX = 500;
export const LABELS_PER_TASK = 20;
/** At most this many values in one `task.fields` (a task keeps the values of the topics it moved through). */
export const VALUES_MAX = 50;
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
/** The characters of a text as the contract counts them (code points, as JSON Schema and the agent tool). */
export const codePoints = (text: string): number => [...text].length;
/**
 * `text` cut to at most `max` code points – what an input takes as it is typed or pasted (a browser's `maxLength` counts
 * UTF-16 units: it would take only half of a name of astral characters the contract allows).
 */
export const cutCodePoints = (text: string, max: number): string =>
  codePoints(text) <= max ? text : [...text].slice(0, max).join('');
const oneLine = (text: string, max: number): boolean =>
  text.length >= 1 && codePoints(text) <= max && !/[\r\n]/.test(text);
const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
/** Whether every key of `value` is one of `keys` (the contract's `additionalProperties: false`). */
const onlyKeys = (value: Readonly<Record<string, unknown>>, keys: ReadonlySet<string>): boolean =>
  Object.keys(value).every((key) => keys.has(key));

/** The keys of `ticket_field_option`, and of a field definition by its type (`ticket_field_*`). */
const OPTION_KEYS: ReadonlySet<string> = new Set(['id', 'label', 'archived']);
const FIELD_KEYS: Readonly<Record<FieldType, ReadonlySet<string>>> = {
  integer: new Set(['id', 'name', 'type', 'min', 'max', 'archived']),
  single: new Set(['id', 'name', 'type', 'options', 'archived']),
  multi: new Set(['id', 'name', 'type', 'options', 'archived']),
  text: new Set(['id', 'name', 'type', 'unique', 'archived']),
  date: new Set(['id', 'name', 'type', 'archived']),
  bool: new Set(['id', 'name', 'type', 'archived']),
};

function parseOption(value: unknown): FieldOption | null {
  if (!isRecord(value) || !isUuid7(value.id) || !isText(value.label) || !optionalFlag(value.archived)) return null;
  return { id: value.id, label: value.label, ...(value.archived === true && { archived: true }) };
}

/** A field definition of a body, or null when malformed (left out by the reader). */
export function parseField(value: unknown): FieldDef | null {
  if (!isRecord(value) || !isUuid7(value.id) || !isText(value.name) || !isType(value.type)) return null;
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

/** Whether an option fits `ticket_field_option` whole, as the agent tool reads it (`_checked_option`). */
const optionComplete = (value: unknown): boolean =>
  isRecord(value) &&
  onlyKeys(value, OPTION_KEYS) &&
  parseOption(value) !== null &&
  oneLine(value.label as string, OPTION_LABEL_MAX);

/**
 * Whether a field definition fits the contract whole, as the agent tool reads it (`checked_field` without `strict`):
 * a UUIDv7, a name of 1–60 characters on one line, a known type with only the keys of that type, a range of safe
 * integers only on an integer field, `unique` only on a text field, at most 50 complete options (none is allowed) only on a choice field,
 * the flags booleans.
 */
function fieldComplete(value: unknown): boolean {
  const field = parseField(value);
  if (field === null || !isRecord(value)) return false;
  if (!onlyKeys(value, FIELD_KEYS[field.type]) || !oneLine(field.name, FIELD_NAME_MAX)) return false;
  if (field.options === undefined) return true;
  const options = value.options as unknown[];
  return options.length <= OPTIONS_MAX && options.every(optionComplete);
}

/**
 * Whether a `topic.fields` body is read completely, as the agent tool reads it (`stored_definitions`): only the key
 * `fields`, at most 50 of them, each complete (`fieldComplete`). The readers take the newest complete version of a
 * topic, as the tool does; a writer never builds on newest definitions that are not complete (`definitions_locked`): it
 * would write them without what it could not read – a key or a type a newer client added, say (`writeFieldDefs`).
 */
export const defsComplete = (body: unknown): boolean =>
  isRecord(body) &&
  onlyKeys(body, DEFS_KEYS) &&
  Array.isArray(body.fields) &&
  body.fields.length <= FIELDS_MAX &&
  body.fields.every(fieldComplete);

const DEFS_KEYS: ReadonlySet<string> = new Set(['fields']);
const defsOfEntry = memoize((entry: EventEntry): readonly FieldDef[] => parseDefs(entry.body));
const NO_DEFS: readonly FieldDef[] = [];

/** Topic ID → the definitions of its newest complete `topic.fields` (the agent tool's `newest_definitions`). */
const defsByTopic = memoize(
  (byRef: ReadonlyMap<string, readonly EventEntry[]>): ReadonlyMap<string, readonly FieldDef[]> =>
    new Map(
      [...byRef].flatMap(([topic, entries]): [string, readonly FieldDef[]][] => {
        const complete = entries.findLast((entry) => defsComplete(entry.body));
        return complete === undefined ? [] : [[topic, defsOfEntry(complete)]];
      }),
    ),
);
const NO_TOPICS: ReadonlyMap<string, readonly FieldDef[]> = new Map();

/** Topic ID → its field definitions in `org` (the newest verified `topic.fields` of each topic). */
export const selectDefsByTopic =
  (org: string) =>
  (state: StoreState): ReadonlyMap<string, readonly FieldDef[]> => {
    const scope = state.events[org];
    return scope === undefined ? NO_TOPICS : defsByTopic(refEntries(scope, TOPIC_FIELDS_KIND));
  };

/** The field definitions of `topic` in `org` (empty while none is read). */
export const selectFieldDefs =
  (org: string, topic: string) =>
  (state: StoreState): readonly FieldDef[] =>
    selectDefsByTopic(org)(state).get(topic) ?? NO_DEFS;

/** Reads the field definitions of every topic of `org`, newest first to the start (`loadKindToStart`). */
export function loadFieldDefs(context: TasksContext, org: string): Promise<number> {
  return loadKindToStart(context, org, TOPIC_FIELDS_KIND);
}

function invalid(): never {
  throw new SendError('request_invalid');
}

function checkOption(option: FieldOption): FieldOption {
  const label = stripped(option.label);
  if (!isUuid7(option.id) || !oneLine(label, OPTION_LABEL_MAX)) invalid();
  return { id: option.id, label, ...(option.archived === true && { archived: true }) };
}

/** The definitions as written (trimmed), or `request_invalid` (module comment). */
export function checkDefs(defs: readonly FieldDef[]): FieldDef[] {
  if (defs.length > FIELDS_MAX) invalid();
  // the options of all fields together (the agent tool's `options_too_many`): the body stays below `max_ct_bytes`
  if (defs.reduce((sum, def) => sum + (def.options?.length ?? 0), 0) > TOPIC_OPTIONS_MAX) {
    throw new SendError('options_too_many');
  }
  const names = new Set<string>();
  const ids = new Set<string>();
  return defs.map((def) => {
    const name = stripped(def.name);
    const key = folded(name);
    if (!isUuid7(def.id) || ids.has(def.id) || !oneLine(name, FIELD_NAME_MAX) || names.has(key)) invalid();
    if (!isType(def.type)) invalid();
    names.add(key);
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
      const labels = new Set(options.map((option) => folded(option.label)));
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

const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);

/** `newest` with the properties the user changed from `base` to `draft` (the others stay as `newest` has them). */
function changedProps<T extends object>(newest: T, base: T, draft: T, skip: readonly string[]): T {
  const merged = { ...newest } as Record<string, unknown>;
  const keys = new Set([...Object.keys(base), ...Object.keys(draft)].filter((key) => !skip.includes(key)));
  for (const key of keys) {
    const before = (base as Record<string, unknown>)[key];
    const after = (draft as Record<string, unknown>)[key];
    if (same(before, after)) continue;
    if (after === undefined) delete merged[key];
    else merged[key] = after;
  }
  return merged as T;
}

/**
 * The user's change of the definitions (`base`: what the dialog started from, `draft`: what it holds now) applied to
 * the `newest` definitions, by field and option ID: a field or option the user did not touch stays as `newest` has it,
 * of a touched one only the changed properties are taken, new fields and options are added; nothing of `newest` is
 * left out. So a change someone else saved meanwhile stays.
 */
export function mergeDefs(
  newest: readonly FieldDef[],
  base: readonly FieldDef[],
  draft: readonly FieldDef[],
): FieldDef[] {
  const byId = <T extends { readonly id: string }>(items: readonly T[] | undefined) =>
    new Map((items ?? []).map((item) => [item.id, item]));
  const bases = byId(base);
  const drafts = byId(draft);
  const mergeField = (stored: FieldDef): FieldDef => {
    const before = bases.get(stored.id);
    const after = drafts.get(stored.id);
    if (before === undefined || after === undefined || same(before, after)) return stored;
    const field = changedProps(stored, before, after, ['id', 'type', 'options']);
    if (stored.options === undefined) return field;
    const beforeOptions = byId(before.options);
    const afterOptions = after.options ?? [];
    const options = stored.options.map((option) => {
      const was = beforeOptions.get(option.id);
      const now = afterOptions.find((item) => item.id === option.id);
      return was === undefined || now === undefined ? option : changedProps(option, was, now, ['id']);
    });
    const known = new Set(options.map((option) => option.id));
    const added = afterOptions.filter((option) => !beforeOptions.has(option.id) && !known.has(option.id));
    return { ...field, options: [...options, ...added] };
  };
  const merged = newest.map(mergeField);
  const known = new Set(newest.map((field) => field.id));
  return [...merged, ...draft.filter((field) => !bases.has(field.id) && !known.has(field.id))];
}

/**
 * Writes the definitions of `topic` (a newer `topic.fields`); any member of the org. The topic's newest definitions are
 * read from the hub first (`changeOrgEvent`, never the bounded pull) and only the user's change from `base` to `draft`
 * is applied to them (`mergeDefs`): every stored field stays, with its type (a change would drop its options, range or
 * unique mark) and every one of its options (an option is archived, never removed). Definitions that do not pass
 * `checkDefs` are `request_invalid`; newest definitions that are locked or not read completely (`defsComplete`, a
 * malformed field or option, or a type this client does not know) are `definitions_locked`, as in the agent tool.
 */
export async function writeFieldDefs(
  context: TasksContext,
  org: string,
  topic: string,
  base: readonly FieldDef[],
  draft: readonly FieldDef[],
): Promise<void> {
  checkDefs(draft);
  await changeOrgEvent(context, org, TOPIC_FIELDS_KIND, topic, (state) => {
    const scope = state.events[org];
    const newest = scope === undefined ? undefined : newestByRef(scope, TOPIC_FIELDS_KIND).get(topic);
    // newest definitions not read completely are like locked ones: nothing is written over what could not be read
    if (newest !== undefined && !defsComplete(newest.body)) throw new SendError('definitions_locked');
    return { fields: checkDefs(mergeDefs(selectFieldDefs(org, topic)(state), base, draft)) };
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

/**
 * A value of the contract's forms (the agent tool's `stored_value`): a safe integer, a text of 1–500 characters on one
 * line (an option ID, a text or a date), at most 50 option IDs (UUIDv7), or a boolean.
 */
const isValue = (value: unknown): value is FieldValue =>
  Number.isSafeInteger(value) ||
  (typeof value === 'string' && oneLine(value, TEXT_MAX)) ||
  typeof value === 'boolean' ||
  (Array.isArray(value) && value.length <= OPTIONS_MAX && value.every(isUuid7));

/** The set of a `task.fields` body (values of keys that are no field ID, malformed values and labels left out). */
export function parseSet(body: unknown): TaskFieldSet {
  if (!isRecord(body)) return EMPTY_SET;
  const values = isRecord(body.values)
    ? Object.entries(body.values).filter(([key, value]) => isUuid7(key) && isValue(value))
    : [];
  const labels = Array.isArray(body.labels) ? body.labels.filter(isUuid7) : [];
  // without a prototype: a key of another client (`constructor`, `toString`) reads only when the body holds it
  const record = Object.assign(Object.create(null) as Record<string, FieldValue>, Object.fromEntries(values));
  return { values: record, labels };
}

const SET_KEYS: ReadonlySet<string> = new Set(['values', 'labels']);

/**
 * Whether a `task.fields` body fits the contract whole, as the agent tool reads it (`stored_values`): exactly `values`
 * and `labels`, at most 50 values of field IDs (UUIDv7) in the contract's forms (`isValue`), at most 20 label IDs. A
 * newest set that does not is treated like a locked one (shown as locked, never written over: `readTaskFields` refuses
 * with `fields_locked`), as in the agent tool – nothing of another or newer client is dropped silently.
 */
export const setComplete = (body: unknown): boolean =>
  isRecord(body) &&
  onlyKeys(body, SET_KEYS) &&
  isRecord(body.values) &&
  Array.isArray(body.labels) &&
  Object.keys(body.values).length <= VALUES_MAX &&
  Object.entries(body.values).every(([key, value]) => isUuid7(key) && isValue(value)) &&
  body.labels.length <= LABELS_PER_TASK &&
  body.labels.every(isUuid7);

/** The newest set of a task whose event the reader holds no key for, or that it cannot read completely. */
const LOCKED = 'locked';

const setsOf = memoize((scope: ScopeEvents): ReadonlyMap<string, TaskFieldSet | typeof LOCKED> => {
  const found = new Map<string, TaskFieldSet | typeof LOCKED>();
  const entries = [...scope.entries.values()]
    .filter(
      (entry) => (entry.status === 'verified' || entry.status === 'locked') && entry.header!.kind === TASK_FIELDS_KIND,
    )
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    const readable = entry.status === 'verified' && setComplete(entry.body);
    found.set(entry.header!.task as string, readable ? parseSet(entry.body) : LOCKED);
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

/** Whether the newest `task.fields` of `task` is locked (this browser holds no key for it, or `setComplete` is false). */
export const selectFieldsLocked =
  (wg: string, task: string) =>
  (state: StoreState): boolean => {
    const scope = state.events[wg];
    return scope !== undefined && setsOf(scope).get(task) === LOCKED;
  };

/**
 * The current set of `task`, read from the hub before an edit: the task's own `task.fields` (filter `task=`), newest
 * first, until one is found or the start is reached – never the bounded workgroup pull. `fields_locked` when the
 * newest one cannot be opened; any failure to read is passed on, so nothing is written over unknown values. An answer
 * after a sign-out enters nothing and is `unauthorized` (the set would be read from the next person's store).
 */
export async function readTaskFields(context: TasksContext, task: FieldsTarget): Promise<TaskFieldSet> {
  const generation = context.store.generation;
  const query = { kinds: [TASK_FIELDS_KIND], task: task.task_id };
  let found = false;
  for (let before: number | null = NEWEST; before !== null;) {
    const read = await readEvents(context, task.wg_id, query, before, PAGE_MAX);
    // an answer after a sign-out writes nothing into the next person's store
    if (context.store.generation !== generation) throw new SendError('unauthorized');
    await context.ingest(task.org_id, task.wg_id, read.events);
    // a sign-out while the page entered the store: nothing is judged or built on the next person's store
    if (context.store.generation !== generation) throw new SendError('unauthorized');
    found = read.events.length > 0;
    // the newest event read must have verified (or be locked): one that did not leaves the current set unknown, and
    // nothing is built on an older one or on none (`fields_locked`)
    if (found && !settled(context.store.getState(), task.wg_id, read.events.at(-1)!.scope_seq)) {
      throw new SendError('fields_locked');
    }
    before = found ? null : read.nextBefore;
  }
  // read to the start without any: the task has no set (known as empty, `knownTaskFields`)
  if (!found) {
    const list = taskFieldsList(task);
    setPage(context.store, pagesKey(list), {
      status: 'ready',
      list: { scope: list.scope, query: list.query },
      before: null,
    });
  }
  const state = context.store.getState();
  if (selectFieldsLocked(task.wg_id, task.task_id)(state)) throw new SendError('fields_locked');
  return selectTaskFields(task.wg_id, task.task_id)(state) ?? EMPTY_SET;
}

/** The paged list of one task's own `task.fields` (its `before` null: read to the start without finding one). */
const taskFieldsList = (task: FieldsTarget) => ({
  org: task.org_id,
  scope: task.wg_id,
  query: { kinds: [TASK_FIELDS_KIND], task: task.task_id },
});

/**
 * Changes the set of `task`: reads the current one first (`readTaskFields`), then writes the full changed set. Edits of
 * one task run one at a time, each on a fresh read after the one before was written: two quick edits (a value and a
 * label, two cells) never write over each other.
 */
export function editTaskFields(
  context: TasksContext,
  task: TaskRow,
  change: (set: TaskFieldSet) => TaskFieldSet,
): Promise<number> {
  return queued(context.store, `fields ${task.task_id}`, async () => {
    writerState(context, task.org_id, task.wg_id);
    return writeTaskFields(context, task, change(await readTaskFields(context, task)));
  });
}

/**
 * `set` with the labels the user added (in `after`, not in `before`) and removed (in `before`, not in `after`) – applied
 * to the fresh set, so a label someone else set meanwhile stays.
 */
export function withLabelChanges(set: TaskFieldSet, before: readonly string[], after: readonly string[]): TaskFieldSet {
  const removed = new Set(before.filter((id) => !after.includes(id)));
  const added = after.filter((id) => !before.includes(id));
  return withLabels(set, [...set.labels.filter((id) => !removed.has(id)), ...added]);
}

/** Whether `value` is a valid calendar date `YYYY-MM-DD`. */
export function isDate(value: string): boolean {
  const match = DATE_RE.exec(value);
  if (match === null) return false;
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  // the years 0001-9999 as the agent tool's `date.fromisoformat` (`Date.UTC` would read 0001-0099 as 1901-1999)
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day);
  return year >= 1 && date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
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
      // an option named twice still fits (the agent tool's `fits`); a new input names each once (`inputValue`)
      return Array.isArray(value) && value.every((id) => options.has(id));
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
 * in its range, an option ID that is not archived, option IDs, a text of 1–500 characters on one line, a date, or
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
    if (!raw.every(kept)) invalid();
    return [...new Set(raw)]; // each option once, as the agent tool's `--field` makes it
  }
  const text = stripped(raw as string);
  if (text === '') return null;
  if (def.archived === true) invalid();
  let value: FieldValue = text;
  // the one form of an integer in both clients (the agent tool's `INTEGER_TEXT`): ASCII digits with an optional sign,
  // also `5.0` as a spreadsheet writes it
  if (def.type === 'integer') value = /^[+-]?[0-9]+(\.0+)?$/.test(text) ? Number(text) : NaN;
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
 * Writes the full set as a new `task.fields` of `task` (a writer of the workgroup), read into the store at once (not
 * after a sign-out); returns its `scope_seq`. More than 50 values are `values_too_many`, more than 20 labels `labels_too_many` (the
 * contract's bounds, as the agent tool refuses them before writing), a text value of more than 500 characters or
 * several lines (also one the set held already) `text_invalid`, a label twice `request_invalid`.
 */
export async function writeTaskFields(context: TasksContext, task: TaskRow, set: TaskFieldSet): Promise<number> {
  const generation = context.store.generation;
  writerState(context, task.org_id, task.wg_id);
  if (Object.keys(set.values).length > VALUES_MAX) throw new SendError('values_too_many');
  if (set.labels.length > LABELS_PER_TASK) throw new SendError('labels_too_many');
  if (Object.values(set.values).some((value) => typeof value === 'string' && !oneLine(value, TEXT_MAX))) {
    throw new SendError('text_invalid');
  }
  if (new Set(set.labels).size !== set.labels.length) invalid();
  // every ID of the contract is a UUIDv7 (`common.json#/$defs/uuid`): field IDs, option IDs, label IDs
  const ids = Object.entries(set.values).every(
    ([key, value]) => isUuid7(key) && (!Array.isArray(value) || value.every(isUuid7)),
  );
  if (!ids || !set.labels.every(isUuid7)) invalid();
  const body = { values: set.values, labels: set.labels };
  const event = await sealWg(context, task.org_id, task.wg_id, task.task_id, TASK_FIELDS_KIND, body);
  const answer = await postEvent(context, TASK_FIELDS_KIND, event);
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : null;
  if (!isRecord(result) || result.scope_id !== task.wg_id || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  const seq = result.scope_seq as number;
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return seq;
  await context.ingest(task.org_id, task.wg_id, [{ scope_seq: seq, received_at: null, event }]);
  return seq;
}

/** The paged list of a workgroup's `task.fields` events. */
export const fieldsList = (org: string, wg: string) => ({ org, scope: wg, query: { kinds: [TASK_FIELDS_KIND] } });

/** A task as the readers of its `task.fields` name it. */
export type FieldsTarget = Pick<TaskRow, 'org_id' | 'wg_id' | 'task_id'>;

/**
 * The known set of a task: its newest `task.fields`; the empty set when it has none – its workgroup's `task.fields`
 * list (`pullMissing`) or its own (`readTaskFields`) was read to the start and holds none of it; null while unknown
 * (not read so far, or the newest one locked). The one rule of every reader of the bounded pull (the table, the grouping, `loadTaskFields`, the
 * uniqueness check).
 */
export function knownTaskFields(state: StoreState, row: FieldsTarget): TaskFieldSet | null {
  const found = selectTaskFields(row.wg_id, row.task_id)(state);
  if (found !== null || selectFieldsLocked(row.wg_id, row.task_id)(state)) return found;
  const readToStart = (list: PagedList) => state.pages[pagesKey(list)]?.before === null;
  // the workgroup's list, or the task's own list (`readTaskFields`), read to the start without a set of it
  return readToStart(fieldsList(row.org_id, row.wg_id)) || readToStart(taskFieldsList(row)) ? EMPTY_SET : null;
}

/** Reads of one task's own `task.fields` running per store and task (`loadTaskFields`). */
const ownReads = new WeakMap<object, Map<string, Promise<void>>>();

/** Own reads of single tasks at a time (`loadTaskFields`). */
const OWN_READS_AT_ONCE = 8;

/**
 * Reads the `task.fields` of `rows` whose set is not known yet: the workgroup's pages first (bounded, `pages` pages per
 * workgroup), then each row still unknown on its own (`task=`, newest first until its newest set or the start,
 * `readTaskFields`), 8 at a time – so a row beyond the bounded pages shows its values, never "Loading …" for good. A
 * failed own read leaves that set unknown for the next call.
 */
export async function loadTaskFields(
  context: TasksContext,
  rows: readonly TitleTarget[],
  pages: number = FIELD_PAGES,
): Promise<void> {
  // unknown after the workgroup's pages were read (a list whose first page failed is left for the next call)
  const unknown = (row: FieldsTarget, state: StoreState) =>
    knownTaskFields(state, row) === null &&
    !selectFieldsLocked(row.wg_id, row.task_id)(state) &&
    state.pages[pagesKey(fieldsList(row.org_id, row.wg_id))] !== undefined;
  await pullMissing(context, rows, fieldsList, (row, state) => knownTaskFields(state, row) === null, pages);
  const left = rows.filter((row) => unknown(row, context.store.getState()));
  const running = ownReads.get(context.store) ?? new Map<string, Promise<void>>();
  ownReads.set(context.store, running);
  const readOwn = (row: FieldsTarget): Promise<void> => {
    const known = running.get(row.task_id);
    if (known !== undefined) return known;
    const read = readTaskFields(context, row).then(
      () => undefined,
      () => undefined,
    );
    running.set(row.task_id, read);
    return read.finally(() => running.delete(row.task_id));
  };
  for (let start = 0; start < left.length; start += OWN_READS_AT_ONCE) {
    await Promise.all(
      left
        .slice(start, start + OWN_READS_AT_ONCE)
        .filter((row) => unknown(row, context.store.getState()))
        .map(readOwn),
    );
  }
}

/** The white space Python's `str.strip()` removes (`str.isspace`): also U+0085 and U+001C–U+001F, never U+FEFF. */
const SPACE = '[\\t\\n\\v\\f\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]';
const EDGE_SPACE = new RegExp(`^${SPACE}+|${SPACE}+$`, 'g');

/**
 * The form names, labels and unique texts are compared in: trimmed of exactly the white space the agent tool's
 * `strip()` removes (`EDGE_SPACE`; JavaScript's `trim()` would also remove U+FEFF and keep U+0085), any case by the
 * locale-independent `toLowerCase()` – the tool's `lower()` – so `STRASSE` and `straße` stay different in both
 * (ADR-455 section 2).
 */
export const folded = (text: string): string => stripped(text).toLowerCase();

/**
 * A text trimmed of exactly the white space the agent tool's `strip()` removes (`EDGE_SPACE`): the one trim of every
 * name, label, option, search and filter text the web writes or compares (ADR-455 section 2), never JavaScript's
 * `trim()`.
 */
export function stripped(text: string): string {
  return text.replace(EDGE_SPACE, '');
}

/**
 * Two texts in the order of their code points (the agent tool's order of `str`; JavaScript's `<` compares UTF-16 code
 * units, which puts a character beyond U+FFFF before U+E000–U+FFFF): negative, zero or positive.
 */
export function byCodePoints(a: string, b: string): number {
  const [left, right] = [[...a], [...b]];
  for (let index = 0; index < Math.min(left.length, right.length); index += 1) {
    const difference = left[index]!.codePointAt(0)! - right[index]!.codePointAt(0)!;
    if (difference !== 0) return Math.sign(difference);
  }
  return Math.sign(left.length - right.length);
}

/**
 * The one form of an integer bound in both clients (the agent tool's `INTEGER_BOUND` of `--min`/`--max`): ASCII digits
 * with an optional sign, untrimmed – never ` 12 `, `1_000`, `1.0`, `1e3` or digits of another script. A value typed
 * into an integer field has its own form (the tool's `INTEGER_TEXT`, which also takes `5.0`; `inputValue`).
 */
export const INTEGER_BOUND = /^[+-]?[0-9]+$/;

/**
 * An integer bound of the fields form: undefined for an empty text (no bound), null for a text that is no integer
 * in the form `INTEGER_BOUND` (`1e3`, `0x10`, ` 12 `, `1.5`) or beyond the safe integers, else its number.
 */
export function integerBound(text: string): number | null | undefined {
  if (text === '') return undefined;
  if (!INTEGER_BOUND.test(text)) return null;
  const value = Number(text);
  return Number.isSafeInteger(value) ? value : null;
}

/** A text compared for uniqueness (`folded`). */
export const uniqueText = folded;

/** What the uniqueness check found: the tasks holding the value, and whether every task of the topic was read. */
export interface Holders {
  readonly tasks: readonly string[];
  readonly complete: boolean;
}

/** A signal that is never aborted: the default of a scan nobody stops. */
const NOT_STOPPED = new AbortController().signal;

/**
 * Reads every task of `topic` in the workgroups `wgs`: every page of each workgroup's list filtered by the topic (to
 * the end), then their `task.fields`; `complete` is false when a list could not be read to the end. `signal` stops the
 * scan (its screen is gone, or its inputs changed): no further page and no `task.fields` are read, also not after a
 * wait for another load, and the scan is incomplete.
 */
export async function scanTopic(
  context: TasksContext,
  wgs: readonly string[],
  topic: string,
  signal: AbortSignal = NOT_STOPPED,
): Promise<{ readonly rows: readonly TaskRow[]; readonly complete: boolean }> {
  const key = filterKey({ topic });
  const state = () => context.store.getState();
  const list = (wg: string) => taskList(state().tasks, wg, key);
  // a load of the same list that runs already (the table's, another scan's) is waited for, never counted as unread;
  // the state is checked again after each wait (another load may have started meanwhile); a stop ends the wait
  const generation = context.store.generation;
  const loading = (wg: string) =>
    !signal.aborted && context.store.generation === generation && list(wg).status === 'loading';
  const changed = () =>
    new Promise<void>((resolve) => {
      const done = () => {
        unsubscribe();
        signal.removeEventListener('abort', done);
        resolve();
      };
      const unsubscribe = context.store.subscribe(done);
      signal.addEventListener('abort', done);
    });
  let complete = true;
  for (const wg of wgs) {
    while (loading(wg)) await changed();
    if (!signal.aborted && list(wg).status !== 'ready') await loadTasks(context, wg, key);
    // every page to the end, decided on the list's state, not on the rows of a page: an empty page with a further
    // cursor reads on; a page that failed (`loadTasks` records `error` and returns no rows) or did not move the cursor
    // (a load dropped by a newer generation) ends the reading (incomplete)
    for (;;) {
      while (loading(wg)) await changed();
      if (signal.aborted || list(wg).status !== 'ready' || list(wg).nextBefore === null) break;
      const cursor = list(wg).nextBefore;
      await loadTasks(context, wg, key, true);
      if (!loading(wg) && list(wg).status === 'ready' && list(wg).nextBefore === cursor) break;
    }
    if (signal.aborted || list(wg).status !== 'ready' || list(wg).nextBefore !== null) complete = false;
  }
  const rows = wgs.flatMap((wg) => list(wg).ids.map((id) => state().tasks.tasks[id]!));
  if (!signal.aborted) await loadTaskFields(context, rows, Number.MAX_SAFE_INTEGER);
  return { rows, complete: complete && !signal.aborted };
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
 * Scans every topic of a `selectScanKey` text; true when every task of every topic and every set of them was read.
 * Never rejects: a list that fails is recorded in the list, a `task.fields` read that fails leaves those sets unknown,
 * and either makes the scan incomplete (false) – never "no holder" ("not unique" is then unknown for some tasks).
 * `signal` stops it between two reads (`scanTopic`); a stopped scan is incomplete.
 */
export async function scanScopes(context: TasksContext, key: string, signal?: AbortSignal): Promise<boolean> {
  let complete = true;
  for (const part of key === '' ? [] : key.split(';')) {
    if (signal?.aborted === true) return false;
    const [, topic, wgs] = part.split('|');
    const scanned = await scanTopic(context, wgs === '' ? [] : wgs!.split(','), topic!, signal);
    const state = context.store.getState();
    if (!scanned.complete || scanned.rows.some((row) => knownTaskFields(state, row) === null)) complete = false;
  }
  return complete;
}

/**
 * A selector of the tasks "not unique" as the agent tool computes them: for each topic of `scopes`, independent of
 * any shown column, per unique text field of the topic, the tasks of the topic in every workgroup of its organization
 * the user reads (the topic's lists in the store, read by `scanScopes`) whose value another task of the topic holds
 * too (trimmed, any case). Field ID → tasks (`found`). A task whose set is unknown – locked, or not read – holds no
 * value here and is counted in `unchecked` (unknown, never "no value"; the tool's `unchecked`). The same answer while
 * the found tasks and the count are the same. Create it once per input.
 */
export function selectNotUnique(scopes: readonly TopicScope[]): (state: StoreState) => NotUnique {
  let last: { readonly signature: string; readonly answer: NotUnique } | null = null;
  return (state) => {
    const found = new Map<string, ReadonlySet<string>>();
    const unknown = new Set<string>();
    for (const scope of scopes) {
      const fields = uniqueFields(state, scope);
      if (fields.length === 0) continue;
      const key = filterKey({ topic: scope.topic });
      const sets = readableOf(state, scope.org).flatMap((wg) =>
        taskList(state.tasks, wg, key).ids.map((id): [string, TaskFieldSet | null] => {
          const set = knownTaskFields(state, { org_id: scope.org, wg_id: wg, task_id: id });
          if (set === null) unknown.add(id);
          return [id, set];
        }),
      );
      for (const field of fields) found.set(field, duplicateTasks(sets.map(([id, set]) => [id, set?.values[field]])));
    }
    const signature =
      [...found].map(([field, tasks]) => `${field}:${[...tasks].sort().join(',')}`).join(';') + `#${unknown.size}`;
    if (last === null || last.signature !== signature) last = { signature, answer: { found, unchecked: unknown.size } };
    return last.answer;
  };
}

/** What `selectNotUnique` finds: field ID → tasks "not unique", and the tasks whose set is unknown (`unchecked`). */
export interface NotUnique {
  readonly found: ReadonlyMap<string, ReadonlySet<string>>;
  readonly unchecked: number;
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

/**
 * The check before `task` moves into `topic` (null: out of every topic, nothing to check; the same topic: none): the
 * task keeps its values, so each unique text field of the target topic it holds a text of is checked against the
 * tasks of that topic (`checkUnique`: `duplicate`, `unique_unchecked`). Only when the target topic has a unique text
 * field are the task's own values read (`readTaskFields`); values that cannot be opened then cannot be checked
 * (`unique_unchecked`) – the rule of the agent tool's `task edit --topic`.
 */
export async function checkMove(context: TasksContext, task: TaskRow, topic: string | null): Promise<void> {
  if (topic === null || topic === taskTopic(task)) return;
  // the target topic's newest definitions read from the hub, never decided on the bounded pull; newest definitions
  // that cannot be read (locked, not verified, not complete) may hold a unique field: the move cannot be checked
  try {
    await readRefs(context, task.org_id, TOPIC_FIELDS_KIND, [topic]);
  } catch (failure) {
    if (failure instanceof SendError && failure.code === 'definitions_locked') throw new SendError('unique_unchecked');
    throw failure;
  }
  const state = context.store.getState();
  const scope = state.events[task.org_id];
  const newest = scope === undefined ? undefined : newestByRef(scope, TOPIC_FIELDS_KIND).get(topic);
  if (refLocked(scope, TOPIC_FIELDS_KIND, topic) || (newest !== undefined && !defsComplete(newest.body))) {
    throw new SendError('unique_unchecked');
  }
  const unique = (selectDefsByTopic(task.org_id)(state).get(topic) ?? []).filter(
    (def) => def.type === 'text' && def.unique === true,
  );
  if (unique.length === 0) return;
  let set: TaskFieldSet;
  try {
    set = await readTaskFields(context, task);
  } catch (failure) {
    if (failure instanceof SendError && failure.code === 'fields_locked') throw new SendError('unique_unchecked');
    throw failure;
  }
  const wgs = readableOf(context.store.getState(), task.org_id);
  for (const def of unique) {
    const value = set.values[def.id];
    if (typeof value === 'string') await checkUnique(context, { wgs, topic, field: def.id, value, task: task.task_id });
  }
}

/** The tasks among `values` (task ID → value) whose text another of them holds too (trimmed, any case). */
export function duplicateTasks(values: Iterable<readonly [string, unknown]>): ReadonlySet<string> {
  const byText = new Map<string, string[]>();
  for (const [task, value] of values) {
    if (typeof value !== 'string' || stripped(value) === '') continue;
    const text = uniqueText(value);
    byText.set(text, [...(byText.get(text) ?? []), task]);
  }
  return new Set([...byText.values()].filter((tasks) => tasks.length > 1).flat());
}

// Resolver, splitter and client evaluator of the query language in the web client (ADR-906 section 6; work package
// WM-11): the twin of the agent tool's `agent_platform.queryplan`. Both are tested against the shared vectors
// `contracts/vectors/query/split.json`, `evaluate.json`, `values.json` and `texts.json`, and the field lists here
// against `contracts/query/fields.json`, which the hub's registry and the agent tool's tables are tested against too.
//
// 1. Resolve (`resolve`): every field is looked up in the field lists, every operator and value checked against the
//    field's kind, and every name - a workgroup, a topic, a person, a label, a custom field with its options -
//    replaced by its ID through the sealed profiles the client opened (`Names`). Names never reach the hub.
// 2. Split (`split`): the top-level `AND` parts whose clauses are all over hub fields form the hub part, the others
//    the client part. The client can evaluate a predicate over a hub field only when the rows carry its value: a
//    client part that holds a list function is refused with `not_evaluable`. The order goes to the hub when the query
//    has no client part and every order field is one the hub orders by; otherwise the client orders what it scanned.
// 3. Evaluate (`matches`, `sortRows`): the client part over the rows of the bounded scan, with the hub's rules - a
//    comparison with a missing value is false, also `!=` and `NOT IN`; `NOT` is the plain negation - and, for a time
//    compared with a day or a function of the reader's day, the time zone the client sends to the hub (`days.ts`).
//    A sealed value is read by the type of its field (`usable`); a field the reader cannot open is locked and passes
//    no clause (`sealedValue`).
//
// A row the evaluator reads is `{row: <task_row of the hub>, sealed: {title, description, labels, repository,
// github_org, values, locked, meta_locked}}`.
import {
  calendarDay,
  DAY,
  dayStart,
  dayText,
  endOf,
  localDay,
  nextDay,
  parseDay,
  parseDuration,
  parseInstant,
  rowTime,
  shifted,
  startOf,
  WEEK,
  type Duration,
  type Zone,
} from './days';
import type { Call, Clause, Field as Written, Node, Tree, Value } from './parse';

export const ID = 'id';
export const USER = 'user';
export const TASK = 'task';
export const CODE = 'code';
export const NUMBER = 'number';
export const TIME = 'time';
export const DAY_KIND = 'day';
export const TEXT = 'text';
export const LABELS = 'labels';
export const CUSTOM = 'custom';
export const DURATION = 'duration';
export const HUB = 'hub';
export const CLIENT = 'client';
export const EQ = '=';
export const NE = '!=';
export const LT = '<';
export const LE = '<=';
export const GT = '>';
export const GE = '>=';
export const LIKE = '~';
export const UNLIKE = '!~';
export const IN = 'in';
export const NOT_IN = 'not_in';
export const EMPTY = 'empty';
export const NOT_EMPTY = 'not_empty';
export const ORDERED = [LT, LE, GT, GE] as const;
export const NUMBER_MAX = 2 ** 53 - 1;
export const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export const STATUSES = ['todo', 'inProgress', 'completed'] as const;
export const URGENCIES = ['low', 'normal', 'high', 'urgent'] as const;
export const STATES = ['scheduling', 'starting', 'working', 'idle', 'failed', 'closed'] as const;
export const OVERVIEWS = ['working', 'waiting', 'no_agent'] as const;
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
export const LINK_KINDS = ['relates', 'blocks', 'duplicates'] as const;
export const ISSUE_TYPES = ['epic', 'story', 'task', 'bug', 'subtask', 'custom'] as const;
export const PLAN_CODES = [
  'field_unknown',
  'field_ambiguous',
  'operator',
  'value',
  'value_unknown',
  'value_ambiguous',
  'function_unknown',
  'function_form',
  'function_args',
  'order',
  'not_evaluable',
] as const;
export type PlanCode = (typeof PLAN_CODES)[number];

/** A query that cannot be resolved or split: a code of `PLAN_CODES` and the field (or function) it concerns. */
export class PlanError extends Error {
  constructor(
    readonly code: PlanCode,
    readonly field: string,
  ) {
    super(code);
    this.name = 'PlanError';
  }
}

/** One field of the language as a client reads it. */
export interface FieldEntry {
  readonly kind: string;
  readonly evaluator: typeof HUB | typeof CLIENT;
  readonly codes: readonly string[];
  readonly ranked: boolean;
  readonly nullable: boolean;
  /** Where the rows carry the value: a dotted path of the hub's task row, or the key of `sealed`. */
  readonly row: string | null;
  readonly group: boolean;
  /** The hub orders the list by it. */
  readonly order: boolean;
  readonly aliases: readonly string[];
  /** The table of `Names` that resolves a name of it to an ID. */
  readonly names: string | null;
  /** A client field the client can order its scanned rows by. */
  readonly sort: boolean;
}

function entry(kind: string, options: Partial<FieldEntry> = {}): FieldEntry {
  return {
    kind,
    evaluator: HUB,
    codes: [],
    ranked: false,
    nullable: false,
    row: null,
    group: false,
    order: false,
    aliases: [],
    names: null,
    sort: false,
    ...options,
  };
}

/** The hub fields, in the order of the hub's registry (`agent_hub.tasks.query`, `contracts/query/fields.json`). */
export const HUB_FIELDS: ReadonlyMap<string, FieldEntry> = new Map([
  ['start', entry(DAY_KIND, { nullable: true, row: 'start_date', order: true, aliases: ['startdate'] })],
  ['due', entry(DAY_KIND, { nullable: true, row: 'due_date', order: true, aliases: ['duedate'] })],
  ['task', entry(TASK, { row: 'task_id' })],
  ['number', entry(NUMBER, { row: 'number', order: true })],
  ['workgroup', entry(ID, { row: 'wg_id', group: true, names: 'workgroups' })],
  ['topic', entry(ID, { nullable: true, row: 'topic_id', group: true, aliases: ['project'], names: 'topics' })],
  ['status', entry(CODE, { codes: STATUSES, row: 'status', group: true })],
  [
    'priority',
    entry(CODE, { codes: URGENCIES, ranked: true, row: 'urgency', group: true, order: true, aliases: ['urgency'] }),
  ],
  ['assignee', entry(USER, { nullable: true, row: 'assignee_id', group: true, names: 'people' })],
  ['reporter', entry(USER, { row: 'owner_id', group: true, aliases: ['owner'], names: 'people' })],
  ['created', entry(TIME, { row: 'created_at', order: true })],
  ['updated', entry(TIME, { row: 'last_activity_at', order: true, aliases: ['activity'] })],
  ['closed', entry(TIME, { nullable: true, row: 'closed_at', order: true })],
  ['state', entry(CODE, { codes: STATES, row: 'state', group: true })],
  ['overview', entry(CODE, { codes: OVERVIEWS, nullable: true, row: 'attention.overview' })],
  ['situation', entry(CODE, { codes: SITUATIONS, nullable: true, row: 'attention.situation' })],
  ['workflow_status', entry(ID, { nullable: true, row: 'status_id', group: true, names: 'statuses' })],
  ['resolution', entry(ID, { nullable: true, row: 'resolution_id', group: true, names: 'resolutions' })],
  ['status_changed', entry(TIME, { row: 'status_at', order: true })],
  ['type', entry(CODE, { codes: ISSUE_TYPES, row: 'issue_type', group: true })],
  ['own_type', entry(ID, { nullable: true, row: 'type_id', group: true, names: 'types' })],
  ['parent', entry(ID, { nullable: true, row: 'parent_id', group: true, names: 'tasks' })],
  ['epic', entry(ID, { nullable: true, row: 'epic_id', names: 'tasks' })],
  ['key', entry(NUMBER, { nullable: true, row: 'key.number' })],
  [
    'original_estimate',
    entry(NUMBER, { nullable: true, row: 'time.original', order: true, aliases: ['originalestimate'] }),
  ],
  [
    'remaining_estimate',
    entry(NUMBER, { nullable: true, row: 'time.remaining', order: true, aliases: ['remainingestimate'] }),
  ],
  ['time_spent', entry(NUMBER, { row: 'time.spent', aliases: ['timespent'] })],
  ['sprint', entry(ID, { nullable: true, row: 'sprint_id', group: true })],
  ['points', entry(NUMBER, { nullable: true, row: 'points', order: true, aliases: ['storypoints'] })],
]);

const client = (kind: string, options: Partial<FieldEntry> = {}): FieldEntry =>
  entry(kind, { evaluator: CLIENT, nullable: true, ...options });

/** The sealed values only a client opens. */
export const CLIENT_FIELDS: ReadonlyMap<string, FieldEntry> = new Map([
  ['title', client(TEXT, { row: 'title', aliases: ['summary'], sort: true })],
  ['description', client(TEXT, { row: 'description' })],
  ['text', client(TEXT, { row: 'text' })],
  ['label', client(LABELS, { row: 'labels', aliases: ['labels'], names: 'labels' })],
  ['repository', client(TEXT, { row: 'repository', aliases: ['repo'] })],
  ['github_org', client(TEXT, { row: 'github_org' })],
]);

export const FIELDS: ReadonlyMap<string, FieldEntry> = new Map([...HUB_FIELDS, ...CLIENT_FIELDS]);
const BY_NAME: ReadonlyMap<string, string> = new Map([
  ...[...FIELDS.keys()].map((name) => [name, name] as const),
  ...[...FIELDS].flatMap(([name, found]) => found.aliases.map((alias) => [alias, name] as const)),
]);

function fieldOf(name: string): FieldEntry {
  return FIELDS.get(name) as FieldEntry;
}

/** The field a text names - its name or an alias, in any case -, null for no field. */
export function fieldName(text: string): string | null {
  return BY_NAME.get(pythonStrip(text).toLowerCase()) ?? null;
}

export const TEXT_OPERATORS = [LIKE, UNLIKE, EQ, NE, IN, NOT_IN, EMPTY, NOT_EMPTY] as const;
export const SET_OPERATORS = [EQ, NE, IN, NOT_IN, EMPTY, NOT_EMPTY] as const;
/** The operators of a custom field by its type (ADR-455 section 2). */
export const CUSTOM_OPERATORS: Readonly<Record<string, readonly string[]>> = {
  integer: [EQ, NE, ...ORDERED, IN, NOT_IN, EMPTY, NOT_EMPTY],
  date: [EQ, NE, ...ORDERED, EMPTY, NOT_EMPTY],
  text: TEXT_OPERATORS,
  single: SET_OPERATORS,
  multi: SET_OPERATORS,
  bool: [EQ, NE, EMPTY, NOT_EMPTY],
};
/** The types of a custom field the client can order its scanned rows by. */
export const CUSTOM_SORTS = ['integer', 'date', 'text'] as const;
const YES = ['yes', 'ja', 'true'];
const NO = ['no', 'nein', 'false'];

/** The operators a field takes; the hub's rule for its own fields. */
export function operators(found: FieldEntry): readonly string[] {
  if (found.kind === TEXT) return TEXT_OPERATORS;
  if (found.kind === LABELS) return SET_OPERATORS;
  const ops: string[] = [EQ, NE];
  if (found.kind === NUMBER || found.kind === TIME || found.kind === DAY_KIND || found.ranked) ops.push(...ORDERED);
  if (found.kind !== TIME && found.kind !== DAY_KIND) ops.push(IN, NOT_IN);
  return [...ops, EMPTY, NOT_EMPTY];
}

/** One function of the language. */
export interface FunctionEntry {
  readonly result: string;
  readonly args: readonly string[];
  readonly optional: number;
  readonly codes: readonly string[];
  readonly isList: boolean;
  readonly reader: boolean;
}

function fn(result: string, options: Partial<FunctionEntry> = {}): FunctionEntry {
  return { result, args: [], optional: 0, codes: [], isList: false, reader: false, ...options };
}

const DAY_FUNCTION = fn(TIME, { args: [DURATION], optional: 1, reader: true });
export const FUNCTIONS: ReadonlyMap<string, FunctionEntry> = new Map([
  ['currentUser', fn(USER, { reader: true })],
  ['now', fn(TIME, { reader: true })],
  ['startOfDay', DAY_FUNCTION],
  ['endOfDay', DAY_FUNCTION],
  ['startOfWeek', DAY_FUNCTION],
  ['endOfWeek', DAY_FUNCTION],
  ['linkedTasks', fn(TASK, { args: [TASK, CODE], optional: 1, codes: LINK_KINDS, isList: true })],
  ['watchedBy', fn(TASK, { args: [USER], isList: true })],
  ['childrenOf', fn(TASK, { args: [TASK], isList: true })],
  ['openSprints', fn(ID, { isList: true })],
  ['futureSprints', fn(ID, { isList: true })],
  ['closedSprints', fn(ID, { isList: true })],
]);
const FUNCTION_NAMES: ReadonlyMap<string, string> = new Map(
  [...FUNCTIONS.keys()].map((name) => [name.toLowerCase(), name]),
);

/** The characters Python's `str.strip` removes: the white space of `str.isspace`. */
const PY_SPACE: ReadonlySet<number> = new Set([
  0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0, 0x1680, 0x2000, 0x2001, 0x2002, 0x2003,
  0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000,
]);

/** A text without the white space before and after it, as the agent tool trims (`str.strip`). */
export function pythonStrip(text: string): string {
  const chars = [...text];
  const space = (char: string | undefined) => char !== undefined && PY_SPACE.has(char.codePointAt(0) as number);
  let first = 0;
  let last = chars.length;
  while (first < last && space(chars[first])) first += 1;
  while (last > first && space(chars[last - 1])) last -= 1;
  return chars.slice(first, last).join('');
}

/** The form a name is compared in: the normal form NFC, trimmed, lower case (ADR-455 section 2, ADR-906 section 6). */
export function folded(text: string): string {
  return pythonStrip(text.normalize('NFC')).toLowerCase();
}

/** The form a text search compares in: NFKC, lower case, trimmed. */
export function searched(text: string): string {
  return pythonStrip(text.normalize('NFKC').toLowerCase());
}

/** A custom field definition of a topic (ADR-455 section 2). */
export interface CustomField {
  readonly id: string;
  readonly name: string;
  readonly type: string;
  readonly options?: readonly { readonly id: string; readonly label: string }[];
}

/** The names a client resolved from the sealed profiles of one organization. */
export class Names {
  constructor(
    readonly tables: Readonly<Record<string, Readonly<Record<string, string>>>> = {},
    readonly fields: Readonly<Record<string, readonly CustomField[]>> = {},
  ) {}

  /** The ID a text names in a table: an ID as it is, else the one thing of that name in any case. */
  idOf(table: string, text: string, name: string): string {
    if (UUID_RE.test(text)) return text;
    const wanted = folded(text);
    const found = Object.entries(this.tables[table] ?? {})
      .filter(([, value]) => folded(value) === wanted)
      .map(([key]) => key);
    if (found.length !== 1) throw new PlanError(found.length > 0 ? 'value_ambiguous' : 'value_unknown', name);
    return found[0] as string;
  }

  /** The one custom field named `text` (its ID or its name in any case) among every topic's fields. */
  custom(text: string): CustomField {
    const wanted = folded(text);
    const found = Object.values(this.fields)
      .flat()
      .filter((item) => item.id === text || folded(String(item.name)) === wanted);
    if (found.length !== 1) throw new PlanError(found.length > 0 ? 'field_ambiguous' : 'field_unknown', text);
    return found[0] as CustomField;
  }
}

// --- resolve ---

/** A resolved value of the hub's tree or of the client's evaluation. */
export type Resolved =
  string | number | boolean | { readonly number: number } | { readonly duration: string } | ResolvedCall;
export interface ResolvedCall {
  readonly fn: string;
  readonly args: readonly Resolved[];
}
export type ResolvedField = string | { readonly cf: string; readonly type: string };
export interface ResolvedClause {
  readonly field: ResolvedField;
  readonly op: string;
  readonly value?: Resolved;
  readonly values?: readonly Resolved[];
  readonly list?: ResolvedCall;
}
export type ResolvedNode =
  | { readonly and: readonly ResolvedNode[] }
  | { readonly or: readonly ResolvedNode[] }
  | { readonly not: ResolvedNode }
  | ResolvedClause;
export interface ResolvedOrder {
  readonly field: ResolvedField;
  readonly dir: 'asc' | 'desc';
}
export interface ResolvedTree {
  readonly where: ResolvedNode | null;
  readonly order: readonly ResolvedOrder[];
}

const isCall = (value: Value): value is Call => 'fn' in value;

function known(value: Call): string {
  const written = String(value.fn);
  const name = FUNCTION_NAMES.get(written);
  if (name === undefined) throw new PlanError('function_unknown', written);
  return name;
}

function noFunction(value: Call, place: string): PlanError {
  known(value);
  return new PlanError('function_form', place);
}

function textOf(value: Value, name: string): string {
  if ('handle' in value) return `#${value.handle}`;
  if ('string' in value) return value.string;
  if ('number' in value) return value.number;
  if ('date' in value) return value.date;
  if ('duration' in value) return value.duration;
  if ('key' in value) return value.key;
  throw noFunction(value, name);
}

function code(text: string, codes: readonly string[], name: string): string {
  const wanted = pythonStrip(text).toLowerCase();
  const found = codes.find((item) => item.toLowerCase() === wanted);
  if (found === undefined) throw new PlanError('value_unknown', name);
  return found;
}

function integer(value: Value, name: string): number {
  if (isCall(value)) throw noFunction(value, name);
  const text = 'number' in value ? value.number : null;
  if (typeof text !== 'string' || text.includes('.')) throw new PlanError('value', name);
  const big = BigInt(text);
  if (big > BigInt(NUMBER_MAX) || big < -BigInt(NUMBER_MAX)) throw new PlanError('value', name);
  return Number(big);
}

function duration(value: Value, name: string): { duration: string } {
  const text = 'duration' in value ? value.duration : null;
  if (typeof text !== 'string' || parseDuration(text) === null) throw new PlanError('value', name);
  return { duration: text };
}

function task(value: Value, name: string, names: Names | null = null): Resolved {
  if ('handle' in value && value.handle >= 1 && value.handle <= NUMBER_MAX) return { number: value.handle };
  if ('key' in value && names !== null) return names.idOf('tasks', value.key, name);
  if ('string' in value && UUID_RE.test(value.string)) return value.string;
  if (isCall(value)) throw noFunction(value, name);
  throw new PlanError('value', name);
}

function resolveFunction(value: Call, asList: boolean, kind: string, names: Names, place: string): ResolvedCall {
  const name = known(value);
  const found = FUNCTIONS.get(name) as FunctionEntry;
  if (found.isList !== asList || found.result !== kind) throw new PlanError('function_form', place);
  const given = value.args;
  if (given.length < found.args.length - found.optional || given.length > found.args.length) {
    throw new PlanError('function_args', name);
  }
  const args = given.map((item, index) => {
    const wanted = found.args[index];
    try {
      if (wanted === DURATION) return duration(item, name);
      if (wanted === TASK) return task(item, name, names);
      if (wanted === USER) return person(item, name, names);
      return code(textOf(item, name), found.codes, name);
    } catch {
      // every refusal of an argument is the function's (the checks above throw nothing but their own refusals)
      throw new PlanError('function_args', name);
    }
  });
  return { fn: name, args };
}

function person(value: Value, name: string, names: Names): Resolved {
  if (isCall(value)) {
    if (value.args.length > 0) throw new PlanError('function_args', name);
    return resolveFunction(value, false, USER, names, name);
  }
  return names.idOf('people', textOf(value, name), name);
}

function moment(value: Value, name: string, names: Names): Resolved {
  if (isCall(value)) return resolveFunction(value, false, TIME, names, name);
  if ('duration' in value) return duration(value, name);
  const text = 'date' in value ? value.date : 'string' in value ? value.string : null;
  if (typeof text === 'string' && (parseDay(text) !== null || parseInstant(text) !== null)) return text;
  throw new PlanError('value', name);
}

function dayValue(value: Value, name: string, names: Names): Resolved {
  const found = moment(value, name, names);
  if (typeof found === 'string' && parseDay(found) === null) throw new PlanError('value', name);
  return found;
}

function hubValue(value: Value, found: FieldEntry, name: string, names: Names): Resolved {
  if (found.kind === TIME) return moment(value, name, names);
  if (found.kind === DAY_KIND) return dayValue(value, name, names);
  if (found.kind === TASK) return task(value, name, names);
  if (found.kind === NUMBER) {
    if ('handle' in value && name === 'number') return (task(value, name) as { number: number }).number;
    return integer(value, name);
  }
  if (found.kind === USER && isCall(value)) return resolveFunction(value, false, USER, names, name);
  const text = textOf(value, name);
  if (found.kind === CODE) return code(text, found.codes, name);
  return names.idOf(found.names ?? '', text, name);
}

function yesNo(text: string, name: string): boolean {
  const wanted = folded(text);
  if (!YES.includes(wanted) && !NO.includes(wanted)) throw new PlanError('value', name);
  return YES.includes(wanted);
}

function option(definition: CustomField, text: string, name: string): string {
  const wanted = folded(text);
  const found = (definition.options ?? [])
    .filter((item) => item.id === text || folded(String(item.label)) === wanted)
    .map((item) => String(item.id));
  if (found.length !== 1) throw new PlanError(found.length > 0 ? 'value_ambiguous' : 'value_unknown', name);
  return found[0] as string;
}

function customValue(value: Value, definition: CustomField, name: string, names: Names): Resolved {
  const kind = definition.type;
  if (kind === 'integer') return integer(value, name);
  if (kind === 'date') return dayValue(value, name, names);
  const text = textOf(value, name);
  if (kind === 'bool') return yesNo(text, name);
  return kind === 'single' || kind === 'multi' ? option(definition, text, name) : text;
}

function keyed(node: Clause): boolean {
  const values = node.values ?? (node.value !== undefined ? [node.value] : []);
  return values.some((value) => 'key' in value);
}

function leaf(node: Clause, names: Names): ResolvedClause {
  const written = node.field;
  let definition: CustomField | null = null;
  let name: string;
  let allowed: readonly string[];
  let found: FieldEntry;
  let resolvedField: ResolvedField;
  if ('cf' in written) {
    definition = names.custom(String(written.cf));
    name = String(definition.name);
    allowed = CUSTOM_OPERATORS[definition.type] as readonly string[];
    found = entry(CUSTOM, { evaluator: CLIENT });
    resolvedField = { cf: definition.id, type: definition.type };
  } else {
    name = BY_NAME.get(written.name) ?? '';
    if (name === '') throw new PlanError('field_unknown', written.name);
    if (name === 'key' && keyed(node)) return leaf({ ...node, field: { name: 'task' } }, names);
    found = fieldOf(name);
    allowed = operators(found);
    resolvedField = name;
  }
  const op = node.op;
  if (!allowed.includes(op)) throw new PlanError('operator', name);
  const custom = definition;
  const one = (value: Value): Resolved => {
    if (custom !== null) return customValue(value, custom, name, names);
    if (found.kind === TEXT) return textOf(value, name);
    if (found.kind === LABELS) return names.idOf('labels', textOf(value, name), name);
    return hubValue(value, found, name, names);
  };
  if (node.list !== undefined) {
    return { field: resolvedField, op, list: resolveFunction(node.list, true, found.kind, names, name) };
  }
  if (node.values !== undefined) return { field: resolvedField, op, values: node.values.map(one) };
  if (node.value !== undefined) return { field: resolvedField, op, value: one(node.value) };
  return { field: resolvedField, op };
}

function resolvedNode(node: Node, names: Names): ResolvedNode {
  if ('and' in node) return { and: node.and.map((child) => resolvedNode(child, names)) };
  if ('or' in node) return { or: node.or.map((child) => resolvedNode(child, names)) };
  if ('not' in node) return { not: resolvedNode(node.not, names) };
  return leaf(node, names);
}

function orderField(written: Written, names: Names): ResolvedField {
  if ('cf' in written) {
    const definition = names.custom(String(written.cf));
    if (!(CUSTOM_SORTS as readonly string[]).includes(definition.type)) {
      throw new PlanError('order', String(definition.name));
    }
    return { cf: definition.id, type: definition.type };
  }
  const name = BY_NAME.get(written.name) ?? '';
  if (name === '') throw new PlanError('field_unknown', written.name);
  if (!(fieldOf(name).order || fieldOf(name).sort)) throw new PlanError('order', name);
  return name;
}

const sameField = (a: ResolvedField, b: ResolvedField): boolean =>
  typeof a === 'string' || typeof b === 'string' ? a === b : a.cf === b.cf && a.type === b.type;

/** The resolved form of a parsed tree: every name replaced by its ID, every value of a hub field in the hub's form. */
export function resolve(tree: Tree, names: Names): ResolvedTree {
  const where = tree.where === null ? null : resolvedNode(tree.where, names);
  const order = tree.order.map((item) => ({ field: orderField(item.field, names), dir: item.dir }));
  const seen: ResolvedField[] = [];
  for (const item of order) {
    if (seen.some((field) => sameField(field, item.field))) {
      const named = item.field;
      throw new PlanError('order', typeof named === 'string' ? named : String(names.custom(named.cf).name));
    }
    seen.push(item.field);
  }
  return { where, order };
}

// --- split ---

/** The clauses of a node. */
export function leaves(node: ResolvedNode): ResolvedClause[] {
  if ('and' in node) return node.and.flatMap(leaves);
  if ('or' in node) return node.or.flatMap(leaves);
  if ('not' in node) return leaves(node.not);
  return [node];
}

function isHub(clause: ResolvedClause): boolean {
  return typeof clause.field === 'string' && fieldOf(clause.field).evaluator === HUB;
}

/** Whether the client can evaluate the clause over its rows: a list function reads rows the client has not. */
export function carried(clause: ResolvedClause): boolean {
  return clause.list === undefined && (!isHub(clause) || fieldOf(clause.field as string).row !== null);
}

function joined(parts: ResolvedNode[]): ResolvedNode | null {
  if (parts.length === 0) return null;
  return parts.length === 1 ? (parts[0] as ResolvedNode) : { and: parts };
}

/** The hub's part of a query: its condition and, when the hub orders, its order (the parameter `query`). */
export interface HubTree {
  readonly where?: ResolvedNode | null;
  readonly order?: readonly ResolvedOrder[];
}

/** A split query: the hub's tree, the client's condition over the scanned rows and the order it applies to them. */
export interface Plan {
  readonly hub: HubTree;
  readonly client: ResolvedNode | null;
  readonly clientOrder: readonly ResolvedOrder[];
}

/** Whether the client evaluates anything itself: the answer is then that of a bounded scan. */
export function scans(plan: Plan): boolean {
  return plan.client !== null || plan.clientOrder.length > 0;
}

/** The hub part and the client part of a resolved query. */
export function split(resolved: ResolvedTree): Plan {
  const { where, order } = resolved;
  const parts = where === null ? [] : 'and' in where ? [...where.and] : [where];
  const hub: ResolvedNode[] = [];
  const clientParts: ResolvedNode[] = [];
  for (const part of parts) {
    const found = leaves(part);
    if (found.every(isHub)) {
      hub.push(part);
      continue;
    }
    for (const clause of found) {
      if (!carried(clause)) throw new PlanError('not_evaluable', String(clause.field));
    }
    clientParts.push(part);
  }
  const tree: HubTree = hub.length === 0 ? {} : { where: joined(hub) };
  const byHub = order.every((item) => typeof item.field === 'string' && fieldOf(item.field).order);
  if (order.length > 0 && byHub && clientParts.length === 0)
    return { hub: { ...tree, order }, client: null, clientOrder: [] };
  return { hub: tree, client: joined(clientParts), clientOrder: [...order] };
}

// --- evaluate ---

/** Who reads and for which day: the current user, the time of the request and the zone sent to the hub. */
export interface Reader {
  readonly user: string;
  readonly now: number;
  readonly zone: Zone;
}

/** A row of the scan: the hub's task row and what the client opened of its sealed objects. */
export interface Item {
  readonly row: Readonly<Record<string, unknown>>;
  readonly sealed: Readonly<Record<string, unknown>>;
}

/**
 * How the client computes each function of `FUNCTIONS` that answers one time, from now moved by the function's
 * optional duration and the reader's zone; a test keeps the rows equal to the functions of a time.
 */
export const MOMENTS: ReadonlyMap<string, (moved: number, zone: Zone) => number> = new Map([
  ['now', (moved: number) => moved],
  ['startOfDay', (moved: number, zone: Zone) => startOf(DAY, moved, zone)],
  ['endOfDay', (moved: number, zone: Zone) => endOf(DAY, moved, zone)],
  ['startOfWeek', (moved: number, zone: Zone) => startOf(WEEK, moved, zone)],
  ['endOfWeek', (moved: number, zone: Zone) => endOf(WEEK, moved, zone)],
]);
/** The functions of `MOMENTS` whose time is the first instant after a day or week. */
export const ENDS: ReadonlySet<string> = new Set(['endOfDay', 'endOfWeek']);

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

function parsedDuration(value: { duration: string }): Duration {
  return parseDuration(value.duration) as Duration;
}

function momentOf(value: Resolved, reader: Reader): number {
  if (typeof value === 'string') return rowTime(value) as number;
  if (isRecord(value) && 'duration' in value)
    return shifted(reader.now, reader.zone, parsedDuration(value as { duration: string }));
  const call = value as ResolvedCall;
  const moved =
    call.args.length > 0
      ? shifted(reader.now, reader.zone, parsedDuration(call.args[0] as { duration: string }))
      : reader.now;
  return (MOMENTS.get(call.fn) as (moved: number, zone: Zone) => number)(moved, reader.zone);
}

/** The instant of a resolved time value that is no day, in milliseconds (the resolution of the API). */
function instant(value: Resolved, reader: Reader): number {
  return momentOf(value, reader);
}

const isDay = (value: Resolved): boolean => typeof value === 'string' && parseDay(value) !== null;

function compare(op: string, held: unknown, wanted: unknown): boolean {
  const a = held as number | string;
  const b = wanted as number | string;
  if (op === EQ) return a === b;
  if (op === NE) return a !== b;
  if (op === LT) return a < b;
  if (op === LE) return a <= b;
  if (op === GT) return a > b;
  return a >= b;
}

function timeMatches(held: number, op: string, value: Resolved, reader: Reader): boolean {
  const day = typeof value === 'string' ? parseDay(value) : null;
  if (day === null) return compare(op, held, instant(value, reader));
  const first = dayStart(day, reader.zone);
  const after = dayStart(nextDay(day), reader.zone);
  const inside = first <= held && held < after;
  if (op === EQ) return inside;
  if (op === NE) return !inside;
  if (op === LT) return held < first;
  if (op === LE) return held < after;
  if (op === GT) return held >= after;
  return held >= first;
}

/** The codes a clause accepts: the named ones, the others, or those on one side of the named one. */
export function acceptedCodes(codes: readonly string[], op: string, named: readonly unknown[]): string[] {
  if (op === EQ || op === IN) return codes.filter((item) => named.includes(item));
  if (op === NE || op === NOT_IN) return codes.filter((item) => !named.includes(item));
  const at = codes.indexOf(named[0] as string);
  return codes.filter((_item, index) => compare(op, index, at));
}

function held(row: unknown, path: string): unknown {
  let found: unknown = row;
  for (const key of path.split('.')) found = isRecord(found) ? found[key] : undefined;
  return found ?? null;
}

const isInteger = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value);

/** The first hub field whose value in a task row is not of the field's kind, null for a row the evaluator can read. */
export function rowProblem(row: Readonly<Record<string, unknown>>): string | null {
  for (const [name, found] of HUB_FIELDS) {
    const value = held(row, found.row as string);
    if (value === null) continue;
    let fits: boolean;
    if (found.kind === NUMBER) fits = isInteger(value);
    else if (found.kind === TIME) fits = typeof value === 'string' && rowTime(value) !== null;
    else if (found.kind === DAY_KIND) fits = aDay(value) !== null;
    else fits = typeof value === 'string';
    if (!fits) return name;
  }
  return null;
}

function aText(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function textsOf(value: unknown): string[] | null {
  if (!Array.isArray(value)) return null;
  const found = value.filter((item): item is string => typeof item === 'string' && item !== '');
  return found.length > 0 ? found : null;
}

function anInteger(value: unknown): number | null {
  return isInteger(value) && Math.abs(value) <= NUMBER_MAX ? value : null;
}

function aDay(value: unknown): string | null {
  return typeof value === 'string' && calendarDay(value) !== null ? value : null;
}

function aFlag(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null;
}

/** What a sealed value is by the type of its field (ADR-906 section 6, "A sealed value is read by the type"). */
export const TYPED: Readonly<Record<string, (value: unknown) => unknown>> = {
  [TEXT]: aText,
  [LABELS]: textsOf,
  integer: anInteger,
  date: aDay,
  single: aText,
  multi: textsOf,
  bool: aFlag,
};

/** The one step every sealed value passes before a clause or an order reads it: the value, or null for no value. */
export function usable(kind: string, value: unknown): unknown {
  return (TYPED[kind] as (value: unknown) => unknown)(value);
}

function valuesOf(clause: ResolvedClause): readonly Resolved[] {
  return clause.values ?? [clause.value as Resolved];
}

function hubMatches(clause: ResolvedClause, row: Readonly<Record<string, unknown>>, reader: Reader): boolean {
  const found = fieldOf(clause.field as string);
  const value = held(row, found.row as string);
  if (clause.op === EMPTY || clause.op === NOT_EMPTY) return (value === null) === (clause.op === EMPTY);
  return value !== null && heldMatches(found, value, clause, row, reader);
}

function heldMatches(
  found: FieldEntry,
  value: unknown,
  clause: ResolvedClause,
  row: Readonly<Record<string, unknown>>,
  reader: Reader,
): boolean {
  const op = clause.op;
  const wanted = valuesOf(clause);
  if (found.kind === CODE) return acceptedCodes(found.codes, op, wanted).includes(value as string);
  if (found.kind === TIME) return timeMatches(rowTime(value as string) as number, op, wanted[0] as Resolved, reader);
  if (found.kind === DAY_KIND) {
    const first = wanted[0] as Resolved;
    return compare(dayOp(op, first), value, dayOfValue(first, reader));
  }
  if (found.kind === TASK) {
    const named = wanted.some((ref) =>
      isRecord(ref) ? row.number === (ref as { number: number }).number : value === ref,
    );
    return named === (op === EQ || op === IN);
  }
  const plain = wanted.map((item) => (isRecord(item) ? reader.user : item));
  if (op === IN || op === NOT_IN) return (plain as unknown[]).includes(value) === (op === IN);
  return compare(op, value, plain[0]);
}

function textMatches(texts: readonly string[], op: string, wanted: readonly Resolved[]): boolean {
  if (op === LIKE || op === UNLIKE) {
    const needle = searched(String(wanted[0]));
    const found = texts.some((text) => searched(text).includes(needle));
    return found === (op === LIKE);
  }
  const found = texts.some((text) => wanted.some((item) => folded(text) === folded(String(item))));
  return found === (op === EQ || op === IN);
}

function setMatches(values: readonly unknown[], op: string, wanted: readonly Resolved[]): boolean {
  const found = values.some((item) => wanted.includes(item as Resolved));
  return found === (op === EQ || op === IN);
}

/** The name of a resolved function, '' for any other value. */
function callName(value: Resolved): string {
  return isRecord(value) && 'fn' in value ? String(value.fn) : '';
}

/** The calendar day a resolved date value names for the reader; an end the last day before its instant. */
function dayOfValue(value: Resolved, reader: Reader): string {
  if (isDay(value)) return value as string;
  let found = instant(value, reader);
  if (ENDS.has(callName(value))) found -= 1;
  return dayText(localDay(found, reader.zone));
}

/** The operator a day is compared by with the day `dayOfValue` names: an end is the first instant after that day. */
function dayOp(op: string, value: Resolved): string {
  if ((op === LT || op === GE) && ENDS.has(callName(value))) {
    return op === LT ? LE : GT;
  }
  return op;
}

function kindOf(written: ResolvedField): string {
  return typeof written === 'string' ? fieldOf(written).kind : written.type;
}

/** What a task holds of a sealed field that the reader cannot open: unknown - neither a value nor no value. */
export const LOCKED: unique symbol = Symbol('LOCKED');
/** The keys of `sealed` that the ticket of a task holds; each is locked on its own. */
export const TICKET_FIELDS = ['title', 'description', 'repository', 'github_org'] as const;

/** What a task holds of `text` when one of title and description is a text and the other is locked. */
export class Partly {
  constructor(readonly texts: readonly string[]) {}
}

function ticketField(key: string, sealed: Readonly<Record<string, unknown>>): unknown {
  const locked = sealed.meta_locked;
  return Array.isArray(locked) && locked.includes(key) ? LOCKED : usable(TEXT, sealed[key]);
}

/** What a task holds of a sealed field: a value, null for no value, `LOCKED`, or `Partly` for `text`. */
export function sealedValue(written: ResolvedField, sealed: Readonly<Record<string, unknown>>): unknown {
  if (typeof written !== 'string' || fieldOf(written).kind === LABELS) {
    if (truthy(sealed.locked)) return LOCKED;
    if (typeof written === 'string') return usable(LABELS, sealed.labels);
    const values = sealed.values;
    return usable(kindOf(written), isRecord(values) ? (values[written.cf] ?? null) : null);
  }
  const key = fieldOf(written).row as string;
  if (key !== 'text') return ticketField(key, sealed);
  const both = ['title', 'description'].map((part) => ticketField(part, sealed));
  const texts = both.filter((part): part is string => typeof part === 'string');
  if (both.includes(LOCKED)) return texts.length > 0 ? new Partly(texts) : LOCKED;
  return texts.length > 0 ? texts : null;
}

/** Python's truth of a JSON value: `false`, 0, '', [] and {} are false. */
function truthy(value: unknown): boolean {
  if (Array.isArray(value)) return value.length > 0;
  if (isRecord(value)) return Object.keys(value).length > 0;
  return Boolean(value);
}

function sealedMatches(kind: string, value: unknown, clause: ResolvedClause, reader: Reader): boolean {
  let op = clause.op;
  let wanted = valuesOf(clause);
  if (kind === LABELS || kind === 'multi') return setMatches(value as unknown[], op, wanted);
  if (kind === 'single') return setMatches([value], op, wanted);
  if (kind === TEXT) return textMatches(Array.isArray(value) ? (value as string[]) : [value as string], op, wanted);
  if (kind === 'date') {
    if ((ORDERED as readonly string[]).includes(op)) op = dayOp(op, wanted[0] as Resolved);
    wanted = wanted.map((item) => dayOfValue(item, reader));
  }
  if (op === IN || op === NOT_IN) return wanted.includes(value as Resolved) === (op === IN);
  return compare(op, value, wanted[0]);
}

function clientMatches(clause: ResolvedClause, sealed: Readonly<Record<string, unknown>>, reader: Reader): boolean {
  const value = sealedValue(clause.field, sealed);
  const op = clause.op;
  if (value === LOCKED) return false;
  if (value instanceof Partly) {
    if (op === LIKE || op === EQ || op === IN) return sealedMatches(TEXT, [...value.texts], clause, reader);
    return op === NOT_EMPTY;
  }
  if (op === EMPTY || op === NOT_EMPTY) return (value === null) === (op === EMPTY);
  return value !== null && sealedMatches(kindOf(clause.field), value, clause, reader);
}

/** Whether a row passes a resolved condition; null passes every row. */
export function matches(node: ResolvedNode | null, item: Item, reader: Reader): boolean {
  if (node === null) return true;
  if ('and' in node) return node.and.every((child) => matches(child, item, reader));
  if ('or' in node) return node.or.some((child) => matches(child, item, reader));
  if ('not' in node) return !matches(node.not, item, reader);
  if (isHub(node)) return hubMatches(node, item.row, reader);
  return clientMatches(node, item.sealed, reader);
}

/** The answer of a condition as far as the readable fields fix it: true, false or null when a lock decides. */
export function knownAnswer(node: ResolvedNode, item: Item, reader: Reader): boolean | null {
  if ('not' in node) {
    const inner = knownAnswer(node.not, item, reader);
    return inner === null ? null : !inner;
  }
  if ('and' in node || 'or' in node) {
    const either = 'or' in node;
    const answers = (either ? node.or : (node as { and: readonly ResolvedNode[] }).and).map((child) =>
      knownAnswer(child, item, reader),
    );
    if (answers.includes(either)) return either;
    return answers.includes(null) ? null : !either;
  }
  return isHub(node) ? hubMatches(node, item.row, reader) : knownClause(node, item.sealed, reader);
}

function knownClause(
  clause: ResolvedClause,
  sealed: Readonly<Record<string, unknown>>,
  reader: Reader,
): boolean | null {
  const value = sealedValue(clause.field, sealed);
  const op = clause.op;
  if (value === LOCKED) return null;
  if (!(value instanceof Partly)) return clientMatches(clause, sealed, reader);
  if (op === EMPTY || op === NOT_EMPTY) return op === NOT_EMPTY;
  const passed = sealedMatches(TEXT, [...value.texts], clause, reader);
  if (op === LIKE || op === EQ || op === IN) return passed ? true : null;
  return passed ? null : false;
}

/** Whether a row a condition does not select was passed over because of a lock (`count.locked` of a scan). */
export function passedOver(node: ResolvedNode | null, item: Item, reader: Reader): boolean {
  return node !== null && !matches(node, item, reader) && knownAnswer(node, item, reader) === null;
}

function sortValue(written: ResolvedField, item: Item): unknown {
  if (typeof written !== 'string' || fieldOf(written).evaluator === CLIENT) {
    const value = sealedValue(written, item.sealed);
    if (value === null || value === LOCKED) return null;
    return kindOf(written) === TEXT ? folded(value as string) : value;
  }
  const found = fieldOf(written);
  const value = held(item.row, found.row as string);
  if (found.kind === CODE) {
    const at = found.codes.indexOf(value as string);
    return at >= 0 ? at : null;
  }
  return value;
}

/** Two values of one field in the order of the agent tool: numbers by size, texts by their code points. */
export function compareValues(a: unknown, b: unknown): number {
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  const left = [...String(a)].map((char) => char.codePointAt(0) as number);
  const right = [...String(b)].map((char) => char.codePointAt(0) as number);
  for (let index = 0; index < Math.min(left.length, right.length); index += 1) {
    if (left[index] !== right[index]) return (left[index] as number) - (right[index] as number);
  }
  return left.length - right.length;
}

/**
 * Whether item `a` comes after item `b` in the order of a query, as the hub orders and `sortRows` sorts: per step a
 * row without a value after one with a value, in either direction, then the value in the step's direction; the task ID
 * descending last. The merge of several lists that the hub ordered so keeps that order (WM-25).
 */
export function comesAfterInOrder(a: Item, b: Item, order: readonly ResolvedOrder[]): boolean {
  for (const step of order) {
    const [x, y] = [sortValue(step.field, a), sortValue(step.field, b)];
    const [none, other] = [x === null || x === undefined, y === null || y === undefined];
    if (none !== other) return none;
    if (none) continue;
    const delta = compareValues(x, y);
    if (delta !== 0) return step.dir === 'desc' ? delta < 0 : delta > 0;
  }
  return compareValues(String(a.row.task_id), String(b.row.task_id)) < 0;
}

/** The rows in the order of a query, as the hub orders: a row without a value last, then the task ID descending. */
export function sortRows<T extends Item>(items: readonly T[], order: readonly ResolvedOrder[]): T[] {
  let found = [...items].sort((a, b) => compareValues(String(b.row.task_id), String(a.row.task_id)));
  for (const step of [...order].reverse()) {
    const keyed = found.map((item) => [sortValue(step.field, item), item] as const);
    const present = keyed.filter(([value]) => value !== null && value !== undefined);
    const sign = step.dir === 'desc' ? -1 : 1;
    present.sort(([a], [b]) => sign * compareValues(a, b));
    found = [
      ...present.map(([, item]) => item),
      ...keyed.filter(([value]) => value === null || value === undefined).map(([, item]) => item),
    ];
  }
  return found;
}

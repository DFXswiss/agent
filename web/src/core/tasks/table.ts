// The table view of the task dashboard (ADR-455 section 5): the columns, the value of a cell, the filter per column and
// the order of the loaded rows. No React; the screen (`ui/screens/tasks/TableView.tsx`) names the values.
//
// - Columns: the built-ins (`BUILTIN_COLUMNS`, the keys of `view_column` in contracts/events/objects.json: `assignee`
//   is the person, `github_repo` the repository, `activity` the last activity) and the custom fields of the chosen
//   topic (`field:<id>`).
// - A cell's value (`cellValue`) comes from the row (codes and IDs of the hub), the sealed `task.meta` (title, GitHub
//   organisation, repository) and the sealed `task.fields` (labels, custom values) – opened in the browser.
// - Filters: status, urgency, person and topic are hub filters (the dashboard's ticket filters, `HUB_COLUMNS`); every
//   other column filters the opened values in the browser (`matchesColumns`, applied by `overview.ts` with the bounded
//   scan of ADR-086): a text (part of it, any case), options (labels: every one of them; a choice field: any of them),
//   a range (integers and dates) or yes / no / empty.
// - Order: a hub order where it exists (`HUB_ORDERS`: activity, created, urgency – newest or most urgent first); every
//   other order sorts the loaded rows here (`sortRows`, empty values last).
// - The table's settings (`TableConfig`): the ordered columns, the order, the widths, the column filters, the display
//   names of the columns and "Only not unique"; a saved view keeps them (`views.ts`).
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { selectTitle } from './directory';
import { isUuid7 } from '../encoding/ids';
import {
  byCodePoints,
  type FieldValue,
  folded,
  isDate,
  knownTaskFields,
  selectFieldsLocked,
  selectTaskFields,
  stripped,
} from './fields';
import { selectMeta, STATUSES, taskAssignee, taskStatus, taskTopic, taskUrgency, URGENCIES } from './tickets';
import { HANDLING_COLUMN, taskHandling } from './handling';
import { selectWorkState, STATE_COLUMN } from './workStates';
import { isDay } from '../work/days';
import { hubQueryOf, OPEN } from './filters';

export const BUILTIN_COLUMNS = [
  'number',
  'title',
  'status',
  'urgency',
  'assignee',
  'topic',
  'github_org',
  'github_repo',
  'labels',
  'workgroup',
  'created',
  'activity',
] as const;
export type BuiltinColumn = (typeof BUILTIN_COLUMNS)[number];
/** The columns of a new table. */
export const DEFAULT_COLUMNS: readonly string[] = ['number', 'title', 'status', 'urgency', 'assignee', 'activity'];
/** Columns filtered by the hub (the dashboard's ticket filters). */
export const HUB_COLUMNS: ReadonlySet<string> = new Set(['status', 'urgency', 'assignee', 'topic']);
/** Columns with a hub order (every order of the hub is descending). */
export const HUB_ORDERS: Readonly<Record<string, string>> = {
  activity: 'activity',
  created: 'created',
  urgency: 'urgency',
};
/** Columns filtered by a text. */
export const TEXT_COLUMNS: ReadonlySet<string> = new Set(['title', 'github_org', 'github_repo']);
export const WIDTH_MIN = 60;
export const WIDTH_MAX = 800;
export const WIDTH_DEFAULT = 160;

const FIELD_PREFIX = 'field:';
export const fieldColumn = (id: string): string => `${FIELD_PREFIX}${id}`;
/** The field ID of a `field:<id>` column, null for a built-in. */
export const fieldOf = (column: string): string | null =>
  column.startsWith(FIELD_PREFIX) ? column.slice(FIELD_PREFIX.length) : null;
/** A column of the contract (`view_column`): a built-in, or `field:<field ID>` of a UUIDv7. */
export const isColumn = (column: string): boolean =>
  (BUILTIN_COLUMNS as readonly string[]).includes(column) || isUuid7(fieldOf(column));

export type CellValue = FieldValue | null;

/** The value of `column` for `row` (null: empty, or not read yet). */
export function cellValue(state: StoreState, row: TaskRow, column: string): CellValue {
  const field = fieldOf(column);
  if (field !== null) return selectTaskFields(row.wg_id, row.task_id)(state)?.values[field] ?? null;
  switch (column) {
    case 'number':
      return row.number ?? null;
    case 'title': {
      const title = selectTitle(row.wg_id, row.task_id, row.title_event_id)(state);
      return title.status === 'verified' ? title.text : null;
    }
    case 'status':
      return taskStatus(row);
    case 'urgency':
      return taskUrgency(row);
    case 'assignee':
      return taskAssignee(row);
    case 'topic':
      return taskTopic(row);
    case 'github_org':
      return selectMeta(row.wg_id, row.task_id)(state)?.github_org || null;
    case 'github_repo':
      return selectMeta(row.wg_id, row.task_id)(state)?.github_repo || null;
    case 'labels':
      return selectTaskFields(row.wg_id, row.task_id)(state)?.labels ?? [];
    case 'workgroup':
      return row.wg_id;
    case 'created':
      return row.created_at;
    // the handling (ADR-1012): a column and filter of the overview while the hub has the feature on, never one of a
    // saved view (`handling.ts`)
    case HANDLING_COLUMN:
      return taskHandling(row);
    // the task state of the DFX Work design (the hub's `work_state` of the task's attention record): a column of the
    // page, never one of a saved view (`workStates.ts`)
    case STATE_COLUMN:
      return selectWorkState(row.task_id)(state);
    default:
      return row.last_activity_at;
  }
}

// --- filters ---

export type ColumnFilter =
  | { readonly column: string; readonly kind: 'text'; readonly text: string }
  | { readonly column: string; readonly kind: 'options'; readonly values: readonly string[] }
  | { readonly column: string; readonly kind: 'range'; readonly min: string; readonly max: string }
  | { readonly column: string; readonly kind: 'bool'; readonly value: 'yes' | 'no' | 'empty' };

/** A range filter (`checkRange`). */
export type RangeFilter = Extract<ColumnFilter, { kind: 'range' }>;

/**
 * Normalized text for a search (the title search and the text filters): NFKC, then the one rule of case and white space
 * of both clients (`folded`) – the agent tool's `search_text` (NFKC, `lower()`, `strip()`), no locale.
 */
export const searchText = (text: string): string => folded(text.normalize('NFKC'));

const two = (value: number) => String(value).padStart(2, '0');

/** The calendar day `YYYY-MM-DD` of an ISO time in the reader's local time zone (the year in four digits). */
export function localDay(iso: string): string {
  const date = new Date(iso);
  return `${String(date.getFullYear()).padStart(4, '0')}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;
}

const INTEGER_RE = /^[+-]?[0-9]+$/;
/** A time of the hub (`created_at`, `last_activity_at`): a day with a time of day that parses. */
const isTime = (value: string): boolean => /^\d{4}-\d{2}-\d{2}T/.test(value) && !Number.isNaN(Date.parse(value));

/**
 * The value a range compares, by the type of its bounds (the agent tool's `within`): a number for integer bounds, a day
 * `YYYY-MM-DD` for day bounds – a date as it is, a time by its calendar day in the reader's time zone (the contract's
 * `view_date_range`); null when the value is of another type (a text, a list, a date against numbers), which lies in
 * no range.
 */
function ranged(value: CellValue, numbers: boolean): number | string | null {
  if (numbers) return typeof value === 'number' ? value : null;
  if (typeof value !== 'string') return null;
  return isDate(value) ? value : isTime(value) ? localDay(value) : null;
}

/** Why a range filter does not apply: a bound not of its column's form (`min`, `max`), or the lower bound above the
 * upper one (`order`) – the agent tool's `range_invalid`. */
export type RangeProblem = 'min' | 'max' | 'order';

/** What `checkRange` finds: the bounds applied (null when none is set or one is invalid) and the problem. */
export interface RangeCheck {
  readonly bounds: readonly [string, string, boolean] | null;
  readonly problem: RangeProblem | null;
}

/**
 * The one check of a range filter, with the rules a saved view keeps (`views.ts`) and the agent tool's
 * (`parse_range`, `field_filter`): the number by task numbers (an integer, 1 or more), creation and last activity by
 * days `YYYY-MM-DD`, a custom field by safe integers when every bound is empty or an integer, else by its days; the lower
 * bound not above the upper one. A bound that is not of that form (`1.5`, `0` of the number, a partly typed day) or a
 * reversed range is a problem the input marks: the filter then narrows nothing – never an emptied or silently widened
 * result – and a view with it is refused (`range_invalid`).
 * A range the hub evaluates in `mode` (`toHub`) takes only the hub's days: a day outside the years 1900 to 2999 (`isDay`,
 * `agent_hub.tasks.days.DAY_MIN`, `DAY_MAX`) is a problem as well, so no clause the hub would refuse is sent; a range
 * the browser applies - every range while the switch is off - takes every calendar day, as before (invariant 11).
 */
export function checkRange(filter: RangeFilter, mode: HubRangeMode = 'off'): RangeCheck {
  const hub = toHub(filter, mode);
  const [low, high] = [stripped(filter.min), stripped(filter.max)];
  const numbers =
    filter.column === 'number' ||
    (filter.column !== 'created' &&
      filter.column !== 'activity' &&
      [low, high].every((side) => side === '' || INTEGER_RE.test(side)));
  const fits = (side: string) =>
    side === '' ||
    (numbers
      ? INTEGER_RE.test(side) && Number.isSafeInteger(Number(side)) && (filter.column !== 'number' || Number(side) >= 1)
      : isDate(side) && (!hub || isDay(side)));
  const reversed = low !== '' && high !== '' && (numbers ? Number(low) > Number(high) : low > high);
  const problem: RangeProblem | null = !fits(low) ? 'min' : !fits(high) ? 'max' : reversed ? 'order' : null;
  return { bounds: problem !== null || (low === '' && high === '') ? null : [low, high, numbers], problem };
}

/** Whether `value` passes `filter` (an empty filter passes everything). */
export function matchesFilter(filter: ColumnFilter, value: CellValue): boolean {
  switch (filter.kind) {
    case 'text': {
      const needle = searchText(filter.text);
      return needle === '' || (typeof value === 'string' && searchText(value).includes(needle));
    }
    case 'options': {
      if (filter.values.length === 0) return true;
      const held = Array.isArray(value) ? value : [value];
      // labels: every chosen one (as a view keeps them); a choice field: any chosen option
      const wanted = (id: string) => held.includes(id);
      return filter.column === 'labels' ? filter.values.every(wanted) : filter.values.some(wanted);
    }
    case 'range': {
      // a range with a problem narrows nothing: its input is marked instead (`checkRange`)
      const { bounds } = checkRange(filter);
      if (bounds === null) return true;
      const [low, high, numbers] = bounds;
      const held = ranged(value, numbers);
      if (held === null) return false;
      const bound = (side: string) => (side === '' ? null : numbers ? Number(side) : side);
      const [min, max] = [bound(low), bound(high)];
      return (min === null || held >= min) && (max === null || held <= max);
    }
    default:
      return filter.value === 'empty' ? value === null : value === (filter.value === 'yes');
  }
}

/** Whether a filter narrows anything, or is kept to be marked (a range with a problem, `checkRange`). */
export function filterSet(filter: ColumnFilter): boolean {
  switch (filter.kind) {
    case 'text':
      return stripped(filter.text) !== '';
    case 'options':
      return filter.values.length > 0;
    case 'range': {
      const check = checkRange(filter);
      return check.bounds !== null || check.problem !== null;
    }
    default:
      return true;
  }
}

/** Whether `column` holds a value of the sealed `task.fields` (labels and custom fields). */
export const sealedColumn = (column: string): boolean => column === 'labels' || fieldOf(column) !== null;

/**
 * Whether the labels and custom values of `row` are known (`knownTaskFields`): its newest `task.fields` was read and is
 * not locked, or it has none – its workgroup's `task.fields` were read to the start. Until then they are unknown –
 * not empty.
 */
export const valuesKnown = (state: StoreState, row: TaskRow): boolean => knownTaskFields(state, row) !== null;

/**
 * Whether the labels and custom values of `row` are locked (`selectFieldsLocked`: its newest `task.fields` cannot be
 * opened here, or not read completely): unknown for good, never "loading" – told apart from a row not read yet.
 */
export const valuesLocked = (state: StoreState, row: TaskRow): boolean =>
  selectFieldsLocked(row.wg_id, row.task_id)(state);

/**
 * Whether `row` passes every filter of the browser (module comment). A filter of labels or a custom field passes no
 * row whose values are unknown (not read yet, or locked): such a row is no "empty" value.
 */
export const matchesColumns = (state: StoreState, row: TaskRow, filters: readonly ColumnFilter[]): boolean =>
  filters.every(
    (filter) =>
      (!sealedColumn(filter.column) || valuesKnown(state, row)) &&
      matchesFilter(filter, cellValue(state, row, filter.column)),
  );

// --- order ---

export type SortDirection = 'asc' | 'desc';
export interface TableSort {
  readonly column: string;
  readonly direction: SortDirection;
}
export type SortKey = number | string | null;

/** The rank of a status or an urgency (their order, not their words). */
export function codeRank(column: string, value: string): number {
  return (column === 'status' ? (STATUSES as readonly string[]) : (URGENCIES as readonly string[])).indexOf(value);
}

/**
 * The order of two sort keys of one column, the agent tool's (`taskviews.sort_key`): numbers before texts, numbers by
 * value, texts in the one rule of case (`folded`) by code point – a total order, also for a column of numbers and texts
 * mixed (a field whose type changed).
 */
export function compareKeys(a: number | string, b: number | string): number {
  const [x, y] = [typeof a === 'number', typeof b === 'number'];
  if (x !== y) return x ? -1 : 1;
  return x ? Math.sign((a as number) - (b as number)) : byCodePoints(folded(a as string), folded(b as string));
}

/** `rows` ordered by `key` (stable; empty keys last in both directions). */
export function sortRows<T>(rows: readonly T[], key: (row: T) => SortKey, direction: SortDirection): T[] {
  const sign = direction === 'asc' ? 1 : -1;
  const keyed = rows.map((row, index) => ({ row, index, key: key(row) }));
  keyed.sort((a, b) => {
    if (a.key === null || b.key === null) return a.key === b.key ? a.index - b.index : a.key === null ? 1 : -1;
    const order = compareKeys(a.key, b.key);
    return order === 0 ? a.index - b.index : sign * order;
  });
  return keyed.map((item) => item.row);
}

/** The hub order of a sort (only descending orders exist at the hub), null when the browser sorts. */
export const hubOrder = (sort: TableSort | null): string | null =>
  sort !== null && sort.direction === 'desc' ? (HUB_ORDERS[sort.column] ?? null) : null;

// --- the hub's ranges (ADR-906 section 6, invariant 7; work package WM-25a) ---
//
// While the hub has work management on, a range over a value the hub holds - the number, the creation, the last
// activity - is the hub's: a condition of the hub part of a query, a day range evaluated by the hub for the reader's
// zone that every list request names (`core/work/zone.ts`), and counted by the counters as well. A day range goes to
// the hub only while that zone is the browser's own (`ownZone`): with a zone the hub does not take (`CET`: UTC is named
// instead) or refused, the hub's day would not be the day of the browser's clock the table shows, so the day ranges
// then stay the browser's, as with the switch off, and only the number goes (`HubRangeMode`). Over a sealed value - a
// date or integer custom field - a range stays the browser's (D-906-11). While the switch is off every range filters
// the loaded rows as before. The sorts stay as they are: the hub's order of a query part does not answer within 100 ms
// on a workgroup of 100,000 tasks (hub-call-inventory `V16`), so the table sends none until the hub's repair.

/** The column → the hub field a range over it compares (`checkRange` decides the form of its bounds). */
export const HUB_RANGE_FIELDS: Readonly<Record<string, string>> = {
  number: 'number',
  created: 'created',
  activity: 'updated',
};

/** Whether a filter is a range over a value the hub holds (`HUB_RANGE_FIELDS`). */
export const hubRange = (filter: ColumnFilter): filter is RangeFilter =>
  filter.kind === 'range' && Object.hasOwn(HUB_RANGE_FIELDS, filter.column);

/** Which ranges the hub evaluates: none (`off`, the switch is off), the number alone (`numbers`, the read does not name
 *  the browser's own zone) or every range over a value it holds (`all`). */
export type HubRangeMode = 'off' | 'numbers' | 'all';

/** The mode of a page: the switch, and whether its reads name the browser's own zone (`ownZone`). */
export const hubRangeMode = (on: boolean, ownZone: boolean): HubRangeMode =>
  !on ? 'off' : ownZone ? 'all' : 'numbers';

/** Whether the hub evaluates `filter` in `mode` (a day range only in `all`). */
export const toHub = (filter: ColumnFilter, mode: HubRangeMode): filter is RangeFilter =>
  hubRange(filter) && (mode === 'all' || (mode === 'numbers' && filter.column === 'number'));

/**
 * The conditions of the ranges the hub evaluates in `mode` among `filters` (`toHub`), as clauses of the hub part of a
 * query: the number as integers, creation and last activity as the reader's days (`>=` from the first instant of the
 * lower day, `<=` up to the last of the upper one). A range with a problem narrows nothing (`checkRange` with the hub's
 * days) and gives no clause.
 */
export function hubRangeClauses(
  filters: readonly ColumnFilter[],
  mode: HubRangeMode = 'all',
): Record<string, unknown>[] {
  const clauses: Record<string, unknown>[] = [];
  for (const filter of filters) {
    if (!toHub(filter, mode)) continue;
    const { bounds } = checkRange(filter, mode);
    if (bounds === null) continue;
    const [low, high, numbers] = bounds;
    const field = HUB_RANGE_FIELDS[filter.column]!;
    const value = (side: string) => (numbers ? Number(side) : side);
    if (low !== '') clauses.push({ field, op: '>=', value: value(low) });
    if (high !== '') clauses.push({ field, op: '<=', value: value(high) });
  }
  return clauses;
}

/**
 * The hub part of a query (the JSON text of its tree) of the query field's hub part `query` (or null) joined with the
 * table's ranges (module comment): the conditions under one `AND`, the query's own order kept; `query` itself when no
 * range applies or the ranges do not fit (`hubRangesFit`; `open`: the list key also has "only open tasks").
 */
export function withTableQuery(
  query: string | null,
  filters: readonly ColumnFilter[],
  mode: HubRangeMode = 'all',
  open = false,
): string | null {
  return joined(query, filters, mode, open) ?? query;
}

/** The bounds of a tree of the hub's parameter `query` (`agent_hub.tasks.query.MAX_TEXT`, `MAX_DEPTH`, `MAX_LEAVES`). */
const TREE_TEXT_MAX = 8192;
const TREE_DEPTH_MAX = 8;
const TREE_LEAVES_MAX = 50;

/** How deep a node of a tree is and how many clauses it holds (a clause is one level, as the hub counts them). */
function measure(node: unknown): { depth: number; leaves: number } {
  const record = node as Record<string, unknown>;
  const children = Array.isArray(record.and) ? record.and : Array.isArray(record.or) ? record.or : null;
  const below = children ?? ('not' in record ? [record.not] : null);
  if (below === null) return { depth: 1, leaves: 1 };
  const found = below.map(measure);
  return {
    depth: 1 + Math.max(0, ...found.map((item) => item.depth)),
    leaves: found.reduce((sum, item) => sum + item.leaves, 0),
  };
}

/**
 * The joined text (`withTableQuery`), null when no range is sent or the tree the hub gets breaks one of its bounds:
 * measured as the list and the counters send it - the hub's parameter `query` of the list key (`hubQueryOf`), with the
 * clause of "only open tasks" (`open`) beside the joined parts.
 */
function joined(
  query: string | null,
  filters: readonly ColumnFilter[],
  mode: HubRangeMode,
  open: boolean,
): string | null {
  const ranges = hubRangeClauses(filters, mode);
  if (ranges.length === 0) return null;
  const tree = query === null ? {} : (JSON.parse(query) as { where?: Record<string, unknown>; order?: unknown });
  const given = tree.where === undefined ? [] : Array.isArray(tree.where.and) ? tree.where.and : [tree.where];
  const parts = [...(given as unknown[]), ...ranges];
  const text = JSON.stringify({ ...tree, where: parts.length === 1 ? parts[0] : { and: parts } });
  const sent = hubQueryOf({ query: text, ...(open && { open: OPEN }) })!;
  const { depth, leaves } = measure((JSON.parse(sent) as { where: unknown }).where);
  return sent.length > TREE_TEXT_MAX || depth > TREE_DEPTH_MAX || leaves > TREE_LEAVES_MAX ? null : text;
}

/**
 * Whether the hub's ranges among `filters` join the query field's hub part `query` within the hub's bounds of a tree
 * (characters, depth, clauses) as the list and the counters send it, with "only open tasks" when `open` - or there is
 * no range to send. When they do not, the table sends the query alone and the ranges stay the browser's over the loaded
 * rows, as while the switch is off: the hub never gets a tree it refuses.
 */
export function hubRangesFit(
  query: string | null,
  filters: readonly ColumnFilter[],
  mode: HubRangeMode = 'all',
  open = false,
): boolean {
  return hubRangeClauses(filters, mode).length === 0 || joined(query, filters, mode, open) !== null;
}

/**
 * Whether the browser leaves `filter` out of its filters over the loaded rows: a range the hub evaluates in `mode`
 * (`toHub`) that the list key sends (`sent`, `hubRangesFit`), or one with a problem of the hub's days, which is marked
 * and narrows nothing. While the switch is off, and for a range kept in the browser, nothing is left out.
 */
export const leftToHub = (filter: ColumnFilter, mode: HubRangeMode, sent: boolean): boolean =>
  toHub(filter, mode) && (sent || checkRange(filter, mode).problem !== null);

// --- settings ---

export interface TableConfig {
  readonly columns: readonly string[];
  readonly sort: TableSort | null;
  readonly widths: Readonly<Record<string, number>>;
  readonly filters: readonly ColumnFilter[];
  /** Column key → the name the header shows instead of the built-in or field name. */
  readonly titles: Readonly<Record<string, string>>;
  /**
   * "Only not unique": only the rows whose unique text another task of their topic holds as well – while it is on, the
   * topic-wide scan runs (`fields.ts` `selectNotUnique`, as the agent tool counts); while it is off and no unique field
   * is being edited, a unique column marks only the loaded rows that share a value (`duplicateTasks`).
   */
  readonly notUnique: boolean;
}

export const DEFAULT_CONFIG: TableConfig = {
  columns: DEFAULT_COLUMNS,
  sort: null,
  widths: {},
  filters: [],
  titles: {},
  notUnique: false,
};

/** `columns` with `column` shown or hidden (a new one at the end). */
export const toggleColumn = (columns: readonly string[], column: string): string[] =>
  columns.includes(column) ? columns.filter((item) => item !== column) : [...columns, column];

/** `columns` with `column` moved by `delta` places (kept inside the list). */
export function moveColumn(columns: readonly string[], column: string, delta: number): string[] {
  const from = columns.indexOf(column);
  if (from < 0) return [...columns];
  const to = Math.min(columns.length - 1, Math.max(0, from + delta));
  const next = columns.filter((item) => item !== column);
  next.splice(to, 0, column);
  return next;
}

/** A column width in pixels, kept between `WIDTH_MIN` and `WIDTH_MAX`. */
export const clampWidth = (width: number): number =>
  Math.round(Math.min(WIDTH_MAX, Math.max(WIDTH_MIN, Number.isFinite(width) ? width : WIDTH_DEFAULT)));

/** The filters with the one of `filter.column` replaced (removed when it narrows nothing). */
export function withFilter(filters: readonly ColumnFilter[], filter: ColumnFilter): ColumnFilter[] {
  const others = filters.filter((item) => item.column !== filter.column);
  return filterSet(filter) ? [...others, filter] : others;
}

// Grouping of the dashboard's list and table (ADR-455 section 5a): by topic, label, status, urgency, person or a
// single-choice custom field of the topic filter. No React; the screen (`ui/screens/tasks/Grouping.tsx`) names the
// groups.
//
// - In the browser over the loaded rows (the names are sealed): a row's keys are the codes and IDs of the row, its
//   labels or the option ID of the field (`cellValue` of `table.ts`); a row without a value is in the group `none`, a
//   row with several labels in the group of each of them.
// - Order of the groups: status and urgency follow their code order (todo, inProgress, completed; urgent, high, normal,
//   low), every other grouping is sorted by the group's name; then `none`, then `locked` (labels or values that cannot
//   be opened here), then `unknown` (not read yet) last. Inside a group the rows keep the order they were given in (the
//   list's order or the table's sort).
// - A saved view keeps the grouping (`group_by`, contract `view_group_by`) and the collapsed groups (`collapsed`, at
//   most 200 keys of `view_group_key`: a status or urgency code, a UUIDv7 or `none`).
// - The grouping by responsible person (`PERSON`, `people.ts`) is no grouping of the contract: a row's key is its
//   responsible person, the groups follow the hub's counts (`personGroups`), and a saved view does not keep it.
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { byCodePoints, type FieldDef, folded } from './fields';
import { attributionOf, type PeopleCounts, PERSON } from './people';
import { rowStatus } from './filters';
import { cellValue, fieldOf, sealedColumn, valuesKnown, valuesLocked } from './table';
import { STATUSES, URGENCIES } from './tickets';

/** The groupings besides `field:<id>` (a single-choice field). */
export const GROUP_BYS = ['topic', 'labels', 'status', 'urgency', 'assignee'] as const;
/** The key of the group of the rows without a value. */
export const NO_VALUE = 'none';
/** The most collapsed groups a view keeps (`body_view_profile.collapsed`). */
export const COLLAPSED_MAX = 200;

const UUID7 = '[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}';
const GROUP_BY_RE = new RegExp(`^(${GROUP_BYS.join('|')}|field:${UUID7})$`);
const GROUP_KEY_RE = new RegExp(`^(${[...STATUSES, ...URGENCIES, NO_VALUE].join('|')}|${UUID7})$`);

/** Whether `value` is a grouping of the contract (`view_group_by`): one of `GROUP_BYS` or `field:<UUIDv7>`. */
export const isGroupBy = (value: unknown): value is string => typeof value === 'string' && GROUP_BY_RE.test(value);

/**
 * The grouping that applies: a field grouping only by a single-choice field of `fields` (the topic filter's), archived
 * or not – any other field grouping (a stored view's of another type, or without its topic) groups nothing.
 */
export function groupingFor(by: string | null, fields: readonly FieldDef[]): string | null {
  const field = by === null ? null : fieldOf(by);
  if (field === null) return by;
  // an archived single-choice field still groups (its values stay): the agent tool's rule (ADR-455 section 5a)
  return fields.some((def) => def.id === field && def.type === 'single') ? by : null;
}

/** Whether `value` is the key of a group of the contract (`view_group_key`). */
export const isGroupKey = (value: unknown): value is string => typeof value === 'string' && GROUP_KEY_RE.test(value);

/**
 * The collapsed groups as a view keeps them: contract keys only, each once, at most `COLLAPSED_MAX` (the screen never
 * collapses more, `toggleCollapsed`; the bound only cuts a stored view of another client beyond the contract).
 */
export const collapsedKeys = (keys: readonly unknown[]): string[] =>
  [...new Set(keys.filter(isGroupKey))].slice(0, COLLAPSED_MAX);

/** The group of rows whose labels or custom values are not read yet: shown last, never stored. */
export const UNKNOWN = 'unknown';
/** The group of rows whose labels or custom values are locked (`valuesLocked`): shown last, never stored. */
export const LOCKED = 'locked';

/**
 * The groups `row` belongs to under `by` (at least one: `none` without a value, `locked` while its labels or custom
 * values are locked, `unknown` while they are not read yet; by person none for a task whose opener can never be known).
 */
export function groupKeys(state: StoreState, row: TaskRow, by: string): readonly string[] {
  // by responsible person (`people.ts`): one person for every task, `unknown` only while its opener is not read yet, and
  // no group at all for a task whose opener can never be known (the screen names it, `unresolvedRows`)
  if (by === PERSON) {
    const found = attributionOf(state, row);
    return found.kind === 'person' ? [found.person] : found.kind === 'pending' ? [UNKNOWN] : [];
  }
  if (sealedColumn(by) && !valuesKnown(state, row)) return [valuesLocked(state, row) ? LOCKED : UNKNOWN];
  // a status or urgency code this client does not know (a newer hub's) is a group of its own, after the known ones –
  // never taken for a known code (ADR-455 section 2, the agent tool's rule)
  const raw: unknown = by === 'status' ? row.status : by === 'urgency' ? row.urgency : undefined;
  if (typeof raw === 'string' && raw !== '') return [raw];
  // a grouping is a column key (`field:<id>` included)
  const value = cellValue(state, row, by);
  if (Array.isArray(value)) return value.length === 0 ? [NO_VALUE] : [...new Set(value as readonly string[])];
  return typeof value === 'string' && value !== '' ? [value] : [NO_VALUE];
}

/** The groups of each of `rows` under `by` (one selector; the same map while no row changed its groups). */
export function selectGroupKeys(
  rows: readonly TaskRow[],
  by: string,
): (state: StoreState) => ReadonlyMap<string, readonly string[]> {
  let last: ReadonlyMap<string, readonly string[]> | null = null;
  let lastText = '';
  return (state) => {
    const next = new Map(rows.map((row) => [row.task_id, groupKeys(state, row, by)]));
    const text = JSON.stringify([...next]);
    if (last === null || text !== lastText) {
      last = next;
      lastText = text;
    }
    return last;
  };
}

export interface Group<T> {
  readonly key: string;
  readonly rows: readonly T[];
}

/** The code order of the status and urgency groupings (most urgent first). */
const CODE_ORDER: Readonly<Record<string, readonly string[]>> = {
  status: STATUSES,
  urgency: [...URGENCIES].reverse(),
};

/**
 * The groups of `rows` under `by` in their order (module comment); `keysOf` names a row's groups, `nameOf` a group's
 * name (for the groupings sorted by name).
 */
export function groupRows<T>(
  rows: readonly T[],
  by: string,
  keysOf: (row: T) => readonly string[],
  nameOf: (key: string) => string,
): Group<T>[] {
  const found = new Map<string, T[]>();
  for (const row of rows) {
    for (const key of keysOf(row)) {
      const list = found.get(key);
      if (list === undefined) found.set(key, [row]);
      else list.push(row);
    }
  }
  const codes = CODE_ORDER[by];
  const rank = (key: string) => (key === UNKNOWN ? 3 : key === LOCKED ? 2 : key === NO_VALUE ? 1 : 0);
  // the agent tool's order: codes in their order (a code it does not know after them), else the name in the one rule
  // of case by code point (no locale); then the key
  const place = (key: string) => (codes!.includes(key) ? codes!.indexOf(key) : codes!.length);
  const compare =
    codes === undefined
      ? (a: string, b: string) => byCodePoints(folded(nameOf(a)), folded(nameOf(b))) || byCodePoints(a, b)
      : (a: string, b: string) => place(a) - place(b) || byCodePoints(a, b);
  return [...found]
    .map(([key, list]) => ({ key, rows: list }))
    .sort((a, b) => rank(a.key) - rank(b.key) || compare(a.key, b.key));
}

/**
 * The groups by responsible person in their order (06-web.md section 5.1a): every person the hub counts open tasks for,
 * most open tasks first as the hub orders them - also one whose rows are not loaded yet (no rows then) -, then the
 * people of loaded rows the hub names none for (only closed tasks under the filters), by name, then `unknown` last.
 * Without the hub's counts (`people` null: not read yet or failed) the groups of the rows as they are. While a filter
 * of the browser narrows the rows (`narrowed`: "Only my tasks", the search, labels, the table's filters - the hub's
 * figures do not know them) a person without a row that passes is no group: the hub's people keep their order, but only
 * those with rows.
 */
export function personGroups<T>(
  groups: readonly Group<T>[],
  people: PeopleCounts | null,
  narrowed = false,
): Group<T>[] {
  if (people === null) return [...groups];
  const found = new Map(groups.map((group) => [group.key, group]));
  const counted = people.order.flatMap((key) => {
    const group = found.get(key);
    return group !== undefined ? [group] : narrowed ? [] : [{ key, rows: [] }];
  });
  return [...counted, ...groups.filter((group) => !people.counts.has(group.key))];
}

/** How many of `rows` are open (status `todo` or `inProgress`): what a header by person compares with the hub's
 *  open tasks of the person. */
export const openRows = (rows: readonly TaskRow[]): number =>
  rows.filter((row) => rowStatus(row) !== 'completed').length;

/** The rows that stand in no group under `by` (by person: whose opener can never be known, `attributionOf`). */
export const ungrouped = <T>(rows: readonly T[], keysOf: (row: T) => readonly string[]): T[] =>
  rows.filter((row) => keysOf(row).length === 0);

/** Whether collapsing `key` is refused: it is not collapsed yet and `COLLAPSED_MAX` groups already are. */
export const collapseRefused = (collapsed: readonly string[], key: string): boolean =>
  !collapsed.includes(key) && collapsedKeys(collapsed).length >= COLLAPSED_MAX;

/**
 * `collapsed` with `key` collapsed or expanded again; `collapsed` itself, unchanged, when the collapse is refused
 * (`collapseRefused`: a view keeps at most `COLLAPSED_MAX`, so the 201st collapse would be lost on saving) – the screen
 * says so.
 */
export const toggleCollapsed = (collapsed: readonly string[], key: string): readonly string[] =>
  collapsed.includes(key)
    ? collapsed.filter((item) => item !== key)
    : collapseRefused(collapsed, key)
      ? collapsed
      : [...collapsed, key];

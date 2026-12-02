// Grouping of the dashboard's list and table (ADR-455 section 5a): by topic, label, status, urgency, person or a
// single-choice custom field of the topic filter. No React; the screen (`ui/screens/tasks/Grouping.tsx`) names the
// groups.
//
// - In the browser over the loaded rows (the names are sealed): a row's keys are the codes and IDs of the row, its
//   labels or the option ID of the field (`cellValue` of `table.ts`); a row without a value is in the group `none`, a
//   row with several labels in the group of each of them.
// - Order of the groups: status and urgency follow their code order (todo, inProgress, completed; urgent, high, normal,
//   low), every other grouping is sorted by the group's name; `none` is always last. Inside a group the rows keep the
//   order they were given in (the list's order or the table's sort).
// - A saved view keeps the grouping (`group_by`) and the collapsed groups (`collapsed`, their keys).
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { cellValue, fieldOf } from './table';
import { STATUSES, URGENCIES } from './tickets';

/** The groupings besides `field:<id>` (a single-choice field). */
export const GROUP_BYS = ['topic', 'labels', 'status', 'urgency', 'assignee'] as const;
/** The key of the group of the rows without a value. */
export const NO_VALUE = 'none';
/** The most collapsed groups a view keeps. */
export const COLLAPSED_MAX = 100;

/** Whether `value` is a grouping: one of `GROUP_BYS` or `field:<id>`. */
export const isGroupBy = (value: unknown): value is string =>
  typeof value === 'string' && ((GROUP_BYS as readonly string[]).includes(value) || (fieldOf(value) ?? '') !== '');

/** The groups `row` belongs to under `by` (at least one: `none` without a value). */
export function groupKeys(state: StoreState, row: TaskRow, by: string): readonly string[] {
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
  const rank = (key: string) => (key === NO_VALUE ? 1 : 0);
  const compare =
    codes === undefined
      ? (a: string, b: string) => nameOf(a).localeCompare(nameOf(b))
      : (a: string, b: string) => codes.indexOf(a) - codes.indexOf(b);
  return [...found]
    .map(([key, list]) => ({ key, rows: list }))
    .sort((a, b) => rank(a.key) - rank(b.key) || compare(a.key, b.key));
}

/** `collapsed` with `key` collapsed or expanded again. */
export const toggleCollapsed = (collapsed: readonly string[], key: string): string[] =>
  collapsed.includes(key) ? collapsed.filter((item) => item !== key) : [...collapsed, key];

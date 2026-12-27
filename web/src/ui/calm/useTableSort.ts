// The order of a sortable `ResponsiveTable` (06-web.md section 12.3a, "Tables"): a click on a column's header orders
// the rows by it, a second click on the same column turns the order round. A column of numbers (`kind: 'num'` or
// `numeric`) starts descending - the largest first -, every other column ascending. A column orders by its
// `sortValue`: numbers by their value, texts by the locale's order with numbers in them read as numbers; a row without
// a value stands last in both directions. The order is a state of the page while it is open, as the design keeps it.
import { useCallback, useMemo, useState } from 'react';
import type { Column, TableSort } from './ResponsiveTable';

/** The direction a column orders by on its first click. */
export function firstDirection<T>(column: Pick<Column<T>, 'kind' | 'numeric'>): TableSort['direction'] {
  return column.kind === 'num' || column.numeric === true ? 'desc' : 'asc';
}

/** The order after a click on the column `id`: its first direction, or the other one when it already orders. */
export function nextSort<T>(columns: readonly Column<T>[], current: TableSort | undefined, id: string): TableSort {
  if (current?.column === id) return { column: id, direction: current.direction === 'asc' ? 'desc' : 'asc' };
  const column = columns.find((item) => item.id === id);
  return { column: id, direction: column === undefined ? 'asc' : firstDirection(column) };
}

type SortKey = string | number | null;

/** Compares two values of a column: numbers by their value, texts by the locale's order, a missing one last. */
function keyOrder(direction: TableSort['direction'], locale: string): (a: SortKey, b: SortKey) => number {
  const collator = new Intl.Collator(locale, { sensitivity: 'base', numeric: true });
  const sign = direction === 'desc' ? -1 : 1;
  return (a, b) => {
    if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1;
    return sign * (typeof a === 'number' && typeof b === 'number' ? a - b : collator.compare(String(a), String(b)));
  };
}

/** Compares two rows by `column` as its head orders them; rows of a column without a value stay as they are. */
export function compareColumn<T>(
  column: Pick<Column<T>, 'sortValue'>,
  direction: TableSort['direction'],
  locale: string,
): (a: T, b: T) => number {
  const value = column.sortValue;
  const order = keyOrder(direction, locale);
  return (a, b) => (value === undefined ? 0 : order(value(a), value(b)));
}

/** `rows` in the order `sort` (a copy; the rows as given without an order or a value to order by). */
export function sortRows<T>(
  rows: readonly T[],
  columns: readonly Column<T>[],
  sort: TableSort | undefined,
  locale = 'en',
): readonly T[] {
  const column = sort === undefined ? undefined : columns.find((item) => item.id === sort.column);
  const value = column?.sortValue;
  if (sort === undefined || value === undefined) return rows;
  const order = keyOrder(sort.direction, locale);
  return rows
    .map((row, index) => ({ row, index, key: value(row) }))
    .sort((a, b) => order(a.key, b.key) || a.index - b.index)
    .map((entry) => entry.row);
}

export interface TableSortState<T> {
  /** The rows in the current order. */
  readonly rows: readonly T[];
  readonly sort: TableSort | undefined;
  /** The `onSort` of the table. */
  readonly onSort: (column: string) => void;
}

/** The order of a table's rows: hand `rows`, `sort` and `onSort` to `ResponsiveTable`. */
export function useTableSort<T>(
  columns: readonly Column<T>[],
  rows: readonly T[],
  options: { readonly initial?: TableSort; readonly locale?: string } = {},
): TableSortState<T> {
  const [sort, setSort] = useState<TableSort | undefined>(options.initial);
  const onSort = useCallback((id: string) => setSort((current) => nextSort(columns, current, id)), [columns]);
  const sorted = useMemo(() => sortRows(rows, columns, sort, options.locale), [rows, columns, sort, options.locale]);
  return { rows: sorted, sort, onSort };
}

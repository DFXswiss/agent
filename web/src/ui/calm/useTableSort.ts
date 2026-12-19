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
  const collator = new Intl.Collator(locale, { sensitivity: 'base', numeric: true });
  const sign = sort.direction === 'desc' ? -1 : 1;
  return rows
    .map((row, index) => ({ row, index, key: value(row) }))
    .sort((a, b) => {
      if (a.key === null || b.key === null) return a.key === b.key ? a.index - b.index : a.key === null ? 1 : -1;
      const order =
        typeof a.key === 'number' && typeof b.key === 'number'
          ? a.key - b.key
          : collator.compare(String(a.key), String(b.key));
      return order === 0 ? a.index - b.index : sign * order;
    })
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

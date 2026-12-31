// A row of a list page whose landing page shows the same things as a card table (`ResponsiveTable`): laid out from the
// table's own columns, so a thing has the same cells in both places. The `title` stands on the first line with the
// row's `menu` at its right, the other cells wrap below it; from `md` each names its column, as the table's head does
// there, and on a phone it stands alone, as in the table's phone rows (a time names itself there, `TimeCell`). A cell without content is left out.
// `columnSorts` gives the list page the orders of the table's heads.
import type { RowProps } from '../lists/WindowedList';
import type { SortDef } from './FullListPage';
import { ofWhole } from './orders';
import type { Column } from './ResponsiveTable';
import { compareColumn, firstDirection } from './useTableSort';

export interface ColumnItem<T> {
  readonly row: T;
  /** The columns of the table (stable while they show the same). */
  readonly columns: readonly Column<T>[];
}

export function ColumnRow<T>({ item }: RowProps<ColumnItem<T>>) {
  const { row, columns } = item;
  const cells = columns.map((column) => ({ column, cell: column.cell(row) })).filter(({ cell }) => cell !== null);
  const of = (kind: 'title' | 'menu') => cells.filter(({ column }) => column.kind === kind);
  return (
    // the row is the positioned box of a title that covers it (`ROW_HIT`); its menu stands above that
    <div className="relative flex min-w-0 items-start gap-2">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        {of('title').map(({ column, cell }) => (
          <div key={column.id} className="min-w-0 font-semibold [overflow-wrap:anywhere]">
            {cell}
          </div>
        ))}
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-600">
          {cells
            .filter(({ column }) => column.kind !== 'title' && column.kind !== 'menu')
            .map(({ column, cell }) => (
              <span key={column.id} className="min-w-0 [overflow-wrap:anywhere]">
                <span className="hidden md:inline">{column.header}: </span>
                {cell}
              </span>
            ))}
        </div>
      </div>
      {of('menu').map(({ column, cell }) => (
        <span key={column.id} className="relative z-[1] shrink-0">
          {cell}
        </span>
      ))}
    </div>
  );
}

/** The orders of a list page as the heads of the table give them: by each column that orders, in its first
 *  direction. Each is one of the whole list (`ofWhole`): a list still read in pages keeps its own order until then. */
export function columnSorts<T>(columns: readonly Column<T>[], locale: string): readonly SortDef<ColumnItem<T>>[] {
  return columns
    .filter((column) => column.sortable === true && column.sortValue !== undefined)
    .map((column) => {
      const compare = compareColumn(column, firstDirection(column), locale);
      const byRow = (a: ColumnItem<T>, b: ColumnItem<T>): number => compare(a.row, b.row);
      return { id: column.id, label: column.header, compare: ofWhole(byRow) };
    });
}

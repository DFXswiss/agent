// A table that never scrolls sideways (ADR-796: no horizontal overflow). Each column has a priority: 1 is always
// shown, 2 from `md`, 3 from `lg`. Below `md` each row is a stacked card with its cells as "label: value" lines – the
// label is the column header, taken from `data-label` by the cell's `before:` content, as the phone cards of the task
// list do –; from `md` it is a table whose cells break long words instead of widening it. One markup for both – the same cells, laid
// out by the breakpoint – so nothing is rendered twice (06-web.md section 12.3b); the roles are set explicitly because
// a table laid out as blocks would lose them. A header may order the rows (`aria-sort`, a button); a cell may hold a
// `UsageBar`. The table is for the bounded rows of a landing page (at most `limit`, 10) and marks its body with
// `data-calm-list`; a longer list is a sub-page (`FullListPage`).
//
// A table of many columns may ask to scroll sideways (`scroll`): from `md` it then takes the width its cells need and
// scrolls inside its own frame, which is marked `data-scroll-ok` on purpose (06-web.md section 12.3c C12) and can be
// scrolled by keyboard; the page itself never scrolls sideways, and below `md` the rows stay stacked cards.
import '../../core/i18n/lazy/calm';
import type { ReactNode } from 'react';
import { useI18n } from '../i18n';
import type { RowAttributes } from '../lists/WindowedList';
import { OVERVIEW_LIMIT } from './Overview';

export type Priority = 1 | 2 | 3;

export interface Column<T> {
  readonly id: string;
  /** The header, also the label of the cell in a stacked card. */
  readonly header: string;
  readonly cell: (row: T) => ReactNode;
  /** 1 (default): always shown, 2: from `md`, 3: from `lg`. */
  readonly priority?: Priority;
  /** Numbers stand at the end of their column. */
  readonly align?: 'start' | 'end';
  /** The header orders the rows (with `onSort`). */
  readonly sortable?: boolean;
}

export interface TableSort {
  readonly column: string;
  readonly direction: 'asc' | 'desc';
}

/** A last row below the rows (a total), never ordered with them: its cells by column ID, a column without one stays
 *  empty. Below `md` it is a card of its own after the cards of the rows, whose lines are exactly its filled cells,
 *  also those of a column of priority 2 the rows' cards leave out (a column of priority 3 stays out of the card). */
export interface TableFooter {
  /** The accessible name of the row. */
  readonly label: string;
  readonly cells: Readonly<Record<string, ReactNode>>;
  readonly attributes?: RowAttributes;
}

export interface ResponsiveTableProps<T> {
  /** The accessible name of the table. */
  readonly label: string;
  readonly columns: readonly Column<T>[];
  /** The rows in their order; only the first `limit` are shown. */
  readonly rows: readonly T[];
  readonly getKey: (row: T) => string;
  readonly limit?: number;
  /** The current order and the request to order by a column (the caller orders the rows and flips the direction). */
  readonly sort?: TableSort;
  readonly onSort?: (column: string) => void;
  readonly rowAttributes?: (row: T) => RowAttributes;
  /** From `md` the table takes the width of its cells and scrolls sideways inside its frame `<testId>.frame`. */
  readonly scroll?: boolean;
  /** The last row, after every row whatever their order (`TableFooter`). */
  readonly footer?: TableFooter;
  /** From `md` the table stands in a white rounded frame `<testId>.frame` with a tinted header and rows of 52 px (the
   *  compact table of a page whose table is its whole content, the open pull request overview); below `md` the rows
   *  stay stacked cards. Not with `scroll`. */
  readonly framed?: boolean;
  /** The test id of the table; its rows are `<testId>.row`, cells `<testId>.cell`, sort buttons `<testId>.sort`. */
  readonly testId?: string;
}

/** A cell per priority: a "label: value" line of the card below `md` (the label left, from `data-label`, the value
 *  right; a line of text is 32 px high, a control in it brings its own touch target), a table cell from its breakpoint. A cell without any content (its column
 *  rendered nothing for this row: no notice, no warning) is no line of the card – a label with nothing beside it
 *  only makes the card longer –; in the table it stays, as the empty cell of its column. */
const CELL: Readonly<Record<Priority, string>> = {
  1:
    'flex min-h-8 items-center justify-end gap-2 text-right before:mr-auto before:shrink-0 before:text-left ' +
    'before:text-xs before:font-normal before:text-gray-600 before:content-[attr(data-label)] empty:hidden ' +
    'md:table-cell md:min-h-0 md:text-left md:before:content-none md:empty:table-cell',
  2: 'hidden md:table-cell',
  3: 'hidden lg:table-cell',
};
const HEAD: Readonly<Record<Priority, string>> = { 1: '', 2: '', 3: 'hidden lg:table-cell' };
/** A cell of the footer row: below `md` a filled one is a line of its card (as a cell of priority 1) and an empty one is
 *  no line (as a cell of priority 2); from its breakpoint each stays in its column, a column of priority 3 from `lg`. */
const footCell = (priority: Priority, filled: boolean): string =>
  priority === 3 ? CELL[3] : filled ? CELL[1] : CELL[2];
const ARIA_SORT = { asc: 'ascending', desc: 'descending' } as const;

/** The footer row (`TableFooter`) in a row group of its own after the body, so no order of the rows moves it. */
function Footer<T>(props: {
  readonly footer: TableFooter;
  readonly columns: readonly Column<T>[];
  readonly testId: string;
}) {
  const { footer, columns, testId } = props;
  const { className = '', ...data } = footer.attributes ?? {};
  return (
    <tfoot role="rowgroup" className="mt-2 flex min-w-0 flex-col md:mt-0 md:table-footer-group">
      <tr
        role="row"
        aria-label={footer.label}
        className={`flex min-w-0 flex-col rounded-lg border border-gray-300 bg-gray-50 px-3 py-1 md:table-row md:rounded-none md:border-0 md:bg-transparent md:p-0 ${className}`}
        data-testid={`${testId}.footer`}
        {...data}
      >
        {columns.map((column) => {
          const filled = column.id in footer.cells;
          return (
            <td
              key={column.id}
              role="cell"
              className={`min-w-0 align-middle [overflow-wrap:anywhere] md:border-t-2 md:border-gray-300 md:px-3 md:py-2 ${
                column.align === 'end' ? 'md:text-right' : ''
              } ${footCell(column.priority ?? 1, filled)}`}
              data-testid={`${testId}.footer.cell`}
              data-column={column.id}
              data-label={column.header}
            >
              {footer.cells[column.id]}
            </td>
          );
        })}
      </tr>
    </tfoot>
  );
}

export function ResponsiveTable<T>(props: ResponsiveTableProps<T>) {
  const { label, columns, rows, getKey, limit = OVERVIEW_LIMIT, sort, onSort, scroll = false } = props;
  const { testId = 'calm.table', footer } = props;
  const framed = props.framed === true && !scroll;
  const { t } = useI18n();
  const table = (
    <table
      role="table"
      aria-label={label}
      className={`block w-full min-w-0 text-sm md:table${scroll ? ' md:w-max md:min-w-full' : ''}`}
      data-testid={testId}
    >
      <thead role="rowgroup" className="hidden md:table-header-group">
        <tr role="row">
          {columns.map((column) => {
            const sorted = sort?.column === column.id ? sort.direction : null;
            return (
              <th
                key={column.id}
                role="columnheader"
                scope="col"
                {...(sorted !== null && { 'aria-sort': ARIA_SORT[sorted] })}
                className={`border-b border-gray-200 px-3 py-2 text-xs ${
                  framed ? 'bg-gray-100 font-semibold text-gray-700 md:px-4 md:py-3' : 'font-medium text-gray-600'
                } ${
                  column.align === 'end' ? 'text-right' : 'text-left'
                } ${HEAD[column.priority ?? 1]}`}
                data-column={column.id}
              >
                {column.sortable === true && onSort !== undefined ? (
                  <button
                    type="button"
                    className="-my-2 inline-flex min-h-11 min-w-11 items-center gap-1 rounded font-medium focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
                    aria-label={t('calm.table.sort', { column: column.header })}
                    onClick={() => onSort(column.id)}
                    data-testid={`${testId}.sort`}
                    data-column={column.id}
                  >
                    {column.header}
                    <svg viewBox="0 0 20 20" className="h-3 w-3 shrink-0" aria-hidden="true" focusable="false">
                      <path d="M10 3l4 5H6z" fill="currentColor" opacity={sorted === 'asc' ? 1 : 0.3} />
                      <path d="M10 17l4-5H6z" fill="currentColor" opacity={sorted === 'desc' ? 1 : 0.3} />
                    </svg>
                  </button>
                ) : (
                  column.header
                )}
              </th>
            );
          })}
        </tr>
      </thead>
      <tbody role="rowgroup" className="flex min-w-0 flex-col gap-2 md:table-row-group" data-calm-list="">
        {rows.slice(0, limit).map((row) => {
          const { className = '', ...data } = props.rowAttributes?.(row) ?? {};
          return (
            <tr
              key={getKey(row)}
              role="row"
              className={`flex min-w-0 flex-col rounded-lg border border-gray-200 bg-white px-3 py-1 md:table-row md:rounded-none md:border-0 md:p-0 ${
                framed ? 'md:h-[52px] md:[&:last-child>td]:border-b-0' : ''
              } ${className}`}
              data-calm-item=""
              data-testid={`${testId}.row`}
              {...data}
            >
              {columns.map((column) => (
                <td
                  key={column.id}
                  role="cell"
                  className={`min-w-0 align-middle [overflow-wrap:anywhere] md:border-b md:border-gray-100 ${
                    framed ? 'md:px-4 md:py-0' : 'md:px-3 md:py-2'
                  } ${
                    column.align === 'end' ? 'md:text-right' : ''
                  } ${CELL[column.priority ?? 1]}`}
                  data-testid={`${testId}.cell`}
                  data-column={column.id}
                  data-label={column.header}
                >
                  {column.cell(row)}
                </td>
              ))}
            </tr>
          );
        })}
      </tbody>
      {footer !== undefined && <Footer footer={footer} columns={columns} testId={testId} />}
    </table>
  );
  if (framed)
    return (
      // the frame clips the table's corners; nothing in it is wider than the frame, so it never scrolls
      <div
        className="min-w-0 md:overflow-hidden md:rounded-lg md:border md:border-gray-200 md:bg-white"
        data-testid={`${testId}.frame`}
      >
        {table}
      </div>
    );
  if (!scroll) return table;
  return (
    // a keyboard reaches the frame to scroll it; its name is the table's
    <div
      role="region"
      aria-label={label}
      tabIndex={0}
      className="min-w-0 md:overflow-x-auto"
      data-scroll-ok=""
      data-testid={`${testId}.frame`}
    >
      {table}
    </div>
  );
}

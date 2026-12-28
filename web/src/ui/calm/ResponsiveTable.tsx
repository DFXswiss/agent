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
//
// The card table of the DFX Work design (06-web.md section 12.3a, "Tables"): once a column names its `kind`, the
// table is laid out as the design's table. `card` gives it the card's frame (radius 12, a 1 px line, the surface); the
// head is the card's surface with a 1 px line below it, never a tinted row. Below `md` each row is two lines instead of
// "label: value" lines: the `title` on the first line (with the row's `menu` at its top right), then the `status`, the
// `time` and the further cells on the second line; a column of kind `extra` is left out on a phone and up to 1180 px, as
// the prototype's card tables, never a column by its place. `time` and `num` are the monospace of times and counts. On a phone the table has no head row, as the
// prototype's phone rows; its header buttons order the rows from `md`. `useTableSort` (`useTableSort.ts`) holds the order: a `num` column starts descending, every
// other one ascending. `ROW_HIT` makes a link of the title cover its whole row.
//
// The card's frame clips nothing, so the menu of a last row opens past its lower edge: instead of clipping, the hover
// tint of the last row and a sticky head take the frame's inner corners themselves (`INNER`). A capped table
// (`capped`, the design's `scroll` table) keeps its rows in a frame of at most 480 px from `md`, scrollable by mouse and
// keyboard, with the head sticky at its top; that frame clips its own content, so a row menu at its end opens into the
// frame's scrollable area there.
//
// What opens from a row and holds a chart (`below`) stands in a row of its own below it, one cell over every column, at
// every width (ADR-3757): a chart never stands in a cell beside other cells.
import '../../core/i18n/lazy/calm';
import { Fragment, memo, type ReactElement, type ReactNode, useId } from 'react';
import type { ListId } from '../../core/lists/ids';
import { useI18n } from '../i18n';
import { Card } from './Card';
import type { RowAttributes } from '../lists/WindowedList';
import { OVERVIEW_LIMIT } from './Overview';

export type Priority = 1 | 2 | 3;

/** The kind of a column of the card table (module comment): its place in a phone's two lines and its type. */
export type ColumnKind = 'title' | 'status' | 'time' | 'num' | 'extra' | 'menu';

export interface Column<T> {
  readonly id: string;
  /** The header, also the label of the cell in a stacked card (of the column `menu` read by screen readers only). */
  readonly header: string;
  readonly cell: (row: T) => ReactNode;
  /** 1 (default): always shown, 2: from `md`, 3: from `lg`. */
  readonly priority?: Priority;
  /** Numbers stand at the end of their column. */
  readonly align?: 'start' | 'end';
  /** The header orders the rows (with `onSort`). */
  readonly sortable?: boolean;
  /** The kind of the column: the table is the design's card table once a column names one (module comment). */
  readonly kind?: ColumnKind;
  /** A column of numbers that is no `num` column (a meter): its first order is descending as well. */
  readonly numeric?: boolean;
  /** The value the column is ordered by (`useTableSort`); absent: the column cannot be ordered there. */
  readonly sortValue?: (row: T) => string | number | null;
  /** From `md` the column takes the width the others leave and no more (`w-full max-w-0`), so a one-line cell is cut
   *  with an ellipsis instead of widening the table (the task list's titles). */
  readonly fill?: boolean;
  /** In the card table below `md` the cell takes a line of its own across the whole row, so what opens in it (a chart,
   *  ADR-3670) spans the card's width instead of a part of the second line. */
  readonly line?: boolean;
  /** The (i) of the column beside its header (`Info`, C15): one sentence of what the column shows; from `md`, where
   *  the table has its head row. */
  readonly info?: ReactNode;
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
  readonly sort?: TableSort | undefined;
  readonly onSort?: (column: string) => void;
  readonly rowAttributes?: (row: T) => RowAttributes;
  /** The content equality of two rows of one key (for example `sameValue` of `screens/members/lists.ts`): a row the
   *  caller built anew with the same content does not render again (`BodyRow`); without it a row renders again
   *  whenever it is a new object. */
  readonly same?: (a: T, b: T) => boolean;
  /** From `md` the table takes the width of its cells and scrolls sideways inside its frame `<testId>.frame`. */
  readonly scroll?: boolean;
  /** From `md` the rows scroll inside the frame `<testId>.frame` once they are taller than 480 px, under a head that
   *  stays in view (the design's capped table); below `md` the page scrolls as a whole and the rows are not capped. */
  readonly capped?: boolean;
  /** What opens below a row across the whole table at every width (a chart, ADR-3757: a chart never stands in a cell
   *  beside other cells): a line of its own after the row, one cell over every column; nothing while it gives
   *  `null`, `undefined` or `false` (`<testId>.below`, `data-key` of its row). */
  readonly below?: (row: T) => ReactNode;
  /** The last row, after every row whatever their order (`TableFooter`). */
  readonly footer?: TableFooter;
  /** The card's frame around the table (`<testId>.card`): radius 12, a 1 px line, the surface. */
  readonly card?: boolean;
  /** With `card`: the card's head above the table, as the prototype's `PROTO.table` inside `PROTO.card` - the title
   *  (`<h2>`, the card a region named by it), the number of its rows in the quiet monospace and the tools at the right
   *  (`Card`; `<testId>.card.head`, `<testId>.card.count`). */
  readonly title?: string;
  readonly count?: number | string | null;
  readonly tools?: ReactNode;
  /** The one short sentence in place of the rows when there is none (`<testId>.empty`). */
  readonly empty?: ReactNode;
  /** The test id of the table; its rows are `<testId>.row`, cells `<testId>.cell`, sort buttons `<testId>.sort`. */
  readonly testId?: string;
  /** The id of a shared list (`core/lists/ids.ts`) whose window this table shows: the table carries `data-list` and its
   *  body the rows shown and given (`data-shown`, `data-total`), as `WindowedList` marks its rows for the volume checks. */
  readonly listId?: ListId;
}

/** The classes of a link in a `title` cell that makes the whole row its target (the row is its positioned box). */
export const ROW_HIT =
  'font-semibold text-gray-900 hover:underline focus-visible:outline focus-visible:outline-2 ' +
  'focus-visible:outline-blue-700 after:absolute after:inset-0';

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

/** A cell of the card table by its kind: its place in a phone's two lines (module comment), a table cell from `md`. */
const KIND_CELL: Readonly<Record<ColumnKind | 'plain', string>> = {
  title: 'order-1 min-w-0 basis-full font-semibold md:table-cell',
  status: 'order-3 mr-auto md:mr-0 md:table-cell',
  time: 'order-3 font-mono text-xs text-gray-500 md:table-cell',
  num: 'order-3 font-mono text-xs text-gray-500 md:table-cell',
  // left out on a phone and, as the prototype's card tables, up to 1180 px ("Kit tables keep that cell and drop kind
  // extra", proto.css): the title has the room there
  extra: 'hidden min-[1181px]:table-cell',
  menu: 'order-2 ml-auto shrink-0 self-start md:table-cell md:w-[1%] md:text-right',
  plain: 'order-3 min-w-0 md:table-cell',
};
/** A cell of the card table on a phone has no padding (the browser gives a `td` 1 px); its `md:` padding comes later in
 *  the style sheet and holds from `md`. */
const PHONE_CELL = 'p-0';
/** The title beside the row's menu on a phone: the rest of the first line, the 44 px menu at its end. */
const TITLE_BESIDE_MENU = 'basis-[calc(100%-44px-8px)] flex-1';
/** The inner corner of the card's frame (its radius of 12 px less its 1 px line). */
const INNER = {
  /** The last row of a card table: its tint stays inside the frame's lower corners (a phone's row, a table's cells). */
  lastRow: 'max-md:last:rounded-b-[11px]',
  lastCells: 'md:group-last:first:rounded-bl-[11px] md:group-last:last:rounded-br-[11px]',
  /** A capped table's frame: rounded like the card, so the rows scrolling under it stay inside the corners. */
  frame: 'md:rounded-[11px]',
} as const;
/** A cell of the footer row: below `md` a filled one is a line of its card (as a cell of priority 1) and an empty one is
 *  no line (as a cell of priority 2); from its breakpoint each stays in its column, a column of priority 3 from `lg`. */
const footCell = (priority: Priority, filled: boolean): string =>
  priority === 3 ? CELL[3] : filled ? CELL[1] : CELL[2];
const ARIA_SORT = { asc: 'ascending', desc: 'descending' } as const;

/** The one arrow of a sortable column header (06-web.md section 12.3a, "Tables"): both chevrons while the column does
 *  not order the rows, one chevron in the direction of the order while it does. Also the arrow of the task table
 *  (`screens/tasks/TableView.tsx`). */
export function SortArrow({ direction }: { readonly direction: 'asc' | 'desc' | null }) {
  return (
    <svg
      viewBox="0 0 16 16"
      className="h-3 w-3 shrink-0"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      data-sorted={direction ?? 'none'}
    >
      <path
        d={direction === null ? 'M5 6l3-3 3 3M5 10l3 3 3-3' : direction === 'desc' ? 'M4 6l4 4 4-4' : 'M4 10l4-4 4 4'}
      />
    </svg>
  );
}

/** The header of a column with its explanation (`Column.info`, an `Info` symbol) beside it; a column without one
 *  shows its header alone. */
function HeadInfo({ info, children }: { readonly info: ReactNode; readonly children: ReactNode }) {
  if (info === undefined || info === null) return <>{children}</>;
  return (
    <span className="inline-flex items-center gap-1">
      {children}
      {info}
    </span>
  );
}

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
        className={`flex min-w-0 flex-col rounded-lg border border-gray-300 bg-gray-50 px-4 py-2 md:table-row md:rounded-none md:border-0 md:bg-transparent md:p-0 ${className}`}
        data-testid={`${testId}.footer`}
        {...data}
      >
        {columns.map((column) => {
          const filled = column.id in footer.cells;
          return (
            <td
              key={column.id}
              role="cell"
              className={`min-w-0 align-middle [overflow-wrap:anywhere] md:border-t-2 md:border-gray-300 md:px-4 md:py-2 ${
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

/** The classes of a header cell. */
function headClass<T>(column: Column<T>, kit: boolean, capped: boolean): string {
  const align = column.align === 'end' || column.kind === 'num' ? 'text-right' : 'text-left';
  const menu = column.kind === 'menu' ? ' md:w-[1%]' : '';
  const extra = kit && column.kind === 'extra' ? ' max-[1180px]:hidden' : '';
  // the head of a capped table stays at the top of its frame, on the card's surface
  const sticky = capped ? ' md:sticky md:top-0 md:z-[2] md:bg-white' : '';
  return `border-b border-gray-200 px-4 py-2 text-xs font-medium text-gray-600 ${align}${menu}${extra} ${
    HEAD[column.priority ?? 1]
  }${sticky}`;
}

/** The classes of a body cell: the card table's by kind, else the stacked card's by priority. `rounded`: the last row's
 *  outer cells take the card frame's inner corners (`INNER`). */
function cellClass<T>(column: Column<T>, kit: boolean, menu: boolean, rounded: boolean): string {
  const align = column.align === 'end' || column.kind === 'num' ? 'md:text-right' : '';
  const base = `min-w-0 align-middle [overflow-wrap:anywhere] md:px-4 md:py-2 ${align}`;
  if (!kit) return `${base} md:border-b md:border-gray-200 ${CELL[column.priority ?? 1]}`;
  // a title beside the row's menu takes the rest of the first line instead of the whole line (never both bases: the
  // whole line would win and push the menu down to the second line)
  const beside = column.kind === 'title' && menu;
  const kind = beside ? KIND_CELL.title.replace('basis-full', TITLE_BESIDE_MENU) : KIND_CELL[column.kind ?? 'plain'];
  // an `extra` column keeps its own breakpoint (1181 px), which a priority must not bring forward; a column of priority 2
  // is left out of a phone's two lines and stands in the table from `md` (the hardware of the fleet table)
  const ranked = column.kind !== 'menu' && column.kind !== 'extra';
  const wide =
    ranked && column.priority === 3
      ? ' hidden lg:table-cell'
      : ranked && column.priority === 2
        ? ' hidden md:table-cell'
        : '';
  const corner = rounded ? ` ${INNER.lastCells}` : '';
  const fill = column.fill === true ? ' md:w-full md:max-w-0' : '';
  const line = column.line === true ? ' basis-full' : '';
  // from `md` the hover tint is the cells', so the last row's corners can round it (a row's tint cannot be rounded);
  // below `md` no padding of its own (`PHONE_CELL`): the browser's 1 px of a `td` would make the 44 px menu 46 px, too
  // wide for the first line beside its title, so it wrapped to the second line left of the status
  return `${base} ${PHONE_CELL} md:border-b md:border-gray-200 md:group-last:border-b-0 md:group-hover:bg-gray-50 ${kind}${wide}${corner}${fill}${line}`;
}

interface BodyRowProps<T> {
  readonly row: T;
  /** The key of the row, as `WindowedList` marks its rows (`data-key`). */
  readonly id: string;
  readonly columns: readonly Column<T>[];
  readonly rowAttributes: ((row: T) => RowAttributes) | undefined;
  readonly kit: boolean;
  readonly menu: boolean;
  readonly rounded: boolean;
  readonly testId: string;
  readonly same: ((a: T, b: T) => boolean) | undefined;
}

/** A row renders again only when a prop changed: its row by `same` (identity without it), every other prop by
 *  identity. */
function sameRowProps<T>(before: BodyRowProps<T>, after: BodyRowProps<T>): boolean {
  const { row: a, ...restBefore } = before;
  const { row: b, ...restAfter } = after;
  const rest = Object.keys(restBefore) as (keyof typeof restBefore)[];
  return (
    rest.every((key) => Object.is(restBefore[key], restAfter[key])) &&
    (Object.is(a, b) || (after.same !== undefined && after.same(a, b)))
  );
}

/** One row of the body. Memoized (ADR-086 section 1, `sameRowProps`): a window that moves by a page renders only the
 *  rows that came into it, never again the ones it kept, as long as the caller keeps its columns and `rowAttributes`;
 *  with `same`, a row the caller built anew with the same content (a further hub page read) does not render again
 *  either. */
const BodyRow = memo(function BodyRow<T>(props: BodyRowProps<T>) {
  const { row, id, columns, kit, menu, rounded, testId } = props;
  const { className = '', ...data } = props.rowAttributes?.(row) ?? {};
  return (
    <tr
      role="row"
      className={
        kit
          ? `group relative flex min-w-0 flex-wrap items-center gap-2 border-b border-gray-200 px-4 py-2 last:border-b-0 max-md:hover:bg-gray-50 md:table-row md:border-0 md:p-0${
              rounded ? ` ${INNER.lastRow}` : ''
            } ${className}`
          : `flex min-w-0 flex-col rounded-lg border border-gray-200 bg-white px-4 py-2 md:table-row md:rounded-none md:border-0 md:p-0 ${className}`
      }
      data-calm-item=""
      data-key={id}
      data-testid={`${testId}.row`}
      {...data}
    >
      {columns.map((column) => (
        <td
          key={column.id}
          role="cell"
          className={cellClass(column, kit, menu, rounded)}
          data-testid={`${testId}.cell`}
          data-column={column.id}
          data-label={column.header}
          {...(column.kind !== undefined && { 'data-kind': column.kind })}
        >
          {column.kind === 'menu' ? <span className="relative z-[1]">{column.cell(row)}</span> : column.cell(row)}
        </td>
      ))}
    </tr>
  );
}, sameRowProps) as <T>(props: BodyRowProps<T>) => ReactElement;

/** What opens below a row (`ResponsiveTableProps.below`): a row of one cell over every column, across the whole table
 *  at every width, so a chart in it fills the table's width and never shares its line with a cell (ADR-3757). Below
 *  `md` it is a line of the card table with the row's inset; from `md` a row of the table with the cells' inset. It is
 *  no item of the list (`data-calm-item`): it belongs to the row above it. Its content stands in a box with
 *  `contain: inline-size`, so the chart follows every width, also when the window narrows (Review 1 pass 3 of
 *  #3758). */
function BelowRow({
  id,
  columns,
  testId,
  children,
}: {
  readonly id: string;
  readonly columns: number;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  return (
    <tr
      role="row"
      className="flex w-full min-w-0 border-b border-gray-200 px-4 py-2 last:border-b-0 md:table-row md:border-0 md:p-0"
      data-key={id}
      data-testid={`${testId}.below`}
    >
      <td role="cell" colSpan={columns} className="w-full min-w-0 md:border-b md:border-gray-200 md:px-4 md:py-2">
        {/* `contain: inline-size`: the content gives the cell no least width of its own, so a chart drawn at its pixel
            width (uPlot) never holds the table at its old width when the window narrows; it follows the cell's width */}
        <div className="w-full min-w-0 [contain:inline-size]" data-testid={`${testId}.below.content`}>
          {children}
        </div>
      </td>
    </tr>
  );
}

export function ResponsiveTable<T>(props: ResponsiveTableProps<T>) {
  const { label, columns, rows, getKey, limit = OVERVIEW_LIMIT, sort, onSort, scroll = false } = props;
  const { testId = 'calm.table', footer, card = false, capped = false } = props;
  const { t } = useI18n();
  const titleId = useId();
  const kit = columns.some((column) => column.kind !== undefined);
  const menu = columns.some((column) => column.kind === 'menu');
  const shown = rows.slice(0, limit);
  // the last row meets the frame's lower edge only in a card without a footer row
  const rounded = kit && card && footer === undefined;
  const table = (
    <table
      role="table"
      aria-label={label}
      className={`block w-full min-w-0 text-sm md:table${scroll ? ' md:w-max md:min-w-full' : ''}${
        kit ? ' md:border-separate md:border-spacing-0' : ''
      }`}
      data-testid={testId}
      data-layout={kit ? 'card' : 'stacked'}
      {...(props.listId !== undefined && { 'data-list': props.listId })}
    >
      <thead
        role="rowgroup"
        className={
          // no head row on a phone, as the prototype's phone rows: the rows are ordered as the page orders them
          'hidden md:table-header-group'
        }
      >
        <tr role="row">
          {columns.map((column) => {
            const sorted = sort?.column === column.id ? sort.direction : null;
            const button = column.sortable === true && onSort !== undefined && column.kind !== 'menu';
            return (
              <th
                key={column.id}
                role="columnheader"
                scope="col"
                {...(sorted !== null && { 'aria-sort': ARIA_SORT[sorted] })}
                className={headClass(column, kit, capped)}
                data-column={column.id}
              >
                <HeadInfo info={column.info}>
                  {button ? (
                    <button
                      type="button"
                      className={`-my-2 inline-flex min-h-11 min-w-11 items-center gap-1 whitespace-nowrap rounded font-medium hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700${
                        sorted === null ? '' : ' text-gray-900'
                      }`}
                      aria-label={t('calm.table.sort', { column: column.header })}
                      onClick={() => onSort(column.id)}
                      data-testid={`${testId}.sort`}
                      data-column={column.id}
                    >
                      {column.header}
                      <SortArrow direction={sorted} />
                    </button>
                  ) : column.kind === 'menu' ? (
                    <span className="sr-only">{column.header}</span>
                  ) : (
                    column.header
                  )}
                </HeadInfo>
              </th>
            );
          })}
        </tr>
      </thead>
      <tbody
        role="rowgroup"
        className={kit ? 'flex min-w-0 flex-col md:table-row-group' : 'flex min-w-0 flex-col gap-2 md:table-row-group'}
        data-calm-list=""
        {...(props.listId !== undefined && { 'data-shown': shown.length, 'data-total': rows.length })}
      >
        {shown.length === 0 && props.empty !== undefined && (
          <tr role="row" className="flex px-4 py-2 md:table-row md:p-0" data-testid={`${testId}.empty`}>
            <td role="cell" colSpan={columns.length} className="text-sm text-gray-600 md:px-4 md:py-2">
              {props.empty}
            </td>
          </tr>
        )}
        {shown.map((row) => {
          const key = getKey(row);
          const opened = props.below?.(row);
          // always the same fragment around the row, so opening what stands below it never mounts the row anew (the
          // control that opened it keeps the focus)
          return (
            <Fragment key={key}>
              <BodyRow
                id={key}
                row={row}
                columns={columns}
                rowAttributes={props.rowAttributes}
                kit={kit}
                menu={menu}
                rounded={rounded}
                testId={testId}
                same={props.same}
              />
              {opened !== undefined && opened !== null && opened !== false && (
                <BelowRow id={key} columns={columns.length} testId={testId}>
                  {opened}
                </BelowRow>
              )}
            </Fragment>
          );
        })}
      </tbody>
      {footer !== undefined && <Footer footer={footer} columns={columns} testId={testId} />}
    </table>
  );
  const framed =
    scroll || capped ? (
      // a keyboard reaches the frame to scroll it; its name is the table's. The frame is positioned where it scrolls
      // sideways, so it clips the visually hidden head of the menu column too: an absolute element is clipped only by
      // a frame that contains its containing block, and past the last column it widened the whole page (ADR-796 C12)
      <div
        role="region"
        aria-label={label}
        tabIndex={0}
        className={`min-w-0${scroll ? ' md:relative md:overflow-x-auto' : ''}${
          capped ? ` md:max-h-[480px] md:overflow-y-auto${card ? ` ${INNER.frame}` : ''}` : ''
        } focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700`}
        {...(scroll && { 'data-scroll-ok': '' })}
        {...(capped && { 'data-capped': '' })}
        data-testid={`${testId}.frame`}
      >
        {table}
      </div>
    ) : (
      table
    );
  if (!card) return framed;
  if (props.title !== undefined || props.tools !== undefined) {
    return (
      <Card
        {...(props.title !== undefined && { title: props.title, titleId: `${titleId}-title` })}
        {...(props.count !== undefined && { count: props.count })}
        {...(props.tools !== undefined && { tools: props.tools })}
        testId={`${testId}.card`}
      >
        {framed}
      </Card>
    );
  }
  // the frame clips nothing, so a row menu opens past its lower edge (module comment)
  return (
    <div className="min-w-0 rounded-lg border border-gray-200 bg-white" data-testid={`${testId}.card`}>
      {framed}
    </div>
  );
}

// The task list as the card table of the DFX Work design (the prototype's `PROTO.table` of the Tasks page; 06-web.md
// section 12.3a, "Tables"): one row per task with exactly the prototype's cells - the title, the workgroup (left out on
// a phone), the task's state in the seven words of the design with its ring (`RowState`, the hub's `work_state`) and the last activity (the calm time label,
// a control of its own above the row's hit area). Everything else a task row said stands in the preview of the Tasks
// page (`TaskPreview`) and on the task's page. The title is the link to the task's tab "Details" covering its row; with
// `onSelect` (the Tasks page) it is a button that shows the task in the preview instead: from 1100 px in the preview
// beside the table, the chosen row marked, below in the preview's dialog. Every head orders the loaded rows (`useTableSort`: a click
// orders by the column, a second one turns the order round); the state orders as the design lists the seven states. On
// a phone each row is two lines: the title, then the state and the time.
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { parseTime } from '../../../core/encoding/time';
import type { ListId } from '../../../core/lists/ids';
import type { ListPaging } from '../../../core/lists/window';
import { WORK_STATES } from '../../../core/tasks/workStates';
import { TimeLabel } from '../../calm/TimeLabel';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { type Column, ResponsiveTable, ROW_HIT } from '../../calm/ResponsiveTable';
import { type TableSortState, useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import { type RowAttributes, WindowedList } from '../../lists/WindowedList';
import { RowFigures, RowState, sameTaskItem, TaskItem, type TaskItemData, TaskTitle, taskKey } from './TaskItem';
import '../../../core/i18n/lazy/tasks';

export interface TaskCardTableProps {
  readonly items: readonly TaskItemData[];
  /** The workgroup column (lists of several workgroups). */
  readonly showWorkgroup?: boolean;
  /** The one short sentence in place of the rows when there is none. */
  readonly empty?: string;
  /** The task shown in the preview beside the table (its row is marked). */
  readonly selected?: string | null;
  /** A click on a row shows its task in the preview (absent: the title is the link to the task). */
  readonly onSelect?: (task: string) => void;
  /** From `md` at most 480 px high, the rows scrolling under the head (the kit's capped table, the prototype's
   *  `scroll: true`). */
  readonly capped?: boolean;
  readonly testId?: string;
}

/** The verified title of a row, the text the title column orders by (null for a title not read or not verifiable). */
const titleText = (item: TaskItemData): string | null => (item.title.status === 'verified' ? item.title.text : null);

/** The hit area of the title when it chooses the row for the preview: the whole row, left-aligned text. */
const SELECT_HIT = `${ROW_HIT} block w-full min-w-0 text-left`;
/** The title's link: a block, so its one line is cut at the cell's edge. */
const OPEN_HIT = `${ROW_HIT} block min-w-0`;

/** The tasks as a card table that shows at most ten of them: the list beside other content. */
export const TaskCardTable = (props: TaskCardTableProps) => <CardTable {...props} most={OVERVIEW_LIMIT} />;

/** The whole task list as a card table, on its list page: the table's rows are the window of the shared list, which
 *  bounds them, at most 480 px high from `md` with the rows scrolling under the head. A head orders all loaded tasks,
 *  of which the window shows a part (`order` of `WindowedList.tsx`). */
export function TaskCardList({
  listId,
  items,
  sent = items.map(taskKey),
  page,
  maxRows,
  paging,
  ...table
}: Omit<TaskCardTableProps, 'capped' | 'empty' | 'testId'> & {
  readonly listId: ListId;
  /** The tasks of the items in the hub's order, where they stand in another one (a query the browser sorts). */
  readonly sent?: readonly string[];
  readonly page: number;
  readonly maxRows: number;
  readonly paging: ListPaging;
}) {
  const order = useTaskColumns({ ...table, items });
  return (
    <WindowedList
      listId={listId}
      items={order.rows}
      {...(order.sort !== undefined && { order: `${order.sort.column} ${order.sort.direction}` })}
      sent={sent}
      // the rows of the filters: the hub names no number of them (KONZEPT E-101)
      uncounted
      getKey={taskKey}
      Row={TaskItem}
      same={sameTaskItem}
      newest="start"
      page={page}
      maxRows={maxRows}
      testId="tasks.list"
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      renderWindow={(shown) => <CardRows {...table} order={{ ...order, rows: shown }} most={shown.length} capped />}
    />
  );
}

function CardTable({ items, ...table }: TaskCardTableProps & { readonly most: number }) {
  return <CardRows {...table} order={useTaskColumns({ ...table, items })} />;
}

interface TaskOrder extends TableSortState<TaskItemData> {
  readonly columns: readonly Column<TaskItemData>[];
}

/** The columns of the table of `items`, and these in the order its heads give them. */
function useTaskColumns({
  items,
  showWorkgroup = false,
  selected = null,
  onSelect,
}: Pick<TaskCardTableProps, 'items' | 'showWorkgroup' | 'selected' | 'onSelect'>): TaskOrder {
  const { t } = useI18n();
  const figured = items.some((item) => item.figures != null);
  const columns = useMemo((): readonly Column<TaskItemData>[] => {
    const title: Column<TaskItemData> = {
      id: 'title',
      header: t('tasks.column.title'),
      kind: 'title',
      // one line, cut with an ellipsis, the whole title on hover (the prototype's title cell)
      fill: true,
      sortable: true,
      sortValue: titleText,
      cell: (item) =>
        onSelect === undefined ? (
          <Link
            className={OPEN_HIT}
            to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(item.row.task_id)}?tab=details`}
            data-testid="tasks.row.open"
          >
            <TaskTitle title={item.title} overview={false} row={item.row} oneLine />
          </Link>
        ) : (
          <button
            type="button"
            className={SELECT_HIT}
            // beside the preview the chosen row is pressed; without one (below 1100 px) the button opens the preview's
            // dialog
            {...(selected === null
              ? { 'aria-haspopup': 'dialog' as const }
              : { 'aria-pressed': selected === item.row.task_id })}
            onClick={() => onSelect(item.row.task_id)}
            data-testid="tasks.row.select"
          >
            <TaskTitle title={item.title} overview={false} row={item.row} oneLine />
          </button>
        ),
    };
    const workgroup: Column<TaskItemData> = {
      id: 'workgroup',
      header: t('tasks.column.workgroup'),
      // left out on a phone and, as every card table's `extra` column, up to 1180 px: the title has the room there
      kind: 'extra',
      sortable: true,
      sortValue: (item) => item.workgroup,
      cell: (item) => (
        <span className="text-gray-700 md:whitespace-nowrap" data-testid="tasks.row.wg" data-wg={item.row.wg_id}>
          {item.workgroup}
        </span>
      ),
    };
    const status: Column<TaskItemData> = {
      id: 'status',
      header: t('tasks.column.status'),
      kind: 'status',
      sortable: true,
      // the design's order of the seven states; a task the hub names no state for stands last
      sortValue: (item) => {
        const state = item.attention?.work_state ?? null;
        return state === null ? null : WORK_STATES.indexOf(state);
      },
      cell: (item) => (
        <span className="inline-flex md:whitespace-nowrap">
          <RowState item={item} />
        </span>
      ),
    };
    const activity: Column<TaskItemData> = {
      id: 'activity',
      header: t('tasks.column.activity'),
      kind: 'time',
      sortable: true,
      // the newest first on the first click, as the design's "Last activity": the order by the time itself starting
      // descending, so the arrow says what the rows show (`firstDirection`)
      numeric: true,
      sortValue: (item) => parseTime(item.row.last_activity_at),
      cell: (item) => (
        <span className="relative z-[1] inline-flex">
          <TimeLabel at={parseTime(item.row.last_activity_at)} now={item.now} testId="tasks.row.activity" />
        </span>
      ),
    };
    // a list ordered by a consumption figure (ADR-477 section 4) shows that figure as a column of numbers, the other
    // five on request
    const consumption: Column<TaskItemData> = {
      id: 'figure',
      header: t('tasks.column.figure'),
      kind: 'num',
      cell: (item) =>
        item.figures == null ? null : (
          <span className="relative z-[1] inline-flex">
            <RowFigures row={item.row} order={item.figures} inset={false} />
          </span>
        ),
    };
    return [title, ...(showWorkgroup ? [workgroup] : []), status, ...(figured ? [consumption] : []), activity];
  }, [t, showWorkgroup, onSelect, selected, figured]);
  return { columns, ...useTableSort(columns, items) };
}

/** The table of the rows `order` holds, at most `most` of them. */
function CardRows({
  order,
  most,
  empty,
  selected = null,
  onSelect,
  capped = false,
  testId = 'tasks.card-table',
}: Omit<TaskCardTableProps, 'items'> & { readonly order: TaskOrder; readonly most: number }) {
  const { t } = useI18n();
  const rowAttributes = (item: TaskItemData): RowAttributes => ({
    'data-testid': 'tasks.row',
    'data-task': item.row.task_id,
    ...(onSelect !== undefined &&
      selected === item.row.task_id && {
        className: 'bg-blue-50 hover:bg-blue-50',
        'data-selected': 'true',
      }),
  });
  return (
    <ResponsiveTable
      label={t('tasks.list.label')}
      columns={order.columns}
      rows={order.rows}
      getKey={taskKey}
      limit={most}
      sort={order.sort}
      onSort={order.onSort}
      rowAttributes={rowAttributes}
      card
      capped={capped}
      {...(empty !== undefined && { empty })}
      testId={testId}
    />
  );
}

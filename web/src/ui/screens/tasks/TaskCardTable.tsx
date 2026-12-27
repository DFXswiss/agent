// The task list as the card table of the DFX Work design (the prototype's `PROTO.table` of the Tasks page and of the
// cards of Home; 06-web.md section 12.3a, "Tables"): one row per task with exactly the prototype's cells - the title,
// the workgroup (left out on a phone), the person where the caller asks for it (`owner`, Home), the task's state in the
// five words of the design with its ring (`RowState`, the hub's `work_state`) and the last activity (the calm time label,
// a control of its own above the row's hit area). Everything else a task row said stands in the preview of the Tasks
// page (`TaskPreview`) and on the task's page. The title is the link to the task's tab "Details" covering its row; with
// `onSelect` (the Tasks page) it is a button that shows the task in the preview instead: from 1100 px in the preview
// beside the table, the chosen row marked, below in the preview's dialog. Every head orders the rows it shows (`useTableSort`: a click
// orders by the column, a second one turns the order round); the state orders as the design lists the five states. On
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
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import { type RowAttributes, WindowedList } from '../../lists/WindowedList';
import { RowFigures, RowState, sameTaskItem, TaskItem, type TaskItemData, TaskTitle, taskKey } from './TaskItem';
import '../../../core/i18n/lazy/tasks';

export interface TaskCardTableProps {
  readonly items: readonly TaskItemData[];
  /** The workgroup column (lists of several workgroups). */
  readonly showWorkgroup?: boolean;
  /** The person column (the owner of the task; Home's lists). */
  readonly owner?: boolean;
  /** The card's frame around the table; without it the table stands in a card of the caller (Home). */
  readonly card?: boolean;
  /** The one short sentence in place of the rows when there is none. */
  readonly empty?: string;
  /** The task shown in the preview beside the table (its row is marked). */
  readonly selected?: string | null;
  /** A click on a row shows its task in the preview (absent: the title is the link to the task). */
  readonly onSelect?: (task: string) => void;
  /** The time column as "Since" (Home's "Waiting for you"): since when the task waits, the hub's `since` of its
   *  attention record (its last activity where it has none), instead of the last activity. */
  readonly since?: boolean;
  /** From `md` at most 480 px high, the rows scrolling under the head (the kit's capped table, the prototype's
   *  `scroll: true`). */
  readonly capped?: boolean;
  /** The task's key before its title (`#n`, work management on); absent: shown. Home's cards leave it out. */
  readonly taskKeys?: boolean;
  readonly testId?: string;
}

/** The time of a row's time column: the attention record's `since` for "Since", else the last activity. */
const timeOf = (item: TaskItemData, since: boolean): string =>
  since && item.attention !== undefined ? item.attention.since : item.row.last_activity_at;

/** The verified title of a row, the text the title column orders by (null for a title not read or not verifiable). */
const titleText = (item: TaskItemData): string | null => (item.title.status === 'verified' ? item.title.text : null);

/** The hit area of the title when it chooses the row for the preview: the whole row, left-aligned text. */
const SELECT_HIT = `${ROW_HIT} block w-full min-w-0 text-left`;
/** The title's link: a block, so its one line is cut at the cell's edge. */
const OPEN_HIT = `${ROW_HIT} block min-w-0`;

/** The tasks as a card table that shows at most ten of them: the list beside other content. */
export const TaskCardTable = (props: TaskCardTableProps) => <CardTable {...props} most={OVERVIEW_LIMIT} />;

/** The whole task list as a card table, on its list page: the table's rows are the window of the shared list, which
 *  bounds them, at most 480 px high from `md` with the rows scrolling under the head. */
export function TaskCardList({
  listId,
  items,
  page,
  maxRows,
  paging,
  ...table
}: Omit<TaskCardTableProps, 'capped' | 'empty' | 'since' | 'testId'> & {
  readonly listId: ListId;
  readonly page: number;
  readonly maxRows: number;
  readonly paging: ListPaging;
}) {
  return (
    <WindowedList
      listId={listId}
      items={items}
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
      renderWindow={(shown) => <CardTable {...table} items={shown} most={shown.length} capped />}
    />
  );
}

function CardTable({
  items,
  most,
  showWorkgroup = false,
  owner = false,
  card = true,
  empty,
  selected = null,
  onSelect,
  since = false,
  capped = false,
  taskKeys = true,
  testId = 'tasks.card-table',
}: TaskCardTableProps & { readonly most: number }) {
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
            <TaskTitle title={item.title} overview={false} row={item.row} oneLine withKey={taskKeys} />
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
            <TaskTitle title={item.title} overview={false} row={item.row} oneLine withKey={taskKeys} />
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
    const person: Column<TaskItemData> = {
      id: 'owner',
      // the prototype's word for the column of Home's lists ("Person")
      header: t('tasks.column.person'),
      kind: 'extra',
      sortable: true,
      sortValue: (item) => item.owner,
      cell: (item) => (
        <span className="text-gray-700 md:whitespace-nowrap" data-testid="tasks.row.owner">
          {item.owner ?? t('tasks.owner.unknown')}
        </span>
      ),
    };
    const status: Column<TaskItemData> = {
      id: 'status',
      header: t('tasks.column.status'),
      kind: 'status',
      sortable: true,
      // the design's order of the five states; a task the hub names no state for stands last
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
      header: t(since ? 'tasks.column.since' : 'tasks.column.activity'),
      kind: 'time',
      sortable: true,
      // the newest first on the first click, as the design's "Last activity" and "Since": the order by the time itself
      // starting descending, so the arrow says what the rows show (`firstDirection`)
      numeric: true,
      sortValue: (item) => parseTime(timeOf(item, since)),
      cell: (item) => (
        <span className="relative z-[1] inline-flex">
          <TimeLabel at={parseTime(timeOf(item, since))} now={item.now} testId="tasks.row.activity" />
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
    return [
      title,
      ...(showWorkgroup ? [workgroup] : []),
      ...(owner ? [person] : []),
      status,
      ...(figured ? [consumption] : []),
      activity,
    ];
  }, [t, showWorkgroup, owner, onSelect, selected, figured, since, taskKeys]);
  const sorted = useTableSort(columns, items);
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
      columns={columns}
      rows={sorted.rows}
      getKey={taskKey}
      limit={most}
      sort={sorted.sort}
      onSort={sorted.onSort}
      rowAttributes={rowAttributes}
      card={card}
      capped={capped}
      {...(empty !== undefined && { empty })}
      testId={testId}
    />
  );
}

// The task list as the card table of the DFX Work design (the prototype's `PROTO.table` of the Tasks page and of the
// tiles of Home; 06-web.md section 12.3a, "Tables"): one row per task with the title as the row's link (to the tab
// "Details"), below it the quiet facts of the row (`RowFacts`), the workgroup and the owner (left out on a phone), the
// task's state in the five words of the design with its ring (`RowState`, the hub's `work_state`) and the last activity
// (the calm time label, a control of its own above the row's link). Every head orders the rows it shows
// (`useTableSort`: a click orders by the column, a second one turns the order round); the state orders as the design
// lists the five states. On a phone each row is two lines: the title, then the state and the time.
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { parseTime } from '../../../core/encoding/time';
import { WORK_STATES } from '../../../core/tasks/workStates';
import { TimeLabel } from '../../calm/TimeLabel';
import { type Column, ResponsiveTable, ROW_HIT } from '../../calm/ResponsiveTable';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';
import { RowFacts, RowState, type TaskItemData, TaskTitle, taskKey } from './TaskItem';
import '../../../core/i18n/lazy/tasks';

export interface TaskCardTableProps {
  readonly items: readonly TaskItemData[];
  /** The workgroup column (lists of several workgroups). */
  readonly showWorkgroup?: boolean;
  /** The card's frame around the table; without it the table stands in a card of the caller (Home's tiles). */
  readonly card?: boolean;
  /** The one short sentence in place of the rows when there is none. */
  readonly empty?: string;
  readonly testId?: string;
}

const rowAttributes = (item: TaskItemData): RowAttributes => ({
  'data-testid': 'tasks.row',
  'data-task': item.row.task_id,
});

/** The verified title of a row, the text the title column orders by (null for a title not read or not verifiable). */
const titleText = (item: TaskItemData): string | null => (item.title.status === 'verified' ? item.title.text : null);

export function TaskCardTable({
  items,
  showWorkgroup = false,
  card = true,
  empty,
  testId = 'tasks.card-table',
}: TaskCardTableProps) {
  const { t } = useI18n();
  const columns = useMemo((): readonly Column<TaskItemData>[] => {
    const title: Column<TaskItemData> = {
      id: 'title',
      header: t('tasks.column.title'),
      kind: 'title',
      sortable: true,
      sortValue: titleText,
      cell: (item) => (
        <span className="flex min-w-0 flex-col gap-1">
          <Link
            className={ROW_HIT}
            to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(item.row.task_id)}?tab=details`}
            data-testid="tasks.row.open"
          >
            <TaskTitle title={item.title} overview={false} row={item.row} />
          </Link>
          <RowFacts item={item} />
        </span>
      ),
    };
    const workgroup: Column<TaskItemData> = {
      id: 'workgroup',
      header: t('tasks.column.workgroup'),
      kind: 'extra',
      sortable: true,
      sortValue: (item) => item.workgroup,
      cell: (item) => (
        <span className="text-gray-700" data-testid="tasks.row.wg" data-wg={item.row.wg_id}>
          {item.workgroup}
        </span>
      ),
    };
    const owner: Column<TaskItemData> = {
      id: 'owner',
      header: t('tasks.column.owner'),
      kind: 'extra',
      sortable: true,
      sortValue: (item) => item.owner,
      cell: (item) => (
        <span className="text-gray-700" data-testid="tasks.row.owner">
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
      cell: (item) => <RowState item={item} />,
    };
    const activity: Column<TaskItemData> = {
      id: 'activity',
      header: t('tasks.column.activity'),
      kind: 'time',
      sortable: true,
      // the newest first on the first click, as the design's "Last activity"
      sortValue: (item) => -parseTime(item.row.last_activity_at),
      cell: (item) => (
        <span className="relative z-[1] inline-flex">
          <TimeLabel at={parseTime(item.row.last_activity_at)} now={item.now} testId="tasks.row.activity" />
        </span>
      ),
    };
    return showWorkgroup ? [title, workgroup, owner, status, activity] : [title, owner, status, activity];
  }, [t, showWorkgroup]);
  const sorted = useTableSort(columns, items);
  return (
    <ResponsiveTable
      label={t('tasks.list.label')}
      columns={columns}
      rows={sorted.rows}
      getKey={taskKey}
      limit={items.length}
      sort={sorted.sort}
      onSort={sorted.onSort}
      rowAttributes={rowAttributes}
      card={card}
      {...(empty !== undefined && { empty })}
      testId={testId}
    />
  );
}

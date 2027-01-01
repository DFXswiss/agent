// The full to-do list of a task (docs/platform/pull-request-records.md, "The to-do list of a task"; calm pages C4):
// route `/o/:org/t/:task/todos`, the sub-page of the task page, whose card "To-dos" (and the to-do list of each task on
// the page of a pull request) shows the first ten to-dos and "Show all" to here (`records/TodoList.tsx`). The route
// belongs to the feature `task_todos` (`TODOS_ROUTE`): while the hub has it off, the address is the not-found page.
//
// - The task's to-dos in the hub's order, read page by page with the hub's `next_after` as the list is scrolled, in the
//   shared sub-page shell (`FullListPage`, list `task.todos`): the way back to the task, the search over the opened
//   texts, the orders (the list's order, open first, newest change first), the windowed list and the state in the
//   address. Each row says the to-do as the card does (`TodoCells`) with the same actions by the person's rights.
// - Above the list the task's count of open to-dos as the hub keeps it, the form that adds one for a writer, and a
//   further page whose read failed, with "Read again"; a failed first read is said instead of the list.
// - The pages and writes are held by `useTodoPages`: a page read that ends after a write is read again, so the list and
//   the count never step back behind the write.
import '../../../../core/i18n/lazy/records';
import '../../../../core/i18n/lazy/watching';
import { useCallback, useMemo, useState } from 'react';
import type { TodoRow } from '../../../../core/records/api';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { useWholeList } from '../../../calm/orders';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import {
  type Acting,
  AddForm,
  type TodoAction,
  TodoCells,
  TodoDialogs,
  type TodoItem,
  todoAttributes,
  todoKey,
  todoName,
  TodoSummary,
} from '../../../records/TodoList';
import { useTodoPages } from '../../../records/useTodoPages';
import { useOrgView } from '../../tasks/hooks';
import { useTaskWords } from '../work/parts';
import { FailedRead, TaskOfPage } from '../work/TaskOfPage';

/** The rank of a state in the order "open first". */
const STATE_RANK: Readonly<Record<TodoRow['todo']['state'], number>> = { open: 0, done: 1, dropped: 2 };

/** One row of the windowed list: the item carries the reader's rights and the action of its menu. */
function Row({ item }: RowProps<TodoItem>) {
  return <TodoCells item={item} />;
}

function TodosPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(row.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const { load, more, loadMore, retry, replace, added } = useTodoPages(row.org_id, row.wg_id, row.task_id);
  const [acting, setActing] = useState<Acting>(null);
  const act = useCallback((kind: TodoAction, todo: TodoRow) => setActing({ kind, row: todo }), []);
  const items = useMemo<readonly TodoItem[]>(
    () => (load.kind === 'ready' ? load.rows.map((todo) => ({ row: todo, left: false, writer, act })) : []),
    [load, writer, act],
  );
  const sorts = useMemo<readonly SortDef<TodoItem>[]>(
    () => [
      {
        id: 'position',
        label: t('records.todos.sort.position'),
        compare: (a, b) => a.row.todo.position - b.row.todo.position,
      },
      {
        id: 'open',
        label: t('records.todos.sort.open'),
        compare: (a, b) =>
          STATE_RANK[a.row.todo.state] - STATE_RANK[b.row.todo.state] || a.row.todo.position - b.row.todo.position,
      },
      {
        id: 'changed',
        label: t('records.todos.sort.changed'),
        compare: (a, b) => Date.parse(b.row.todo.state_at) - Date.parse(a.row.todo.state_at),
      },
    ],
    [t],
  );
  const hasMore = load.kind === 'ready' && load.next !== null;
  useWholeList(sorts, { hasMore, loading: more.busy, failed: more.code !== null, loadMore });
  // the search covers what a row says: the opened text, a review's finding, or the words of a text that cannot be
  // opened here
  const text = useCallback(
    (item: TodoItem) =>
      [
        todoName(t, item.row),
        t(`records.origin.${item.row.todo.origin}`),
        t(`records.todo.state.${item.row.todo.state}`),
      ].join(' '),
    [t],
  );
  return (
    <>
      <FullListPage<TodoItem>
        title={t('records.todos.page.title', { task })}
        back={{
          to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
          label: t('watching.page.back'),
        }}
        searchLabel={t('records.todos.page.search')}
        searchPlaceholder={t('records.todos.page.search')}
        listId="task.todos"
        items={items}
        getKey={todoKey}
        Row={Row}
        rowAttributes={todoAttributes}
        text={text}
        sorts={sorts}
        ready={load.kind === 'ready'}
        hasMore={hasMore}
        loading={more.busy}
        failed={more.code !== null}
        onLoadMore={loadMore}
        testId="task.todos.page"
        {...(load.kind === 'ready' && {
          intro: (
            <>
              <TodoSummary loaded={items.length} open={load.open} />
              {more.code !== null && (
                <FailedRead
                  textKey="records.todos.page.failed"
                  code={more.code}
                  retry={loadMore}
                  testId="task.todos.page.more-failed"
                />
              )}
              {writer ? (
                <AddForm org={row.org_id} wg={row.wg_id} task={row.task_id} onAdded={added} />
              ) : (
                <p className="m-0 text-xs text-gray-500" data-testid="todos.no_write">
                  {t('records.todos.no_write')}
                </p>
              )}
            </>
          ),
        })}
        empty={
          load.kind === 'failed' ? (
            <FailedRead
              textKey="records.todos.page.failed"
              code={load.code}
              retry={retry}
              testId="task.todos.page.failed"
            />
          ) : (
            <p className="text-sm text-gray-600" data-testid="task.todos.page.empty" data-state={load.kind}>
              {load.kind === 'loading' ? t('records.todos.loading') : t('records.todos.none')}
            </p>
          )
        }
      />
      <TodoDialogs
        org={row.org_id}
        task={row.task_id}
        pull={null}
        acting={acting}
        onWritten={replace}
        onClose={() => setActing(null)}
      />
    </>
  );
}

export function TodosScreen() {
  return <TaskOfPage testId="task.todos.page">{(row) => <TodosPage key={row.task_id} row={row} />}</TaskOfPage>;
}

// The full list of the history of a task (ADR-455 section 1; calm pages C4): route `/o/:org/t/:task/history`, the
// sub-page of the task page, whose tab "History" shows the ten newest entries and "Show all" to here
// (`task-tabs/history/HistoryTab.tsx`). The hub's pages of the task's audit rows and sealed events, the newest first,
// read on as the list is scrolled, each entry as the row of the tab with every change it made. The search over who
// changed it and what looks at texts only the browser can open, so it reads the further pages by itself, one at a time.
import { LIMIT } from '../../../core/org/pages';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import {
  historyAttributes,
  HistoryFailed,
  HistoryHead,
  type HistoryItem,
  historyItemKey,
  HistoryRow,
  HistoryState,
  sameHistoryItem,
  useTaskHistory,
} from '../../task-tabs/history/HistoryTab';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/watching';

function HistoryPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const history = useTaskHistory(row.org_id, row.task_id, LIMIT);
  const { list } = history;
  const sorts = useListSorts(history.items, historyItemKey, { given: 'newest', back: true }, list.paging);
  return (
    <FullListPage<HistoryItem>
      title={t('ticketing.history.page.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=history`,
        label: t('watching.page.back'),
      }}
      searchLabel={t('ticketing.history.page.search')}
      searchPlaceholder={t('ticketing.history.page.search')}
      sorts={sorts}
      listId="task.history"
      items={history.items}
      getKey={historyItemKey}
      Row={HistoryRow}
      same={sameHistoryItem}
      rowAttributes={historyAttributes}
      tableHead={<HistoryHead />}
      text={(item) => `${item.who} ${item.what.join(' ')}`}
      ready={list.rows !== null}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      {...(list.rows !== null && list.code !== null && { intro: <HistoryFailed history={history} /> })}
      testId="task.history.page"
      empty={<HistoryState history={history} />}
    />
  );
}

export function HistoryScreen() {
  return <TaskOfPage testId="task.history.page">{(row) => <HistoryPage key={row.task_id} row={row} />}</TaskOfPage>;
}

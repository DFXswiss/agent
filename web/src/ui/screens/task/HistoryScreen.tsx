// The full list of the history of a task (ADR-455 section 1; calm pages C4): route `/o/:org/t/:task/history`, the
// sub-page of the task page, whose tab "History" shows the ten newest entries and "Show all" to here
// (`task-tabs/history/HistoryTab.tsx`). Every entry of the join of the task's audit rows and sealed events, the newest
// first, each as the row of the tab, with a search over who changed it and what. A line says which source was cut.
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import {
  historyAttributes,
  HistoryHead,
  type HistoryItem,
  historyItemKey,
  historyNotes,
  HistoryRow,
  HistoryState,
  sameHistoryItem,
  useTaskHistory,
} from '../../task-tabs/history/HistoryTab';
import { useTaskWords } from './work/parts';
import { TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/watching';

function HistoryPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const history = useTaskHistory(row.org_id, row.task_id);
  const notes = historyNotes(history.loaded);
  return (
    <FullListPage<HistoryItem>
      title={t('ticketing.history.page.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=history`,
        label: t('watching.page.back'),
      }}
      searchLabel={t('ticketing.history.page.search')}
      searchPlaceholder={t('ticketing.history.page.search')}
      listId="task.history"
      items={history.entries.map(history.item)}
      getKey={historyItemKey}
      Row={HistoryRow}
      same={sameHistoryItem}
      rowAttributes={historyAttributes}
      tableHead={<HistoryHead />}
      text={(item) => `${item.who} ${item.what}`}
      ready={history.loaded.status === 'ready'}
      {...(notes !== null && { intro: notes() })}
      testId="task.history.page"
      empty={<HistoryState history={history} />}
    />
  );
}

export function HistoryScreen() {
  return <TaskOfPage testId="task.history.page">{(row) => <HistoryPage key={row.task_id} row={row} />}</TaskOfPage>;
}

// The full list of the operations of a task (06-web.md section 5.4; calm pages C4): route `/o/:org/t/:task/operations`,
// the sub-page of the task page, whose tab "Operations" shows the ten newest and "Show all {n}" to here. Every
// operation newest first, read in pages of 100 as the list is scrolled, new ones live, each in the columns of the tab's
// table (Operation, State, When, the row menu); "Details" opens the operation's dialog on this page (`?op=<id>`). A
// failed read of a further page is said above the list with "Read again", a failed first read instead of the list.
import { OPERATIONS_READ } from '../../../core/operations/load';
import type { OperationView } from '../../../core/operations/view';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { StateBadge, useTypeLabel } from '../../chat-items/operation/Card';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import {
  OpenedOperation,
  operationAttributes,
  operationKey,
  OperationMenu,
  OperationName,
  OperationTime,
  useTaskOperations,
} from '../../task-tabs/operations/OperationsTab';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/operations';
import '../../../core/i18n/lazy/watching';

/** The columns from `md`; on a phone the name and the menu share the first line, the state and the time the second. */
const GRID = 'md:grid md:grid-cols-[minmax(0,1fr)_minmax(0,12rem)_10rem_3rem] md:items-center md:gap-4';

function OperationLine({ item: view }: RowProps<OperationView>) {
  return (
    <div className={`flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 ${GRID}`}>
      <span className="order-1 min-w-0 basis-[calc(100%-4rem)] [overflow-wrap:anywhere] md:order-none md:basis-auto">
        <OperationName view={view} />
      </span>
      <span className="order-3 min-w-0 md:order-none">
        <StateBadge state={view.state} />
      </span>
      <span className="order-3 min-w-0 text-sm text-gray-600 md:order-none">
        <OperationTime at={view.row!.created_at} />
      </span>
      <span className="order-2 ml-auto shrink-0 md:order-none md:ml-0">
        <OperationMenu view={view} />
      </span>
    </div>
  );
}

function Head() {
  const { t } = useI18n();
  return (
    <div className={`hidden border-b border-gray-200 px-4 py-2 text-xs font-medium text-gray-600 ${GRID}`}>
      <span>{t('operations.col.operation')}</span>
      <span>{t('operations.col.state')}</span>
      <span>{t('operations.col.when')}</span>
      <span className="sr-only">{t('operations.col.menu')}</span>
    </div>
  );
}

function OperationsPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const typeLabel = useTypeLabel();
  const { list, shown: views, again } = useTaskOperations(row.org_id, row.wg_id, row.task_id, OPERATIONS_READ);
  const sorts = useListSorts(views, operationKey, { given: 'newest', back: true }, list.paging);
  const failedFirst = list.rows === null && list.code !== null;
  return (
    <>
      <FullListPage<OperationView>
        title={t('operations.page.title', { task })}
        back={{
          to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=operations`,
          label: t('watching.page.back'),
        }}
        searchLabel={t('operations.page.search')}
        searchPlaceholder={t('operations.page.search')}
        sorts={sorts}
        listId="task.operations"
        items={views}
        getKey={operationKey}
        Row={OperationLine}
        rowAttributes={operationAttributes}
        tableHead={<Head />}
        // the search covers what the row says: the operation in words and its state
        text={(view) => `${typeLabel(view.type)} ${t(`operations.state.${view.state}`)}`}
        ready={list.rows !== null}
        hasMore={list.more}
        loading={list.paging.loading}
        failed={list.paging.failed}
        onLoadMore={list.paging.loadMore}
        testId="task.operations.page"
        {...(!failedFirst &&
          list.code !== null && {
            intro: (
              <FailedRead
                textKey="operations.failed"
                code={list.code}
                retry={list.paging.failed ? list.paging.loadMore : again}
                testId="task.operations.page.more-failed"
              />
            ),
          })}
        empty={
          failedFirst ? (
            <FailedRead
              textKey="operations.failed"
              code={list.code!}
              retry={again}
              testId="task.operations.page.failed"
            />
          ) : (
            <p className="text-sm text-gray-600" data-testid="task.operations.page.empty">
              {t(list.rows === null ? 'operations.loading' : 'operations.empty')}
            </p>
          )
        }
      />
      <OpenedOperation orgId={row.org_id} />
    </>
  );
}

export function OperationsScreen() {
  return (
    <TaskOfPage testId="task.operations.page">{(row) => <OperationsPage key={row.task_id} row={row} />}</TaskOfPage>
  );
}

// The full list of the sessions of a task (06-web.md section 5.3; calm pages C4): route `/o/:org/t/:task/sessions`, the
// sub-page of the task page, whose tab "Sessions" shows the ten newest and "Show all {n}" to here, as does the card
// "Sessions" of a session's page, whose session is then marked (`?session=<id>`), and its tab "Children", whose link
// leaves only the sessions that session started itself (`?parent=<id>`). Every session newest first, read in pages of
// 100 as the list is scrolled, new ones live, each in the columns of the tab's table (Session, Id, Model, Started,
// Status, the row menu). A failed read of a further page is said above the list with "Read again", a failed first read
// instead of the list.
import { createContext, useContext } from 'react';
import { useLocation } from 'react-router-dom';
import { shownState } from '../../../core/sessions/shown';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { SESSIONS_READ } from '../../../core/tasks/sessions';
import { FullListPage } from '../../calm/FullListPage';
import { ShortId } from '../../calm/ShortId';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import {
  sessionAttributes,
  type SessionItem,
  sessionKey,
  SessionLink,
  SessionMenu,
  SessionModel,
  sessionName,
  type SessionRows,
  SessionState,
  StartedAt,
  useSessionItems,
  useSessionRows,
} from '../../task-tabs/sessions/SessionsTab';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/watching';

/** What the rows share (`useSessionRows`): the windowed list hands its rows the item alone. */
const RowsContext = createContext<SessionRows | null>(null);

/** The columns from `md`; on a phone the name and the menu share the first line, the state and the time the second, the
 *  ID and the model are left out as in the tab's table. */
const GRID = 'md:grid md:grid-cols-[minmax(0,1fr)_6rem_9rem_9rem_9rem_3rem] md:items-center md:gap-4';

function SessionLine({ item }: RowProps<SessionItem>) {
  const rows = useContext(RowsContext)!;
  return (
    <div className={`flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 ${GRID}`}>
      <span className="order-1 min-w-0 basis-[calc(100%-4rem)] md:order-none md:basis-auto">
        <SessionLink item={item} missing={rows.missing.has(sessionKey(item))} />
      </span>
      <span className="hidden min-w-0 md:block">
        <ShortId id={sessionKey(item)} testId="sessions.id" />
      </span>
      <span className="hidden min-w-0 truncate text-sm md:block">
        <SessionModel item={item} />
      </span>
      <span className="order-3 min-w-0 text-sm text-gray-600 md:order-none">
        <StartedAt item={item} />
      </span>
      <span className="order-3 min-w-0 md:order-none">
        <SessionState session={sessionKey(item)} state={item.node.entry.row.state} />
      </span>
      <span className="order-2 ml-auto shrink-0 md:order-none md:ml-0">
        <SessionMenu item={item} rows={rows} />
      </span>
    </div>
  );
}

function Head() {
  const { t } = useI18n();
  return (
    <div className={`hidden border-b border-gray-200 px-4 py-2 text-xs font-medium text-gray-600 ${GRID}`}>
      <span>{t('task.sessions.col.session')}</span>
      <span>{t('task.sessions.col.id')}</span>
      <span>{t('task.sessions.col.model')}</span>
      <span>{t('task.sessions.col.started')}</span>
      <span>{t('task.sessions.col.status')}</span>
      <span className="sr-only">{t('task.sessions.col.menu')}</span>
    </div>
  );
}

function SessionsPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const query = new URLSearchParams(useLocation().search);
  const parent = query.get('parent');
  const { live, items } = useSessionItems(row.org_id, row.task_id, SESSIONS_READ, query.get('session'), parent);
  const own = `/o/${encodeURIComponent(row.org_id)}`;
  const { rows, sheet } = useSessionRows(items);
  const { list, again } = live;
  const sorts = useListSorts(items, sessionKey, { given: 'newest', back: true }, list.paging);
  const failedFirst = list.rows === null && list.code !== null;
  return (
    <RowsContext.Provider value={rows}>
      <FullListPage<SessionItem>
        title={t(parent === null ? 'task.sessions.page.title' : 'task.sessions.page.children', { task })}
        back={
          parent === null
            ? { to: `${own}/t/${encodeURIComponent(row.task_id)}?tab=sessions`, label: t('watching.page.back') }
            : { to: `${own}/s/${encodeURIComponent(parent)}?tab=children`, label: t('task.sessions.page.back') }
        }
        searchLabel={t('task.sessions.page.search')}
        searchPlaceholder={t('task.sessions.page.search')}
        sorts={sorts}
        listId="task.sessions"
        items={items}
        getKey={sessionKey}
        Row={SessionLine}
        rowAttributes={sessionAttributes}
        tableHead={<Head />}
        // the search covers what the row says: the session's name, its state and its ID
        text={(item) =>
          [
            sessionName(t, item.node, item.handle),
            t(`task.state.${shownState(sessionKey(item), item.node.entry.row.state, row.waits)}`),
            sessionKey(item),
          ].join(' ')
        }
        ready={list.rows !== null}
        hasMore={list.more}
        loading={list.paging.loading}
        failed={list.paging.failed}
        onLoadMore={list.paging.loadMore}
        testId="task.sessions.page"
        {...(!failedFirst &&
          list.code !== null && {
            intro: (
              <FailedRead
                textKey="task.sessions.failed"
                code={list.code}
                retry={list.paging.failed ? list.paging.loadMore : again}
                testId="task.sessions.page.more-failed"
              />
            ),
          })}
        empty={
          failedFirst ? (
            <FailedRead
              textKey="task.sessions.failed"
              code={list.code!}
              retry={again}
              testId="task.sessions.page.failed"
            />
          ) : (
            <p className="text-sm text-gray-600" data-testid="task.sessions.page.empty">
              {t(list.rows === null ? 'task.sessions.loading' : 'task.sessions.empty')}
            </p>
          )
        }
      />
      {sheet}
    </RowsContext.Provider>
  );
}

export function SessionsScreen() {
  return <TaskOfPage testId="task.sessions.page">{(row) => <SessionsPage key={row.task_id} row={row} />}</TaskOfPage>;
}

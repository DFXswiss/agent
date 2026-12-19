// The full list of the watchers of a task (ADR-906 sections 9 and 10; calm pages C4; work package WM-17): route
// `/o/:org/t/:task/watchers`, the sub-page of the task page, whose detail column shows the hub's count and the first
// watchers and "Show all {n} watchers" to here (`WatchersField.tsx`). Every watcher the hub answers to this reader (only
// people who read the task, invariant 2), in the hub's order, read in pages of 200 ("Load more" on request), each with
// since when and why the person watches, in the shared sub-page shell. The route belongs to work management
// (`WORK_ROUTE`): while the hub has it off, the address shows the not-found page.
import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatClock, localTimeZone } from '../../../../core/i18n';
import { parseTime } from '../../../../core/encoding/time';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../../core/tasks/send';
import { loadWatchers, type Watcher, WATCHERS_MAX } from '../../../../core/work/watchers';
import { FullListPage } from '../../../calm/FullListPage';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { Avatar } from '../../../work/Avatar';
import { personName } from '../../../names/names';
import { useDirectory, useOrgView } from '../../tasks/hooks';
import { useTaskWords } from './parts';
import { TaskOfPage } from './TaskOfPage';
import '../../../../core/i18n/lazy/watching';

/** One watcher; the organization is the page's (its address). */
function Row({ item }: RowProps<Watcher>) {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const name = personName(t, directory, item.user_id);
  const since = formatClock(parseTime(item.since), { locale, timeZone: localTimeZone(), now: app.tasks.now() });
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm" data-testid="task.watchers.page.row">
      <Avatar userId={item.user_id} name={name} testId="task.watchers.page.avatar" />
      <span className="font-medium text-theme-text [overflow-wrap:anywhere]">{name}</span>
      <span className="text-theme-text-muted">
        {t('watching.page.since', { time: since, source: t(`watching.source.${item.source}`) })}
      </span>
    </div>
  );
}

type Read = {
  readonly status: 'loading' | 'ready' | 'error';
  readonly code?: string;
  readonly items: readonly Watcher[];
  readonly next: string | null;
};

function WatchersPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const task = useTaskWords(row);
  const { state } = useOrgView(row.org_id);
  const directory = useDirectory(row.org_id, state !== null);
  const [read, setRead] = useState<Read>({ status: 'loading', items: [], next: null });
  const [asked, setAsked] = useState<{ readonly cursor: string | null; readonly attempt: number }>({
    cursor: null,
    attempt: 0,
  });
  useEffect(() => {
    let live = true;
    loadWatchers(app.tasks, row.task_id, asked.cursor, WATCHERS_MAX).then(
      (page) =>
        live && setRead((was) => ({ status: 'ready', items: [...was.items, ...page.watchers], next: page.next })),
      (failure: unknown) =>
        live && setRead((was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: asked.cursor })),
    );
    return () => {
      live = false;
    };
  }, [app, row.task_id, asked]);
  const readOn = () => {
    setRead((was) => ({ ...was, status: 'loading' }));
    setAsked((was) => ({ cursor: read.next, attempt: was.attempt + 1 }));
  };
  const failedFirst = read.status === 'error' && read.items.length === 0;
  return (
    <FullListPage<Watcher>
      title={t('watching.page.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
        label: t('watching.page.back'),
      }}
      searchLabel={t('watching.page.search')}
      searchPlaceholder={t('watching.page.search')}
      listId="task.watchers"
      items={read.items}
      getKey={(item) => item.user_id}
      Row={Row}
      text={(item) => personName(t, directory, item.user_id)}
      ready={read.items.length > 0 || read.status === 'ready'}
      hasMore={read.next !== null}
      loading={read.status === 'loading'}
      onLoadMore={readOn}
      testId="task.watchers.page"
      rowAttributes={(item) => ({ 'data-testid': 'task.watchers.item', 'data-user': item.user_id })}
      empty={
        failedFirst ? (
          <p className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text" role="alert">
            <span data-testid="task.watchers.page.failed">
              {t('watching.page.failed', { reason: error(read.code!).title })}
            </span>
            <button
              type="button"
              className="min-h-11 rounded border border-theme-border px-4 text-theme-text"
              onClick={(event) => {
                // the button goes while the list is read again: the focus waits on the search field, never the body
                event.currentTarget.closest('main')?.querySelector<HTMLElement>('input[type="search"]')?.focus();
                readOn();
              }}
              data-testid="task.watchers.page.retry"
            >
              {t('watching.retry')}
            </button>
          </p>
        ) : (
          <p className="text-sm text-theme-text-muted" data-testid="task.watchers.page.empty" data-state={read.status}>
            {read.status === 'loading' ? t('watching.page.loading') : t('watching.page.empty')}
          </p>
        )
      }
    />
  );
}

export function WatchersScreen() {
  return <TaskOfPage testId="task.watchers.page">{(row) => <WatchersPage key={row.task_id} row={row} />}</TaskOfPage>;
}

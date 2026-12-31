// The full list of the watchers of a task (ADR-906 sections 9 and 10; calm pages C4; work package WM-17): route
// `/o/:org/t/:task/watchers`, the sub-page of the task page, whose detail column shows the hub's count and the first
// watchers and "Show all {n} watchers" to here (`WatchersField.tsx`). Every watcher the hub answers to this reader (only
// people who read the task, invariant 2), the newest first as the hub orders them or by name, which only the client
// knows and applies to the whole list alone, read in pages of 200 as it is scrolled, each with since when and why the
// person watches, in the shared sub-page shell. The route belongs to work management (`WORK_ROUTE`): while the hub has
// it off, the address shows the not-found page.
import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { parseTime } from '../../../../core/encoding/time';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../../core/tasks/send';
import { loadWatchers, type Watcher, WATCHERS_MAX } from '../../../../core/work/watchers';
import { FullListPage } from '../../../calm/FullListPage';
import { StateLabel } from '../../../calm/StateLabel';
import { TimeLabel } from '../../../calm/TimeLabel';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { Avatar } from '../../../work/Avatar';
import { personName } from '../../../names/names';
import { useDirectory, useOrgView } from '../../tasks/hooks';
import { useTaskWords } from './parts';
import { useListSorts } from './sorts';
import { FailedRead, TaskOfPage } from './TaskOfPage';
import '../../../../core/i18n/lazy/watching';

/** One watcher; the organization is the page's (its address). */
function Row({ item }: RowProps<Watcher>) {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const name = personName(t, directory, item.user_id);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm" data-testid="task.watchers.page.row">
      <Avatar userId={item.user_id} name={name} testId="task.watchers.page.avatar" />
      <span className="font-medium text-theme-text [overflow-wrap:anywhere]">{name}</span>
      <StateLabel
        label={t(`watching.source.${item.source}`)}
        code={item.source}
        wrap
        testId="task.watchers.page.source"
      />
      <TimeLabel at={parseTime(item.since)} now={app.tasks.now()} testId="task.watchers.page.since" />
    </div>
  );
}

type Read = {
  readonly status: 'loading' | 'ready' | 'error';
  readonly code?: string;
  readonly items: readonly Watcher[];
  readonly next: string | null;
};

const watcherKey = (item: Watcher): string => item.user_id;

function WatchersPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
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
  const nameOf = (item: Watcher) => personName(t, directory, item.user_id);
  const sorts = useListSorts(
    read.items,
    watcherKey,
    { given: 'newest', name: nameOf },
    {
      hasMore: read.next !== null,
      loading: read.status === 'loading',
      failed: read.status === 'error',
      loadMore: readOn,
    },
  );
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
      getKey={watcherKey}
      sorts={sorts}
      Row={Row}
      text={nameOf}
      ready={read.items.length > 0 || read.status === 'ready'}
      hasMore={read.next !== null}
      loading={read.status === 'loading'}
      failed={read.status === 'error'}
      onLoadMore={readOn}
      testId="task.watchers.page"
      rowAttributes={(item) => ({ 'data-testid': 'task.watchers.item', 'data-user': item.user_id })}
      // a further page that failed: said above the list, "Read again" there or "Try again" at the end reads it again
      {...(read.status === 'error' &&
        !failedFirst && {
          intro: (
            <FailedRead
              textKey="watching.page.failed"
              code={read.code!}
              retry={readOn}
              testId="task.watchers.page.more-failed"
            />
          ),
        })}
      empty={
        failedFirst ? (
          <FailedRead
            textKey="watching.page.failed"
            code={read.code!}
            retry={readOn}
            testId="task.watchers.page.failed"
          />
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

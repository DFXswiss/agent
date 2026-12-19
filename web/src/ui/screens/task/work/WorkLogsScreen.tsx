// The full list of the work logs of a task (ADR-906 sections 9 and 10; calm pages C4; work package WM-17): route
// `/o/:org/t/:task/worklogs`, the sub-page of the task page, whose detail column shows the newest logs and "Show all
// work logs" to here (`TimeField.tsx`). Every log the hub holds - live, voided and replaced alike, nothing is ever
// removed - newest first, read in pages of 200 ("Load more" on request), each as the row of the task page with its
// sealed note and, where allowed, "Correct" and "Void". The route belongs to work management (`WORK_ROUTE`).
import { createContext, useContext, useEffect, useState } from 'react';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../../core/tasks/send';
import {
  formatDuration,
  loadWorkLogs,
  mayCorrect,
  type WorkLog,
  WORKLOGS_PAGE_MAX,
} from '../../../../core/work/worklogs';
import { FullListPage } from '../../../calm/FullListPage';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { personName } from '../../../names/names';
import { useAppEnv } from '../../../shell/context';
import { useDirectory, useOrgView } from '../../tasks/hooks';
import { useTaskWords } from './parts';
import { TaskOfPage } from './TaskOfPage';
import { LogRow, useNotes } from './TimeField';
import '../../../../core/i18n/lazy/watching';

/** What every row of the page shares: the task, the logs read, their notes and the rights of the reader. */
interface Shared {
  readonly row: TaskRow;
  readonly logs: readonly WorkLog[];
  readonly notes: ReadonlyMap<string, string | null | 'locked'>;
  readonly status: 'loading' | 'ready' | 'error';
  readonly correct: (log: WorkLog) => boolean;
  readonly changed: () => void;
}

const SharedContext = createContext<Shared | null>(null);

function Row({ item }: RowProps<WorkLog>) {
  const shared = useContext(SharedContext)!;
  const { state } = useOrgView(shared.row.org_id);
  const directory = useDirectory(shared.row.org_id, state !== null);
  return (
    <ul className="flex flex-col">
      <LogRow
        row={shared.row}
        log={item}
        logs={shared.logs}
        note={shared.notes.get(item.worklog_id) ?? null}
        notesStatus={shared.status}
        directory={directory}
        correctable={shared.correct(item)}
        onChanged={shared.changed}
      />
    </ul>
  );
}

type Read = {
  readonly status: 'loading' | 'ready' | 'error';
  readonly code?: string;
  readonly items: readonly WorkLog[];
  readonly next: string | null;
};

function WorkLogsPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(row.org_id);
  const directory = useDirectory(row.org_id, state !== null);
  const [read, setRead] = useState<Read>({ status: 'loading', items: [], next: null });
  const [asked, setAsked] = useState<{
    readonly cursor: string | null;
    readonly attempt: number;
    readonly fresh: boolean;
  }>({
    cursor: null,
    attempt: 0,
    fresh: true,
  });
  useEffect(() => {
    let live = true;
    loadWorkLogs(app.tasks, row.task_id, asked.cursor, WORKLOGS_PAGE_MAX).then(
      (page) =>
        live &&
        setRead((was) => ({
          status: 'ready',
          items: asked.fresh ? page.logs : [...was.items, ...page.logs],
          next: page.next,
        })),
      (failure: unknown) =>
        live && setRead((was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: asked.cursor })),
    );
    return () => {
      live = false;
    };
  }, [app, row.task_id, asked]);
  const readOn = () => {
    setRead((was) => ({ ...was, status: 'loading' }));
    setAsked((was) => ({ cursor: read.next, attempt: was.attempt + 1, fresh: read.items.length === 0 }));
  };
  // a void or a correction changes the list: it is read again from its start, never patched by the page
  const changed = () => setAsked((was) => ({ cursor: null, attempt: was.attempt + 1, fresh: true }));
  const { notes, status } = useNotes(row, read.items);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const failedFirst = read.status === 'error' && read.items.length === 0;
  const shared: Shared = {
    row,
    logs: read.items,
    notes,
    status,
    correct: (log) => mayCorrect(log, userId, writer, admin),
    changed,
  };
  return (
    <SharedContext.Provider value={shared}>
      <FullListPage<WorkLog>
        title={t('watching.logs.page.title', { task })}
        back={{
          to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
          label: t('watching.page.back'),
        }}
        searchLabel={t('watching.logs.page.search')}
        searchPlaceholder={t('watching.logs.page.search')}
        listId="task.worklogs"
        items={read.items}
        getKey={(item) => item.worklog_id}
        Row={Row}
        // the search covers what the row says: the person, the duration and the opened note
        text={(item) => {
          const note = notes.get(item.worklog_id);
          return `${personName(t, directory, item.user_id)} ${formatDuration(item.seconds)} ${typeof note === 'string' && note !== 'locked' ? note : ''}`;
        }}
        ready={read.items.length > 0 || read.status === 'ready'}
        hasMore={read.next !== null}
        loading={read.status === 'loading'}
        onLoadMore={readOn}
        testId="task.worklogs.page"
        rowAttributes={(item) => ({ 'data-testid': 'task.worklogs.item', 'data-worklog-row': item.worklog_id })}
        empty={
          failedFirst ? (
            <p className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text" role="alert">
              <span data-testid="task.worklogs.page.failed">
                {t('watching.logs.failed', { reason: error(read.code!).title })}
              </span>
              <button
                type="button"
                className="min-h-11 rounded border border-theme-border px-4 text-theme-text"
                onClick={(event) => {
                  event.currentTarget.closest('main')?.querySelector<HTMLElement>('input[type="search"]')?.focus();
                  readOn();
                }}
                data-testid="task.worklogs.page.retry"
              >
                {t('watching.retry')}
              </button>
            </p>
          ) : (
            <p
              className="text-sm text-theme-text-muted"
              data-testid="task.worklogs.page.empty"
              data-state={read.status}
            >
              {read.status === 'loading' ? t('watching.logs.loading') : t('watching.logs.page.empty')}
            </p>
          )
        }
      />
    </SharedContext.Provider>
  );
}

export function WorkLogsScreen() {
  return <TaskOfPage testId="task.worklogs.page">{(row) => <WorkLogsPage key={row.task_id} row={row} />}</TaskOfPage>;
}

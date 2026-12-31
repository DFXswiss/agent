// The full list of the work logs of a task (ADR-906 sections 9 and 10; calm pages C4; work package WM-17): route
// `/o/:org/t/:task/worklogs`, the sub-page of the task page, whose detail column shows the newest logs and "Show all
// work logs" to here (`TimeField.tsx`). Every log the hub holds - live, voided and replaced alike, nothing is ever
// removed - newest or oldest first, both orders the hub's (`useHubView`), or by the person's name, which only the
// client knows and applies to the whole list alone, read in pages of 200 as the list is scrolled, each as the row of
// the task page with its sealed note and, where allowed, "Correct" and "Void". The notes are read for the rows the
// windowed list renders, as they come into view (`useNotes`: the newest page of notes once, an older note by its log's
// ID), so an older log never reads "no note" while one is stored. The search covers the person, the duration and the
// note of every loaded log: every note the store holds counts, and while a search is on the missing notes of the loaded
// logs are read as well; how many are still being read, or could not be read, is said above the list, so the search
// never claims notes it has not read. A void or a correction is applied in place (`useLogPages`): the pages read stay
// and the changed row keeps the focus. A failed read of a further page is said above the list with "Read again"; a
// failed first read is said instead of the list. The route belongs to work management (`WORK_ROUTE`).
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { SEARCH_KEY } from '../../../../core/calm/query';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { formatDuration, mayCorrect, type WorkLog, WORKLOGS_PAGE_MAX } from '../../../../core/work/worklogs';
import { FullListPage } from '../../../calm/FullListPage';
import { useHubView } from '../../../calm/useHubView';
import { useQueryParam } from '../../../calm/useQuery';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { personName } from '../../../names/names';
import { useDirectory, useOrgView } from '../../tasks/hooks';
import { useTaskWords } from './parts';
import { useListSorts } from './sorts';
import { FailedRead, TaskOfPage } from './TaskOfPage';
import { LogRow, type NoteStatus, useLogPages, useNotes } from './TimeField';
import '../../../../core/i18n/lazy/watching';

/** What every row of the page shares: the task, the logs read, their notes and the rights of the reader. */
interface Shared {
  readonly row: TaskRow;
  readonly logs: readonly WorkLog[];
  readonly notes: ReadonlyMap<string, string | null | 'locked'>;
  readonly statusOf: (id: string) => NoteStatus;
  /** A row the list renders asks for the note of its log. */
  readonly want: (id: string) => void;
  /** "Read again" of the notes whose read failed. */
  readonly retryNotes: () => void;
  readonly correct: (log: WorkLog) => boolean;
  readonly changed: (log: WorkLog) => void;
}

const SharedContext = createContext<Shared | null>(null);

function Row({ item }: RowProps<WorkLog>) {
  const shared = useContext(SharedContext)!;
  const { state } = useOrgView(shared.row.org_id);
  const directory = useDirectory(shared.row.org_id, state !== null);
  const { want } = shared;
  useEffect(() => want(item.worklog_id), [want, item.worklog_id]);
  return (
    <ul className="flex flex-col">
      <LogRow
        row={shared.row}
        log={item}
        logs={shared.logs}
        note={shared.notes.get(item.worklog_id) ?? null}
        notesStatus={shared.statusOf(item.worklog_id)}
        directory={directory}
        correctable={shared.correct(item)}
        onChanged={shared.changed}
        onRetryNote={shared.retryNotes}
      />
    </ul>
  );
}

const logKey = (item: WorkLog): string => item.worklog_id;

function WorkLogsPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(row.org_id);
  const directory = useDirectory(row.org_id, state !== null);
  const hub = useHubView<WorkLog>();
  const { pages, readOn, apply } = useLogPages(row.task_id, WORKLOGS_PAGE_MAX, true, hub);
  const nameOf = (item: WorkLog) => personName(t, directory, item.user_id);
  const sorts = useListSorts(
    pages.logs,
    logKey,
    { given: 'newest', name: nameOf, hub: hub.controls.sorts },
    {
      hasMore: pages.next !== null,
      loading: pages.status === 'loading',
      failed: pages.status === 'error',
      loadMore: readOn,
    },
  );
  // the logs whose rows the windowed list rendered, in the order they came into view: without a search only their
  // missing notes are read; the map holds every note the store has of the loaded logs, so the search finds them
  const [wanted, setWanted] = useState<readonly string[]>([]);
  const want = useCallback((id: string) => setWanted((was) => [...new Set([...was, id])]), []);
  const loaded = useMemo(() => pages.logs.map((log) => log.worklog_id), [pages.logs]);
  // a search covers the notes of every loaded log: while it is on, their missing notes are read too (batch after
  // batch), and what is still being read, or could not be read, is said above the list
  const [query] = useQueryParam(SEARCH_KEY);
  const searching = query.trim() !== '';
  const { notes, statusOf, retry } = useNotes(row, searching ? loaded : wanted, loaded);
  const pending = searching ? loaded.filter((id) => statusOf(id) === 'loading').length : 0;
  const unread = searching ? loaded.filter((id) => statusOf(id) === 'error').length : 0;
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const failedFirst = pages.status === 'error' && pages.logs.length === 0;
  // a further page that failed: said above the list, "Read again" there or "Try again" at the end reads it again
  const moreFailed =
    pages.status === 'error' && !failedFirst ? (
      <FailedRead
        textKey="watching.logs.failed"
        code={pages.code!}
        retry={readOn}
        testId="task.worklogs.page.more-failed"
      />
    ) : null;
  const notesLine =
    pending > 0 ? (
      <p className="text-sm text-theme-text-muted" role="status" data-testid="task.worklogs.page.notes-pending">
        {t('watching.logs.notes-pending', { count: pending })}
      </p>
    ) : unread > 0 ? (
      <p className="text-sm text-theme-text-muted" role="status" data-testid="task.worklogs.page.notes-unread">
        {t('watching.logs.notes-unread', { count: unread })}
      </p>
    ) : null;
  const shared: Shared = {
    row,
    logs: pages.logs,
    notes,
    statusOf,
    want,
    retryNotes: retry,
    correct: (log) => mayCorrect(log, userId, writer, admin),
    changed: apply,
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
        items={pages.logs}
        getKey={logKey}
        sorts={sorts}
        sortStays
        Row={Row}
        // the search covers what the row says: the person, the duration and the opened note
        text={(item) => {
          const note = notes.get(item.worklog_id);
          return `${nameOf(item)} ${formatDuration(item.seconds)} ${typeof note === 'string' && note !== 'locked' ? note : ''}`;
        }}
        ready={pages.logs.length > 0 || pages.status === 'ready'}
        hasMore={pages.next !== null}
        loading={pages.status === 'loading'}
        failed={pages.status === 'error'}
        onLoadMore={readOn}
        testId="task.worklogs.page"
        rowAttributes={(item) => ({ 'data-testid': 'task.worklogs.item', 'data-worklog-row': item.worklog_id })}
        {...((moreFailed !== null || notesLine !== null) && {
          intro: (
            <>
              {moreFailed}
              {notesLine}
            </>
          ),
        })}
        empty={
          failedFirst ? (
            <FailedRead
              textKey="watching.logs.failed"
              code={pages.code!}
              retry={readOn}
              testId="task.worklogs.page.failed"
            />
          ) : (
            <p
              className="text-sm text-theme-text-muted"
              data-testid="task.worklogs.page.empty"
              data-state={pages.status}
            >
              {pages.status === 'loading' ? t('watching.logs.loading') : t('watching.logs.page.empty')}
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

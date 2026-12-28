// The full list of a run of file changes of a session (06-web.md section 5.2, HOT-05; calm pages C3): route
// `/o/:org/t/:task/sessions/:session/files?from=…&to=…`, behind "Show all" of the row "N files changed" of the chat.
// The address names the first and the last event of the run; every change between them, newest first, read in pages of
// 100 as the list is scrolled, each as the row of the chat with its path, size and, when stored, its patch. A person of
// DFX support has the same list below `/support` (`screens/support/SupportListScreens.tsx`), read with their own keys.
import { useCallback, useState } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import type { AppSession } from '../../../core/account/session';
import { FILES_READ, type FilesContext, loadSessionFiles } from '../../../core/chat/session-files';
import type { TimelineItem } from '../../../core/chat/timeline';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { FileChange } from '../../chat-items/file/FileChange';
import { fileKey } from '../../chat-items/files';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { isRecord } from '../../../core/registry';
import { useAppEnv } from '../../shell/context';
import { taskPages } from '../../task-pages';
import { usePagedList } from '../members/usePagedList';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/chat-list';
import '../../../core/i18n/lazy/watching';

const NONE: readonly TimelineItem[] = [];

/** The path of a changed file, empty for a change that could not be read. */
const filePath = ({ body }: TimelineItem): string => (isRecord(body) && typeof body.path === 'string' ? body.path : '');

function FileRow({ item }: RowProps<TimelineItem>) {
  const { t } = useI18n();
  if (item.code !== null)
    return <p className="text-sm text-gray-500">{t('task.chat.unverifiable', { code: item.code })}</p>;
  return <FileChange item={item} />;
}

/** A bound of the run in the address: a `scope_seq`, else `other` (the whole session). */
function bound(value: string | null, other: number): number {
  const number = value === null || value === '' ? Number.NaN : Number(value);
  return Number.isSafeInteger(number) && number >= 0 ? number : other;
}

const memberReader = (app: AppSession): FilesContext => app.browser;

export function FilesPage({
  row,
  session,
  back,
  reader,
}: {
  readonly row: TaskRow;
  readonly session: string;
  /** The conversation the list belongs to, as its reader reads it. */
  readonly back: string;
  /** The reader of the events (a function of the module, stable). */
  readonly reader: (app: AppSession) => FilesContext;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const [query] = useSearchParams();
  const from = bound(query.get('from'), 0);
  const to = bound(query.get('to'), Number.MAX_SAFE_INTEGER - 1);
  const [round, setRound] = useState(0);
  const again = () => setRound((value) => value + 1);
  const { org_id: org, wg_id: wg, task_id: taskId } = row;
  const read = useCallback(
    (before: string | null) => loadSessionFiles(reader(app), { org, wg, task: taskId, session, from, to }, before),
    [app, reader, org, wg, taskId, session, from, to],
  );
  const list = usePagedList(read, fileKey, round);
  const rows = list.rows ?? NONE;
  const sorts = useListSorts(
    rows,
    fileKey,
    { given: 'newest', back: true, name: filePath, nameLabel: t('chat-list.files.sort.path') },
    list.paging,
  );
  const failedFirst = list.rows === null && list.code !== null;
  return (
    <FullListPage<TimelineItem>
      title={t('chat-list.files.page', { task })}
      back={{ to: back, label: t('watching.page.back') }}
      searchLabel={t('chat-list.files.search')}
      searchPlaceholder={t('chat-list.files.search')}
      text={filePath}
      sorts={sorts}
      listId="chat.files"
      items={rows}
      getKey={fileKey}
      Row={FileRow}
      ready={list.rows !== null}
      page={FILES_READ / 2}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="chat.files.page"
      {...(!failedFirst &&
        list.code !== null && {
          intro: (
            <FailedRead
              textKey="chat-list.files.failed"
              code={list.code}
              retry={list.paging.failed ? list.paging.loadMore : again}
              testId="chat.files.page.more-failed"
            />
          ),
        })}
      empty={
        failedFirst ? (
          <FailedRead
            textKey="chat-list.files.failed"
            code={list.code!}
            retry={again}
            testId="chat.files.page.failed"
          />
        ) : (
          <p className="text-sm text-gray-600" data-testid="chat.files.page.empty">
            {t(list.rows === null ? 'chat-list.files.loading' : 'chat-list.files.empty')}
          </p>
        )
      }
    />
  );
}

export function FilesScreen() {
  const { session = '' } = useParams();
  return (
    <TaskOfPage testId="chat.files.page">
      {(row) => (
        <FilesPage
          key={`${row.task_id} ${session}`}
          row={row}
          session={session}
          back={`${taskPages(row.org_id, row.task_id)}?tab=chat`}
          reader={memberReader}
        />
      )}
    </TaskOfPage>
  );
}

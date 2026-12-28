// The whiteboard of a task on pages of its own (06-web.md section 6.1; calm pages C4), sub-pages of the task page:
// `/o/:org/t/:task/whiteboard`, every entry with the form of the board, a search over text and author and the order
// newest or oldest first (the shell's, applied by the board, which holds the entries), behind "Show all {n}" of the
// tab "Whiteboard", which shows the ten newest (`task-tabs/whiteboard/WhiteboardTab.tsx`); and
// `/o/:org/t/:task/whiteboard/:entry/history`, every version of an entry, behind "Show all" of the dialog of its
// history.
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { boardPath, taskBoard } from '../../../core/whiteboards/location';
import { FullListPage, type ListView, type SortChoice } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { Unlocking } from '../../unlock/Unlocking';
import { Board, OLDEST } from '../../whiteboard/Board';
import { VersionsPage } from '../../whiteboard/VersionsPage';
import { useTaskWords } from './work/parts';
import { TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/watching';

const useBoardOf = ({ org_id: org, wg_id: wg, task_id: task }: TaskRow) =>
  useMemo(() => taskBoard(org, wg, task), [org, wg, task]);

function BoardPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const location = useBoardOf(row);
  const sorts = useMemo<readonly SortChoice[]>(
    () => [
      { id: 'newest', label: t('calm.list.sort.newest') },
      { id: OLDEST, label: t('calm.list.sort.oldest') },
    ],
    [t],
  );
  const body = useCallback(
    ({ query, sort }: ListView) => (
      <Unlocking org={row.org_id} wg={row.wg_id}>
        <Board location={location} list={{ query, sort, sorts }} />
      </Unlocking>
    ),
    [location, sorts, row.org_id, row.wg_id],
  );
  return (
    <FullListPage
      title={t('whiteboard.page.title', { task })}
      back={{ to: boardPath(location), label: t('watching.page.back') }}
      search
      searchLabel={t('whiteboard.page.search')}
      searchPlaceholder={t('whiteboard.page.search')}
      sorts={sorts}
      body={body}
      testId="task.whiteboard.page"
    />
  );
}

function EntryPage({ row, entry }: { readonly row: TaskRow; readonly entry: string }) {
  return (
    <Unlocking org={row.org_id} wg={row.wg_id}>
      <VersionsPage location={useBoardOf(row)} entry={entry} />
    </Unlocking>
  );
}

export function BoardScreen() {
  return <TaskOfPage testId="task.whiteboard.page">{(row) => <BoardPage key={row.task_id} row={row} />}</TaskOfPage>;
}

export function BoardVersionsScreen() {
  const { entry } = useParams() as { readonly entry: string };
  return (
    <TaskOfPage testId="whiteboard.versions">
      {(row) => <EntryPage key={row.task_id} row={row} entry={entry} />}
    </TaskOfPage>
  );
}

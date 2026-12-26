// The full list of one part of a topic's backlog (ADR-906 sections 4 and 10; calm pages C3 and C4; work package WM-21):
// routes `/o/:org/topics/:topic/backlog/sprints/:sprint` (a sprint) and `/o/:org/topics/:topic/backlog/tasks` (the
// backlog proper), below the backlog, whose parts show their first tasks. Every task of the part the hub answers to this
// reader - of the board of `?board=` -, in the hub's order (the rank), read in pages of 50 by its cursor ("Load more" on
// request), each with its key and title as the link to the task, its ticket parts and its points, in the shared sub-page
// shell: the way back to the backlog and a search over key and title (titles are sealed: D-906-11, case 1). A task is
// planned on the backlog; this list shows the part as the hub orders it.
import { useEffect, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { sendErrorCode } from '../../../core/tasks/send';
import { selectRowsOf } from '../../../core/work/children';
import { taskWords } from '../../../core/work/label';
import { BACKLOG_PAGE, loadBacklogTasks, loadSprint, pointsOf, type Sprint } from '../../../core/work/sprints';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { TaskKey } from '../../work/TaskName';
import { TicketParts } from '../../work/TicketParts';
import { chosenBoard, useBoardName, useBoardProfile, useTopicBoards } from '../board/parts';
import { FailedRead } from '../task/work/TaskOfPage';
import { useDirectory, useOrgView, useTitle, useTitles } from '../tasks/hooks';
import { useTopicView } from '../topics/context';
import { backlogPath, unitFigure, useSprintNames } from './parts';
import '../../../core/i18n/lazy/backlog';
import '../../../core/i18n/lazy/board';
import '../../../core/i18n/lazy/tasks';

function Row({ item: row }: RowProps<TaskRow>) {
  const { t, locale } = useI18n();
  const title = useTitle(row);
  const { state } = useOrgView(row.org_id);
  const directory = useDirectory(row.org_id, state !== null);
  const person = row.assignee_id == null ? null : personName(t, directory, row.assignee_id);
  const points = pointsOf(row);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1" data-testid="backlog.page.row">
      <Link
        className="flex min-h-11 min-w-0 grow basis-48 items-center text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-9"
        to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`}
        data-testid="backlog.page.link"
      >
        <span className="min-w-0">
          <TaskKey row={row} />
          {title.status === 'verified' ? title.text : t('tasks.title.loading')}
        </span>
      </Link>
      <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <TicketParts row={row} person={person} testId="backlog.page.ticket" />
        {points !== null && (
          <span className="text-xs tabular-nums text-theme-text-muted" data-testid="backlog.page.points">
            {unitFigure(t, locale, 'points', points)}
          </span>
        )}
      </span>
    </div>
  );
}

const keyOf = (row: TaskRow): string => row.task_id;

/** A selector of the search text of each row - its key (or handle) and its title -: the same map while none changed. */
function textsOf(rows: readonly TaskRow[]): (state: StoreState) => ReadonlyMap<string, string> {
  let last: ReadonlyMap<string, string> | null = null;
  return (state) => {
    const texts = new Map<string, string>();
    for (const row of rows) texts.set(row.task_id, taskWords(state, row, ''));
    if (last !== null && last.size === texts.size && [...texts].every(([id, text]) => last!.get(id) === text)) {
      return last;
    }
    last = texts;
    return texts;
  };
}

type Read = {
  readonly ids: readonly string[];
  readonly next: string | null;
} & ({ readonly status: 'loading' | 'ready' } | { readonly status: 'error'; readonly code: string });

/** The full list: one per organization, topic, part and address (the board). */
export function BacklogPartScreen() {
  const { org, topic } = useTopicView();
  const { sprint = null } = useParams();
  const [params] = useSearchParams();
  return <PartList key={`${org} ${topic} ${sprint ?? ''} ${params.toString()}`} sprint={sprint} />;
}

/** The sprint of the list, read once for its number (the name of a sprint without a sealed one). */
function useSprint(org: string, sprint: string | null): Sprint | null {
  const { app } = useAppEnv();
  const [found, setFound] = useState<Sprint | null>(null);
  useEffect(() => {
    if (sprint === null) return;
    let live = true;
    loadSprint(app.tasks, org, sprint).then(
      (item) => live && setFound(item),
      // without it the sprint is named "Sprint": the list itself says whether the hub knows it
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [app, org, sprint]);
  return found;
}

function PartList({ sprint }: { readonly sprint: string | null }) {
  const { org, topic, name } = useTopicView();
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [params] = useSearchParams();
  const boards = useTopicBoards(org, topic);
  const board = chosenBoard(boards.read, params.get('board'));
  const { profile } = useBoardProfile(org, board?.id ?? null);
  const boardName = useBoardName(board, profile);
  const names = useSprintNames(org);
  const sprintRow = useSprint(org, sprint);
  const boardId = board?.id ?? null;
  const [read, setRead] = useState<Read>({ status: 'loading', ids: [], next: null });
  const [cursor, setCursor] = useState<{ readonly at: string | null; readonly attempt: number }>({
    at: null,
    attempt: 0,
  });
  const boardsFailed = boards.read.status === 'error' ? boards.read.code : null;
  const shown: Read = boardsFailed === null ? read : { ...read, status: 'error', code: boardsFailed };
  useEffect(() => {
    if (boardsFailed !== null || boardId === null) return;
    let live = true;
    loadBacklogTasks(app.tasks, org, boardId, { sprint, cursor: cursor.at, limit: BACKLOG_PAGE }).then(
      // a task ranked anew between two pages may stand on both: it stays once, at its first place
      (page) =>
        live &&
        setRead((was) => {
          const held = new Set(was.ids);
          return { status: 'ready', ids: [...was.ids, ...page.ids.filter((id) => !held.has(id))], next: page.next };
        }),
      // the cursor stays the one that failed: "Load more" (or "Try again" before the first page) reads it again
      (failure: unknown) =>
        live && setRead((was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: cursor.at })),
    );
    return () => {
      live = false;
    };
  }, [app, org, boardId, sprint, cursor, boardsFailed]);
  const readOn = () => {
    if (boardsFailed !== null) boards.reload();
    setRead((was) => ({ ...was, status: 'loading' }));
    setCursor((was) => ({ at: shown.next, attempt: was.attempt + 1 }));
  };
  const failedFirst = shown.status === 'error' && shown.ids.length === 0;
  const rows = useStore(
    useMemo(() => selectRowsOf(shown.ids), [shown.ids]),
    app.store,
  );
  useTitles(rows);
  const selectTexts = useMemo(() => textsOf(rows), [rows]);
  const textOf = useStore(selectTexts, app.store);
  const sorts = useMemo<readonly SortDef<TaskRow>[]>(
    () => [{ id: 'rank', label: t('board.page.sort.rank'), compare: () => 0 }],
    [t],
  );
  const partName =
    sprint === null
      ? t('backlog.part.backlog')
      : sprintRow === null
        ? t('backlog.sprint.unknown')
        : names.name(sprintRow);
  const boardParam = params.get('board');
  return (
    <FullListPage<TaskRow>
      title={t('backlog.page.title', { part: partName, board: boardName, topic: name })}
      back={{
        to: backlogPath(org, topic, boardParam === null || boardParam === '' ? null : boardParam),
        label: t('backlog.page.back'),
      }}
      searchLabel={t('backlog.page.search')}
      searchPlaceholder={t('backlog.page.search')}
      listId={sprint === null ? 'topic.backlog.tasks' : 'topic.backlog.sprint'}
      items={rows}
      getKey={keyOf}
      Row={Row}
      // the texts are selected for exactly these rows in the same render (`textsOf`)
      text={(row) => textOf.get(row.task_id)!}
      sorts={sorts}
      ready={shown.ids.length > 0 || shown.status === 'ready'}
      hasMore={shown.next !== null}
      loading={shown.status === 'loading'}
      failed={shown.status === 'error'}
      onLoadMore={readOn}
      testId="backlog.page"
      rowAttributes={(row) => ({ 'data-testid': 'backlog.page.item', 'data-task': row.task_id })}
      {...(shown.status === 'error' &&
        !failedFirst && {
          intro: (
            <p
              className="text-sm text-theme-danger-text"
              role="alert"
              data-testid="backlog.page.failed"
              data-code={shown.code}
            >
              {t('backlog.failed', { reason: error(shown.code).title })}
            </p>
          ),
        })}
      empty={
        failedFirst ? (
          <FailedRead
            textKey="backlog.failed"
            code={shown.code}
            retry={readOn}
            testId="backlog.page.failed"
            on="text"
            retryKey="backlog.retry"
            retryTestId="backlog.page.retry"
          />
        ) : (
          <p className="text-sm text-theme-text-muted" data-testid="backlog.page.empty" data-state={shown.status}>
            {shown.status === 'loading'
              ? t('backlog.loading')
              : t(sprint === null ? 'backlog.part.backlog.empty' : 'backlog.part.sprint.empty')}
          </p>
        )
      }
    />
  );
}

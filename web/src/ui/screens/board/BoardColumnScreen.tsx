// The full list of one column of a topic's status board (ADR-906 sections 3 and 10; calm pages C3 and C4; work package
// WM-20): route `/o/:org/topics/:topic/board/columns/:column`, below the board, whose columns show their first ten
// cards. Every card of the column the hub answers to this reader - of the board of `?board=`, of one lane with `?lane=`,
// under the quick filters of `?qf=` -, in the hub's order (the rank), read in pages of 50 by its cursor as it is
// scrolled, each with its key and title as the link to the task and its ticket parts, in the shared sub-page shell: the
// way back to the board and a search over key and title (titles are sealed: D-906-11, case 1). A card is moved on the
// board; this list shows the column as the hub orders it.
import { useEffect, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { sendErrorCode } from '../../../core/tasks/send';
import { CARDS_PAGE, loadColumnCards, scrumBoard } from '../../../core/work/board';
import { isSprintId } from '../../../core/work/sprints';
import { selectRowsOf } from '../../../core/work/children';
import { taskWords } from '../../../core/work/label';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { TaskKey } from '../../work/TaskName';
import { TicketParts } from '../../work/TicketParts';
import { FailedRead } from '../task/work/TaskOfPage';
import { useDirectory, useOrgView, useTitle, useTitles } from '../tasks/hooks';
import { useTopicView } from '../topics/context';
import {
  boardSearch,
  chosenBoard,
  FilterNotice,
  filterQuery,
  noticed,
  onlyOf,
  useBoardName,
  useBoardProfile,
  useColumnName,
  useQuickFilters,
  useTopicBoards,
} from './parts';
import '../../../core/i18n/lazy/board';
import '../../../core/i18n/lazy/tasks';

function Row({ item: row }: RowProps<TaskRow>) {
  const { t } = useI18n();
  const title = useTitle(row);
  const { state } = useOrgView(row.org_id);
  const directory = useDirectory(row.org_id, state !== null);
  const person = row.assignee_id == null ? null : personName(t, directory, row.assignee_id);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1" data-testid="board.page.row">
      <Link
        // a touch target of 44 px (the key and the title stay one inline run)
        className="flex min-h-11 min-w-0 grow basis-48 items-center text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-9"
        to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`}
        data-testid="board.page.link"
      >
        <span className="min-w-0">
          <TaskKey row={row} />
          {title.status === 'verified' ? title.text : t('tasks.title.loading')}
        </span>
      </Link>
      <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <TicketParts row={row} person={person} testId="board.page.ticket" />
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

/** The pages read so far, the cursor of the next page and the state of the newest read; a failed read keeps what was
 *  read before and the cursor it failed with. */
type Read = {
  readonly ids: readonly string[];
  readonly next: string | null;
  readonly total: number | null;
} & ({ readonly status: 'loading' | 'ready' } | { readonly status: 'error'; readonly code: string });

/** The full list: one list per organization, topic, column and address (board, lane and filters): another one starts
 *  from its first page, and the reads of the list before write nothing more. */
export function BoardColumnScreen() {
  const { org, topic } = useTopicView();
  const { column = '' } = useParams();
  const [params] = useSearchParams();
  return <ColumnList key={`${org} ${topic} ${column} ${params.toString()}`} column={column} />;
}

function ColumnList({ column }: { readonly column: string }) {
  const { org, topic, name } = useTopicView();
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [params] = useSearchParams();
  const boards = useTopicBoards(org, topic);
  const board = chosenBoard(boards.read, params.get('board'));
  const { profile, settled } = useBoardProfile(org, board?.id ?? null);
  const boardName = useBoardName(board, profile);
  const quick = useQuickFilters(org, profile, settled);
  const query = filterQuery(quick.state);
  // a lane only of a board with a swimlane, as the board reads it (the hub refuses `lane` for a board without one)
  const asked = params.get('lane');
  const lane = board !== null && board.swimlane !== 'none' && asked !== null && asked !== '' ? asked : null;
  // a sprint only of a stored Scrum board, as the board reads it (WM-21)
  const askedSprint = params.get('sprint');
  const sprint = board !== null && scrumBoard(board) && isSprintId(askedSprint) ? askedSprint : null;
  const columnOf = board?.columns.find((item) => item.id === column) ?? null;
  const nameOf = useColumnName(org, profile);
  const boardId = board?.id ?? null;
  // the pages read belong to one board and one query: another one starts again from its first page
  const readOf = `${boardId ?? ''} ${query === undefined ? '' : String(query)}`;
  const [own, setRead] = useState<Read & { readonly of: string }>({
    of: readOf,
    status: 'loading',
    ids: [],
    next: null,
    total: null,
  });
  const [cursor, setCursor] = useState<{ readonly at: string | null; readonly attempt: number }>({
    at: null,
    attempt: 0,
  });
  if (own.of !== readOf) {
    setRead({ of: readOf, status: 'loading', ids: [], next: null, total: null });
    setCursor({ at: null, attempt: 0 });
  }
  const boardsFailed = boards.read.status === 'error' ? boards.read.code : null;
  // a failed read of the boards is the list's failure: "Try again" reads them again
  const read: Read = boardsFailed === null ? own : { ...own, status: 'error', code: boardsFailed };
  useEffect(() => {
    // the board is read first, and the quick filters' query is checked first
    if (boardsFailed !== null || boardId === null || query === undefined) return;
    let live = true;
    loadColumnCards(app.tasks, org, boardId, column, {
      lane,
      query,
      sprint,
      cursor: cursor.at,
      limit: CARDS_PAGE,
    }).then(
      (page) =>
        live &&
        setRead(
          onlyOf(readOf, (was) => ({
            of: readOf,
            status: 'ready',
            ids: [...was.ids, ...page.ids],
            next: page.next,
            total: page.total,
          })),
        ),
      // the cursor stays the one that failed: "Try again" reads it again
      (failure: unknown) =>
        live &&
        setRead(onlyOf(readOf, (was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: cursor.at }))),
    );
    return () => {
      live = false;
    };
  }, [app, org, boardId, column, lane, sprint, query, cursor, boardsFailed, readOf]);
  const readOn = () => {
    if (boardsFailed !== null) boards.reload();
    setRead((was) => ({ ...was, status: 'loading' }));
    setCursor((was) => ({ at: read.next, attempt: was.attempt + 1 }));
  };
  const failedFirst = read.status === 'error' && read.ids.length === 0;
  const rows = useStore(
    useMemo(() => selectRowsOf(read.ids), [read.ids]),
    app.store,
  );
  useTitles(rows);
  const selectTexts = useMemo(() => textsOf(rows), [rows]);
  const textOf = useStore(selectTexts, app.store);
  const sorts = useMemo<readonly SortDef<TaskRow>[]>(
    () => [{ id: 'rank', label: t('board.page.sort.rank'), compare: () => 0 }],
    [t],
  );
  const columnName = columnOf === null ? t('board.page.column') : nameOf(columnOf);
  return (
    <FullListPage<TaskRow>
      title={t('board.page.title', { column: columnName, board: boardName, topic: name })}
      back={{
        to: `/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/board${boardSearch(params, { lane })}`,
        label: t('board.page.back'),
      }}
      searchLabel={t('board.page.search')}
      searchPlaceholder={t('board.page.search')}
      listId="topic.board.cards"
      items={rows}
      // the lane, the sprint and the quick filters of the board narrow the list outside the shell
      narrowedBy={`${lane ?? ''} ${sprint ?? ''} ${query ?? ''}`.trim()}
      getKey={keyOf}
      Row={Row}
      // the texts are selected for exactly these rows in the same render (`textsOf`)
      text={(row) => textOf.get(row.task_id)!}
      sorts={sorts}
      ready={read.ids.length > 0 || read.status === 'ready'}
      hasMore={read.next !== null}
      loading={read.status === 'loading'}
      failed={read.status === 'error'}
      onLoadMore={readOn}
      testId="board.page"
      rowAttributes={(row) => ({ 'data-testid': 'board.page.item', 'data-task': row.task_id })}
      {...((noticed(quick.state) || (read.status === 'error' && !failedFirst)) && {
        intro: (
          <>
            {/* a refused quick filter: the list is read without them, and says so (06-web.md section 12.1h) */}
            <FilterNotice state={quick.state} />
            {read.status === 'error' && !failedFirst && (
              <p
                className="text-sm text-theme-danger-text"
                role="alert"
                data-testid="board.page.failed"
                data-code={read.code}
              >
                {t('board.failed', { reason: error(read.code).title })}
              </p>
            )}
          </>
        ),
      })}
      empty={
        failedFirst ? (
          <FailedRead
            textKey="board.failed"
            code={read.code}
            retry={readOn}
            testId="board.page.failed"
            on="text"
            retryKey="board.retry"
            retryTestId="board.page.retry"
          />
        ) : (
          <p className="text-sm text-theme-text-muted" data-testid="board.page.empty" data-state={read.status}>
            {read.status === 'loading' ? t('board.loading') : t('board.column.empty')}
          </p>
        )
      }
    />
  );
}

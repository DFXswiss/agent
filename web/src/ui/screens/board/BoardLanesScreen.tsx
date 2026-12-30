// The list of the lanes of a topic's status board (ADR-906 sections 3 and 10; calm pages C3 and C4; work package WM-20):
// route `/o/:org/topics/:topic/board/lanes`, below the board, which shows the first ten lanes of its swimlane. Every lane
// the hub answers for the board of `?board=` under the quick filters of `?qf=` - the person, the epic or the urgency,
// and the lane of the cards without one -, in the hub's order, read in pages of 50 by its cursor as it is
// scrolled, each with the hub's count of its cards and the link that shows that lane as the board (`?lane=`).
import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { sendErrorCode } from '../../../core/tasks/send';
import { type Lane, LANES_PAGE, loadLanes, scrumBoard, type Swimlane } from '../../../core/work/board';
import { isSprintId } from '../../../core/work/sprints';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { FailedRead } from '../task/work/TaskOfPage';
import { useTopicView } from '../topics/context';
import {
  boardSearch,
  chosenBoard,
  FilterNotice,
  filterQuery,
  LaneName,
  laneCount,
  noticed,
  onlyOf,
  useBoardName,
  useBoardProfile,
  useQuickFilters,
  useTopicBoards,
} from './parts';
import '../../../core/i18n/lazy/board';

/** A row of the list: the lane, and what its link needs. */
interface Item {
  readonly lane: Lane;
  readonly swimlane: Swimlane;
  readonly to: string;
}

function Row({ item }: RowProps<Item>) {
  const { org } = useTopicView();
  const { t, locale } = useI18n();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1" data-testid="board.lanes.row">
      <Link
        className="flex min-h-11 min-w-0 grow basis-48 items-center text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-9"
        to={item.to}
        data-testid="board.lanes.link"
      >
        <LaneName org={org} swimlane={item.swimlane} lane={item.lane.key} />
      </Link>
      <span className="text-sm tabular-nums text-theme-text-muted" data-testid="board.lanes.count">
        {laneCount(t, locale, item.lane.count)}
      </span>
    </div>
  );
}

const keyOf = (item: Item): string => item.lane.key;

type Read = {
  readonly lanes: readonly Lane[];
  readonly next: string | null;
} & ({ readonly status: 'loading' | 'ready' } | { readonly status: 'error'; readonly code: string });

/** The list: one per organization, topic and address (board and filters). */
export function BoardLanesScreen() {
  const { org, topic } = useTopicView();
  const [params] = useSearchParams();
  return <LanesList key={`${org} ${topic} ${params.toString()}`} />;
}

function LanesList() {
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
  const boardId = board?.id ?? null;
  // a sprint only of a stored Scrum board, as the board reads it (WM-21)
  const askedSprint = params.get('sprint');
  const sprint = board !== null && scrumBoard(board) && isSprintId(askedSprint) ? askedSprint : null;
  // the pages read belong to one board and one query: another one starts again from its first page
  const readOf = `${boardId ?? ''} ${query === undefined ? '' : String(query)}`;
  const [own, setRead] = useState<Read & { readonly of: string }>({
    of: readOf,
    status: 'loading',
    lanes: [],
    next: null,
  });
  const [cursor, setCursor] = useState<{ readonly at: string | null; readonly attempt: number }>({
    at: null,
    attempt: 0,
  });
  if (own.of !== readOf) {
    setRead({ of: readOf, status: 'loading', lanes: [], next: null });
    setCursor({ at: null, attempt: 0 });
  }
  const boardsFailed = boards.read.status === 'error' ? boards.read.code : null;
  // a failed read of the boards is the list's failure: "Try again" reads them again
  const read: Read = boardsFailed === null ? own : { ...own, status: 'error', code: boardsFailed };
  useEffect(() => {
    if (boardsFailed !== null || boardId === null || query === undefined) return;
    let live = true;
    loadLanes(app.tasks, org, boardId, { query, sprint, cursor: cursor.at, limit: LANES_PAGE }).then(
      (page) =>
        live &&
        setRead(
          onlyOf(readOf, (was) => ({
            of: readOf,
            status: 'ready',
            lanes: [...was.lanes, ...page.lanes],
            next: page.next,
          })),
        ),
      (failure: unknown) =>
        live &&
        setRead(onlyOf(readOf, (was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: cursor.at }))),
    );
    return () => {
      live = false;
    };
  }, [app, org, boardId, sprint, query, cursor, boardsFailed, readOf]);
  const readOn = () => {
    if (boardsFailed !== null) boards.reload();
    setRead((was) => ({ ...was, status: 'loading' }));
    setCursor((was) => ({ at: read.next, attempt: was.attempt + 1 }));
  };
  const failedFirst = read.status === 'error' && read.lanes.length === 0;
  const boardPath = `/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/board`;
  const items = useMemo(
    () =>
      board === null
        ? []
        : read.lanes.map((lane) => ({
            lane,
            swimlane: board.swimlane,
            to: `${boardPath}${boardSearch(params, { lane: lane.key })}`,
          })),
    [board, read.lanes, boardPath, params],
  );
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [{ id: 'hub', label: t('board.lanes.sort.hub'), compare: () => 0 }],
    [t],
  );
  return (
    <FullListPage<Item>
      title={t('board.lanes.title', { board: boardName, topic: name })}
      back={{ to: `${boardPath}${boardSearch(params)}`, label: t('board.page.back') }}
      listId="topic.board.lanes"
      items={items}
      // the sprint and the quick filters of the board narrow the list outside the shell; the hub counts each lane
      narrowedBy={`${sprint ?? ''} ${query ?? ''}`.trim()}
      getKey={keyOf}
      Row={Row}
      sorts={sorts}
      ready={read.lanes.length > 0 || read.status === 'ready'}
      hasMore={read.next !== null}
      loading={read.status === 'loading'}
      failed={read.status === 'error'}
      onLoadMore={readOn}
      testId="board.lanes.page"
      rowAttributes={(item) => ({ 'data-testid': 'board.lanes.item', 'data-lane': item.lane.key })}
      {...((noticed(quick.state) || (read.status === 'error' && !failedFirst)) && {
        intro: (
          <>
            {/* a refused quick filter: the list is read without them, and says so (06-web.md section 12.1h) */}
            <FilterNotice state={quick.state} />
            {read.status === 'error' && !failedFirst && (
              <p
                className="text-sm text-theme-danger-text"
                role="alert"
                data-testid="board.lanes.failed"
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
            testId="board.lanes.failed"
            on="text"
            retryKey="board.retry"
            retryTestId="board.lanes.retry"
          />
        ) : (
          <p className="text-sm text-theme-text-muted" data-testid="board.lanes.empty" data-state={read.status}>
            {read.status === 'loading' ? t('board.loading') : t('board.lanes.empty')}
          </p>
        )
      }
    />
  );
}

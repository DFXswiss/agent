// The status board of a topic (ADR-906 sections 3 and 10; work package WM-20): the view `board` of the topic shell,
// route `/o/:org/topics/:topic/board`. The hub computes the board (`core/work/board.ts`): its columns with the first ten
// cards of each by rank, each column's count for this reader, its WIP mark, the summary and the lanes of its swimlane.
// The page counts nothing of its own and shows them as a calm page (ADR-796):
//
// - **The board** - the topic's boards as the hub orders them; with several a choice (`?board=`). The names are the
//   board's sealed profile, else the client's neutral names (invariant 16).
// - **Quick filters** - the board's pinned filters as switches, the others behind "More filters" (`?qf=`): the ones
//   switched on are one query whose hub part every read of the board carries; a filter the hub cannot evaluate alone is
//   not applied, and the page says so (`parts.tsx`).
// - **Summary** - the hub's figures of the board: its tasks, by category, and its estimate in the board's unit.
// - **Sprint** (a stored Scrum board, WM-21) - the board shows its active sprint, or the one of the choice (`?sprint=`,
//   the board's open sprints by name), with the sprint's health, its one place (`summary.sprint`: its days and the
//   hub's figures by category); a Scrum board without an active sprint says so. "Backlog" leads to the topic's
//   backlog, where sprints are planned (`backlog/BacklogScreen.tsx`).
// - **Columns** - each with its name, the hub's count and its WIP limit, and the mark "over its limit" from the hub's
//   count of all its tasks (the same for every reader; that count is never shown, so no reader learns of tasks they
//   cannot read). The first ten cards; "Show all" leads to the column's full list (`BoardColumnScreen.tsx`). On a phone
//   one column at a time (the column switch), from `md` the columns side by side, without scrolling sideways.
// - **Swimlanes** - a board with a swimlane shows its columns' heads and its lanes, each closed (C6) and opened on
//   request with its own columns; "Show all" leads to the list of the lanes (`BoardLanesScreen.tsx`), and `?lane=` shows
//   one lane as the board.
// - **Moving a card** (a writer of the task's workgroup): the shared drag and drop of WM-06 (`ui/work/DragDrop.tsx`) -
//   the handle or "Move to …" moves a card to another column (its status and its place at the column's top, one request
//   the hub judges), the arrows move it up or down in its column (its rank). The card holds its drop place with the
//   pending mark until the hub answered, then every shown part of the board is read again; a refusal stands beside the
//   card at its old place in words.
//
// The view belongs to work management, as the shell (`WORK_ROUTE`); with the switch off the address is no page.
import { type CSSProperties, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import {
  type Board,
  type BoardProfile,
  type BoardView,
  type ColumnView,
  dropOnColumn,
  isRankTarget,
  loadBoardView,
  rankOf,
  rankTarget,
  scrumBoard,
} from '../../../core/work/board';
import { rankTask, selectRowsOf } from '../../../core/work/children';
import { isPending } from '../../../core/work/dnd';
import { isSprintId } from '../../../core/work/sprints';
import { taskWords } from '../../../core/work/label';
import { formatDuration } from '../../../core/work/worklogs';
import { HubError } from '../../../core/net/signedFetch';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { ToggleGroup } from '../../responsive/ToggleGroup';
import { useAppEnv } from '../../shell/context';
import {
  Announcer,
  type DragDrop,
  DragHandle,
  DROP_OVER,
  dropZone,
  MoveMenu,
  PendingMark,
  Refusal,
  useDragDrop,
} from '../../work/DragDrop';
import { TaskKey } from '../../work/TaskName';
import { TicketParts } from '../../work/TicketParts';
import { backlogPath, SprintChoice, SprintHealthPanel, useOpenSprints, useSprintNames } from '../backlog/parts';
import { useDirectory, useOrgView, useTitle, useTitles } from '../tasks/hooks';
import { useTopicView } from '../topics/context';
import {
  BoardChoice,
  boardSearch,
  chosenBoard,
  FilterNotice,
  filterQuery,
  LaneName,
  laneCount,
  useBoardName,
  useBoardProfile,
  useColumnName,
  useQuickFilters,
  useTopicBoards,
} from './parts';
import '../../../core/i18n/lazy/backlog';
import '../../../core/i18n/lazy/board';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/work';

/** The parts of the board that are shown (the board, and each open lane): each read again after a write, so a move
 *  resolves once every part shows the hub's state. */
type Reloads = Map<string, () => Promise<void>>;
type ReloadsRef = { readonly current: Reloads };

/** What a part of the board is: being read (with the answer before, kept while a read runs), read, or failed. */
type ViewRead =
  | { readonly status: 'loading'; readonly view: BoardView | null }
  | { readonly status: 'ready'; readonly view: BoardView }
  | { readonly status: 'error'; readonly code: string; readonly view: BoardView | null };

/** One part of the board (`lane` null: the board), read at every visit and again after each write; nothing is read
 *  while the quick filters' query is checked (`query` undefined). */
function useBoardRead(
  org: string,
  board: string,
  lane: string | null,
  sprint: string | null,
  query: string | null | undefined,
  reloads: ReloadsRef,
  key: string,
): { readonly read: ViewRead; readonly reload: () => Promise<void> } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<ViewRead>({ status: 'loading', view: null });
  // the ticket of the newest read: an older read answered after a newer one writes nothing
  const newest = useRef(0);
  const reload = useCallback(async () => {
    if (query === undefined) return;
    newest.current += 1;
    const ticket = newest.current;
    setRead((was) => ({ status: 'loading', view: was.view }));
    try {
      const view = await loadBoardView(app.tasks, org, board, { lane, query, sprint });
      if (ticket === newest.current) setRead({ status: 'ready', view });
    } catch (failure) {
      if (ticket === newest.current) {
        setRead((was) => ({ status: 'error', code: sendErrorCode(failure), view: was.view }));
      }
    }
  }, [app, org, board, lane, sprint, query]);
  useEffect(() => {
    const registry = reloads.current;
    const tickets = newest;
    registry.set(key, reload);
    void reload();
    return () => {
      // the reads of this request write nothing more
      tickets.current += 1;
      registry.delete(key);
    };
  }, [reload, key, reloads]);
  return { read, reload };
}

/** The board of the open topic: one page per organization and topic (a second guard beside the topic shell's). */
export function BoardScreen() {
  const { org, topic } = useTopicView();
  return <TopicBoard key={`${org} ${topic}`} />;
}

function TopicBoard() {
  const { org, topic, name } = useTopicView();
  const { t } = useI18n();
  const [params] = useSearchParams();
  const boards = useTopicBoards(org, topic);
  const board = chosenBoard(boards.read, params.get('board'));
  const { profile, settled } = useBoardProfile(org, board?.id ?? null);
  const boardName = useBoardName(board, profile);
  return (
    <Page
      head={
        <PageHead
          title={
            board === null
              ? t('board.title-loading', { topic: name })
              : t('board.title', { board: boardName, topic: name })
          }
          testId="board.head"
        />
      }
      testId="board"
      data={{ 'data-board': board?.id ?? '' }}
    >
      {board === null ? (
        <ReadState
          read={{
            answer: null,
            error: boards.read.status === 'error' ? boards.read.code : null,
            reload: boards.reload,
          }}
          failed="board.failed"
          loading="board.loading"
          testId="board.boards"
        />
      ) : (
        // a board of its own reads anew: its columns, lanes and moves are its own
        <BoardBody key={board.id} board={board} profile={profile} settled={settled} boards={boards.read} />
      )}
    </Page>
  );
}

function BoardBody({
  board,
  profile,
  settled,
  boards,
}: {
  readonly board: Board;
  readonly profile: BoardProfile | null;
  readonly settled: boolean;
  readonly boards: ReturnType<typeof useTopicBoards>['read'];
}) {
  const { org, topic } = useTopicView();
  const [params, setParams] = useSearchParams();
  const { t } = useI18n();
  const quick = useQuickFilters(org, profile, settled);
  const query = filterQuery(quick.state);
  const noticeId = useId();
  const asked = params.get('lane');
  const lane = board.swimlane !== 'none' && asked !== null && asked !== '' ? asked : null;
  // a sprint only of a stored Scrum board (the hub refuses `sprint` for another one, WM-21)
  const scrum = scrumBoard(board);
  const askedSprint = params.get('sprint');
  const sprint = scrum && isSprintId(askedSprint) ? askedSprint : null;
  const open = useOpenSprints(org, scrum ? board.id : null);
  const names = useSprintNames(org);
  const reloads = useRef<Reloads>(new Map());
  const main = useBoardRead(org, board.id, lane, sprint, query, reloads, '');
  const view = main.read.view;
  const read = {
    answer: view,
    error: main.read.status === 'error' ? main.read.code : null,
    reload: () => void main.reload(),
  };
  const showLane = (key: string | null) => {
    const next = new URLSearchParams(params);
    if (key === null) next.delete('lane');
    else next.set('lane', key);
    setParams(next);
  };
  const showSprint = (id: string | null) => {
    const next = new URLSearchParams(params);
    if (id === null) next.delete('sprint');
    else next.set('sprint', id);
    setParams(next);
  };
  const shownSprint =
    view?.sprint == null ? null : (open.sprints?.find((item) => item.id === view.sprint) ?? null);
  return (
    <div
      className="flex min-w-0 flex-col gap-4"
      data-testid="board.body"
      data-read={String(main.read.status === 'ready')}
    >
      <div className="flex min-w-0 flex-wrap items-start gap-4">
        {boards.status === 'ready' && boards.boards.boards.length > 1 && (
          <BoardChoice org={org} board={board} boards={boards.boards.boards} />
        )}
        {scrum && open.sprints !== null && (
          <SprintChoice sprints={open.sprints} chosen={sprint} name={names.name} onChange={showSprint} />
        )}
        <QuickFilters quick={quick} noticeId={noticeId} />
        <Link
          className="inline-flex min-h-11 items-center self-end px-1 text-sm text-theme-accent-text underline md:min-h-9"
          to={backlogPath(org, topic, boards.status === 'ready' && boards.boards.boards.length > 1 ? board.id : null)}
          data-testid="board.backlog"
        >
          {t('backlog.link')}
        </Link>
      </div>
      <FilterNotice state={quick.state} id={noticeId} />
      {view === null ? (
        <ReadState read={read} failed="board.failed" loading="board.loading" testId="board.read" />
      ) : (
        <>
          <StaleFailure read={read} failed="board.failed" loading="board.loading" testId="board.stale" />
          <Summary view={view} />
          {board.mode === 'scrum' &&
            (view.health !== null ? (
              // the sprint's health, its one place (ADR-906 section 4): named by its profile once the sprint is known
              <SprintHealthPanel
                health={view.health}
                name={
                  shownSprint === null
                    ? t('backlog.sprint.shown')
                    : names.name(shownSprint)
                }
                goal={names.goal({ id: view.health.sprint })}
              />
            ) : (
              <p className="text-sm text-theme-text-muted" data-testid="board.sprint">
                {t(view.sprint === null ? 'board.sprint.none' : 'board.sprint.active')}
              </p>
            ))}
          {scrum && open.error !== null && (
            <p className="text-sm text-theme-text-muted" data-testid="board.sprints.failed" data-code={open.error}>
              {t('backlog.sprints.failed')}
            </p>
          )}
          {lane !== null && (
            <p className="flex min-w-0 flex-wrap items-center gap-2 text-sm text-theme-text" data-testid="board.lane">
              <span>
                {t('board.lane.shown')} <LaneName org={org} swimlane={board.swimlane} lane={lane} />
              </span>
              <button
                type="button"
                className="inline-flex min-h-11 items-center rounded px-2 text-theme-accent-text underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9"
                onClick={() => showLane(null)}
                data-testid="board.lane.all"
              >
                {t('board.lane.every')}
              </button>
            </p>
          )}
          {view.lanes === null || lane !== null ? (
            <ColumnGrid
              board={board}
              view={view}
              profile={profile}
              lane={lane}
              reloads={reloads}
              testId="board.columns"
            />
          ) : (
            <Lanes board={board} view={view} profile={profile} sprint={sprint} query={query} reloads={reloads} />
          )}
        </>
      )}
    </div>
  );
}

/** The board's quick filters (module comment): the pinned ones as switches, the others behind "More filters". A switch
 *  that is on stays pressed while its query is not applied - it is the choice of the address, and pressing it again
 *  switches it off -, drawn with a dashed line and described by the notice that says why. */
function QuickFilters({
  quick,
  noticeId,
}: {
  readonly quick: ReturnType<typeof useQuickFilters>;
  readonly noticeId: string;
}) {
  const { t } = useI18n();
  if (quick.filters.length === 0) return null;
  const pinned = quick.filters.filter((filter) => filter.pinned);
  const others = quick.filters.filter((filter) => !filter.pinned);
  const refused = quick.state.kind === 'refused';
  const button = (filter: (typeof quick.filters)[number]) => {
    const on = quick.on.includes(filter.id);
    return (
      <button
        key={filter.id}
        type="button"
        className={`inline-flex min-h-11 items-center rounded border border-theme-border px-3 text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-pressed:border-theme-accent-border-strong aria-pressed:bg-theme-accent-surface aria-pressed:font-semibold md:min-h-9 ${on && refused ? 'border-dashed aria-pressed:bg-theme-surface' : ''}`}
        aria-pressed={on}
        aria-describedby={on && refused ? noticeId : undefined}
        onClick={() => quick.toggle(filter.id)}
        data-testid="board.filter"
        data-filter={filter.id}
        data-applied={on ? String(!refused) : undefined}
      >
        <span className="[overflow-wrap:anywhere]">{filter.name}</span>
      </button>
    );
  };
  const switchedOthers = others.filter((filter) => quick.on.includes(filter.id)).length;
  return (
    <div
      className="flex min-w-0 flex-wrap items-center gap-2"
      role="group"
      aria-label={t('board.filters.label')}
      data-testid="board.filters"
    >
      {pinned.map(button)}
      {others.length > 0 && (
        <details className="min-w-0" data-testid="board.filters.more" open={switchedOthers > 0 || undefined}>
          <summary className="inline-flex min-h-11 cursor-pointer items-center rounded px-2 text-sm text-theme-accent-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9">
            {t('board.filters.more', { count: others.length })}
          </summary>
          <div className="flex min-w-0 flex-wrap items-center gap-2 pt-2">{others.map(button)}</div>
        </details>
      )}
    </div>
  );
}

/** The hub's figures of the board (module comment). */
function Summary({ view }: { readonly view: BoardView }) {
  const { t, locale } = useI18n();
  const { summary } = view;
  const unit = view.board.estimateUnit;
  const items: [string, string, string][] = [
    ['total', 'board.summary.total', formatNumber(summary.total, locale)],
    ['todo', 'tickets.status.todo', formatNumber(summary.byCategory.todo, locale)],
    ['inProgress', 'tickets.status.inProgress', formatNumber(summary.byCategory.inProgress, locale)],
    ['completed', 'tickets.status.completed', formatNumber(summary.byCategory.completed, locale)],
  ];
  // the estimate of a board that counts tasks is its number of tasks, shown once above
  if (unit === 'points') items.push(['estimate', 'board.summary.points', formatNumber(summary.estimate, locale)]);
  if (unit === 'time') items.push(['estimate', 'board.summary.time', formatDuration(summary.estimate)]);
  return (
    <dl className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-5" data-testid="board.summary">
      {items.map(([id, key, value]) => (
        <div
          key={id}
          className="flex min-w-0 flex-col rounded border border-theme-border bg-theme-surface px-4 py-2"
          data-testid={`board.summary.${id}`}
        >
          <dt className="text-xs text-theme-text-muted">{t(key)}</dt>
          <dd className="text-xl font-semibold tabular-nums text-theme-text">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The grid style of the columns from `md`: side by side, each as wide as the others, never scrolled sideways. */
const columnsStyle = (count: number) => ({ gridTemplateColumns: `repeat(${count}, minmax(0, 1fr))` });

/** The head of a column: its name, the hub's count, its WIP limit and the mark "over its limit". */
function ColumnHead({
  column,
  name,
  headingId,
}: {
  readonly column: ColumnView;
  readonly name: string;
  readonly headingId?: string;
}) {
  const { t, locale } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-0.5 px-1" data-testid="board.column.head" data-column={column.id}>
      <h2
        id={headingId}
        className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-sm font-semibold text-theme-text"
      >
        <span className="[overflow-wrap:anywhere]">{name}</span>
        <span className="font-normal tabular-nums text-theme-text-muted" data-testid="board.column.count">
          {formatNumber(column.count, locale)}
        </span>
      </h2>
      {column.wipMax !== null && (
        <span
          className={`text-xs ${column.overLimit ? 'font-medium text-theme-danger-text' : 'text-theme-text-muted'}`}
          data-testid="board.column.wip"
          data-over={column.overLimit}
        >
          {t(column.overLimit ? 'board.column.over' : 'board.column.limit', {
            max: formatNumber(column.wipMax, locale),
          })}
        </span>
      )}
    </div>
  );
}

/** The columns of a board with a swimlane: their heads, then the lanes, each closed until it is opened (C6). */
function Lanes({
  board,
  view,
  profile,
  sprint,
  query,
  reloads,
}: {
  readonly board: Board;
  readonly view: BoardView;
  readonly profile: BoardProfile | null;
  readonly sprint: string | null;
  readonly query: string | null | undefined;
  readonly reloads: ReloadsRef;
}) {
  const { org, topic } = useTopicView();
  const { t, locale } = useI18n();
  const [params] = useSearchParams();
  const nameOf = useColumnName(org, profile);
  const lanes = view.lanes ?? [];
  return (
    <section className="flex min-w-0 flex-col gap-3" aria-label={t('board.lanes.label')} data-testid="board.lanes">
      <div className="hidden min-w-0 gap-2 md:grid" style={columnsStyle(view.columns.length)}>
        {view.columns.map((column) => (
          <ColumnHead key={column.id} column={column} name={nameOf(column)} />
        ))}
      </div>
      <ul className="flex min-w-0 flex-col gap-1 md:hidden" data-testid="board.lanes.heads">
        {view.columns.map((column) => (
          <li key={column.id}>
            <ColumnHead column={column} name={nameOf(column)} />
          </li>
        ))}
      </ul>
      {lanes.length === 0 ? (
        <p className="text-sm text-theme-text-muted" data-testid="board.empty">
          {t('board.empty')}
        </p>
      ) : (
        <ol className="flex min-w-0 flex-col divide-y divide-theme-border" data-testid="board.lanes.list">
          {lanes.map((lane) => (
            <li
              key={lane.key}
              className="flex min-w-0 flex-col py-1"
              data-testid="board.lane.item"
              data-lane={lane.key}
            >
              <LaneSection
                board={board}
                lane={lane.key}
                count={lane.count}
                profile={profile}
                sprint={sprint}
                query={query}
                reloads={reloads}
              />
            </li>
          ))}
        </ol>
      )}
      {view.lanesTotal !== null && view.lanesTotal > lanes.length && (
        <Link
          className="inline-flex min-h-11 items-center self-start text-theme-accent-text underline"
          to={`/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/board/lanes${boardSearch(params)}`}
          data-testid="board.lanes.all"
        >
          {t('board.lanes.all', { count: formatNumber(view.lanesTotal, locale) })}
        </Link>
      )}
    </section>
  );
}

/** One lane: its name and the hub's count, opened on request with its own columns. */
function LaneSection({
  board,
  lane,
  count,
  profile,
  sprint,
  query,
  reloads,
}: {
  readonly board: Board;
  readonly lane: string;
  readonly count: number;
  readonly profile: BoardProfile | null;
  readonly sprint: string | null;
  readonly query: string | null | undefined;
  readonly reloads: ReloadsRef;
}) {
  const { org } = useTopicView();
  const { t, locale } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className="inline-flex min-h-11 min-w-0 items-center gap-2 self-start rounded px-2 text-left text-sm font-medium text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9"
        aria-expanded={open}
        onClick={() => setOpen((was) => !was)}
        data-testid="board.lane.toggle"
      >
        <span className="[overflow-wrap:anywhere]">
          <LaneName org={org} swimlane={board.swimlane} lane={lane} />
        </span>
        <span className="font-normal tabular-nums text-theme-text-muted">{laneCount(t, locale, count)}</span>
      </button>
      {open && (
        <LaneBoard board={board} lane={lane} profile={profile} sprint={sprint} query={query} reloads={reloads} />
      )}
    </>
  );
}

function LaneBoard({
  board,
  lane,
  profile,
  sprint,
  query,
  reloads,
}: {
  readonly board: Board;
  readonly lane: string;
  readonly profile: BoardProfile | null;
  readonly sprint: string | null;
  readonly query: string | null | undefined;
  readonly reloads: ReloadsRef;
}) {
  const { org } = useTopicView();
  const { read, reload } = useBoardRead(org, board.id, lane, sprint, query, reloads, `lane ${lane}`);
  const view = read.view;
  const state = { answer: view, error: read.status === 'error' ? read.code : null, reload: () => void reload() };
  if (view === null) {
    return <ReadState read={state} failed="board.lane.failed" loading="board.lane.loading" testId="board.lane.read" />;
  }
  return (
    <div className="flex min-w-0 flex-col gap-2 pb-2 pl-2 md:pl-4">
      <StaleFailure read={state} failed="board.lane.failed" loading="board.lane.loading" testId="board.lane.stale" />
      <ColumnGrid
        board={board}
        view={view}
        profile={profile}
        lane={lane}
        reloads={reloads}
        testId="board.lane.columns"
      />
    </div>
  );
}

/** The columns of one part of the board with their cards and the shared drag and drop (module comment). */
function ColumnGrid({
  board,
  view,
  profile,
  lane,
  reloads,
  testId,
}: {
  readonly board: Board;
  readonly view: BoardView;
  readonly profile: BoardProfile | null;
  readonly lane: string | null;
  readonly reloads: ReloadsRef;
  readonly testId: string;
}) {
  const { org } = useTopicView();
  const { app } = useAppEnv();
  const { t } = useI18n();
  const grid = useRef<HTMLDivElement>(null);
  const nameOf = useColumnName(org, profile);
  const columns = view.columns;
  const targets = useMemo(() => columns.map((column) => column.id), [columns]);
  const words = (task: string): string => {
    const state = app.store.getState();
    const row = state.tasks.tasks[task];
    return row === undefined ? t('tasks.title.loading') : taskWords(state, row, t('tasks.title.loading'));
  };
  const targetName = (target: string): string => {
    if (isRankTarget(target)) {
      const place = rankOf(target);
      return 'before' in place
        ? t('board.rank.before', { task: words(place.before) })
        : t('board.rank.after', { task: words(place.after) });
    }
    const column = columns.find((item) => item.id === target);
    return column === undefined ? target : nameOf(column);
  };
  const drag = useDragDrop({
    targets,
    itemName: words,
    targetName,
    place: `board ${org} ${board.id} ${lane ?? ''}`,
    onMove: async (task, to) => {
      try {
        if (isRankTarget(to)) {
          await rankTask(app.tasks, task, rankOf(to));
        } else {
          const row = app.store.getState().tasks.tasks[task];
          const column = columns.find((item) => item.id === to);
          if (row === undefined || column === undefined) throw new HubError('not_found', 404);
          await dropOnColumn(app.tasks, row, column.statuses, column.ids[0] ?? null);
        }
      } finally {
        // every shown part read again: the hub computes the columns, counts and marks anew (module comment)
        await Promise.all([...reloads.current.values()].map((reload) => reload()));
      }
    },
    focusFallback: () => grid.current,
  });
  // the column a card on its way to another column is shown in (its drop place), with the pending mark
  const moving =
    drag.state.phase === 'pending' && !isRankTarget(drag.state.to)
      ? { item: drag.state.item, to: drag.state.to }
      : null;
  const shownIds = (column: ColumnView): readonly string[] => {
    if (moving === null) return column.ids;
    if (moving.to === column.id) return column.ids.includes(moving.item) ? column.ids : [moving.item, ...column.ids];
    return column.ids.filter((id) => id !== moving.item);
  };
  const [phoneColumn, setPhoneColumn] = useState<string>(targets[0] ?? '');
  // the card a move names, while it waits or stands refused, and whether this part of the board still shows it (the
  // read after a refusal may no longer hold it: someone else moved it, or the quick filters changed)
  const step = drag.state;
  const standing = step.phase === 'pending' || step.phase === 'refused' ? step.item : null;
  const onBoard = standing !== null && columns.some((item) => item.ids.includes(standing));
  // a phone shows the column of a card on its way (its drop place) and, after a refusal, its old one, so the card, its
  // pending mark or its refusal is in sight and its handle keeps the focus; it follows once per step of the move, and
  // the switch is the person's again afterwards (also while a refusal stands)
  const following =
    step.phase === 'pending' && !isRankTarget(step.to)
      ? step.to
      : (step.phase === 'pending' || step.phase === 'refused') && onBoard
        ? step.from
        : null;
  const followKey = following === null ? null : `${step.phase} ${standing ?? ''} ${following}`;
  const [followed, setFollowed] = useState<string | null>(null);
  // kept as the choice in the same render (React's state adjusted while rendering, no effect)
  if (followKey !== followed) {
    setFollowed(followKey);
    if (following !== null) setPhoneColumn(following);
  }
  const chosen = following !== null && followKey !== followed ? following : phoneColumn;
  const shownOnPhone = targets.includes(chosen) ? chosen : (targets[0] ?? '');
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const person = useCallback((id: string) => personName(t, directory, id), [t, directory]);
  if (columns.length === 0) {
    return (
      <p className="text-sm text-theme-text-muted" data-testid="board.no-columns">
        {t('board.no-columns')}
      </p>
    );
  }
  return (
    <div
      ref={grid}
      tabIndex={-1}
      className="flex min-w-0 flex-col gap-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus"
      data-testid={testId}
    >
      {columns.length > 1 && (
        <div className="md:hidden">
          <ToggleGroup
            value={shownOnPhone}
            values={targets}
            label={t('board.column.choice')}
            text={(id) => targetName(id)}
            onChange={setPhoneColumn}
            testId={`${testId}.choice`}
            fill
          />
        </div>
      )}
      {/* a refusal of a card this part no longer shows stands above the columns, with its "Dismiss" */}
      {step.phase === 'refused' && !onBoard && <Refusal drag={drag} testId={`${testId}.refused`} />}
      <div
        className="grid min-w-0 grid-cols-1 gap-2 md:[grid-template-columns:var(--board-columns)]"
        style={{ '--board-columns': columnsStyle(columns.length).gridTemplateColumns } as CSSProperties}
      >
        {columns.map((column) => (
          <Column
            key={column.id}
            column={column}
            ids={shownIds(column)}
            name={nameOf(column)}
            drag={drag}
            lane={lane}
            person={person}
            phoneHidden={column.id !== shownOnPhone}
          />
        ))}
      </div>
      <Announcer drag={drag} testId={`${testId}.live`} />
    </div>
  );
}

/** One column: its head, its cards and "Show all"; a drop target of the board's drag and drop. */
function Column({
  column,
  ids,
  name,
  drag,
  lane,
  person,
  phoneHidden,
}: {
  readonly column: ColumnView;
  readonly ids: readonly string[];
  readonly name: string;
  readonly drag: DragDrop;
  readonly lane: string | null;
  readonly person: (id: string) => string;
  readonly phoneHidden: boolean;
}) {
  const { org, topic } = useTopicView();
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const [params] = useSearchParams();
  const headingId = useId();
  const rows = useStore(
    useMemo(() => selectRowsOf(ids), [ids]),
    app.store,
  );
  useTitles(rows);
  const lifted = drag.state.phase === 'lifted';
  return (
    <section
      className={`min-w-0 flex-col gap-2 rounded border border-theme-border bg-theme-surface-sunken p-2 ${phoneHidden ? 'hidden md:flex' : 'flex'} ${DROP_OVER}`}
      aria-labelledby={headingId}
      data-testid="board.column"
      data-column={column.id}
      {...dropZone(drag, column.id)}
    >
      <ColumnHead column={column} name={name} headingId={headingId} />
      {rows.length === 0 ? (
        <p
          className="rounded border border-dashed border-theme-border px-2 py-4 text-sm text-theme-text-muted"
          data-testid="board.column.empty"
        >
          {lifted ? t('work.dnd.target', { target: name }) : t('board.column.empty')}
        </p>
      ) : (
        <ol className="flex min-w-0 flex-col gap-1.5" data-testid="board.cards">
          {rows.map((row, at) => (
            <Card
              key={row.task_id}
              row={row}
              column={column.id}
              drag={drag}
              above={at > 0 ? rows[at - 1]!.task_id : null}
              below={at < rows.length - 1 ? rows[at + 1]!.task_id : null}
              moreBelow={at === rows.length - 1 && column.count > column.ids.length}
              person={row.assignee_id == null ? null : person(row.assignee_id)}
            />
          ))}
        </ol>
      )}
      {column.count > column.ids.length && (
        <Link
          className="inline-flex min-h-11 items-center self-start px-1 text-sm text-theme-accent-text underline md:min-h-9"
          to={`/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/board/columns/${encodeURIComponent(column.id)}${boardSearch(params, { lane })}`}
          data-testid="board.column.all"
        >
          {t('board.column.all', { count: formatNumber(column.count, locale) })}
        </Link>
      )}
    </section>
  );
}

/** The face of a card's "Move to …" menu: three dots (its accessible name is the shared menu's), as wide as a touch
 *  target below `md`. */
const MOVE_FACE = (
  <span className="flex w-7 justify-center md:w-4">
    <svg
      viewBox="0 0 16 16"
      className="h-4 w-4 fill-current text-theme-text-muted"
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="3" cy="8" r="1.5" />
      <circle cx="8" cy="8" r="1.5" />
      <circle cx="13" cy="8" r="1.5" />
    </svg>
  </span>
);

/** A card: the ticket parts of the task, and for a writer the handle, the arrows of its rank and "Move to …". */
function Card({
  row,
  column,
  drag,
  above,
  below,
  moreBelow,
  person,
}: {
  readonly row: TaskRow;
  readonly column: string;
  readonly drag: DragDrop;
  /** The cards above and below it in its column (null: none), the anchors of its arrows. */
  readonly above: string | null;
  readonly below: string | null;
  /** The last card shown of a column with more cards: the card below it is not on the board. The hub places a card
   *  only before or after a task the request names (`POST /v1/tasks/rank`), and the board knows only the cards it
   *  shows, so "Move down" stays off and says why. */
  readonly moreBelow: boolean;
  readonly person: string | null;
}) {
  const { t } = useI18n();
  const title = useTitle(row);
  const { state, userId } = useOrgView(row.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const task = row.task_id;
  const pending = isPending(drag.state, task);
  const busy = drag.state.phase === 'pending';
  const lifted = drag.state.phase === 'lifted' && drag.state.item === task;
  const words = drag.options.itemName(task);
  const hiddenBelow = (step: 'up' | 'down', anchor: string | null) => step === 'down' && anchor === null && moreBelow;
  const arrow = (step: 'up' | 'down', anchor: string | null) => (
    <button
      ref={drag.control(step, task)}
      type="button"
      className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded text-theme-text-muted md:w-9 hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:opacity-40"
      aria-label={t(hiddenBelow(step, anchor) ? 'board.card.down.hidden' : `board.card.${step}`, { task: words })}
      title={hiddenBelow(step, anchor) ? t('board.card.down.hidden', { task: words }) : undefined}
      aria-disabled={anchor === null || busy || undefined}
      onClick={() => {
        if (anchor === null || busy) return;
        drag.move(task, column, rankTarget(step === 'up' ? 'before' : 'after', anchor), step);
      }}
      data-testid={`board.card.${step}`}
    >
      <svg viewBox="0 0 16 16" className="h-4 w-4" aria-hidden="true" focusable="false">
        <path
          d={step === 'up' ? 'M4 10l4-4 4 4' : 'M4 6l4 4 4-4'}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
      </svg>
    </button>
  );
  return (
    <li
      className={`flex min-w-0 flex-col gap-1 rounded border border-theme-border bg-theme-surface p-2 ${lifted ? 'outline outline-2 outline-theme-accent-border-strong' : ''}`}
      data-testid="board.card"
      data-task={task}
      data-pending={pending}
    >
      {/* the handle, the link and the controls in one line where the column is wide enough (a calm page: ten cards of
          a column fit the height of C2), the controls below the link where it is not */}
      <div className="flex min-w-0 flex-wrap items-start gap-1">
        {writer && <DragHandle drag={drag} item={task} from={column} testId="board.card.handle" />}
        <Link
          className="flex min-h-11 min-w-0 flex-1 basis-24 items-center text-sm text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-9"
          to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(task)}`}
          data-testid="board.card.link"
        >
          <span className="min-w-0">
            <TaskKey row={row} />
            {title.status === 'verified' ? title.text : t('tasks.title.loading')}
          </span>
        </Link>
        {(writer || pending) && (
          <div className="ml-auto flex shrink-0 items-center gap-1" data-testid="board.card.controls">
            {writer && (
              <>
                {arrow('up', above)}
                {arrow('down', below)}
                {/* named "Move … to …" by the shared menu; its face an icon, so the controls stand beside the link */}
                <MoveMenu drag={drag} item={task} from={column} face={MOVE_FACE} testId="board.card.menu" />
              </>
            )}
            {pending && <PendingMark testId="board.card.pending" />}
          </div>
        )}
      </div>
      <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <TicketParts row={row} person={person} testId="board.card.ticket" />
      </span>
      {drag.state.phase === 'refused' && drag.state.item === task && (
        <Refusal drag={drag} testId="board.card.refused" />
      )}
    </li>
  );
}

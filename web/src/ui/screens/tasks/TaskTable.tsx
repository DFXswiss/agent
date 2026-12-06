// The building blocks of every task list (06-web.md sections 5.1 and 5.1a; KOR-32): the rows of one or more
// workgroups merged newest activity first (`core/tasks/overview.ts`; one workgroup is the merge of one list), the error
// with a retry, the empty state given by the screen, and the state filter. Used by the task list of a workgroup and the
// task overview of the organization (the situation view shares the row's columns, `TaskEntry`, KOR-39).
//
// Volume (ADR-086 section 1): the rows are a `WindowedList` – at most `MAX_ROWS` rendered, newest first, "Load more"
// loads the next page on request only (no automatic infinite scroll). Titles and owners come from one selector for the
// list (`useRowInfo`); the rows are memoized on their content. The title search and "only mine" load at most
// `SCAN_PAGES` further pages per request and then say how many tasks were searched (`scan.ts`).
import { type ReactNode, useCallback, useEffect, useId, useMemo, useRef } from 'react';
import { formatNumber } from '../../../core/i18n';
import type { ListId } from '../../../core/lists/ids';
import { taskList, type TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { TASK_STATES } from '../../../core/tasks/countdown';
import {
  byOverview,
  FIGURE_ORDERS,
  filterKey,
  parseFilter,
  type Overview as TaskOverviewFilter,
} from '../../../core/tasks/filters';
import { PAGE_SIZE } from '../../../core/tasks/list';
import {
  clientFiltered,
  invalidateOverview,
  loadOverview,
  loadOverviewMore,
  type Overview,
  type OverviewQuery,
  selectOverview,
} from '../../../core/tasks/overview';
import { taskAssignee, taskTopic } from '../../../core/tasks/tickets';
import { OTHER_ORGS_MS } from '../home/Overview';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { WindowedList } from '../../lists/WindowedList';
import { knownPersonName, personName } from '../../names/names';
import { topicLabel, useTopicsOf } from './tickets';
import { useAppEnv } from '../../shell/context';
import { useNow } from '../../countdown/useNow';
import { BOARD_OF_SITUATION, boardHint, type BoardStage } from './board';
import { useDirectories, useRowInfo, useTitles } from './hooks';
import { type SearchScan, useSearchScan } from './scan';
import { sameTaskItem, TaskItem, type TaskItemData, taskKey, taskRowAttributes } from './TaskItem';
import { type BoardStageData, OverviewPresentationView, type OverviewPresentation } from './OverviewPresentation';

/** The most rows rendered at once. */
export const MAX_ROWS = 200;
const BOARD_STAGES: readonly BoardStage[] = ['waiting', 'working', 'no-agent', 'closed'];

export interface TaskTableProps {
  readonly org: string;
  /** The organizations of the rows (the task dashboard lists several, ADR-108; default `org` alone). */
  readonly orgs?: readonly string[];
  /** The windowed list this table is (`tasks.list` for a workgroup and home, `tasks.overview` for the overview). */
  readonly listId?: ListId;
  /** The workgroups to list (only ones the user can read). */
  readonly wgs: readonly string[];
  /** Visible workgroups outside the organization covered by the current live channel. */
  readonly fallbackWgs?: readonly string[];
  /** The hub filters as a list key (`core/tasks/filters.ts`: the state alone, or with the ticket fields; null: all). */
  readonly state: string | null;
  /** Only the tasks of this owner (null: everyone's). */
  readonly mine?: string | null;
  /** Title search (empty: none). */
  readonly search?: string;
  /** GitHub organisation and repository of the sealed `task.meta` (empty: any; ADR-107). */
  readonly githubOrg?: string;
  readonly githubRepo?: string;
  /** Show the workgroup of each row (lists of several workgroups). */
  readonly showWorkgroup?: boolean;
  /** What an empty list says. */
  readonly empty: ReactNode;
  /** The organization overview's approved list or board presentation; absent keeps the ordinary linked rows. */
  readonly presentation?: OverviewPresentation;
  /** Narrows only the list to one exact open-task situation; `closed` uses the closed stage key. */
  readonly listSituation?: TaskOverviewFilter | 'closed' | null;
}

/**
 * The authoritative list key of one board stage. Every compatible common hub filter is preserved. `undefined` means
 * that the explicit state/overview selection cannot intersect this stage, so no request is made for it.
 */
export function boardFilterKey(filter: string | null, stage: BoardStage): string | null | undefined {
  const {
    state: currentState = null,
    overview: currentSituation = null,
    board: currentBoard = null,
    ...common
  } = parseFilter(filter);
  const situationStage = currentSituation === null ? null : BOARD_OF_SITUATION[currentSituation];
  if (currentSituation !== null && situationStage === undefined) return undefined;
  if (stage === 'closed') {
    if (currentSituation !== null || currentBoard !== null || (currentState !== null && currentState !== 'closed'))
      return undefined;
    return filterKey({ ...common, state: 'closed' });
  }
  const board = stage === 'no-agent' ? 'no_agent' : stage;
  if (
    currentState === 'closed' ||
    (currentBoard !== null && currentBoard !== board) ||
    (situationStage !== null && situationStage !== stage)
  )
    return undefined;
  return filterKey({ ...common, state: currentState, overview: currentSituation, board });
}

/** Exact situation key for the list-only Status control, preserving every compatible common hub filter. */
export function listSituationFilterKey(
  filter: string | null,
  situation: TaskOverviewFilter | 'closed',
): string | null | undefined {
  if (situation === 'closed') return boardFilterKey(filter, 'closed');
  const {
    state: currentState = null,
    overview: currentSituation = null,
    board: currentBoard = null,
    ...common
  } = parseFilter(filter);
  const stage = BOARD_OF_SITUATION[situation];
  const board = stage === 'no-agent' ? 'no_agent' : stage;
  if (
    currentState === 'closed' ||
    (currentSituation !== null && currentSituation !== situation) ||
    (currentBoard !== null && currentBoard !== board)
  )
    return undefined;
  return filterKey({ ...common, state: currentState, overview: situation, board: currentBoard });
}

const EMPTY_OVERVIEW: Overview = {
  status: 'ready',
  merged: [],
  rows: [],
  binding: null,
  busy: false,
  failed: [],
  code: null,
};

interface LoadedOverview {
  readonly enabled: boolean;
  readonly query: OverviewQuery;
  readonly view: Overview;
}

/** One ordinary merged task query, shared by the list and each authoritative board stage. */
function useLoadedOverview(query: OverviewQuery, enabled: boolean, invalidateOnReconnect = false): LoadedOverview {
  const { app } = useAppEnv();
  const { wgs, state } = query;
  const select = useMemo(() => selectOverview(query), [query]);
  const stored = useStore(select, app.store);
  const view = enabled ? stored : EMPTY_OVERVIEW;
  useEffect(() => {
    if (enabled) void loadOverview(app.tasks, wgs, state);
  }, [app, enabled, wgs, state]);
  const authoritative = enabled && byOverview(state);
  // Page rows never change this signal: only accepted live frames invalidate server-authoritative membership.
  const selectTaskChanges = useMemo(
    () => (store: StoreState) => (authoritative ? wgs.map((wg) => store.tasks.liveChanges[wg] ?? 0).join(',') : ''),
    [authoritative, wgs],
  );
  const taskChanges = useStore(selectTaskChanges, app.store);
  const attentionChanges = useStore((store) => (authoritative ? store.attention.changes : 0), app.store);
  const signature = `${taskChanges}:${attentionChanges}`;
  const scope = authoritative ? `${JSON.stringify(wgs)}:${state}` : null;
  const seen = useRef({ scope, signature });
  useEffect(() => {
    if (scope === null || scope !== seen.current.scope) {
      seen.current = { scope, signature };
      return;
    }
    if (signature === seen.current.signature) return;
    seen.current = { scope, signature };
    void invalidateOverview(app.tasks, wgs, state);
  }, [app, scope, wgs, state, signature]);
  useLiveReload(app.store, () => {
    if (authoritative || (enabled && invalidateOnReconnect)) void invalidateOverview(app.tasks, wgs, state);
    else if (enabled) void loadOverview(app.tasks, wgs, state, true);
  });
  return { enabled, query, view };
}

export function TaskTable({
  org,
  orgs,
  listId = 'tasks.list',
  wgs,
  fallbackWgs = [],
  state,
  mine = null,
  search = '',
  githubOrg = '',
  githubRepo = '',
  showWorkgroup = false,
  empty,
  presentation,
  listSituation = null,
}: TaskTableProps) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const orgList = useMemo(() => orgs ?? [org], [orgs, org]);
  const directories = useDirectories(orgList);
  const topicsBy = useTopicsOf(orgList);
  const attention = useStore((store) => store.attention.rows, app.store);
  const several = orgList.length > 1;
  // the same array while the workgroups are the same (the lists load again only when they or the state change)
  const wgsKey = JSON.stringify(wgs);
  const lists = useMemo(() => JSON.parse(wgsKey) as string[], [wgsKey]);
  const fallbackKey = JSON.stringify(fallbackWgs);
  const fallbackLists = useMemo(() => JSON.parse(fallbackKey) as string[], [fallbackKey]);
  const query: OverviewQuery = useMemo(
    () => ({ org, wgs: lists, state, mine, search, githubOrg, githubRepo }),
    [org, lists, state, mine, search, githubOrg, githubRepo],
  );
  const board = presentation === 'board';
  const stageKeys = useMemo(
    () =>
      Object.fromEntries(BOARD_STAGES.map((stage) => [stage, boardFilterKey(state, stage)])) as Record<
        BoardStage,
        string | null | undefined
      >,
    [state],
  );
  const stageQueries = useMemo(
    () =>
      Object.fromEntries(BOARD_STAGES.map((stage) => [stage, { ...query, state: stageKeys[stage] ?? null }])) as Record<
        BoardStage,
        OverviewQuery
      >,
    [query, stageKeys],
  );
  // A stage the other filters cannot meet is an empty list and makes no request, as a board column does.
  const listState = listSituation !== null ? listSituationFilterKey(state, listSituation) : state;
  const listQuery = useMemo(
    () => ({ ...query, state: listState === undefined ? null : listState }),
    [query, listState],
  );
  const listData = useLoadedOverview(listQuery, !board && listState !== undefined);
  const waitingData = useLoadedOverview(stageQueries.waiting, board && stageKeys.waiting !== undefined);
  const workingData = useLoadedOverview(stageQueries.working, board && stageKeys.working !== undefined);
  const noAgentData = useLoadedOverview(stageQueries['no-agent'], board && stageKeys['no-agent'] !== undefined);
  const closedData = useLoadedOverview(stageQueries.closed, board && stageKeys.closed !== undefined, true);
  const fallbackStates = useMemo(
    () =>
      BOARD_STAGES.flatMap((stage) => {
        const key = stageKeys[stage];
        return key !== undefined ? [key] : [];
      }),
    [stageKeys],
  );
  useEffect(() => {
    if (!board || fallbackLists.length === 0 || fallbackStates.length === 0) return;
    const refresh = () => {
      // Do not reset a page while its first or next page is still being read. The next bounded tick will retry.
      const tasks = app.store.getState().tasks;
      if (fallbackStates.some((filter) => fallbackLists.some((wg) => taskList(tasks, wg, filter).status === 'loading')))
        return;
      void Promise.all(fallbackStates.map((filter) => invalidateOverview(app.tasks, fallbackLists, filter)));
    };
    const timer = setInterval(refresh, OTHER_ORGS_MS);
    return () => clearInterval(timer);
  }, [app, board, fallbackLists, fallbackStates]);
  const stageData: Readonly<Record<BoardStage, LoadedOverview>> = useMemo(
    () => ({ waiting: waitingData, working: workingData, 'no-agent': noAgentData, closed: closedData }),
    [waitingData, workingData, noAgentData, closedData],
  );
  const active = useMemo(
    () => (board ? BOARD_STAGES.map((stage) => stageData[stage]).filter((item) => item.enabled) : [listData]),
    [board, stageData, listData],
  );
  const boardScanQueries = useMemo(
    () => BOARD_STAGES.flatMap((stage) => (stageKeys[stage] === undefined ? [] : [stageQueries[stage]])),
    [stageKeys, stageQueries],
  );
  const listScanQueries = useMemo(() => (listState === undefined ? [] : [listQuery]), [listQuery, listState]);
  const scanQueries = board ? boardScanQueries : listScanQueries;
  const rows = useMemo(
    () =>
      board
        ? [...waitingData.view.rows, ...workingData.view.rows, ...noAgentData.view.rows, ...closedData.view.rows]
        : listData.view.rows,
    [
      board,
      listData.view.rows,
      waitingData.view.rows,
      workingData.view.rows,
      noAgentData.view.rows,
      closedData.view.rows,
    ],
  );
  const merged = useMemo(
    () =>
      board
        ? [
            ...waitingData.view.merged,
            ...workingData.view.merged,
            ...noAgentData.view.merged,
            ...closedData.view.merged,
          ]
        : listData.view.merged,
    [
      board,
      listData.view.merged,
      waitingData.view.merged,
      workingData.view.merged,
      noAgentData.view.merged,
      closedData.view.merged,
    ],
  );
  const info = useRowInfo(rows);
  const now = useNow(true, 30_000);
  // the search and "only mine" need the titles and owners of every merged row, not only of the shown ones
  useTitles(merged);
  const filtering = clientFiltered(query);
  const scan: SearchScan = useSearchScan(
    app.tasks,
    scanQueries,
    active.map((item) => item.view),
    filtering,
  );
  const unnamed = t('tasks.wg.unnamed');
  const unnamedOrg = t('home.org.unnamed');
  const filter = parseFilter(state);
  const overview = filter.overview ?? null;
  const listOverview = listSituation !== null && listSituation !== 'closed' ? listSituation : overview;
  // the consumption figures show only in a list ordered by one of them (ADR-477 section 4; the store keeps them)
  const figures = (FIGURE_ORDERS as readonly string[]).includes(filter.order ?? '');
  const buildItems = useCallback(
    (source: readonly TaskRow[], hint: string | null): TaskItemData[] =>
      source.map((row): TaskItemData => {
        const { title, owner } = info.get(row.task_id)!;
        const assignee = taskAssignee(row);
        const topic = taskTopic(row);
        // the row's own organization (every listed workgroup belongs to one of `orgList`)
        const directory = directories.get(row.org_id)!;
        const wgName = directory.workgroups.get(row.wg_id) ?? unnamed;
        const orgName = directory.orgName ?? unnamedOrg;
        return {
          org: row.org_id,
          row,
          title,
          owner: knownPersonName(t, directory, owner) ?? null,
          workgroup: showWorkgroup ? (several ? `${orgName} · ${wgName}` : wgName) : null,
          now,
          attention: attention[row.task_id] ?? null,
          assignee: assignee === null ? null : personName(t, directory, assignee),
          topic: topic === null ? null : topicLabel(t, topicsBy.get(row.org_id)!, topic),
          overview: hint,
          figures,
        };
      }),
    [attention, directories, figures, info, now, several, showWorkgroup, t, topicsBy, unnamed, unnamedOrg],
  );
  const items = useMemo(
    () => buildItems(listData.view.rows, listOverview),
    [buildItems, listData.view.rows, listOverview],
  );
  const boardItems = useMemo(
    () => ({
      waiting: buildItems(waitingData.view.rows, boardHint(overview, 'waiting', 'waiting')),
      working: buildItems(workingData.view.rows, boardHint(overview, 'working', 'working')),
      'no-agent': buildItems(noAgentData.view.rows, boardHint(overview, 'no-agent', 'no_agent')),
      closed: buildItems(closedData.view.rows, null),
    }),
    [waitingData.view.rows, workingData.view.rows, noAgentData.view.rows, closedData.view.rows, buildItems, overview],
  );
  // "Load more" of the plain list; while filtering, "Search further" loads the next pages instead
  const paging = !filtering;
  const boardPresentation: Readonly<Record<BoardStage, BoardStageData>> = useMemo(() => {
    const stagePresentation = (stage: BoardStage): BoardStageData => {
      const loaded = stageData[stage];
      return {
        items: boardItems[stage],
        hasMore: paging && loaded.view.binding !== null,
        moreAvailable: loaded.view.binding !== null,
        loading: loaded.view.busy,
        onLoadMore: () => void loadOverviewMore(app.tasks, loaded.query),
      };
    };
    return {
      waiting: stagePresentation('waiting'),
      working: stagePresentation('working'),
      'no-agent': stagePresentation('no-agent'),
      closed: stagePresentation('closed'),
    };
  }, [app, boardItems, paging, stageData]);
  const code = active.find((item) => item.view.code !== null)?.view.code ?? null;
  const loading = active.some((item) => item.view.status === 'loading') || (scan.loading && rows.length === 0);
  const busy = active.some((item) => item.view.busy) || scan.loading;
  const ready = active.every((item) => item.view.status === 'ready');
  const showEmpty = ready && code === null && rows.length === 0 && !scan.loading;
  const selectionKey = JSON.stringify(query);
  const retry = () =>
    active.forEach((item) => {
      if (item.view.code !== null) void loadOverview(app.tasks, item.view.failed, item.query.state);
    });
  return (
    <div className="flex flex-col gap-2" data-testid="tasks.table" aria-busy={busy}>
      {code !== null && (
        <div role="alert" className="flex items-center gap-2 text-red-800" data-testid="tasks.error">
          <span>{error(code).title}</span>
          <button type="button" className="min-h-11 underline" onClick={retry}>
            {t('tasks.reload')}
          </button>
        </div>
      )}
      {loading && (
        <p className="text-gray-600" data-testid="tasks.list-loading">
          {t('tasks.loading')}
        </p>
      )}
      {showEmpty && presentation !== 'list' && <div data-testid="tasks.empty">{empty}</div>}
      {presentation === undefined ? (
        <WindowedList
          listId={listId}
          items={items}
          getKey={taskKey}
          Row={TaskItem}
          same={sameTaskItem}
          newest="start"
          page={PAGE_SIZE}
          maxRows={MAX_ROWS}
          testId="tasks.list"
          testIds={{ loadMore: 'tasks.more' }}
          rowAttributes={taskRowAttributes}
          hasMore={paging && listData.view.binding !== null}
          loading={listData.view.busy}
          onLoadMore={() => void loadOverviewMore(app.tasks, listQuery)}
        />
      ) : board || rows.length > 0 || showEmpty ? (
        <OverviewPresentationView
          presentation={presentation}
          selectionKey={selectionKey}
          firstPagesReady={ready}
          listId={listId}
          items={board ? BOARD_STAGES.flatMap((stage) => boardItems[stage]) : items}
          stages={boardPresentation}
          hasMore={paging && listData.view.binding !== null}
          loading={listData.view.busy}
          onLoadMore={() => void loadOverviewMore(app.tasks, listQuery)}
          empty={presentation === 'list' && showEmpty ? empty : null}
        />
      ) : null}
      {filtering && ready && code === null && <ScanStatus scan={scan} />}
    </div>
  );
}

/** How far a search went, with "Search further" while a list has a further page. */
export function ScanStatus({ scan }: { readonly scan: SearchScan }) {
  const { t, locale } = useI18n();
  if (!scan.hasMore || scan.loading) return null;
  const scanned = formatNumber(scan.scanned, locale);
  return (
    <div className="flex flex-wrap items-center gap-x-2 text-sm text-gray-700" data-testid="tasks.search.status">
      <p>
        {scan.total === null
          ? t('tasks.search.scanned', { scanned })
          : t('tasks.search.scanned-of', { scanned, total: formatNumber(scan.total, locale) })}
      </p>
      <button
        type="button"
        className="min-h-11 min-w-11 text-blue-800 underline"
        onClick={scan.searchFurther}
        data-testid="tasks.search.further"
      >
        {t('tasks.search.further')}
      </button>
    </div>
  );
}

/**
 * The state filter of a task list. `testId` stays `tasks.filter` for the workgroup list. The visible label is
 * "Status"; `accessibleKey` is the longer name when another "Status" sits beside it (the overview).
 */
export function StateFilter({
  value,
  onChange,
  testId = 'tasks.filter',
  accessibleKey,
}: {
  value: string | null;
  onChange: (state: string | null) => void;
  testId?: string;
  accessibleKey?: string;
}) {
  const { t } = useI18n();
  const id = useId();
  const visible = t('tasks.filter.label');
  const control = (
    <select
      id={id}
      value={value ?? ''}
      onChange={(event) => onChange(event.target.value === '' ? null : event.target.value)}
      data-testid={testId}
    >
      <option value="">{t('tasks.filter.all')}</option>
      {TASK_STATES.map((name) => (
        <option key={name} value={name}>
          {t(`tasks.state.${name}`)}
        </option>
      ))}
    </select>
  );
  if (accessibleKey === undefined) {
    return (
      <label className="dw-filter-field" htmlFor={id}>
        <span>{visible}</span>
        {control}
      </label>
    );
  }
  return (
    <div className="dw-filter-field">
      <span aria-hidden="true">{visible}</span>
      <label className="dw-visually-hidden" htmlFor={id}>
        {t(accessibleKey)}
      </label>
      {control}
    </div>
  );
}

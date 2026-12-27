// The building blocks of every task list (06-web.md sections 5.1 and 5.1a; KOR-32): the rows of one or more
// workgroups merged newest activity first (`core/tasks/overview.ts`; one workgroup is the merge of one list), the error
// with a retry, the empty state given by the screen, and the state filter. Used by the task list of a workgroup and the
// task overview of the organization (the situation view shares the row's columns, `TaskEntry`, KOR-39).
//
// Volume (ADR-086 section 1): list rows and board cards use the same `WindowedList` window, which brings further rows
// by itself while the reader scrolls, and so does the grouped list; a page that shows anything else has the first ten
// rows (`short`) and a link to the list page, and reads no more than these: ten of the one workgroup it lists, or the
// ten newest of the whole organization in one read (`whole`). Titles, owners and attention records come from one
// selector each for the list (`useRowInfo` plus the attention map); rows are memoized on their content. The title
// search loads at most `SCAN_PAGES` further pages at once, goes on while the reader scrolls and says how many tasks
// were searched (`scan.ts`); "My tasks" is a hub filter of the list key (`core/tasks/filters.ts`), complete without a
// scan.
import '../../../core/i18n/lazy/home';
import { type ReactNode, type RefObject, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import type { ListId } from '../../../core/lists/ids';
import type { ListPaging } from '../../../core/lists/window';
import { TASK_STATES } from '../../../core/tasks/countdown';
import { WORK_STATES, type WorkState } from '../../../core/tasks/workStates';
import { selectCountsSignature } from '../../../core/tasks/counts';
import { FIGURE_ORDERS, hubDecides, parseFilter } from '../../../core/tasks/filters';
import { loadTasks, PAGE_SIZE } from '../../../core/tasks/list';
import {
  clientFiltered,
  loadOverview,
  loadOverviewMore,
  type OverviewQueryPart,
  selectOverview,
} from '../../../core/tasks/overview';
import { QueryLocked } from './QueryBar';
import { loadTaskFields, notUniqueTasks } from '../../../core/tasks/fields';
import { useNotUnique } from './fieldkit';
import { groupRows, openRows, selectGroupKeys, ungrouped } from '../../../core/tasks/grouping';
import { type ColumnFilter, sealedColumn } from '../../../core/tasks/table';
import { putFields, STATUSES, taskAssignee, type TaskStatus, taskTopic } from '../../../core/tasks/tickets';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useWide } from '../../charts/useWide';
import type { Figure } from '../../../core/consumption/figures';
import { OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { type RowAttributes, type RowProps, WindowedList, type WindowRenderContext } from '../../lists/WindowedList';
import { TaskCardTable } from './TaskCardTable';
import { knownPersonName, personName } from '../../names/names';
import { ToggleGroup } from '../../responsive/ToggleGroup';
import { topicLabel, useTopicsOf } from './tickets';
import { useAppEnv } from '../../shell/context';
import { useNow } from '../../countdown/useNow';
import { useDirectories, useRowInfo, useTitles } from './hooks';
import { type SearchScan, useSearchScan } from './scan';
import {
  arranged,
  entryKey,
  groupEntries,
  type GroupEntry,
  type GroupProps,
  GroupHeader,
  shownGroups,
  UnresolvedOpeners,
} from './Grouping';
import { useOpenerPulls } from './usePeopleCounts';
import { PERSON } from '../../../core/tasks/people';
import {
  sameTaskItem,
  TaskBoardCard,
  TaskItem,
  type TaskItemData,
  taskKey,
  TaskPreview,
  TaskPreviewDialog,
  taskRowAttributes,
} from './TaskItem';
import type { AppSession } from '../../../core/account/session';
import { orgScope, type TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { type DragState, isPending, placeOf } from '../../../core/work/dnd';
import { taskWords } from '../../../core/work/label';
import { useWorkOn } from '../../work/hooks';
import {
  Announcer,
  DragHandle,
  type DragDrop,
  DROP_OVER,
  dropZone,
  MoveMenu,
  PendingMark,
  Refusal,
  useDragDrop,
} from '../../work/DragDrop';
import '../../../core/i18n/lazy/work';

/** The grouping by status, whose rows move between the groups while work management is on. */
const STATUS_GROUP = 'status';
import '../../../core/i18n/lazy/lists';
import '../../../core/i18n/lazy/tasks';

/** The most rows rendered at once in the grouped list of the dashboard (`GroupedRows`). */
export const MAX_ROWS = 200;
/** The most rows the windowed task list and the board render: two pages. A task row is a heavy row (its title with the
 *  task's key and ticket parts, workgroup, status, owner, activity, attention and the drag handle; a phone card), so
 *  the list sets its window from that weight, below the 200 of a table (ADR-086 section 1, "Weight, not only rows";
 *  06-web.md: heavy rows fewer): 200 rows of the full list measured 8 311 elements and 200 board cards 7 259, over the
 *  page budget of 6 000 (KOR-35). */
export const LIST_MAX_ROWS = 2 * PAGE_SIZE;
const NO_COLUMNS: readonly ColumnFilter[] = [];

export type TaskLayout = 'compact' | 'list' | 'board';
export interface TaskTableProps {
  readonly org: string;
  /** The organizations of the rows (the task dashboard lists several, ADR-108; default `org` alone). */
  readonly orgs?: readonly string[];
  /** The windowed list this table is (`tasks.list` for a workgroup and home, `tasks.overview` for the overview). */
  readonly listId?: ListId;
  /** The workgroups to list (only ones the user can read). */
  readonly wgs: readonly string[];
  /** The hub filters as a list key (`core/tasks/filters.ts`: the state alone, or with the ticket fields and "My
   * tasks"; null: all). */
  readonly state: string | null;
  /** Title search (empty: none). */
  readonly search?: string;
  /** GitHub organisation and repository of the sealed `task.meta` (empty: any; ADR-107). */
  readonly githubOrg?: string;
  readonly githubRepo?: string;
  /** Filters of sealed columns in the browser (the dashboard's label filter, ADR-455; empty: none). */
  readonly columns?: readonly ColumnFilter[];
  /** The browser's part of a query of the query language (ADR-906 section 6, WM-11; null: none). */
  readonly query?: OverviewQueryPart | null;
  /** "Only not unique" of the dashboard: just the tasks the agent tool counts as not unique (`useNotUnique`). */
  readonly notUnique?: boolean;
  /** Show the workgroup of each row (lists of several workgroups). */
  readonly showWorkgroup?: boolean;
  /** The grouping of the dashboard (ADR-455 section 5a; absent: one list). */
  readonly group?: GroupProps | null;
  /** What an empty list says. */
  readonly empty: ReactNode;
  /** Compact workgroup list, organization list, or organization board. */
  readonly layout?: TaskLayout;
  /** The board's number per column: the hub's `by_work_state` of the counters the page read for exactly the list's
   *  key and scope (`OverviewScreen`); absent where no hub figure counts exactly the board's rows - then the columns
   *  name no number (rule E-58: never the length of the loaded window). */
  readonly boardCounts?: Readonly<Record<WorkState, number>>;
  /** A page that shows anything else (ADR-796 C3): only the first ten rows, in the overview list of the calm building
   *  blocks, with no window and no search status; the full list is the list page's. */
  readonly short?: boolean;
  /** With `short`: the ten newest tasks of the whole organization `org` in one read of the hub (`orgScope`), not ten of
   *  every workgroup; `wgs` are then all its readable workgroups. */
  readonly whole?: boolean;
  /** The card's frame around the table of the layout `list` (default); without it the table stands in a card of the
   *  caller (the tiles of Home). */
  readonly card?: boolean;
  /** The person column of the card table (Home's lists). */
  readonly owner?: boolean;
  /** The preview of the chosen task beside the card table from 1100 px (the Tasks page, `TaskPreview`). */
  readonly preview?: boolean;
  /** The card table's time column as "Since" (Home's "Waiting for you", `TaskCardTable`). */
  readonly since?: boolean;
  /** The task's key before its title (`#n`, work management on); Home's cards leave it out, as the prototype. */
  readonly taskKeys?: boolean;
}

/** The width from which the Tasks page shows its preview beside the table (06-web.md section 12.1: `lg`). */
export const LARGE_QUERY = '(min-width: 1100px)';

/** Whether the viewport is at least `lg`; false without `matchMedia` (the preview is an addition, the rows stay). */
const largeQuery = (): MediaQueryList | null =>
  typeof window.matchMedia === 'function' ? window.matchMedia(LARGE_QUERY) : null;

export function useLarge(): boolean {
  const [large, setLarge] = useState(() => largeQuery()?.matches ?? false);
  useEffect(() => {
    const list = largeQuery();
    if (list === null) return;
    const change = () => setLarge(list.matches);
    list.addEventListener('change', change);
    return () => list.removeEventListener('change', change);
  }, []);
  return large;
}

/**
 * Every loaded row in its groups (the counts of all of them), each group collapsible; the shared window of at most
 * `MAX_ROWS` entries is rendered at a time and moves while the reader scrolls (a task in several groups is one entry in
 * each; no loaded row is cut off). The groups are formed over the whole list, so its further pages come by themselves
 * (`TaskTable`), one read at a time.
 */
function GroupedRows({
  group,
  items,
  listId,
  paging,
  place,
}: {
  readonly group: GroupProps;
  readonly items: readonly TaskItemData[];
  readonly listId: ListId;
  readonly paging: ListPaging;
  /** The list's name for the move it keeps while it is not shown (`useDragDrop`). */
  readonly place: string;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const rows = useMemo(() => items.map((item) => item.row), [items]);
  const keys = useStore(
    useMemo(() => selectGroupKeys(rows, group.by), [rows, group.by]),
    app.store,
  );
  useOpenerPulls(rows, group.by === PERSON);
  // work management on and grouped by status: a row moves between the status groups by drag and drop or "Move to …"
  // (ADR-906 section 10; WM-06), the write of its status through the fields route
  const movable = useWorkOn() && group.by === STATUS_GROUP;
  // a row moves only while it is shown, so its item is at hand; a move kept from before names a row the list may no
  // longer hold (`place`): the store's row then, else the words for a title not read yet
  const pendingId = useId();
  const drag = useDragDrop({
    targets: STATUSES,
    targetName: group.name,
    itemName: (task) => moveItemName(app.store.getState(), rows, task, t('tasks.title.loading')),
    onMove: statusWrite(app, rows),
    place,
  });
  const homeOf = (item: TaskItemData) => keys.get(item.row.task_id)!;
  // a row grouped by status is in one group: on its way it is shown at its drop place (`placeOf`)
  const keyOf = (item: TaskItemData) =>
    movable && isPending(drag.state, item.row.task_id)
      ? [placeOf(drag.state, item.row.task_id, homeOf(item)[0]!)]
      : homeOf(item);
  // the count of a group is that of the hub's state: an item on its way is shown at its drop place and still counted
  // at its old place until the hub answers (ADR-906 section 10)
  const homeGroups = new Map(groupRows(items, group.by, homeOf, group.name).map((item) => [item.key, item.rows]));
  const formed = arranged(groupRows(items, group.by, keyOf, group.name), group);
  // while a row is lifted every status is a target, also one no loaded row has
  // while one waits for the hub, the group it left keeps its header and count, also when no other row is in it
  const lifted = movable && drag.state.phase === 'lifted';
  const waiting = movable && drag.state.phase === 'pending';
  const groups =
    lifted || waiting
      ? STATUSES.filter((status) => lifted || homeGroups.has(status) || formed.some((g) => g.key === status)).map(
          (status) => formed.find((item) => item.key === status) ?? { key: status, rows: [] },
        )
      : formed;
  // by person: the tasks no group takes (their opener can never be known) are named, never hidden in a group
  const unresolved = ungrouped(items, keyOf).map((item) => item.row);
  // the entries in the order shown (collapsed groups have none): one per group and task
  const entries = groupEntries(groups, group.collapsed, taskKey);
  /** The group whose header has the focus: no move of the window takes it away. */
  const [held, setHeld] = useState<string | null>(null);
  // the collapsed group a row waits in: the row is named below its header, and the header - the control of that
  // target - holds the focus of the move meanwhile and names the row (the focus rule of `useDragDrop`)
  const waitsIn =
    movable && drag.state.phase === 'pending' && group.collapsed.includes(drag.state.to) ? drag.state : null;
  const section = (shown: readonly GroupEntry<TaskItemData>[], { positions }: WindowRenderContext) => {
    const rendered = new Set(shown.map(entryKey));
    // the status groups are drop targets and few: all of them stand; of every other grouping those of the window
    const standing = movable
      ? groups
      : shownGroups(groups, shown, {
          atStart: positions.includes(1),
          atEnd: positions.includes(entries.length),
          held,
        });
    return (
      <div className="flex flex-col gap-4">
        {standing.map(({ key, rows: members }) => {
          const collapsed = group.collapsed.includes(key);
          const home = homeGroups.get(key) ?? [];
          const waitsHere = waitsIn?.to === key;
          return (
            <section
              key={key}
              className={movable ? `flex min-w-0 flex-col gap-1 rounded ${DROP_OVER}` : 'flex min-w-0 flex-col gap-1'}
              data-testid="tasks.group.section"
              data-group={key}
              {...(movable ? dropZone(drag, key) : {})}
            >
              <div onFocus={() => setHeld(key)} onBlur={() => setHeld(null)}>
                <GroupHeader
                  group={key}
                  name={group.name(key)}
                  count={home.length}
                  collapsed={collapsed}
                  onToggle={() => group.onToggle(key)}
                  person={group.people?.counts.get(key) ?? null}
                  shown={openRows(home.map((item) => item.row))}
                  {...(movable && collapsed && { buttonRef: drag.control('target', key) })}
                  {...(waitsHere && { describedBy: pendingId })}
                />
              </div>
              {/* a collapsed group hides its rows: a row waiting there is named below the header with its mark */}
              {waitsIn?.to === key && (
                <p
                  id={pendingId}
                  className="flex flex-wrap items-center gap-2 px-4 text-sm text-theme-text-muted"
                  data-testid="tasks.group.pending"
                >
                  <PendingMark testId="tasks.group.pending.mark" />
                  {drag.options.itemName(waitsIn.item)}
                </p>
              )}
              {lifted && members.length === 0 && (
                <p className="rounded border border-dashed border-theme-border-strong px-4 py-4 text-sm text-theme-text-muted">
                  {t('work.dnd.target', { target: group.name(key) })}
                </p>
              )}
              {!collapsed && (
                <ul className="flex flex-col">
                  {members
                    .filter((item) => rendered.has(`${key}|${item.row.task_id}`))
                    .map((item) => {
                      const { className, ...data } = taskRowAttributes(item);
                      return (
                        <li
                          key={item.row.task_id}
                          className={className}
                          data-key={`${key}|${item.row.task_id}`}
                          {...data}
                        >
                          {movable ? (
                            <MovableRow drag={drag} item={item} from={homeOf(item)[0]!} />
                          ) : (
                            <TaskItem item={item} />
                          )}
                        </li>
                      );
                    })}
                </ul>
              )}
            </section>
          );
        })}
      </div>
    );
  };
  return (
    <div className="flex flex-col gap-4" data-testid="tasks.groups" data-group-by={group.by}>
      <UnresolvedOpeners rows={unresolved} />
      {movable && <Announcer drag={drag} testId="tasks.move.live" />}
      <WindowedList
        listId={listId}
        items={entries}
        loaded={items.length}
        getKey={entryKey}
        Row={GroupedRow}
        newest="start"
        page={PAGE_SIZE}
        maxRows={MAX_ROWS}
        testId="tasks.groups.rows"
        frame
        // while every group is collapsed there is no row to read on for
        hasMore={paging.hasMore && (entries.length > 0 || groups.length === 0)}
        loading={paging.loading}
        failed={paging.failed}
        onLoadMore={paging.loadMore}
        renderWindow={section}
      />
    </div>
  );
}

/** A row of the groups for the shared window, which draws its rows itself (`renderWindow`). */
const GroupedRow = ({ item }: RowProps<GroupEntry<TaskItemData>>) => <TaskItem item={item.row} />;

/** The write of a move between the status groups: the row's status through the fields route (WM-06). A row moves
 *  only while it is shown, so its row is in `rows`. */
const statusWrite =
  (app: AppSession, rows: readonly TaskRow[]) =>
  async (task: string, to: string): Promise<void> => {
    await putFields(
      app.tasks,
      rows.find((row) => row.task_id === task)!,
      { status: to as TaskStatus },
    );
  };

/** The name of a moved task in words: its row in the list, else the store's (a kept move names a row the list may no
 *  longer hold), else the words for a title not read yet. */
function moveItemName(state: StoreState, rows: readonly TaskRow[], task: string, loading: string): string {
  const row = rows.find((item) => item.task_id === task) ?? state.tasks.tasks[task];
  return row === undefined ? loading : taskWords(state, row, loading);
}

/** The task of a move a list keeps, null for none (the store keeps only a waiting or a refused move, which name one). */
const keptTask = (move: DragState | undefined): string | null =>
  (move as { readonly item?: string } | undefined)?.item ?? null;

/** The focus ring of a list that takes the focus of a dismissed move (`tabindex=-1`, never in the tab order). */
const LIST_FOCUS = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus';

/**
 * Where the focus of a move goes when no control of the moved task is mounted (`focusFallback` of `useDragDrop`):
 * the control of the task's row in `list` when the list shows it - its link, or on the Tasks page the button that shows
 * the task in the preview (`tasks.row.select`, beside the preview and as its dialog below 1100 px) -, else the list
 * itself - never the page's body.
 */
function rowOrList(list: HTMLElement, task: string): HTMLElement {
  const row = `[data-task="${task}"]`;
  return list.querySelector<HTMLElement>(`${row} a[href], ${row} [data-testid="tasks.row.select"]`) ?? list;
}

/**
 * The move the list keeps (`useDragDrop`, `place`) where the status groups do not show it: a refusal that arrived
 * after the person left the list stands above the list in whatever grouping it opens - the same `Refusal` with
 * "Dismiss" -, also grouped by status when the list holds no row of the task, and is said by the list's live region
 * once it is shown (grouped by status the groups' own live region says it: `announce` false). A move that still waits
 * follows the hub's answer here. Dismissed, the focus goes to the task's row (its link) in `list`, else to the list.
 */
function KeptMove({
  place,
  rows,
  list,
  announce,
}: {
  readonly place: string;
  readonly rows: readonly TaskRow[];
  readonly list: RefObject<HTMLElement | null>;
  readonly announce: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const drag = useDragDrop({
    targets: STATUSES,
    targetName: (status) => t(`tickets.status.${status}`),
    itemName: (task) => moveItemName(app.store.getState(), rows, task, t('tasks.title.loading')),
    // nothing is moved from here (no handle, no menu): the write is the status groups' one
    onMove: statusWrite(app, rows),
    place,
    // the fallback acts after a step of the move, when the list it stands in is mounted
    focusFallback: (task) => rowOrList(list.current!, task),
  });
  return (
    <>
      {announce && <Announcer drag={drag} testId="tasks.move.live" />}
      <Refusal drag={drag} testId="tasks.move.refused" />
    </>
  );
}

/**
 * A row of the status groups that moves (ADR-906 section 10; WM-06): the handle before the row, "Move to …" after it,
 * the pending mark while the hub has not answered, and the hub's refusal below it, back at its old place.
 */
function MovableRow({
  drag,
  item,
  from,
}: {
  readonly drag: DragDrop;
  readonly item: TaskItemData;
  readonly from: string;
}) {
  const task = item.row.task_id;
  const lifted = drag.state.phase === 'lifted' && drag.state.item === task;
  return (
    <div
      className={`flex min-w-0 flex-col ${lifted ? 'bg-theme-accent-surface' : ''}`}
      data-testid="tasks.move.row"
      data-pending={isPending(drag.state, task)}
    >
      <div className="flex min-w-0 items-start gap-1">
        <DragHandle drag={drag} item={task} from={from} testId="tasks.move.handle" />
        <div className="min-w-0 flex-1">
          <TaskItem item={item} />
        </div>
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-2 pb-1 pl-12">
        <MoveMenu drag={drag} item={task} from={from} testId="tasks.move.menu" />
        {isPending(drag.state, task) && <PendingMark testId="tasks.move.pending" />}
      </div>
      {drag.state.phase === 'refused' && drag.state.item === task && (
        <div className="pb-2 pl-12 pr-2">
          <Refusal drag={drag} testId="tasks.move.refused" />
        </div>
      )}
    </div>
  );
}

export function TaskTable({
  org,
  orgs,
  listId = 'tasks.list',
  wgs,
  state,
  search = '',
  githubOrg = '',
  githubRepo = '',
  columns = NO_COLUMNS,
  query: queryPart = null,
  notUnique = false,
  showWorkgroup = false,
  group = null,
  empty,
  layout = 'compact',
  boardCounts,
  short = false,
  whole = false,
  card = true,
  owner = false,
  preview = false,
  since = false,
  taskKeys = true,
}: TaskTableProps) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const orgList = useMemo(() => orgs ?? [org], [orgs, org]);
  const directories = useDirectories(orgList);
  const topicsBy = useTopicsOf(orgList);
  const several = orgList.length > 1;
  // the same array while the workgroups are the same (the lists load again only when they or the state change)
  const wgsKey = JSON.stringify(wgs);
  const readable = useMemo(() => JSON.parse(wgsKey) as string[], [wgsKey]);
  const lists = useMemo(() => (whole && readable.length > 0 ? [orgScope(org)] : readable), [whole, org, readable]);
  const query = useMemo(
    () => ({ org, wgs: lists, state, search, githubOrg, githubRepo, columns, query: queryPart }),
    [org, lists, state, search, githubOrg, githubRepo, columns, queryPart],
  );
  const select = useMemo(() => selectOverview(query), [query]);
  const view = useStore(select, app.store);
  // "Only not unique" of the dashboard: the same set as the table's (`useNotUnique`)
  const { found, complete: scannedAll } = useNotUnique(view.rows, notUnique);
  const rows = useMemo(() => {
    if (!notUnique) return view.rows;
    const doubled = notUniqueTasks(found);
    return view.rows.filter((row) => doubled.has(row.task_id));
  }, [view.rows, notUnique, found]);
  const info = useRowInfo(rows);
  const attention = useStore((store) => store.attention.rows, app.store);
  const now = useNow(true, 30_000);
  // the search needs the titles of every merged row, not only of the shown ones; a filter of
  // sealed columns and a grouping by labels or a field their `task.fields` (a grouping by topic, status, urgency or
  // person groups by the row itself and reads none)
  useTitles(view.merged);
  const groupedBySealed = group !== null && sealedColumn(group.by);
  // a query evaluated in the browser reads the labels and custom field values of the rows as well (WM-11)
  const readsFields = queryPart !== null && queryPart.where !== null;
  useEffect(() => {
    if ((columns.length > 0 || groupedBySealed || readsFields) && view.merged.length > 0) {
      void loadTaskFields(app.tasks, view.merged);
    }
  }, [app, columns, groupedBySealed, readsFields, view.merged]);
  const filtering = clientFiltered(query);
  // a page that shows anything else loads no more than the rows it shows; what the browser filters itself it searches
  // in whole pages
  const size = !short || filtering || notUnique ? PAGE_SIZE : OVERVIEW_LIMIT;
  useEffect(() => {
    void loadOverview(app.tasks, lists, state, false, size);
  }, [app, lists, state, size]);
  // a list by overview of the open tasks, and "My tasks", load again when a row of their workgroups appears or changes
  // its state, status, urgency or person (a row does not carry its attention record, and whose task it is the hub
  // decides for the reader, so the store cannot move it between such lists itself; ADR-108, `hubDecides`)
  const selectSignature = useMemo(
    () => selectCountsSignature(hubDecides(state) ? readable.join(',') : ''),
    [state, readable],
  );
  const signature = useStore(selectSignature, app.store);
  const seen = useRef(signature);
  useEffect(() => {
    if (signature === seen.current) return;
    seen.current = signature;
    void loadOverview(app.tasks, lists, state, true, size);
  }, [app, lists, state, signature, size]);
  useLiveReload(app.store, () => void loadOverview(app.tasks, query.wgs, query.state, true, size));
  const scan = useSearchScan(app.tasks, query, view, filtering);
  const unnamed = t('tasks.wg.unnamed');
  const unnamedOrg = t('home.org.unnamed');
  const filter = parseFilter(state);
  // the consumption figures show only in a list ordered by one of them (ADR-477 section 4; the store keeps them): the
  // row names that one, the others on request
  const figures = (FIGURE_ORDERS as readonly string[]).includes(filter.order ?? '') ? (filter.order as Figure) : null;
  // the organization is a fact of the preview only while the loaded tasks belong to several organizations
  const spanning = several && new Set(rows.map((row) => row.org_id)).size > 1;
  const items = useMemo(
    () =>
      rows.map((row): TaskItemData => {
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
          // the workgroup's name alone (the prototype's column); the organization of a list of several stands in the
          // preview
          workgroup: showWorkgroup ? wgName : null,
          organization: showWorkgroup && spanning ? orgName : null,
          now,
          attention: attention[row.task_id],
          assignee: assignee === null ? null : personName(t, directory, assignee),
          topic: topic === null ? null : topicLabel(t, topicsBy.get(row.org_id)!, topic),
          figures,
          overview: layout !== 'compact',
        };
      }),
    [
      rows,
      info,
      attention,
      directories,
      showWorkgroup,
      spanning,
      unnamed,
      unnamedOrg,
      now,
      t,
      topicsBy,
      figures,
      layout,
    ],
  );
  // the lists read on by themselves while the reader scrolls, a search beyond its first step (`scan.ts`) as well
  const hasMore = view.binding !== null;
  const paging: ListPaging = {
    hasMore,
    loading: view.busy || scan.loading,
    failed: view.code !== null,
    loadMore: () => void loadOverviewMore(app.tasks, query),
  };
  // the groups are formed and counted over the whole list: its further pages are read by themselves, one at a time,
  // until the last one or a failure (06-web.md section 12.4)
  const next = group !== null && !short && view.status === 'ready' && view.code === null ? view.binding : null;
  const reading = view.busy || scan.loading;
  useEffect(() => {
    if (next !== null && !reading) void loadTasks(app.tasks, next, state, true);
  }, [app, next, reading, state]);
  // the move the list keeps (WM-06): the status groups show it themselves, every other grouping above the list
  const place = `tasks ${org} ${listId} ${wgsKey}`;
  const workOn = useWorkOn();
  const keptItem = useStore((store) => keptTask(store.work.moves[place]), app.store);
  // the status groups show a kept move at its row; a task they do not hold, and every other grouping, above the list
  const byStatus = group !== null && group.by === STATUS_GROUP;
  const inGroups = byStatus && rows.some((row) => row.task_id === keptItem);
  const keptAbove = workOn && keptItem !== null && !short && !inGroups;
  const table = useRef<HTMLDivElement>(null);
  // the preview beside the table from 1100 px (the Tasks page): the chosen task, else the first row
  const large = useLarge();
  const [chosen, setChosen] = useState<string | null>(null);
  const withPreview = preview && large && items.length > 0 && layout === 'list';
  const current = items.find((item) => item.row.task_id === chosen) ?? items[0];
  // below 1100 px, and on the board at every width, choosing a task opens the preview as a dialog (the prototype's
  // `tasks-select`: `if (board || narrow) PROTO._openDialog = 'task-preview'`); nothing is preselected for it
  const [dialogTask, setDialogTask] = useState<string | null>(null);
  const inDialog = preview && (layout === 'board' || !large);
  const dialogItem = dialogTask === null ? undefined : items.find((item) => item.row.task_id === dialogTask);
  const closeDialog = useCallback(() => setDialogTask(null), []);
  return (
    <div
      ref={table}
      // only while work management is on is the list the focus fallback of a dismissed move; off it renders as before
      tabIndex={workOn ? -1 : undefined}
      className={workOn ? `flex flex-col gap-2 ${LIST_FOCUS}` : 'flex flex-col gap-2'}
      data-testid="tasks.table"
      aria-busy={view.busy || scan.loading}
    >
      {view.code !== null && (
        <div role="alert" className="flex items-center gap-2 text-red-800" data-testid="tasks.error">
          <span>{error(view.code).title}</span>
          <button
            type="button"
            className="min-h-11 underline"
            onClick={() => void loadOverview(app.tasks, view.failed, query.state, false, size)}
          >
            {t('tasks.reload')}
          </button>
        </div>
      )}
      <QueryLocked count={view.locked ?? 0} />
      {notUnique && scannedAll === false && (
        <p role="status" className="text-amber-800" data-testid="tasks.not-unique-unknown">
          {t('tasks.not-unique-unknown')}
        </p>
      )}
      {(view.status === 'loading' || (scan.loading && rows.length === 0)) && (
        <p className="text-gray-600" data-testid="tasks.list-loading">
          {t('tasks.loading')}
        </p>
      )}
      {keptAbove && <KeptMove place={place} rows={rows} list={table} announce={!byStatus} />}
      {view.status === 'ready' && view.code === null && rows.length === 0 && !scan.loading && (
        <div data-testid="tasks.empty">{empty}</div>
      )}
      {/* above the rows: nothing stands below a list that reads on by itself */}
      {!short && filtering && view.status === 'ready' && view.code === null && <ScanStatus scan={scan} />}
      {short ? (
        // the first rows of the list on a landing page (ADR-796 C3): no window and no paging, the rest is the sub-page's
        // (the card table of the design where the list is one of the design's cards, `layout` 'list': Home's "My
        // tasks"; the rows with every fact elsewhere: the landing page of a workgroup)
        items.length > 0 &&
        (layout === 'list' ? (
          // with the preview (the landing page of a workgroup): beside the table from 1100 px, as its dialog below
          <div
            className={
              withPreview ? 'grid min-w-0 grid-cols-[minmax(0,1fr)_minmax(320px,400px)] items-start gap-6' : ''
            }
            data-testid="tasks.list-layout"
          >
            <TaskCardTable
              items={items}
              showWorkgroup={showWorkgroup}
              owner={owner}
              card={card}
              since={since}
              taskKeys={taskKeys}
              testId="tasks.list"
              {...(withPreview && { selected: current?.row.task_id ?? null, onSelect: setChosen })}
              {...(inDialog && { onSelect: setDialogTask })}
            />
            {withPreview && current !== undefined && <TaskPreview item={current} />}
          </div>
        ) : (
          <OverviewList
            items={items}
            getKey={taskKey}
            Row={TaskItem}
            label={t('tasks.list.label')}
            limit={OVERVIEW_LIMIT}
            rowAttributes={overviewRowAttributes}
            testId="tasks.list"
          />
        ))
      ) : layout === 'board' ? (
        // without a task the screen's own words stand alone (`tasks.empty`)
        (items.length > 0 || hasMore) && (
          <TaskBoard
            listId={listId}
            items={items}
            paging={paging}
            {...(boardCounts !== undefined && { counts: boardCounts })}
            {...(inDialog && { onSelect: setDialogTask })}
          />
        )
      ) : group !== null ? (
        <GroupedRows place={place} group={group} items={items} listId={listId} paging={paging} />
      ) : layout === 'list' ? (
        // the card table of the DFX Work design over the rows of the shared window (`TaskCardTable`); with the preview
        // from 1100 px the chosen task's facts beside it (the first row until one is chosen)
        <div
          className={withPreview ? 'grid min-w-0 grid-cols-[minmax(0,1fr)_minmax(320px,400px)] items-start gap-6' : ''}
          data-testid="tasks.list-layout"
        >
          <WindowedList
            listId={listId}
            items={items}
            getKey={taskKey}
            Row={TaskItem}
            same={sameTaskItem}
            newest="start"
            page={PAGE_SIZE}
            maxRows={LIST_MAX_ROWS}
            testId="tasks.list"
            hasMore={hasMore}
            loading={paging.loading}
            failed={paging.failed}
            onLoadMore={paging.loadMore}
            renderWindow={(shown) => (
              <TaskCardTable
                items={shown}
                windowed
                showWorkgroup={showWorkgroup}
                owner={owner}
                card={card}
                // at most 480 px high from `md`, the rows scrolling under the head (the prototype's `scroll: true`)
                capped
                taskKeys={taskKeys}
                testId="tasks.card-table"
                {...(withPreview && { selected: current?.row.task_id ?? null, onSelect: setChosen })}
                {...(inDialog && { onSelect: setDialogTask })}
              />
            )}
          />
          {withPreview && current !== undefined && <TaskPreview item={current} />}
        </div>
      ) : (
        <WindowedList
          listId={listId}
          items={items}
          getKey={taskKey}
          Row={TaskItem}
          same={sameTaskItem}
          newest="start"
          page={PAGE_SIZE}
          maxRows={LIST_MAX_ROWS}
          testId="tasks.list"
          rowAttributes={taskRowAttributes}
          hasMore={hasMore}
          loading={paging.loading}
          failed={paging.failed}
          onLoadMore={paging.loadMore}
        />
      )}
      {inDialog && dialogItem !== undefined && <TaskPreviewDialog item={dialogItem} onClose={closeDialog} />}
    </div>
  );
}

/** The attributes of a row of the first rows on a landing page (the list building block draws the separators). */
const overviewRowAttributes = (item: TaskItemData): RowAttributes => ({
  'data-testid': 'tasks.row',
  'data-task': item.row.task_id,
});

/**
 * The columns of the board: the five task states of the DFX Work design in their order (the prototype's board), each
 * the hub's `work_state` of a row's attention record; a row the hub names no state for stands in none.
 */
const BOARD_COLUMNS: readonly WorkState[] = WORK_STATES;

/** The column of the board a row stands in, null for none. */
const columnOf = (item: TaskItemData): WorkState | null => item.attention?.work_state ?? null;

/** What the board shows beside its rows. */
interface BoardFacts {
  /** The hub's tasks per state for exactly the board's list (`by_work_state`); absent: no number per column. */
  readonly counts?: Readonly<Record<WorkState, number>>;
  /** Choosing a card opens its task in the preview dialog (the Tasks page); absent: each card links to its task. */
  readonly onSelect?: (task: string) => void;
}

/**
 * The board: five presentation columns over one shared window of its rows, below `md` the one chosen column alone. The
 * window holds only rows a shown column has - on a phone those of the chosen column, else its end would stay in view
 * behind rows nobody sees and the board would read the whole list. A column's number is the hub's count (`counts`) or
 * none, never the rows of the window, which are only part of the list (rule E-58).
 */
export function TaskBoard({
  listId,
  items,
  paging,
  counts,
  onSelect,
}: BoardFacts & {
  readonly listId: ListId;
  readonly items: readonly TaskItemData[];
  readonly paging: ListPaging;
}) {
  const { t } = useI18n();
  const wide = useWide();
  const [chosen, setChosen] = useState<WorkState | null>(null);
  const standing = useMemo(() => items.filter((item) => columnOf(item) !== null), [items]);
  // the first column with a row of the first page: a later page never changes the column under the reader
  const first = standing.slice(0, PAGE_SIZE).map(columnOf);
  const selected = chosen ?? BOARD_COLUMNS.find((column) => first.includes(column)) ?? BOARD_COLUMNS[0]!;
  const rows = useMemo(
    () => (wide ? standing : standing.filter((item) => columnOf(item) === selected)),
    [standing, wide, selected],
  );
  const columns = wide ? BOARD_COLUMNS : [selected];
  // a chosen column with every task the hub counts for it is complete: there is nothing further to read for it
  const complete = !wide && counts !== undefined && rows.length >= counts[selected];
  const facts: BoardFacts = { ...(counts !== undefined && { counts }), ...(onSelect !== undefined && { onSelect }) };
  return (
    <section className="flex flex-col gap-4" data-testid="tasks.board">
      <div className="md:hidden">
        <ToggleGroup
          value={selected}
          values={BOARD_COLUMNS}
          label={t('tasks.board.columns.label')}
          text={(column) => t(`task.work-state.${column}`)}
          onChange={setChosen}
          testId="tasks.board.columns"
          fill
        />
      </div>
      <WindowedList
        // another column is another list: it starts at its first row
        key={wide ? 'all' : selected}
        listId={listId}
        items={rows}
        loaded={items.length}
        getKey={taskKey}
        Row={TaskItem}
        same={sameTaskItem}
        newest="start"
        page={PAGE_SIZE}
        maxRows={LIST_MAX_ROWS}
        testId="tasks.board.window"
        hasMore={paging.hasMore && !complete}
        loading={paging.loading}
        failed={paging.failed}
        onLoadMore={paging.loadMore}
        empty={<BoardColumns columns={columns} items={[]} positions={[]} setsize={0} {...facts} />}
        renderWindow={(shown, context) => <BoardColumns columns={columns} items={shown} {...context} {...facts} />}
      />
    </section>
  );
}

/** The columns of the board with the rows of the window, each row in the column of its state. */
function BoardColumns({
  columns,
  items,
  positions,
  setsize,
  counts,
  onSelect,
}: BoardFacts &
  WindowRenderContext & {
    readonly columns: readonly WorkState[];
    readonly items: readonly TaskItemData[];
  }) {
  const { t, locale } = useI18n();
  const placed = items.map((item, index) => ({ item, position: positions[index]! }));
  return (
    <div className="grid min-w-0 grid-cols-1 gap-4 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))]">
      {columns.map((column) => {
        const cards = placed.filter(({ item }) => columnOf(item) === column);
        return (
          <section
            key={column}
            className="flex min-w-0 flex-col gap-2"
            aria-labelledby={`tasks-board-${column}`}
            data-testid={`tasks.board.column.${column}`}
          >
            <header className="flex min-h-8 items-center gap-2">
              <h2 id={`tasks-board-${column}`} className="text-sm font-semibold">
                {t(`task.work-state.${column}`)}
              </h2>
              {counts !== undefined && (
                <span className="font-mono text-xs text-gray-500" data-testid={`tasks.board.count.${column}`}>
                  {formatNumber(counts[column], locale)}
                </span>
              )}
            </header>
            <div className="flex flex-col gap-2">
              {cards.length === 0 ? (
                <p className="text-sm text-gray-600" data-testid={`tasks.board.empty.${column}`}>
                  {t('tasks.board.empty')}
                </p>
              ) : (
                cards.map(({ item, position }) => (
                  <TaskBoardCard
                    key={item.row.task_id}
                    item={item}
                    position={position}
                    setsize={setsize}
                    {...(onSelect !== undefined && { onSelect })}
                  />
                ))
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}

/** How far a search went (`said`), or why it stopped, with "Try again" - the one status of every bounded search: the
 *  task lists', the link picker's and the parent picker's (which reads pages of its own, WM-08). */
export function ScanWords({
  said,
  failed = null,
  onRetry,
  testId = 'tasks.search.status',
}: {
  readonly said: string;
  readonly failed?: { readonly text: string; readonly code: string } | null;
  readonly onRetry?: () => void;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  return (
    <div className="flex flex-wrap items-center gap-x-2 text-sm text-gray-700" data-testid={testId}>
      {failed === null ? (
        <p>{said}</p>
      ) : (
        <>
          <p className="text-theme-danger-text" data-code={failed.code}>
            {failed.text}
          </p>
          <button
            type="button"
            className="min-h-11 min-w-11 text-blue-800 underline"
            onClick={onRetry}
            data-testid={`${testId}.retry`}
          >
            {t('lists.retry')}
          </button>
        </>
      )}
    </div>
  );
}

/** How far the search of a task list went; nothing while its first step loads (`quiet`). */
export function ScanStatus({ scan, quiet = true }: { readonly scan: SearchScan; readonly quiet?: boolean }) {
  const { t, locale } = useI18n();
  if (quiet && scan.loading) return null;
  if (!scan.hasMore && !scan.failed) return <ScanWords said={t('tasks.search.scanned-all')} />;
  const scanned = formatNumber(scan.scanned, locale);
  return (
    <ScanWords
      said={
        scan.total === null
          ? t('tasks.search.scanned', { scanned })
          : t('tasks.search.scanned-of', { scanned, total: formatNumber(scan.total, locale) })
      }
      failed={scan.failed ? { text: t('lists.failed'), code: 'unavailable' } : null}
      onRetry={scan.again}
    />
  );
}

/** The state filter of a task list. */
export function StateFilter({ value, onChange }: { value: string | null; onChange: (state: string | null) => void }) {
  const { t } = useI18n();
  const id = useId();
  return (
    <div className="flex items-center gap-2">
      <label htmlFor={id} className="text-sm">
        {t('tasks.filter.label')}
      </label>
      <select
        id={id}
        className="min-h-11 rounded border border-gray-300 px-2"
        value={value ?? ''}
        onChange={(event) => onChange(event.target.value === '' ? null : event.target.value)}
        data-testid="tasks.filter"
      >
        <option value="">{t('tasks.filter.all')}</option>
        {TASK_STATES.map((name) => (
          <option key={name} value={name}>
            {t(`tasks.state.${name}`)}
          </option>
        ))}
      </select>
    </div>
  );
}

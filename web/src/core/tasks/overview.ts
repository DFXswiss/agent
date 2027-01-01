// The task overview of an organization (KOR-32, route `/o/:org/tasks`): every task of the workgroups the user can
// read, newest activity first. The overview reads the hub's lists per workgroup (`GET /v1/workgroups/{wg}/tasks`, right
// `wg:read`): it loads the list of each readable workgroup – the readable set comes from the verified
// membership log, a workgroup the user cannot read is never requested – and merges them (k-way merge):
//
// - Every workgroup list is ordered by latest activity (`order=activity`) and paged with its own cursor; the lists are
//   the same store lists as the task list of a single workgroup (`core/tasks/list.ts`), one per workgroup and state.
// - A merged row is shown only when no unloaded row of another list can come before it: the cut-off is the newest
//   "last loaded row" among the lists that have a further page. Rows below it wait for those pages, so paging never
//   shows a row in the wrong place and never skips one.
// - Reading on loads the next page of the list that holds the cut-off (the binding list) until at least one page more
//   of merged rows is shown or no list has a further page.
// - The title search runs in the browser over the merged rows, because titles are encrypted; so do the GitHub
//   organisation and repository of a captured task (sealed in its `task.meta`, ADR-107 section 2). Status, urgency,
//   person, topic and "My tasks" (the tasks the reader created or is assigned to) are hub filters (the list key,
//   `filters.ts`): the hub lists and counts them completely.
import { type OrgState, WG } from '../log/state';
import { workgroupOrder } from '../org/members';
import { type TaskList, taskList, type TaskRow, type TasksState } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { selectTitle } from './directory';
import { stripped } from './fields';
import { comesAfter, orderOf } from './filters';
import { selectMeta } from './tickets';
import { loadTasks, PAGE_SIZE } from './list';
import { type ColumnFilter, matchesColumns, searchText } from './table';
import type { TasksContext } from './pull';
import { matches, passedOver, type Reader, type ResolvedNode, type ResolvedOrder, sortRows } from '../query/plan';
import { itemOf } from '../query/search';

/** The workgroups of `org` whose tasks `user` can read (default first, then active, then archived; verified log). */
export function readableWorkgroups(state: OrgState, user: string): string[] {
  return workgroupOrder(state).filter((wg) => state.canRead(user, WG, wg));
}

export interface OverviewQuery {
  readonly org: string;
  /** The workgroups to merge (readable ones only, see `readableWorkgroups`). */
  readonly wgs: readonly string[];
  /** The hub filters as a list key (`filters.ts`: the state alone, or with the ticket fields and "My tasks"; null:
   * every task). */
  readonly state: string | null;
  /** Title search (case-insensitive part of the title; empty: no search). */
  readonly search: string;
  /** GitHub organisation of the sealed `task.meta` (case-insensitive, whole login; empty or absent: any; ADR-107). */
  readonly githubOrg?: string;
  /** Repository `owner/name` of the sealed `task.meta` (case-insensitive, whole name; empty or absent: any). */
  readonly githubRepo?: string;
  /** Filters of sealed columns: labels, custom fields, the table's text filters (ADR-455; `table.ts`). */
  readonly columns?: readonly ColumnFilter[];
  /** The part of a query the browser evaluates over the loaded rows (ADR-906 section 6, WM-11; `core/query/search.ts`):
   * its condition and its order, for the reader; the hub part is in the list key (`state`). */
  readonly query?: OverviewQueryPart | null;
}

/** The browser's part of a query of the query language. */
export interface OverviewQueryPart {
  readonly where: ResolvedNode | null;
  readonly order: readonly ResolvedOrder[];
  readonly reader: Reader;
}

/** Whether the browser-side filters of `query` are set (search, GitHub organisation or repository, columns). */
export const clientFiltered = (
  query: Pick<OverviewQuery, 'search' | 'githubOrg' | 'githubRepo' | 'columns' | 'query'>,
): boolean =>
  stripped(query.search) !== '' ||
  stripped(query.githubOrg ?? '') !== '' ||
  stripped(query.githubRepo ?? '') !== '' ||
  (query.columns ?? []).length > 0 ||
  (query.query != null && query.query.where !== null);

export interface Overview {
  /** `loading` while a list has not answered its first page yet. */
  readonly status: 'loading' | 'ready';
  /** The rows in merged order up to the cut-off, before the browser-side filters (titles are pulled for these). */
  readonly merged: readonly TaskRow[];
  /** The rows to show: `merged` after the browser-side filters (the title search and the sealed columns). */
  readonly rows: readonly TaskRow[];
  /** A list has a further page (the binding list, null if none). */
  readonly binding: string | null;
  /** A list is loading (first or further page). */
  readonly busy: boolean;
  /** The workgroups whose list failed, with the error code of the first one. */
  readonly failed: readonly string[];
  readonly code: string | null;
  /** Rows of `merged` a query passed over because a field it reads is locked for the reader (`passedOver`): whether
   * they belong to the result is unknown (ADR-906 section 6); 0 without a query. */
  readonly locked?: number;
}

/** A list that has not answered its first page yet. */
const pending = (list: TaskList): boolean =>
  list.status === 'idle' || (list.status === 'loading' && list.ids.length === 0 && list.nextBefore === null);

export { searchText };

/** The overview of `query` in `state` (pure; `selectOverview` memoizes it for React). */
export function overview(state: StoreState, query: OverviewQuery): Overview {
  const tasks: TasksState = state.tasks;
  const order = orderOf(query.state);
  const after = (a: TaskRow, b: TaskRow): boolean => comesAfter(order, a, b);
  const lists = query.wgs.map((wg) => taskList(tasks, wg, query.state));
  const failed = lists.filter((list) => list.status === 'error');
  const busy = lists.some((list) => list.status === 'loading');
  const base = { busy, failed: failed.map((list) => list.wg), code: failed[0]?.code ?? null };
  if (lists.some(pending)) return { status: 'loading', merged: [], rows: [], binding: null, ...base };
  // the cut-off: the newest last row among the lists with a further page (a list without rows binds everything)
  let binding: TaskList | null = null;
  let cut: TaskRow | null = null;
  for (const list of lists) {
    if (list.nextBefore === null) continue;
    const last = list.ids.length === 0 ? null : tasks.tasks[list.ids.at(-1)!]!;
    if (binding === null || (cut !== null && (last === null || after(cut, last)))) {
      binding = list;
      cut = last;
    }
  }
  const all = lists.flatMap((list) => list.ids.map((id) => tasks.tasks[id]!));
  const sorted = all.sort((a, b) => (after(a, b) ? 1 : -1));
  const merged = binding === null ? sorted : cut === null ? [] : sorted.filter((row) => !after(row, cut));
  const needle = searchText(query.search);
  const org = stripped(query.githubOrg ?? '').toLowerCase();
  const repo = stripped(query.githubRepo ?? '').toLowerCase();
  const rows = merged.filter((row) => {
    if (org !== '' || repo !== '') {
      const meta = selectMeta(row.wg_id, row.task_id)(state);
      if (org !== '' && meta?.github_org.toLowerCase() !== org) return false;
      if (repo !== '' && meta?.github_repo.toLowerCase() !== repo) return false;
    }
    if (!matchesColumns(state, row, query.columns ?? [])) return false;
    if (needle === '') return true;
    const title = selectTitle(row.wg_id, row.task_id, row.title_event_id)(state);
    return title.status === 'verified' && searchText(title.text).includes(needle);
  });
  const part = query.query ?? null;
  if (part === null) return { status: 'ready', merged, rows, binding: binding?.wg ?? null, ...base };
  // the browser's part of a query: its condition and its order over the rows, as the hub's rule says
  const items = rows.map((row) => ({ row, item: itemOf(state, row) }));
  const kept = items.filter(({ item }) => matches(part.where, item, part.reader));
  const locked = items.filter(({ item }) => passedOver(part.where, item, part.reader)).length;
  const byRow = new Map(kept.map(({ row, item }) => [item, row] as const));
  const ordered =
    part.order.length === 0
      ? kept.map(({ row }) => row)
      : sortRows(
          kept.map(({ item }) => item),
          part.order,
        ).map((item) => byRow.get(item)!);
  return { status: 'ready', merged, rows: ordered, binding: binding?.wg ?? null, locked, ...base };
}

/** `entries` of rows of an overview in the order the hub sends those rows (`merged`), whatever order or groups they are
 *  shown in: the rows of a further page stand behind all others there. `task` names the task of an entry. */
export function inHubOrder<T>(
  entries: readonly T[],
  merged: readonly TaskRow[],
  task: (entry: T) => string,
): readonly T[] {
  const places = new Map(merged.map((row, index) => [row.task_id, index]));
  return [...entries].sort((a, b) => places.get(task(a))! - places.get(task(b))!);
}

const same = (a: readonly TaskRow[], b: readonly TaskRow[]): boolean =>
  a.length === b.length && a.every((row, index) => row === b[index]);

/**
 * A selector of the overview that returns the same object while nothing it shows changed (React's `useStore` needs
 * stable snapshots); create it once per query.
 */
export function selectOverview(query: OverviewQuery): (state: StoreState) => Overview {
  let last: Overview | null = null;
  return (state) => {
    const next = overview(state, query);
    const unchanged =
      last !== null &&
      last.status === next.status &&
      last.binding === next.binding &&
      last.busy === next.busy &&
      last.code === next.code &&
      last.failed.join() === next.failed.join() &&
      last.locked === next.locked &&
      same(last.merged, next.merged) &&
      same(last.rows, next.rows);
    if (!unchanged) last = next;
    return last!;
  };
}

/** Loads the first page of every list (`refresh`: again after a reconnect, keeping further pages; KOR-11). The first
 *  `size` merged rows need no more than `size` rows of each list. */
export async function loadOverview(
  context: TasksContext,
  wgs: readonly string[],
  state: string | null,
  refresh = false,
  size = PAGE_SIZE,
): Promise<void> {
  await Promise.all(wgs.map((wg) => loadTasks(context, wg, state, false, refresh, size)));
}

/**
 * Loads further pages of the binding list until one page more of merged rows is shown, no list has a further page,
 * or a load brings nothing (a failure, or a load already running).
 */
export async function loadOverviewMore(context: TasksContext, query: OverviewQuery): Promise<void> {
  const target = overview(context.store.getState(), query).merged.length + PAGE_SIZE;
  for (;;) {
    const now = overview(context.store.getState(), query);
    if (now.binding === null || now.merged.length >= target) return;
    const rows = await loadTasks(context, now.binding, query.state, true);
    if (rows.length === 0) return;
  }
}

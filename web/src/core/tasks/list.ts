// The task list of a workgroup (06-web.md section 5.1, 03-api.md section 4.6): `GET /v1/workgroups/{wg}/tasks`
// newest first by latest activity (`order=activity`, KOR-32) with optional hub filters (state and the ticket fields of
// ADR-107, `filters.ts`; `filter` is the list's key), page by page (`before` = the previous page's `next_before`, infinite
// scroll). Rows enter the `tasks` slice, the attention record each row carries (the hub's state of the row,
// contracts/changes/ATTENTION-STATE.md) the `attention` slice; later changes arrive as `task` and `attention` frames
// and move rows between the loaded lists.
// The list of a whole organization (`orgScope`) is the same list over every workgroup the reader reads, from one read
// of the hub (`GET /v1/orgs/{org}/tasks`, contracts/changes/org-tasks-list.md), whose only order is the latest
// activity: a page that shows the first tasks of an organization reads just these, not some of every workgroup.
// Titles are encrypted: `titles` pulls the `task.meta` events of tasks whose title is not in the store yet (newest
// pages per workgroup, bounded per call).
import { eventsBefore, NEWEST, PAGE_MAX } from '../net/pages';
import { setPage } from '../store/slices/pages';
import { isAttentionRow, putAttentionRows } from '../store/slices/attention';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import {
  isTaskRow,
  listFailed,
  listKey,
  listLoading,
  listPage,
  scopeOrg,
  type TaskList,
  type TaskRow,
  taskList,
  type TasksState,
} from '../store/slices/tasks';
import type { Store, StoreState } from '../store/store';
import { type PagedList, pagesKey } from './paged-list';
import type { TasksContext } from './pull';
import { selectTitle, TITLE_KIND } from './directory';
import { filterParams } from './filters';
import { sendErrorCode } from './send';
import { putListReaders } from '../work/reader';
import { readWithZone } from '../work/zone';

/** Rows per page (the hub's default list size, 03-api.md section 1). */
export const PAGE_SIZE = 50;

/** A row of the list as the hub sends it: the task row with its attention record (null while the hub has none). */
type ListedRow = TaskRow & { readonly attention?: unknown };

const NO_ROWS: readonly TaskRow[] = [];
const rowsCache = new WeakMap<TaskList, { readonly tasks: TasksState['tasks']; readonly rows: readonly TaskRow[] }>();

/** The rows of a list in its order (the same array while neither the list nor the rows changed). */
export const selectListRows =
  (wg: string, filter: string | null) =>
  (state: StoreState): readonly TaskRow[] => {
    const list = taskList(state.tasks, wg, filter);
    if (list.ids.length === 0) return NO_ROWS;
    const cached = rowsCache.get(list);
    if (cached !== undefined && cached.tasks === state.tasks.tasks) return cached.rows;
    const rows = list.ids.map((id) => state.tasks.tasks[id]!);
    rowsCache.set(list, { tasks: state.tasks.tasks, rows });
    return rows;
  };

/**
 * The request target of a page of a workgroup's list, or of an organization's (`orgScope`); `tz` the reader's time zone
 * of the readers the page brings (`core/work/zone.ts`), named only while the hub has work management on; `size` the
 * rows of the page.
 */
export function listTarget(
  wg: string,
  filter: string | null,
  before: string | null,
  tz: string | null = null,
  size = PAGE_SIZE,
): string {
  const params = new URLSearchParams();
  filterParams(filter, params);
  if (before !== null) params.set('before', before);
  params.set('limit', String(size));
  const org = scopeOrg(wg);
  // the order of the key (ADR-108 section 2), else the latest activity (KOR-32); the organization's list has that one
  if (org === null && !params.has('order')) params.set('order', 'activity');
  if (tz !== null) params.set('tz', tz);
  if (org !== null) return `/v1/orgs/${encodeURIComponent(org)}/tasks?${params.toString()}`;
  return `/v1/workgroups/${encodeURIComponent(wg)}/tasks?${params.toString()}`;
}

/** The newest running read of a list, without a refresh that runs beside it: the rows it asked for, `Infinity` for a
 *  further page, which only a list that has its first one reads. */
interface ListRead {
  readonly generation: number;
  readonly size: number;
}

const listReads = new WeakMap<Store, Map<string, ListRead>>();

/**
 * Loads the first page (`more` false) or the next page of a list; a list that is loading, or that has no further
 * page, is left alone. Failures are recorded in the list (`status: error`, `code`), never thrown. `refresh` (after a
 * reconnect or resync of the live channel, KOR-11) loads the first page again even while another load runs (that one
 * may have been answered before the lost frames) and keeps the further pages already loaded and the list's state: a
 * failure leaves the rows as they are for the next round. `size` is the rows of the page: a page that shows only the
 * first rows of a list loads no more than these. A first page of more rows than the running read asked for is loaded at
 * once and takes that read's place, whose answer is then dropped: a list opened meanwhile never stays at the few rows.
 * A refresh of more rows does the same and is the first load then, so its failure is the list's.
 */
export async function loadTasks(
  context: TasksContext,
  wg: string,
  filter: string | null,
  more = false,
  refresh = false,
  size = PAGE_SIZE,
): Promise<readonly TaskRow[]> {
  const { store } = context;
  const list = taskList(store.getState().tasks, wg, filter);
  const generation = store.generation;
  const key = listKey(wg, filter);
  const reads = listReads.get(store) ?? new Map<string, ListRead>();
  listReads.set(store, reads);
  const running = reads.get(key);
  const larger = !more && running !== undefined && running.generation === generation && running.size < size;
  if (!refresh && ((list.status === 'loading' && !larger) || (more && list.nextBefore === null))) return [];
  const read: ListRead = { generation, size: more ? Infinity : size };
  // a refresh runs beside the other reads, unless it takes the place of a smaller one
  const beside = refresh && !larger;
  if (!beside) {
    reads.set(key, read);
    listLoading(store, wg, filter);
  }
  // the answer counts while the store is the same and no newer read took this one's place
  const counts = () => store.generation === generation && (beside || reads.get(key) === read);
  try {
    const before = more ? list.nextBefore : null;
    const body = await readWithZone(store.getState(), (tz) =>
      context.client.request('GET', listTarget(wg, filter, before, tz, size)),
    );
    const valid =
      isRecord(body) &&
      Array.isArray(body.tasks) &&
      body.tasks.every(isTaskRow) &&
      (body.next_before === null || typeof body.next_before === 'string');
    if (!valid) throw new HubError('unavailable', 200);
    if (!counts()) return [];
    // each row brings its attention record (the hub's state of the row): it enters the `attention` slice, where
    // live frames keep it current; the task row is kept without it
    const listed = body.tasks as ListedRow[];
    const rows = listed.map(({ attention: _attention, ...row }): TaskRow => row);
    const records = listed.flatMap(({ attention, task_id, org_id }) =>
      isAttentionRow(attention) && attention.task_id === task_id ? [{ org: org_id, row: attention }] : [],
    );
    for (const org of new Set(records.map((record) => record.org))) {
      putAttentionRows(
        store,
        org,
        records.filter((record) => record.org === org).map((record) => record.row),
      );
    }
    listPage(store, { wg, state: filter, rows, nextBefore: body.next_before as string | null, first: !more, refresh });
    // the per-reader object of each row (work management, ADR-906 section 11; absent while the switch is off)
    putListReaders(
      store,
      body,
      rows.map((row) => row.task_id),
    );
    return rows;
  } catch (error) {
    if (counts() && !beside) listFailed(store, wg, filter, sendErrorCode(error));
    return [];
  } finally {
    if (reads.get(key) === read) reads.delete(key);
  }
}

/** Older `task.meta` pages one `titles` call reads per workgroup at most (ADR-086: bounded, never every page). */
export const TITLE_PAGES = 10;

/** A task whose title is wanted. */
export type TitleTarget = Pick<TaskRow, 'org_id' | 'wg_id' | 'task_id' | 'title_event_id'>;

/** The workgroups whose events could not be read, each with the code of its failure. */
export type FailedPulls = ReadonlyMap<string, string>;

interface TitleQueue {
  readonly generation: number;
  /** The running read (reads of one workgroup run one after another). */
  tail: Promise<void>;
}

const titleQueues = new WeakMap<Store, Map<string, TitleQueue>>();

/** The paged list of a workgroup's title events (its `before` in the `pages` slice is where the next read goes on). */
export const titleList = (org: string, wg: string): PagedList => ({ org, scope: wg, query: { kinds: [TITLE_KIND] } });

/**
 * Pulls the title events of tasks whose title is not in the store, once per list (ADR-086 section 1): per workgroup
 * the `task.meta` pages newest first, continuing where the previous call stopped, while a wanted title is missing –
 * at most `TITLE_PAGES` pages per call, never the same page twice in a row, never a pull per row. Where the next read
 * goes on is the list's `before` in the `pages` slice: the event store raises it above an evicted title
 * (`slices/events.ts`), so an evicted title is read again. Later titles arrive over the live channel. Failed pulls only
 * leave titles missing (the deterministic title is shown); the answer names them for a page that has to say so.
 */
export function titles(context: TasksContext, rows: readonly TitleTarget[]): Promise<FailedPulls> {
  return pullMissing(
    context,
    rows,
    titleList,
    (row, state) => selectTitle(row.wg_id, row.task_id, row.title_event_id)(state).status === 'missing',
    TITLE_PAGES,
  );
}

/**
 * The reading of `titles` for any task-level kind: per workgroup the pages of the list `listOf(org, wg)` newest first,
 * continuing where the previous call stopped, while `missing` is true for a row of the workgroup – at most `pages`
 * pages per call. Reads of one list run one after another. A failed read never throws: the answer names its workgroup.
 */
export async function pullMissing(
  context: TasksContext,
  rows: readonly TitleTarget[],
  listOf: (org: string, wg: string) => PagedList,
  isMissing: (row: TitleTarget, state: StoreState) => boolean,
  pages: number,
): Promise<FailedPulls> {
  const { store } = context;
  const missing = (wg: string) => rows.some((row) => row.wg_id === wg && isMissing(row, store.getState()));
  // the workgroups with a missing row in one pass over the rows: asking `missing` per row walked every row again for
  // each row, quadratic in the list (1500 listed tasks: over two million checks on every batch of live frames, KOR-39)
  const scopes = new Map<string, string>();
  const state = store.getState();
  for (const row of rows) if (!scopes.has(row.wg_id) && isMissing(row, state)) scopes.set(row.wg_id, row.org_id);
  const queues = titleQueues.get(store) ?? new Map<string, TitleQueue>();
  titleQueues.set(store, queues);
  const failed = new Map<string, string>();
  await Promise.all(
    [...scopes].map(([wg, org]) => {
      const list = listOf(org, wg);
      const key = pagesKey(list);
      let queue = queues.get(key);
      if (queue === undefined || queue.generation !== store.generation) {
        queue = { generation: store.generation, tail: Promise.resolve() };
        queues.set(key, queue);
      }
      const current = queue;
      // where the next read goes on: NEWEST before the first, null when every page was read
      const next = (): number | null => {
        const page = store.getState().pages[key];
        return page === undefined ? NEWEST : page.before;
      };
      current.tail = current.tail
        .then(async () => {
          let last: number | null = null;
          for (let page = 0; page < pages && next() !== null && missing(wg); page += 1) {
            const before = next()!;
            // back at the page this call just read: the store evicted that page's own events again (it cannot hold
            // them with what it holds), so a further read makes no progress; a later call reads them again
            if (before === last) break;
            last = before;
            const read = await eventsBefore(context.client, wg, list.query, before, PAGE_MAX);
            if (store.generation !== current.generation) return;
            // the cursor moves on before the events arrive (an eviction meanwhile raises it again)
            const known = store.getState().pages[key];
            if (known === undefined || known.before === before) {
              setPage(store, key, { status: 'ready', list: { scope: wg, query: list.query }, before: read.nextBefore });
            }
            await context.ingest(org, wg, read.events);
          }
        })
        .catch((error: unknown) => {
          failed.set(wg, sendErrorCode(error));
        });
      return current.tail;
    }),
  );
  return failed;
}

/** Whether the title of a task may still be read: the store has none, and the title pages of its workgroup are not read
 *  to their end. */
export const titleUnread = (state: StoreState, row: TitleTarget): boolean =>
  selectTitle(row.wg_id, row.task_id, row.title_event_id)(state).status === 'missing' &&
  state.pages[pagesKey(titleList(row.org_id, row.wg_id))]?.before !== null;

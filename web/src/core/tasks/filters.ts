// The hub-side filters of a task list (03-api.md section 4.6, ADR-107 section 5): the state (06-web.md section 5.1)
// and the ticket fields status, urgency, person (`assignee`: a user ID or `none`) and topic (a topic ID or `none`) of
// `GET /v1/workgroups/{wg}/tasks`. A list of the `tasks` slice is keyed by one text (`filterKey`): null for every task,
// the state alone for a state filter (the key of before), else the query of the set filters in a fixed order. Changed
// rows are placed into the loaded lists whose filter they match (`matchesFilter`). "My tasks" (`mine=1`) is a hub
// filter too: the hub applies it for the reader of the request, completely, and counts the same set. "Only open tasks"
// (`open`) is the hub's query of the open statuses (`OPEN_QUERY`). One task state of the design DFX Work (`work_state`,
// DFX-WORK-STATES) is the hub's query `work_state`, "Finished today" its query `done_today` of the list (the counters
// take no `done_today`: `countsTarget` leaves it out). No runtime imports: the store slice uses it.
import type { TaskRow } from '../store/slices/tasks';

/** The filters the hub applies; null or absent: not filtered. `order` is the list's order (ADR-108 section 2;
 * absent: latest activity). */
export interface HubFilter {
  readonly state?: string | null;
  readonly status?: string | null;
  readonly urgency?: string | null;
  readonly assignee?: string | null;
  readonly topic?: string | null;
  /** The situation of the open tasks (HOT-53: `answer`, `person`, `merge`, `decision`, `stuck`, `result`, `todo`,
   * `working`): the start page's tiles, read by the hub from the tasks' attention records (query `situation`). */
  readonly overview?: string | null;
  /** "My tasks" (`MINE`: the tasks the reader created or is assigned to; the hub's query `mine=1`, which resolves the
   * reader from the signed request - the key never names a person). */
  readonly mine?: string | null;
  /** Only the open tasks (`OPEN`: status `todo` or `inProgress`; the hub's query `OPEN_QUERY`, 06-web.md section 5.1a,
   * only while the hub has `work_management` on). */
  readonly open?: string | null;
  /** One of the five task states of the design DFX Work (`WORK_STATES` of `./workStates`: `merge`, `waiting`,
   * `working`, `noagent`, `done`; DFX-WORK-STATES): the hub's query `work_state`, read from the tasks' attention
   * records, so the list holds exactly the tasks `by_work_state` counts for it. */
  readonly work_state?: string | null;
  /** "Finished today" (DFX-WORK-STATES): the zone of the reader's day (`UTC`, `Europe/Zurich`), the hub's query
   * `done_today`: only the tasks closed since the start of that day, exactly those `done_today` of the counters
   * counts in the same zone (`withDoneToday` of `./workStates`). */
  readonly done_today?: string | null;
  /** The hub part of a query of the query language (ADR-906 section 6, WM-11): the JSON text `{"where": …}` of IDs,
   * codes, numbers and days (`core/query/search.ts`), never the text of the query; with "only open tasks" the hub gets
   * both as one tree (`filterParams`). Only the hub knows which rows such a list holds (`hubDecides`). */
  readonly query?: string | null;
  readonly order?: string | null;
}

const NAMES = [
  'state',
  'status',
  'urgency',
  'assignee',
  'topic',
  'overview',
  'mine',
  'open',
  'work_state',
  'done_today',
  'query',
  'order',
] as const;

/** The value of `mine` in a filter ("My tasks" is on). */
export const MINE = '1';

/** The value of `open` in a filter: only the open tasks. */
export const OPEN = '1';

/** The hub part of a query (`query`, ADR-906 section 6) of "only open tasks": status `todo` or `inProgress`. */
export const OPEN_QUERY = JSON.stringify({ where: { field: 'status', op: 'in', values: ['todo', 'inProgress'] } });

/** The list key `key` with "only open tasks" set (`open`) or as it is. */
export const withOpen = (key: string | null, open: boolean): string | null =>
  open ? filterKey({ ...parseFilter(key), open: OPEN }) : key;

/** The list key `key` with the hub part of a query (`query`, the JSON text of its tree; null: as it is). */
export const withQuery = (key: string | null, query: string | null): string | null =>
  query === null ? key : filterKey({ ...parseFilter(key), query });

/** The situations of the open tasks, the tiles of the start page (HOT-53, `agent_hub.attention.derive.SITUATIONS`). */
export const OVERVIEWS = [
  'answer',
  'person',
  'merge',
  'decision',
  'stuck',
  'paused',
  'result',
  'todo',
  'working',
] as const;
export type Overview = (typeof OVERVIEWS)[number];

/**
 * The two overviews of the open tasks that are no situation (`waiting` and `no_agent` span several; `working` is both):
 * a saved view's `overview` may name them (the contract's closed list is the three overviews and the situations,
 * ADR-455 section 6), and the hub reads them as its query `overview`.
 */
export const COARSE = ['waiting', 'no_agent'] as const;

/**
 * Whether only the hub knows which rows the list of `key` holds: a list filtered by the overview or the task state -
 * a row does not carry its attention record -, or "My tasks", whose tasks the hub chooses for the reader of the request (the owner or
 * the person is the reader or an agent account of the reader); the client never works that out from a row (KONZEPT
 * E-58). A changed row is not moved into such a list here: it keeps the rows it holds, takes no new one from a frame
 * and loads again instead (`TaskTable`).
 */
export const hubDecides = (key: string | null): boolean => {
  const filter = parseFilter(key);
  return (
    filter.overview != null ||
    filter.mine != null ||
    filter.work_state != null ||
    filter.done_today != null ||
    filter.query != null
  );
};

/** The consumption figures a task list orders by, the largest first (ADR-477 sections 4 and 7): a row of such a list
 * carries them as `consumption`. */
export const FIGURE_ORDERS = ['tokens', 'value', 'core_time', 'memory_peak', 'runtime', 'equivalent'] as const;

/** The orders of a task list: latest activity (the default), newest creation, most urgent first, or a consumption
 * figure. */
export const ORDERS = ['activity', 'created', 'urgency', ...FIGURE_ORDERS] as const;
export type Order = (typeof ORDERS)[number];

/** The order of a list key (latest activity when it names none or an unknown one). */
export const orderOf = (key: string | null): Order => {
  const order = parseFilter(key).order;
  return (ORDERS as readonly string[]).includes(order ?? '') ? (order as Order) : 'activity';
};

/** A consumption figure of a row (-1 when it carries none or it was never measured, so it comes last, as the hub
 * orders it). */
export function figureOf(row: TaskRow, figure: string): number {
  const figures = row.consumption;
  const value = typeof figures === 'object' && figures !== null ? (figures as Record<string, unknown>)[figure] : null;
  return typeof value === 'number' ? value : -1;
}

/** "No person", "no topic". */
export const NONE = 'none';

/** The key of a filter (module comment). */
export function filterKey(filter: HubFilter): string | null {
  const set = NAMES.filter((name) => filter[name] != null && filter[name] !== '');
  if (set.length === 0) return null;
  if (set.length === 1 && set[0] === 'state') return filter.state!;
  const params = new URLSearchParams();
  for (const name of set) params.set(name, filter[name]!);
  return params.toString();
}

/** The filter of a key (`filterKey`'s inverse). */
export function parseFilter(key: string | null): HubFilter {
  if (key === null) return {};
  if (!key.includes('=')) return { state: key };
  const params = new URLSearchParams(key);
  return Object.fromEntries(
    NAMES.flatMap((name): [string, string][] => (params.has(name) ? [[name, params.get(name)!]] : [])),
  ) as HubFilter;
}

/** The status of a row: the hub's, or derived from the state for an older hub (closed: completed). */
export function rowStatus(row: TaskRow): string {
  if (row.status === 'todo' || row.status === 'inProgress' || row.status === 'completed') return row.status;
  return row.state === 'closed' ? 'completed' : 'inProgress';
}

/** Whether a row belongs to the list of `key`, as far as the row says it: the overview and "My tasks" are the hub's
 * alone (`hubDecides`). */
export function matchesFilter(key: string | null, row: TaskRow): boolean {
  const filter = parseFilter(key);
  const id = (value: string | null | undefined, wanted: string) => (wanted === NONE ? value == null : value === wanted);
  return (
    (filter.state == null || filter.state === row.state) &&
    (filter.status == null || filter.status === rowStatus(row)) &&
    (filter.open == null || rowStatus(row) !== 'completed') &&
    (filter.urgency == null || filter.urgency === (row.urgency ?? 'normal')) &&
    (filter.assignee == null || id(row.assignee_id, filter.assignee)) &&
    (filter.topic == null || id(row.topic_id, filter.topic))
  );
}

/** The query parameters of a filter key for `GET /v1/workgroups/{wg}/tasks` (the order only with `withOrder`). */
export function filterParams(key: string | null, params: URLSearchParams, withOrder = true): void {
  const filter = parseFilter(key);
  for (const name of NAMES) {
    const value = filter[name];
    // the situation of the open tasks is the hub's query parameter `situation` (HOT-53); one of the three overviews a
    // view may keep (the agent tool's `--overview waiting|no-agent`, `view_filters.overview`) its parameter `overview`
    const hub =
      name !== 'overview' ? name : (COARSE as readonly string[]).includes(value ?? '') ? 'overview' : 'situation';
    // "only open tasks" and the hub part of a query are the hub's one parameter `query` (`hubQueryOf`)
    if (name === 'open' || name === 'query') continue;
    if (value != null && (withOrder || name !== 'order')) params.set(hub, value);
  }
  // a count has no order: the hub refuses a counter request whose query names one (`/query/order`)
  const query = hubQueryOf(filter, withOrder);
  if (query !== null) params.set('query', query);
}

/** The value of a JSON text, null for a text that is none. */
function jsonOf(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

/**
 * The hub's parameter `query` of a filter: "only open tasks" (`OPEN_QUERY`), the hub part of a query, or both as one
 * tree (`AND` of the two conditions); null for neither. A query part that is no tree of a condition is left out (the
 * key is the page's own writing, `core/query/search.ts`). With `withOrder` the query's order goes along (the list); a
 * counter takes none (WM-25).
 */
export function hubQueryOf(filter: HubFilter, withOrder = true): string | null {
  const parts: unknown[] = [];
  let order: unknown = undefined;
  if (filter.open != null) parts.push(JSON.parse(OPEN_QUERY).where);
  if (filter.query != null) {
    const tree = jsonOf(filter.query);
    const where = typeof tree === 'object' && tree !== null ? (tree as { where?: unknown }).where : undefined;
    // the parts of a top-level `AND` stand beside "only open tasks": the tree gets no level deeper than the query's
    const and = typeof where === 'object' && where !== null ? (where as { and?: unknown }).and : undefined;
    if (Array.isArray(and)) parts.push(...(and as unknown[]));
    else if (where !== undefined && where !== null) parts.push(where);
    // the order of the table by values the hub holds (WM-25): the hub orders the list by it
    order = withOrder && typeof tree === 'object' && tree !== null ? (tree as { order?: unknown }).order : undefined;
  }
  const ordered = Array.isArray(order) && order.length > 0;
  if (parts.length === 0 && !ordered) return null;
  return JSON.stringify({
    ...(parts.length > 0 && { where: parts.length === 1 ? parts[0] : { and: parts } }),
    ...(ordered && { order }),
  });
}

/** The order a list key's query names for the hub (`{"field", "dir"}` each; empty without one): the table's order
 *  by values the hub holds (WM-25), which replaces the list's `order` at the hub. */
export function queryOrderOf(key: string | null): readonly { readonly field: string; readonly dir: string }[] {
  const text = parseFilter(key).query;
  const tree = text == null ? null : jsonOf(text);
  const order = typeof tree === 'object' && tree !== null ? (tree as { order?: unknown }).order : undefined;
  return Array.isArray(order) ? (order as { field: string; dir: string }[]) : [];
}

const URGENCY_RANK: Readonly<Record<string, number>> = { low: 0, normal: 1, high: 2, urgent: 3 };

/**
 * Whether row `a` comes after row `b` in the order of `order` (every order descending, the task ID last): the hub's
 * order of each list, so the merge of several lists keeps it.
 */
export function comesAfter(order: Order, a: TaskRow, b: TaskRow): boolean {
  if ((FIGURE_ORDERS as readonly string[]).includes(order)) {
    const delta = figureOf(a, order) - figureOf(b, order);
    return delta < 0 || (delta === 0 && a.task_id < b.task_id);
  }
  const time = (row: TaskRow) => Date.parse(order === 'created' ? row.created_at : row.last_activity_at);
  const rank = (row: TaskRow) => URGENCY_RANK[row.urgency ?? 'normal'] ?? 1;
  const byRank = order === 'urgency' ? rank(a) - rank(b) : 0;
  if (byRank !== 0) return byRank < 0;
  const delta = time(a) - time(b);
  return delta < 0 || (delta === 0 && a.task_id < b.task_id);
}

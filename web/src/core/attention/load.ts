// Loading the situation view (06-web.md section 4.0, 03-api.md section 4.6, ADR-076 section 4):
//
// - `loadGroup` / `loadGroupMore`: the pages of one group (`GET /v1/orgs/{org}/attention?category=…&limit=50`, then
//   `before` = the previous page's `next_before`); "Recently finished" asks for the last 7 days (`since`). A narrowed
//   group (`GroupFilter`) asks for the user's own tasks (`mine=1`, its owner is the signed-in user) and for the records
//   since its bound (`since`). The task rows of a page enter the `tasks` slice like the rows of a task list. Failures are recorded in the group, never thrown. `refresh` (after a reconnect, KOR-11)
//   loads the first page again and keeps the further pages. The list `no_agent` of the start page's overview asks with
//   `overview=no_agent` instead of a category.
// - `refreshSummary`: the counters (`…/attention/summary?since=<local midnight>`), at most once per `SUMMARY_MS` per
//   org: a call inside that time is answered by one load at its end (a burst of frames costs one request a second).
//   `refreshAcross` the same for the counters over every org of the user (`/v1/me/attention/summary?since=<local
//   midnight>`, HOME-TOTALS: the hub sums them; each org's entry also updates its counters).
// - `ensureTask`: the row of a task a live frame named before its row was known (`GET /v1/tasks/{task}`), once per
//   store generation.
// - `loadQuestion`: the operation behind a `question` / `approval` record (its row and its sealed `operation.params`
//   event, `GET /v1/scopes/{wg}/events?kinds=operation.params&task=…&ref=…`), read by the event reader like every
//   event (`core/operations/view.ts` checks it: verified, names the operation, written by the operation's device).
import { formatTime } from '../encoding/time';
import { nextRead } from '../lists/reads';
import { HubError } from '../net/signedFetch';
import { onceShown, pageHidden } from '../net/visibility';
import { loadOperation } from '../operations/load';
import { isRecord } from '../registry';
import {
  attentionGroup,
  type AttentionRow,
  attentionRow,
  failAcross,
  groupFailed,
  type GroupFilter,
  groupLoading,
  groupPage,
  isAcross,
  isSummary,
  kindSituation,
  type ListKind,
  NO_FILTER,
  putAcross,
  putSummary,
} from '../store/slices/attention';
import { isTaskRow, putTasks, type TaskRow } from '../store/slices/tasks';
import { pullOnce, type TasksContext } from '../tasks/pull';
import { loadTask, sendErrorCode } from '../tasks/send';

/** Records per page (the hub's default and the view's step). */
export const PAGE_SIZE = 50;
/** "Recently finished" covers this long (06-web.md section 4.0). */
export const DONE_DAYS = 7;
/** The counters are refetched at most this often (ADR-076 section 4). */
export const SUMMARY_MS = 1000;

const DAY_MS = 86_400_000;

/** Local midnight of the day of `now` (the start of "Finished today"). */
export function localMidnight(now: number): number {
  const date = new Date(now);
  date.setHours(0, 0, 0, 0);
  return date.getTime();
}

/** The request target of a page. */
export function groupTarget(
  org: string,
  category: ListKind,
  before: string | null,
  now: number,
  filter: GroupFilter = NO_FILTER,
): string {
  const situation = kindSituation(category);
  const params = new URLSearchParams(
    category === 'no_agent'
      ? { overview: category }
      : category === 'closed'
        ? { situation: 'closed' }
        : situation !== null
          ? { situation }
          : { category },
  );
  if (filter.owner !== null) params.set('mine', '1');
  const recent = category === 'done' || category === 'closed';
  const since = filter.after ?? (recent ? formatTime(now - DONE_DAYS * DAY_MS) : null);
  if (since !== null) params.set('since', since);
  if (before !== null) params.set('before', before);
  params.set('limit', String(PAGE_SIZE));
  return `/v1/orgs/${encodeURIComponent(org)}/attention?${params.toString()}`;
}

interface Item {
  readonly task: TaskRow;
  readonly attention: AttentionRow;
}

/** A task row with the attention record of that task, null for anything else; words of a newer hub are taken
 *  (`attentionRow`). */
function itemOf(value: unknown): Item | null {
  if (!isRecord(value) || !isTaskRow(value.task)) return null;
  const attention = attentionRow(value.attention);
  return attention?.task_id === value.task.task_id ? { task: value.task, attention } : null;
}

/** The items of an answer (also of `core/attention/steps.ts`), null when one of them is malformed. */
export function itemsOf(values: unknown): Item[] | null {
  if (!Array.isArray(values)) return null;
  const items = values.map(itemOf).filter((item): item is Item => item !== null);
  return items.length === values.length ? items : null;
}

/**
 * Loads the first page (`more` false) or the next page of a group; a group that starts over, or has no further page, is
 * left alone (except for `refresh`). A first page asked for while a further one loads starts the group over, and the
 * answer of the further one is dropped. After a failed first page there is no next one: the records held are older than
 * that read, so the first page is read instead. Returns the number of records the page brought.
 */
export async function loadGroup(
  context: TasksContext,
  org: string,
  category: ListKind,
  more = false,
  refresh = false,
  filter: GroupFilter = NO_FILTER,
): Promise<number> {
  const { store } = context;
  const held = () => attentionGroup(store.getState().attention, org, category, filter);
  const group = held();
  const next = more && !group.stale;
  const busy = group.status === 'loading' && (more || group.stale);
  if (!refresh && (busy || (next && group.nextBefore === null))) return 0;
  const generation = store.generation;
  const read = next || refresh ? group.read : nextRead();
  /** Whether a sign-out came, or the group started over, since this page was asked for. */
  const outdated = () => store.generation !== generation || held().read !== read;
  if (!refresh) groupLoading(store, org, category, filter, next ? null : read);
  try {
    const target = groupTarget(org, category, next ? group.nextBefore : null, context.now(), filter);
    const body = await context.client.request('GET', target);
    const found = isRecord(body) ? itemsOf(body.items) : null;
    const valid = isRecord(body) && (body.next_before === null || typeof body.next_before === 'string');
    if (found === null || !valid) throw new HubError('unavailable', 200);
    if (outdated()) return 0;
    // a hub must not slip another org's task into the list
    const items = found.filter((item) => item.task.org_id === org);
    putTasks(
      store,
      items.map((item) => item.task),
    );
    const rows = items.map((item) => item.attention);
    const nextBefore = body.next_before as string | null;
    // a refresh answers a first read that still loads as well, so that one says nothing any more
    const ended = refresh && held().stale ? nextRead() : read;
    groupPage(store, { org, category, filter, rows, nextBefore, first: !next, refresh, read: ended });
    return rows.length;
  } catch (error) {
    if (!refresh && !outdated()) groupFailed(store, org, category, sendErrorCode(error), filter);
    return 0;
  }
}

/** The next page of a group (no-op while it loads or has no further page), or its first page again where that failed. */
export const loadGroupMore = (
  context: TasksContext,
  org: string,
  category: ListKind,
  filter: GroupFilter = NO_FILTER,
): Promise<number> => loadGroup(context, org, category, true, false, filter);

/** Loads the counters now; failures leave the old ones. */
export async function loadSummary(context: TasksContext, org: string): Promise<void> {
  const generation = context.store.generation;
  const since = formatTime(localMidnight(context.now()));
  const params = new URLSearchParams({ since });
  try {
    const body = await context.client.request(
      'GET',
      `/v1/orgs/${encodeURIComponent(org)}/attention/summary?${params.toString()}`,
    );
    if (isSummary(body) && context.store.generation === generation) putSummary(context.store, org, body);
  } catch {
    // the counters stay as they were; the next change or reconnect asks again
  }
}

interface Throttle {
  last: number;
  timer: ReturnType<typeof setTimeout> | null;
  /** A read deferred while the tab is hidden (`core/net/visibility.ts`): it runs once the tab is shown. */
  deferred: boolean;
}

const throttles = new WeakMap<object, Map<string, Throttle>>();

/** `load` at most once per `SUMMARY_MS` per `key` (module comment); also the throttle of the re-read of the per-reader
 *  objects (`core/work/refresh.ts`, whose keys never equal an organization ID). */
export function throttled(context: TasksContext, key: string, load: () => Promise<void>): void {
  const byKey = throttles.get(context.store) ?? new Map<string, Throttle>();
  throttles.set(context.store, byKey);
  const throttle = byKey.get(key) ?? { last: -Infinity, timer: null, deferred: false };
  byKey.set(key, throttle);
  if (throttle.timer !== null || throttle.deferred) return;
  const wait = throttle.last + SUMMARY_MS - context.now();
  const run = () => {
    throttle.timer = null;
    if (pageHidden()) {
      // a hidden tab shows no counter: one read once it is shown again, however many changes came meanwhile
      throttle.deferred = true;
      onceShown(() => {
        throttle.deferred = false;
        throttled(context, key, load);
      });
      return;
    }
    throttle.last = context.now();
    void load();
  };
  if (wait <= 0) run();
  else throttle.timer = setTimeout(run, wait);
}

/** The counters of `org`, at most once per `SUMMARY_MS` (module comment). */
export const refreshSummary = (context: TasksContext, org: string): void =>
  throttled(context, org, () => loadSummary(context, org));

/** The reads of the counters over every org per store: how many began, and the newest one that answered or failed. */
const acrossReads = new WeakMap<object, { begun: number; ended: number }>();

/** Loads the counters over every org of the user now; failures leave the old ones, marked (`acrossFailed`). A read that
 *  ends after a later one says nothing any more, neither its answer nor its failure. */
export async function loadAcross(context: TasksContext): Promise<void> {
  const { store } = context;
  const generation = store.generation;
  const reads = acrossReads.get(store) ?? { begun: 0, ended: 0 };
  acrossReads.set(store, reads);
  reads.begun += 1;
  const read = reads.begun;
  const params = new URLSearchParams({ since: formatTime(localMidnight(context.now())) });
  let body: unknown = null;
  // an answer of another form is no answer
  let code = 'unavailable';
  try {
    body = await context.client.request('GET', `/v1/me/attention/summary?${params.toString()}`);
  } catch (failure) {
    code = sendErrorCode(failure);
    // the counters stay as they were; the next change, reconnect or round asks again
  }
  if (store.generation !== generation || read < reads.ended) return;
  reads.ended = read;
  if (isAcross(body)) putAcross(store, body);
  else failAcross(store, code);
}

/** The throttle key of the counters over every org (no org ID is empty). */
const ACROSS = '';

/** The counters over every org of the user, at most once per `SUMMARY_MS` (module comment). */
export const refreshAcross = (context: TasksContext): void => throttled(context, ACROSS, () => loadAcross(context));

const tasks = new WeakMap<object, Map<string, Promise<unknown>>>();

/** The row of `task` once per store generation (a failure is forgotten, so the next caller tries again). */
export function ensureTask(context: TasksContext, task: string): Promise<unknown> {
  const store = context.store;
  const loads = tasks.get(store) ?? new Map<string, Promise<unknown>>();
  tasks.set(store, loads);
  const key = `${store.generation} ${task}`;
  const known = loads.get(key);
  if (known !== undefined) return known;
  const load = loadTask(context, task).catch(() => {
    loads.delete(key);
    return null;
  });
  loads.set(key, load);
  return load;
}

/** The operation of a `question` / `approval` record and its sealed parameters (module comment). */
export async function loadQuestion(context: TasksContext, task: TaskRow, operation: string): Promise<void> {
  await Promise.all([
    loadOperation(context, operation),
    pullOnce(context, task.org_id, task.wg_id, { kinds: ['operation.params'], task: task.task_id, ref: operation }),
  ]);
}

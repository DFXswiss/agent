// The counters of the task dashboard (ADR-108 section 1): per status, per urgency and per situation of the open tasks
// (the start page's tiles, HOT-53: the same numbers there, here and in `task overview`) the number of tasks of the
// readable
// workgroups: of one organization from `GET /v1/orgs/{org}/tasks/counts`, of several from `GET /v1/me/tasks/counts`
// leaving out the organizations not shown (`exclude_org`), which the hub counts (HOME-TOTALS, rule E-58). The hub filters of the list
// apply (state, person, topic; one workgroup); each group of counters ignores its own filter, so a click on a counter
// gives that many rows. The sealed filters (title search, "only mine", GitHub organisation and repository) narrow only
// the list, never the counters.
import { isRecord } from '../registry';
import { HubError } from '../net/signedFetch';
import type { StoreState } from '../store/store';
import { filterParams, type Overview, OVERVIEWS, rowStatus } from './filters';
import type { TasksContext } from './pull';
import { STATUSES, type TaskStatus, URGENCIES, type Urgency } from './tickets';

export interface TaskCounts {
  readonly byStatus: Readonly<Record<TaskStatus, number>>;
  readonly byUrgency: Readonly<Record<Urgency, number>>;
  readonly byOverview: Readonly<Record<Overview, number>>;
  readonly total: number;
}

export const NO_COUNTS: TaskCounts = {
  byStatus: { todo: 0, inProgress: 0, completed: 0 },
  byUrgency: { low: 0, normal: 0, high: 0, urgent: 0 },
  byOverview: { answer: 0, person: 0, merge: 0, decision: 0, stuck: 0, paused: 0, result: 0, todo: 0, working: 0 },
  total: 0,
};

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const countsOf = (value: unknown, names: readonly string[]): Record<string, number> | null =>
  isRecord(value) && names.every((name) => isCount(value[name]))
    ? Object.fromEntries(names.map((name) => [name, value[name] as number]))
    : null;

/** The organizations one `GET /v1/me/tasks/counts` leaves out at most (`exclude_org`, repeated; the hub's
 *  `EXCLUDED_MAX`, `400 request_invalid` beyond). */
export const EXCLUDED_MAX = 100;

/** Whether the counters of `orgs` wait (pending, no request, no error): over several organizations while more than
 *  `EXCLUDED_MAX` are left out, `excluded` (logs not yet verified); they are asked once at most that many remain. */
export const countsPending = (orgs: readonly string[], excluded: readonly string[]): boolean =>
  orgs.length > 1 && excluded.length > EXCLUDED_MAX;

/** The request target of the counters of the shown organizations `orgs` (at least one) for the list key `filter` (and
 *  one workgroup, `wg`, of a single organization): one organization's route, or for several the hub's count over
 *  every organization of the user but the ones not shown, `excluded` (`exclude_org` repeated, at most `EXCLUDED_MAX`:
 *  see `countsPending`; none once every log is verified). */
export function countsTarget(
  orgs: readonly string[],
  filter: string | null,
  wg: string | null,
  excluded: readonly string[] = [],
): string {
  const params = new URLSearchParams();
  if (orgs.length > 1) for (const org of excluded) params.append('exclude_org', org);
  filterParams(filter, params, false);
  if (wg !== null) params.set('wg', wg);
  const target = orgs.length > 1 ? '/v1/me/tasks/counts' : `/v1/orgs/${encodeURIComponent(orgs[0]!)}/tasks/counts`;
  const query = params.toString();
  return query === '' ? target : `${target}?${query}`;
}

/** The counters of the shown organizations as the hub counts them (HOME-TOTALS: the client adds nothing up);
 *  `unavailable` for an answer of another form. */
export async function loadCounts(
  context: Pick<TasksContext, 'client'>,
  orgs: readonly string[],
  filter: string | null,
  wg: string | null,
  excluded: readonly string[] = [],
): Promise<TaskCounts> {
  const body = await context.client.request('GET', countsTarget(orgs, filter, wg, excluded));
  if (!isRecord(body) || !isCount(body.total)) throw new HubError('unavailable', 200);
  const byStatus = countsOf(body.by_status, STATUSES);
  const byUrgency = countsOf(body.by_urgency, URGENCIES);
  // the situations of the open tasks, the start page's tiles (HOT-53)
  const byOverview = countsOf(body.by_situation, OVERVIEWS);
  if (byStatus === null || byUrgency === null || byOverview === null) throw new HubError('unavailable', 200);
  return { byStatus, byUrgency, byOverview, total: body.total } as TaskCounts;
}

/**
 * A selector of what the counters depend on among the loaded rows of the workgroups in `key` (IDs joined by commas):
 * each row's ID, state, status and urgency. A text, so it changes only when a row appears or one of these changes (a
 * live row frame; the task state moves a task between the overviews), and the counters are loaded again then – not on
 * every page of the list.
 */
export function selectCountsSignature(key: string): (state: StoreState) => string {
  const wgs = new Set(key === '' ? [] : key.split(','));
  return (state) =>
    Object.values(state.tasks.tasks)
      .filter((row) => wgs.has(row.wg_id))
      .map((row) => `${row.task_id}:${row.state}:${rowStatus(row)}:${row.urgency ?? 'normal'}`)
      .sort()
      .join();
}

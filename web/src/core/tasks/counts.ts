// The counters of the task dashboard (ADR-108 section 1): per status, per urgency and per situation of the open tasks
// (the start page's tiles, HOT-53: the same numbers there, here and in `task overview`) the number of tasks of the
// readable
// workgroups: of one organization from `GET /v1/orgs/{org}/tasks/counts`, of several from `GET /v1/me/tasks/counts`,
// which the hub sums over every organization of the user (HOME-TOTALS, rule E-57). The hub filters of the list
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

/** The request target of one organization's counters for the list key `filter` (and one workgroup, `wg`), or with
 *  `org` null of the counters over every organization of the user (`wg` null then). */
export function countsTarget(org: string | null, filter: string | null, wg: string | null): string {
  const params = new URLSearchParams();
  filterParams(filter, params, false);
  if (wg !== null) params.set('wg', wg);
  const target = org === null ? '/v1/me/tasks/counts' : `/v1/orgs/${encodeURIComponent(org)}/tasks/counts`;
  const query = params.toString();
  return query === '' ? target : `${target}?${query}`;
}

/** One organization's counters, or with `org` null those over every organization of the user as the hub counts them
 *  (HOME-TOTALS); `unavailable` for an answer of another form. */
export async function loadCounts(
  context: Pick<TasksContext, 'client'>,
  org: string | null,
  filter: string | null,
  wg: string | null,
): Promise<TaskCounts> {
  const body = await context.client.request('GET', countsTarget(org, filter, wg));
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

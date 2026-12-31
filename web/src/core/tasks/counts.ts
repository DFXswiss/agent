// The counters of the task dashboard (ADR-108 section 1): per status, per urgency and per situation of the open tasks
// (the start page's tiles, HOT-53: the same numbers there, here and in `task overview`) the number of tasks of the
// readable workgroups: of one organization from `GET /v1/orgs/{org}/tasks/counts`, of several from
// `GET /v1/me/tasks/counts` leaving out the organizations not listed (`exclude_org`: not verified or not chosen by a
// view, `countsScope`); of the workgroups a view chose
// one workgroup from its organization's route, several from `GET /v1/me/tasks/counts?wg=…` – always counted by the hub
// (HOME-TOTALS, rule E-58). The hub filters of the list apply (state, person, topic, "My tasks"); each group of counters
// ignores its own filter, so a click on a counter gives that many rows. The sealed filters (title search, GitHub
// organisation and repository) narrow only the list, never the counters.
import { isRecord } from '../registry';
import { HubError } from '../net/signedFetch';
import type { StoreState } from '../store/store';
import { browserZone, markRefused, zoneRefused } from '../work/zone';
import { filterParams, type Overview, OVERVIEWS, parseFilter, rowStatus } from './filters';
import type { TasksContext } from './pull';
import { STATUSES, type TaskStatus, URGENCIES, type Urgency } from './tickets';
import { readWorkStateCounts, WAIT_STATES, type WorkStateCounts } from './workStates';

export interface TaskCounts {
  readonly byStatus: Readonly<Record<TaskStatus, number>>;
  readonly byUrgency: Readonly<Record<Urgency, number>>;
  readonly byOverview: Readonly<Record<Overview, number>>;
  readonly total: number;
  /** The seven task states of the design DFX Work and "Finished today" (DFX-WORK-STATES); absent from an older hub. */
  readonly workStates?: WorkStateCounts;
}

export const NO_COUNTS: TaskCounts = {
  byStatus: { todo: 0, inProgress: 0, completed: 0 },
  byUrgency: { low: 0, normal: 0, high: 0, urgent: 0 },
  byOverview: {
    answer: 0,
    person: 0,
    merge: 0,
    decision: 0,
    stuck: 0,
    paused: 0,
    pull: 0,
    result: 0,
    todo: 0,
    unknown: 0,
    pending: 0,
    working: 0,
  },
  total: 0,
};

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

/** The counters of `value` named by `names`, null for another form; a wait or an unknown state (`WAIT_STATES`) an older
 *  hub does not name counts 0, because that hub names no such task. */
const countsOf = (value: unknown, names: readonly string[]): Record<string, number> | null => {
  if (!isRecord(value)) return null;
  const counts = names.map((name) => [name, value[name] ?? (WAIT_STATES.includes(name) ? 0 : undefined)] as const);
  return counts.every(([, count]) => isCount(count)) ? (Object.fromEntries(counts) as Record<string, number>) : null;
};

/** The organizations one `GET /v1/me/tasks/counts` leaves out at most (`exclude_org`, repeated; the hub's
 *  `EXCLUDED_MAX`, `400 request_invalid` beyond). */
export const EXCLUDED_MAX = 100;

/** The workgroups one `GET /v1/me/tasks/counts` counts at most (`wg`, repeated; the hub's `WG_MAX`,
 *  `400 request_invalid` beyond). */
export const WG_MAX = 100;

/** Whether the counters wait (pending, no request, no error) because one address cannot carry the list: of the chosen
 *  workgroups `wgs` while more than `WG_MAX` are chosen, else over several organizations `orgs` while more than
 *  `EXCLUDED_MAX` are left out, `excluded` (logs not yet verified; asked once at most that many remain). */
export const countsPending = (
  orgs: readonly string[],
  excluded: readonly string[],
  wgs: readonly string[] = [],
): boolean => (wgs.length > 0 ? wgs.length > WG_MAX : orgs.length > 1 && excluded.length > EXCLUDED_MAX);

/** What the dashboard's counters name (rule E-58: the hub counts them): the workgroups a view chose, `picked`, when
 *  there are some; else every organization of the user it does not list, `unlisted` (a log not yet verified, or one a
 *  view did not choose), left out – and while more than `EXCLUDED_MAX` are, over several listed organizations `orgs`
 *  their listed workgroups `listed` instead, when there are at most `WG_MAX` (else the counters wait:
 *  `countsPending`). */
export function countsScope<T>(
  orgs: readonly string[],
  picked: readonly T[],
  listed: readonly T[],
  unlisted: readonly string[],
): { readonly picked: readonly T[]; readonly excluded: readonly string[] } {
  if (picked.length > 0) return { picked, excluded: [] };
  if (orgs.length > 1 && unlisted.length > EXCLUDED_MAX && listed.length > 0 && listed.length <= WG_MAX) {
    return { picked: listed, excluded: [] };
  }
  return { picked: [], excluded: unlisted };
}

/** The request target of the counters of the shown organizations `orgs` (at least one) for the list key `filter`: of
 *  one organization with at most one chosen workgroup `wgs` its own route (`wg`); else the hub's count over the chosen
 *  workgroups (`wg` repeated, at most `WG_MAX`) or, without, over every organization of the user but the ones not
 *  listed, `excluded` (`exclude_org` repeated, at most `EXCLUDED_MAX`: see `countsPending`; none once every
 *  organization is listed). */
export function countsTarget(
  orgs: readonly string[],
  filter: string | null,
  wgs: readonly string[] = [],
  excluded: readonly string[] = [],
  tz: string | null = null,
): string {
  const params = new URLSearchParams();
  const across = orgs.length > 1 || wgs.length > 1;
  if (wgs.length === 0 && orgs.length > 1) for (const org of excluded) params.append('exclude_org', org);
  filterParams(filter, params, false);
  // "Finished today" is a filter of the list alone (DFX-WORK-STATES): the counters name it as `done_today` themselves
  params.delete('done_today');
  for (const wg of wgs) params.append('wg', wg);
  // the reader's zone for the days of a query (ADR-906 section 6, WM-11), as the list names it
  if (tz !== null) params.set('tz', tz);
  const target = across ? '/v1/me/tasks/counts' : `/v1/orgs/${encodeURIComponent(orgs[0]!)}/tasks/counts`;
  const query = params.toString();
  return query === '' ? target : `${target}?${query}`;
}

/** Why the hub answers no counters yet (KEPT-COUNTS, `counting`): its counts of a counted workgroup are being built or
 *  start again (`building`), or more tasks were written since its last round than a request corrects (`marked`). It
 *  answers this instead of a figure it could not count exactly within a request; never a figure. */
export type Counting = 'building' | 'marked';

/** The error code of a read of the counters that the hub answered with `counting` (`throwIfCounting`), its reason as
 *  `detail.reason`: no figure, and no failure either. */
export const COUNTING = 'counting';

/** How long the counters wait before they ask again while the hub answers `counting` (it ends with the hub's job's
 *  next steps, within seconds; nothing else may read them again meanwhile). */
export const COUNTING_RETRY_MS = 5000;

/** Throws `COUNTING` for an answer of the counters that holds `counting` instead of figures, `unavailable` for one
 *  whose reason is of another form; answers nothing for any other answer. */
export function throwIfCounting(body: unknown): void {
  if (!isRecord(body) || body.counting === undefined) return;
  const reason = isRecord(body.counting) ? body.counting.reason : undefined;
  if (reason !== 'building' && reason !== 'marked') throw new HubError('unavailable', 200);
  throw new HubError(COUNTING, 200, { reason });
}

/** The reason of a failed read that is the hub's `counting` (`throwIfCounting`); null for every other failure. */
export function countingOfError(error: unknown): Counting | null {
  if (!(error instanceof HubError) || error.code !== COUNTING || !isRecord(error.detail)) return null;
  const reason = error.detail.reason;
  return reason === 'building' || reason === 'marked' ? reason : null;
}

/** The counters of the shown organizations (and chosen workgroups) as the hub counts them (HOME-TOTALS: the client
 *  adds nothing up); `COUNTING` while the hub is counting them (`throwIfCounting`), `unavailable` for an answer of
 *  another form. */
export async function loadCounts(
  context: Pick<TasksContext, 'client'>,
  orgs: readonly string[],
  filter: string | null,
  wgs: readonly string[] = [],
  excluded: readonly string[] = [],
): Promise<TaskCounts> {
  // a list key with a query (WM-11) names the reader's zone, read again without it when the hub does not list it
  // and remembered (`core/work/zone.ts`), so the browser's part of the query takes the same UTC day; every other key
  // asks as before
  const zone = parseFilter(filter).query != null ? browserZone() : null;
  const read = (tz: string | null) => context.client.request('GET', countsTarget(orgs, filter, wgs, excluded, tz));
  let body: unknown;
  try {
    body = await read(zone);
  } catch (error) {
    if (zone === null || !zoneRefused(error)) throw error;
    markRefused(zone);
    body = await read(null);
  }
  throwIfCounting(body);
  if (!isRecord(body) || !isCount(body.total)) throw new HubError('unavailable', 200);
  const byStatus = countsOf(body.by_status, STATUSES);
  const byUrgency = countsOf(body.by_urgency, URGENCIES);
  // the situations of the open tasks, the start page's tiles (HOT-53)
  const byOverview = countsOf(body.by_situation, OVERVIEWS);
  // the seven task states of DFX Work, counted by the hub (DFX-WORK-STATES); none from an older hub
  const workStates = readWorkStateCounts(body);
  if (byStatus === null || byUrgency === null || byOverview === null || workStates === undefined) {
    throw new HubError('unavailable', 200);
  }
  const counts = { byStatus, byUrgency, byOverview, total: body.total } as TaskCounts;
  return workStates === null ? counts : { ...counts, workStates };
}

/**
 * A selector of what the counters depend on among the loaded rows of the workgroups in `key` (IDs joined by commas):
 * each row's ID, state, status, urgency and person. A text, so it changes only when a row appears or one of these
 * changes (a live row frame; the task state moves a task between the overviews, the person into or out of "My tasks"
 * and the counters by person), and the counters are loaded again then – not on every page of the list.
 */
export function selectCountsSignature(key: string): (state: StoreState) => string {
  const wgs = new Set(key === '' ? [] : key.split(','));
  return (state) =>
    Object.values(state.tasks.tasks)
      .filter((row) => wgs.has(row.wg_id))
      .map((row) => `${row.task_id}:${row.state}:${rowStatus(row)}:${row.urgency ?? 'normal'}:${row.assignee_id ?? ''}`)
      .sort()
      .join();
}

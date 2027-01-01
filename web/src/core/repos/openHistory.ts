// The course of the open pull requests over time (ADR-1516 section 17): at every point the hub counts what the page's
// total counts now - the same repositories, person and age -, and the last point is that total. The hub stores every
// point ahead; the page adds, compares and derives none (rule E-58).
//
// - `loadOpenHistory`: `GET /v1/orgs/{org}/pulls/open-history?form=3&days=&person=&age=`. The answer names the filter
//   its points count (`counts`), and one of another filter than the page asked for is refused. While the hub works out
//   the past of the repositories that count now it answers `building` without a point. It says since when GitHub gives no
//   usable answer, or since when the hub waits for its budget of requests to GitHub, if it does: for the past it still
//   needs, and beside a line for the newest check of it (contracts/changes/PULLS-COURSE.md).
// - `historyChartData`: the points as the shared chart takes them.
import type { ChartData } from '../monitoring/series';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { FORM } from './openCounts';
import { OverviewError } from './overview';

/** The windows the hub answers, in days; 30 is the default. */
export const HISTORY_DAYS = [1, 7, 30] as const;
export type HistoryDays = (typeof HISTORY_DAYS)[number];
export const DEFAULT_HISTORY_DAYS: HistoryDays = 30;

/** `ready`: the points are the course; `building`: the hub is still working it out; `none`: the page counts no
 *  repository. */
export type HistoryState = 'ready' | 'building' | 'none';

export interface HistoryPoint {
  /** Unix milliseconds. */
  readonly at: number;
  /** The open pull requests at that time. */
  readonly open: number;
}

/** The answer of the hub (module comment). */
export interface OpenHistory {
  readonly state: HistoryState;
  /** Since when the hub gets no usable answer from GitHub, in Unix milliseconds, null while none fails: while `state` is
   *  `building` for a past it still needs, beside a line for any repository the line counts. */
  readonly failedSince: number | null;
  /** Since when the hub's budget of requests to GitHub holds the read of such a past, likewise. */
  readonly heldSince: number | null;
  /** Oldest first, the page's total as the last one; empty unless `state` is `ready`. */
  readonly points: readonly HistoryPoint[];
}

function invalid(): never {
  throw new OverviewError('response_invalid');
}

const STATES: readonly HistoryState[] = ['ready', 'building', 'none'];
const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;

function time(value: unknown): number {
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  if (Number.isNaN(at)) invalid();
  return at;
}

function point(value: unknown): HistoryPoint {
  if (!isRecord(value) || !isCount(value.open)) invalid();
  return { at: time(value.at), open: value.open };
}

/** The address of the read of `org` for the window, the person (an ID or one of the two groups without one, null for
 *  everyone) and the age (`24h`, `3d`, `7d`, null for every age). */
export function historyTarget(org: string, days: HistoryDays, person: string | null, age: string | null): string {
  const query = new URLSearchParams({ form: FORM, days: String(days) });
  if (person !== null) query.set('person', person);
  if (age !== null) query.set('age', age);
  return `/v1/orgs/${encodeURIComponent(org)}/pulls/open-history?${query.toString()}`;
}

/** The course of `org` (module comment). */
export async function loadOpenHistory(
  context: TasksContext,
  org: string,
  days: HistoryDays,
  person: string | null,
  age: string | null,
): Promise<OpenHistory> {
  const body = await context.client.request('GET', historyTarget(org, days, person, age));
  if (
    !isRecord(body) ||
    body.days !== days ||
    !isRecord(body.counts) ||
    body.counts.person !== person ||
    body.counts.age !== age ||
    !STATES.includes(body.state as HistoryState) ||
    !Array.isArray(body.points) ||
    (body.state === 'ready') !== body.points.length > 0
  ) {
    invalid();
  }
  return {
    state: body.state as HistoryState,
    failedSince: body.failed_since === null ? null : time(body.failed_since),
    heldSince: body.held_since === null ? null : time(body.held_since),
    points: body.points.map(point),
  };
}

/** The points as the shared chart draws them: Unix seconds and one series. */
export function historyChartData(history: OpenHistory): ChartData {
  return {
    x: history.points.map((item) => item.at / 1000),
    series: [{ metric: 'open', values: history.points.map((item) => item.open) }],
  };
}

// The history of the open pull requests of an organization's overview setting (ADR-1516 section 8): the hub's own
// snapshots, one per slot of 30 minutes from their activation on; the hub answers every slot of the window as complete
// (with its count), partial or missing (both without one), and the page draws only what the hub answers (rule E-58).
//
// - `loadOpenHistory`: `GET /v1/orgs/{org}/pulls/open-history?days=&person=` - for everyone (the total the page's
//   table counts) or for one responsible person, within the workgroups the reader reads.
// - `historyChartData`: the points as the shared chart takes them: a partial or missing slot is null, so the line
//   breaks there - never a zero and never a line across a gap.
import type { ChartData } from '../monitoring/series';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { OverviewError } from './overview';

/** The windows the hub answers, in days; 30 is the default. */
export const HISTORY_DAYS = [1, 7, 30] as const;
export type HistoryDays = (typeof HISTORY_DAYS)[number];
export const DEFAULT_HISTORY_DAYS: HistoryDays = 30;

export type PointState = 'complete' | 'partial' | 'missing';

export interface HistoryPoint {
  /** The start of the slot, Unix milliseconds. */
  readonly at: number;
  /** The open pull requests at that time; null on a partial or missing slot. */
  readonly open: number | null;
  readonly state: PointState;
}

/** The answer of `GET /v1/orgs/{org}/pulls/open-history` (module comment). */
export interface OpenHistory {
  readonly slotSeconds: number;
  readonly days: HistoryDays;
  /** The person the counts are for, null for everyone. */
  readonly person: string | null;
  /** The first slot of the organization's history (its coverage), null without a snapshot. */
  readonly firstAt: number | null;
  /** When the hub took its newest snapshot (its freshness), null without one. */
  readonly latestAt: number | null;
  readonly points: readonly HistoryPoint[];
}

function invalid(): never {
  throw new OverviewError('response_invalid');
}

const STATES: readonly PointState[] = ['complete', 'partial', 'missing'];
const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;

function time(value: unknown): number | null {
  if (value === null) return null;
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  if (Number.isNaN(at)) invalid();
  return at;
}

function point(value: unknown): HistoryPoint {
  if (!Array.isArray(value) || value.length !== 3) invalid();
  const [at, open, state] = value as unknown[];
  const when = time(at);
  if (when === null || !STATES.includes(state as PointState)) invalid();
  // a count only on a complete slot, and a complete slot always with one
  if (state === 'complete' ? !isCount(open) : open !== null) invalid();
  return { at: when, open: open as number | null, state: state as PointState };
}

/** The address of the read of `org` for the window and the person. */
export function historyTarget(org: string, days: HistoryDays, person: string | null): string {
  const query = new URLSearchParams({ days: String(days) });
  if (person !== null) query.set('person', person);
  return `/v1/orgs/${encodeURIComponent(org)}/pulls/open-history?${query.toString()}`;
}

/** The history of `org` (module comment). */
export async function loadOpenHistory(
  context: TasksContext,
  org: string,
  days: HistoryDays,
  person: string | null,
): Promise<OpenHistory> {
  const body = await context.client.request('GET', historyTarget(org, days, person));
  if (
    !isRecord(body) ||
    !isCount(body.slot_seconds) ||
    body.slot_seconds === 0 ||
    !HISTORY_DAYS.includes(body.days as HistoryDays) ||
    !(body.person === null || typeof body.person === 'string') ||
    !Array.isArray(body.points)
  ) {
    invalid();
  }
  return {
    slotSeconds: body.slot_seconds,
    days: body.days as HistoryDays,
    person: body.person,
    firstAt: time(body.first_at),
    latestAt: time(body.latest_at),
    points: body.points.map(point),
  };
}

/** The points as the shared chart draws them (module comment): Unix seconds and one series. */
export function historyChartData(history: OpenHistory): ChartData {
  return {
    x: history.points.map((item) => item.at / 1000),
    series: [{ metric: 'open', values: history.points.map((item) => item.open) }],
  };
}

/** The complete slots: the points with a count. */
export const completePoints = (history: OpenHistory): readonly HistoryPoint[] =>
  history.points.filter((item) => item.state === 'complete');

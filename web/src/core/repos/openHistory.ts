// The history of the open pull requests of an organization's overview setting (ADR-1516 section 8): the hub's own
// snapshots, one per slot of 30 minutes from their activation on; the hub answers every slot of the window as complete
// (with its count), partial or missing (both without one), and the page draws only what the hub answers (rule E-58).
//
// - `loadOpenHistory`: `GET /v1/orgs/{org}/pulls/open-history?days=&person=&wg=&age=` - for everyone (every repository of
//   the setting) or for one responsible person within one workgroup. The answer names what its points count (`counts`),
//   how many slots it holds, how many of them are complete, gaps or from before the figures by age, and whether its
//   newest snapshot is out of date (contracts/changes/PULLS-OVERVIEW-FIGURES.md): the page counts no slot and compares
//   no time with a clock of its own.
// - `historyChartData`: the points as the shared chart takes them: a partial or missing slot is null, so the line
//   breaks there - never a zero and never a line across a gap.
import type { ChartData } from '../monitoring/series';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { FORM_WG, readFor } from './openCounts';
import { OverviewError } from './overview';

/** The windows the hub answers, in days; 30 is the default. */
export const HISTORY_DAYS = [1, 7, 30] as const;
export type HistoryDays = (typeof HISTORY_DAYS)[number];
export const DEFAULT_HISTORY_DAYS: HistoryDays = 30;

/** `absent`: a complete snapshot from before the hub counted the pull requests per age (only with an age, ADR-1516
 *  section 11): a gap like `partial` and `missing`, never a zero. */
export type PointState = 'complete' | 'partial' | 'missing' | 'absent';

export interface HistoryPoint {
  /** The start of the slot, Unix milliseconds. */
  readonly at: number;
  /** The open pull requests at that time; null on a partial or missing slot. */
  readonly open: number | null;
  readonly state: PointState;
}

/** From when on the points count how many repositories. */
export interface HistoryCoverage {
  /** The start of the slot, Unix milliseconds. */
  readonly at: number;
  readonly repos: number;
}

/** What the points of an answer count: the responsible person (a user ID) within a workgroup, both null for every pull
 *  request of the setting's repositories, and the age they are older than, null for every age. */
export interface HistoryScope {
  readonly wg: string | null;
  readonly person: string | null;
  readonly age: string | null;
}

/** The answer of `GET /v1/orgs/{org}/pulls/open-history` (module comment). */
export interface OpenHistory {
  readonly slotSeconds: number;
  readonly days: HistoryDays;
  readonly counts: HistoryScope;
  /** The slots of the window, and how many of them have a count and how many are gaps. */
  readonly slots: number;
  readonly complete: number;
  readonly gaps: number;
  /** The gaps from before the hub counted by age; 0 without an age. */
  readonly absent: number;
  /** The newest snapshot is out of date by the hub's clock. */
  readonly stale: boolean;
  /** The first slot of the organization's history (its coverage), null without a snapshot. */
  readonly firstAt: number | null;
  /** When the hub took its newest snapshot (its freshness), null without one. */
  readonly latestAt: number | null;
  readonly points: readonly HistoryPoint[];
  /** With an age: the first slot whose snapshot holds the figures by age, null while none does; undefined without an
   *  age (ADR-1516 section 11). */
  readonly ageSince?: number | null;
  /** How many repositories the points count: the first entry holds from the start of the window, each later one from
   *  the slot at which their number changed, oldest first; empty of a hub that does not name them. */
  readonly coverage: readonly HistoryCoverage[];
}

function invalid(): never {
  throw new OverviewError('response_invalid');
}

const STATES: readonly PointState[] = ['complete', 'partial', 'missing', 'absent'];
const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;

function time(value: unknown): number | null {
  if (value === null) return null;
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  if (Number.isNaN(at)) invalid();
  return at;
}

function point(value: unknown): HistoryPoint {
  if (!isRecord(value)) invalid();
  const { at, open, state } = value;
  const when = time(at);
  if (when === null || !STATES.includes(state as PointState)) invalid();
  // a count only on a complete slot, and a complete slot always with one
  if (state === 'complete' ? !isCount(open) : open !== null) invalid();
  return { at: when, open: open as number | null, state: state as PointState };
}

function covered(value: unknown): HistoryCoverage {
  if (!isRecord(value) || !isCount(value.repos)) invalid();
  const at = time(value.slot);
  if (at === null) invalid();
  return { at, repos: value.repos };
}

const isName = (value: unknown): value is string | null => value === null || typeof value === 'string';

function scope(value: unknown): HistoryScope {
  if (!isRecord(value) || !isName(value.wg) || !isName(value.person) || !isName(value.age)) invalid();
  return { wg: value.wg, person: value.person, age: value.age };
}

/** The address of the read of `org` for the window, the person in the workgroup `wg` (null: the default one) and the
 *  age (`24h`, `3d`, `7d`, null for every age). */
export function historyTarget(
  org: string,
  days: HistoryDays,
  person: string | null,
  age: string | null = null,
  wg: string | null = null,
): string {
  const query = new URLSearchParams({ days: String(days) });
  // the points are stored per person and workgroup, so the workgroup goes with the person
  if (person !== null) {
    query.set('person', person);
    query.set('form', FORM_WG);
    if (wg !== null) query.set('wg', wg);
  }
  if (age !== null) query.set('age', age);
  return `/v1/orgs/${encodeURIComponent(org)}/pulls/open-history?${query.toString()}`;
}

/** The history of `org` (module comment); with `age` each point counts the pull requests older than it at that time. */
export async function loadOpenHistory(
  context: TasksContext,
  org: string,
  days: HistoryDays,
  person: string | null,
  age: string | null = null,
  wg: string | null = null,
): Promise<OpenHistory> {
  const body = await readFor(context, historyTarget(org, days, person, age, wg), person, 'counts');
  if (
    !isRecord(body) ||
    !isCount(body.slot_seconds) ||
    body.slot_seconds === 0 ||
    !HISTORY_DAYS.includes(body.days as HistoryDays) ||
    !isCount(body.slots) ||
    !isCount(body.complete) ||
    !isCount(body.gaps) ||
    !isCount(body.absent) ||
    typeof body.stale !== 'boolean' ||
    !Array.isArray(body.points) ||
    !(body.coverage === undefined || Array.isArray(body.coverage)) ||
    // with an age the hub names it and the first slot of its figures; without one neither
    (age === null ? body.age_since !== undefined : body.age !== age || body.age_since === undefined)
  ) {
    invalid();
  }
  const points = body.points.map(point);
  // an absent figure exists only with an age
  if (age === null && points.some((item) => item.state === 'absent')) invalid();
  return {
    slotSeconds: body.slot_seconds,
    days: body.days as HistoryDays,
    counts: scope(body.counts),
    slots: body.slots,
    complete: body.complete,
    gaps: body.gaps,
    absent: body.absent,
    stale: body.stale,
    firstAt: time(body.first_at),
    latestAt: time(body.latest_at),
    points,
    ...(age !== null && { ageSince: time(body.age_since) }),
    coverage: (body.coverage ?? []).map(covered),
  };
}

/** The slots of the window from which on the points count another number of repositories: every entry of the coverage
 *  after the first, which holds from the start of the window. */
export const coverageChanges = (history: OpenHistory): readonly HistoryCoverage[] => history.coverage.slice(1);

/** The points as the shared chart draws them (module comment): Unix seconds and one series. */
export function historyChartData(history: OpenHistory): ChartData {
  return {
    x: history.points.map((item) => item.at / 1000),
    series: [{ metric: 'open', values: history.points.map((item) => item.open) }],
  };
}

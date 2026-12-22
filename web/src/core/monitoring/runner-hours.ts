// The used device capacity per hour (ADR-1291, 08-monitoring.md section 6.3a, 03-api.md section 4.11; feature
// `start_device_capacity`): `GET /v1/monitoring/runner-hours` answers per UTC hour of a range of the capacity charts the
// measured CPU core-seconds of the organization's sessions, work VMs and CI VMs the caller reads - everybody's per hour,
// one line per person (the most first; beyond four people the first three and the hub's sum of the others) and one per
// kind (`session`: Claude sessions, `workvm`: Ubuntu VMs, `ci`: the test VMs of CI checks, `test_run`: the test VMs
// of `test.run`, ADR-1836). An hour before the bound the hub's back-fill
// reached (`complete_from`), and an hour not begun by the hub clock (the end of a `30d` or `90d` window), has no figure
// (null), never 0.
//
// The hub sums every figure; this module only reads the answer and lays the lines out as the stacked bars of the two
// charts (`runnerHoursChart`), one per split, as the token use per hour of a workspace does
// (`core/subscriptions/workspace-hours.ts`). The browser sums nothing.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import type { ChartData } from './series';

/** The kinds of the split by kind, in the hub's order of its lines: the two kinds of test VM (`ci`, `test_run`,
 *  ADR-1836) apart from the ordinary work VMs (`workvm`), each VM in exactly one of them. */
export const KINDS = ['session', 'workvm', 'ci', 'test_run'] as const;
export type RunnerKind = (typeof KINDS)[number];

/** How the bars are split: one part per person or per kind. */
export type HoursSplit = 'person' | 'kind';
export const HOURS_SPLITS: readonly HoursSplit[] = ['person', 'kind'];

/** The parts a bar may have: the four series colours of the theme (`chart-series-1` to `-4`), the hub's `SERIES`. */
export const SERIES = 4;

/** The key of the part that stands for the hub's sum of the people beyond the first three. */
export const REST = 'rest';

/** One hour: its start (Unix ms) and everybody's core-seconds, null before the hub's bound. */
export interface RunnerHour {
  readonly start: number;
  readonly coreSeconds: number | null;
}

/** One line of a split: its key (a user ID or a kind), its total and its core-seconds per hour. */
export interface HoursLine {
  readonly key: string;
  readonly total: number | null;
  readonly values: readonly (number | null)[];
}

/** The hub's sum of the people beyond the first three (`people_rest`). */
export interface HoursRest {
  readonly count: number;
  readonly total: number;
  readonly values: readonly (number | null)[];
}

export interface RunnerHours {
  /** Oldest first. */
  readonly hours: readonly RunnerHour[];
  /** Unix ms: the end of the window, the end of the range's step that holds the hub clock. */
  readonly until: number;
  /** The hub's sum of the known hours; null while none is known. */
  readonly total: number | null;
  /** Unix ms from which the hours are known; null while none is. */
  readonly completeFrom: number | null;
  /** The people the bars show, in the hub's order (the most first): every person while there are at most `SERIES`,
   *  else the first `SERIES - 1` (`peopleRest` holds the others). */
  readonly people: readonly HoursLine[];
  /** How many people used capacity in the range. */
  readonly peopleCount: number;
  readonly peopleRest: HoursRest | null;
  /** Every kind of `KINDS`, in that order. */
  readonly kinds: readonly HoursLine[];
}

/** One part of the bars: a line of the hub (`count` null) or its sum of the further people (`key` `REST`). */
export interface HoursPart {
  readonly key: string;
  readonly count: number | null;
  readonly values: readonly (number | null)[];
}

const malformed = (): never => {
  throw new HubError('unavailable', 200);
};

const isAmount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const isAmountOrNull = (value: unknown): value is number | null => value === null || isAmount(value);
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

function timeOf(value: unknown): number {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : malformed();
}

function valuesOf(value: unknown, count: number): (number | null)[] {
  if (!Array.isArray(value) || value.length !== count || !value.every(isAmountOrNull)) return malformed();
  return value as (number | null)[];
}

function lineOf(value: unknown, key: string, count: number, valid: (key: unknown) => boolean): HoursLine {
  if (!isRecord(value) || !valid(value[key]) || !isAmountOrNull(value.total)) return malformed();
  return { key: value[key] as string, total: value.total, values: valuesOf(value.core_seconds, count) };
}

function restOf(value: unknown, count: number): HoursRest | null {
  if (value === null) return null;
  if (!isRecord(value) || !isCount(value.count) || value.count < 2 || !isAmount(value.total)) return malformed();
  return { count: value.count, total: value.total, values: valuesOf(value.core_seconds, count) };
}

const isUserId = (value: unknown): boolean => typeof value === 'string' && value !== '';
const isKind = (value: unknown): boolean => (KINDS as readonly unknown[]).includes(value);

/** The body of `GET /v1/monitoring/runner-hours`; a malformed body is `unavailable`. */
export function parseRunnerHours(body: unknown): RunnerHours {
  if (
    !isRecord(body) ||
    !Array.isArray(body.hours) ||
    !Array.isArray(body.people) ||
    !Array.isArray(body.kinds) ||
    !isAmountOrNull(body.total) ||
    !isCount(body.people_count)
  )
    return malformed();
  const hours = body.hours.map((hour: unknown): RunnerHour => {
    if (!isRecord(hour) || !isAmountOrNull(hour.core_seconds)) return malformed();
    return { start: timeOf(hour.start), coreSeconds: hour.core_seconds };
  });
  const count = hours.length;
  const kinds = body.kinds.map((line: unknown) => lineOf(line, 'kind', count, isKind));
  if (kinds.map((line) => line.key).join() !== KINDS.join()) return malformed();
  return {
    hours,
    until: timeOf(body.until),
    total: body.total,
    completeFrom: body.complete_from === null ? null : timeOf(body.complete_from),
    people: body.people.map((line: unknown) => {
      const found = lineOf(line, 'user_id', count, isUserId);
      return found.total === null ? malformed() : found;
    }),
    peopleCount: body.people_count,
    peopleRest: restOf(body.people_rest ?? null, count),
    kinds,
  };
}

/** The request target of the used device capacity of `org` per hour of `range`. */
export const runnerHoursTarget = (org: string, range: string): string =>
  `/v1/monitoring/runner-hours?${new URLSearchParams({ org, range }).toString()}`;

/** Reads the used device capacity of `org` per hour of `range`. */
export async function loadRunnerHours(context: RequestsContext, org: string, range: string): Promise<RunnerHours> {
  return parseRunnerHours(await context.client.request('GET', runnerHoursTarget(org, range)));
}

/** The parts of the bars of a split: every line of the hub, and for the people the hub's sum of the further people
 *  (`REST`) after its at most `SERIES - 1` lines - at most `SERIES` parts, so every part has a colour of its own. */
export function runnerHoursParts(found: RunnerHours, split: HoursSplit): readonly HoursPart[] {
  const lines = split === 'person' ? found.people : found.kinds;
  const parts = lines.map((line): HoursPart => ({ key: line.key, count: null, values: line.values }));
  const rest = split === 'person' ? found.peopleRest : null;
  if (rest === null) return parts;
  return [...parts.slice(0, SERIES - 1), { key: REST, count: rest.count, values: rest.values }];
}

/** The chart data of a split: per hour (x: its start in Unix seconds) one series per part; no series while nobody used
 *  anything in the range or no hour is known (the chart's empty state). */
export function runnerHoursChart(found: RunnerHours, split: HoursSplit): ChartData {
  const x = found.hours.map((hour) => hour.start / 1000);
  if (found.total === null || found.total === 0) return { x, series: [] };
  return {
    x,
    series: runnerHoursParts(found, split).map((part) => ({ metric: `${split}:${part.key}`, values: part.values })),
  };
}

/** The hub's total of every hour (the tooltip and the data table name it), null for an hour without a figure. */
export const hourTotals = (found: RunnerHours): readonly (number | null)[] =>
  found.hours.map((hour) => hour.coreSeconds);

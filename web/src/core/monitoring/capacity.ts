// The device capacity charts of the monitoring page (08-monitoring.md section 6.3, 03-api.md section 4.11; feature
// `device_capacity_charts`): `GET /v1/monitoring/capacity` answers the free device capacity of an organization over
// time - the total in percent 0..100 per step, per step the number of devices counted in it, per device its own free
// percent and why steps with a device have no total (`total_missing`) -, `GET /v1/monitoring/runner-usage` who used
// how much runner capacity in the same window, as measured CPU in core-seconds per person with the total.
//
// The hub computes every figure (the core-weighted average of the devices, the sums, the shares, the means); this
// module only reads
// the answers and lays the points out for the chart, a null value stays a gap. Both routes take the ranges of the chart
// "Net free over time" of "My subscriptions" by their IDs (`CAPACITY_RANGES`); their length and step are the hub's.
// Nothing here keeps an answer: the page holds the newest one of its range while it is open (`useCapacity`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import type { StoreState } from '../store';
import { DEVICE_CAPACITY_CHARTS, featureOn } from '../work/features';
import { type ChartData, type HubWindow, parsePoints, parseSeries, type Point, type Range } from './series';

/** Whether this hub has the device capacity charts switched on (here, not in `core/work/features.ts`, so the question
 *  loads with the monitoring page, not with the first load of the app: 06-web.md section 12.2). */
export const deviceCapacityChartsOn = (state: StoreState): boolean =>
  featureOn(state.config.config, DEVICE_CAPACITY_CHARTS);

/** The ranges of both charts: the IDs of `HISTORY_RANGES` of "My subscriptions" (`core/subscriptions/summary.ts`). */
export const CAPACITY_RANGES: readonly Range[] = ['1h', '5h', '24h', '7d', '30d', '90d'].map((id) => ({ id }));

export const DEFAULT_CAPACITY_RANGE = '24h';

/** The range with `id` (the default range for an unknown one). */
export const capacityRange = (id: string | null): Range =>
  CAPACITY_RANGES.find((range) => range.id === id) ??
  CAPACITY_RANGES.find((range) => range.id === DEFAULT_CAPACITY_RANGE)!;

const query = (org: string, range: string): string => new URLSearchParams({ org, range }).toString();

/** The request target of the free device capacity of `org` over `range`. */
export const capacityTarget = (org: string, range: string): string => `/v1/monitoring/capacity?${query(org, range)}`;

/** The request target of one page of the runner capacity per person of `org` over `range`: at most `limit` people after
 *  `before` (null: from who used most). */
export const runnerUsageTarget = (org: string, range: string, before: string | null, limit: number): string => {
  const page = new URLSearchParams({ ...(before !== null && { before }), limit: String(limit) });
  return `/v1/monitoring/runner-usage?${query(org, range)}&${page.toString()}`;
};

/** One device of the capacity answer with its own free percent per step. */
export interface CapacityDevice {
  readonly deviceId: string;
  /** The device's name as the hub knows it, null when it knows none. */
  readonly nameHint: string | null;
  /** The CPUs of its reported capacity, null when it reports none. */
  readonly cpus: number | null;
  readonly points: readonly Point[];
}

/** Why a device gives the total no figure: it reports no CPU cores, or it gives no usable measurement of CPU or memory
 *  (none at all, or samples without a CPU or memory share). */
export type TotalMissingReason = 'no_cores' | 'no_measurement';

const isReason = (value: unknown): value is TotalMissingReason => value === 'no_cores' || value === 'no_measurement';

/** One device of `TotalMissing`, as the hub names it. */
export interface TotalMissingDevice {
  readonly deviceId: string;
  /** The device's name as the hub knows it, null when it knows none. */
  readonly nameHint: string | null;
  readonly reason: TotalMissingReason;
  /** The steps in which this device kept the total from a figure. */
  readonly steps: number;
}

/** The hub's account of the steps that had an available device but no total (`total_missing`): every count the hub's. */
export interface TotalMissing {
  readonly steps: number;
  /** No step of the window has a total. */
  readonly all: boolean;
  /** At most ten, in the hub's order: the first is the one to name. */
  readonly devices: readonly TotalMissingDevice[];
  readonly devicesTotal: number;
}

export interface Capacity {
  readonly window: HubWindow;
  /** The total free percent per step, null where the hub has no figure. */
  readonly points: readonly Point[];
  /** Per step the number of devices the hub counted in it. */
  readonly available: readonly Point[];
  readonly devices: readonly CapacityDevice[];
  /** The hub cut the devices at the cap of its device list. */
  readonly truncated: boolean;
  /** Why steps with an available device have no total, null when every such step has one. */
  readonly totalMissing: TotalMissing | null;
}

const unavailable = (): never => {
  throw new HubError('unavailable', 200);
};

const isText = (value: unknown): value is string => typeof value === 'string';
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isAmount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const amountOrNull = (value: unknown): value is number | null => value === null || isAmount(value);
/** A number of steps of `total_missing`: at least one, as its contract says. */
const isSteps = (value: unknown): value is number => isCount(value) && value >= 1;

function parseDevice(item: unknown): CapacityDevice {
  if (
    !isRecord(item) ||
    !isText(item.device_id) ||
    !(item.name_hint === undefined || item.name_hint === null || isText(item.name_hint)) ||
    !(item.cpus === null || isCount(item.cpus))
  )
    return unavailable();
  return {
    deviceId: item.device_id,
    nameHint: item.name_hint ?? null,
    cpus: item.cpus,
    points: parsePoints(item),
  };
}

function parseMissingDevice(item: unknown): TotalMissingDevice {
  if (
    !isRecord(item) ||
    !isText(item.device_id) ||
    !(item.name_hint === undefined || item.name_hint === null || isText(item.name_hint)) ||
    !isReason(item.reason) ||
    !isSteps(item.steps)
  )
    return unavailable();
  return {
    deviceId: item.device_id,
    nameHint: item.name_hint ?? null,
    reason: item.reason,
    steps: item.steps,
  };
}

function parseTotalMissing(value: unknown): TotalMissing | null {
  // a hub before the field sends none: read as every step with a device having its total
  if (value === undefined || value === null) return null;
  if (
    !isRecord(value) ||
    !isSteps(value.steps) ||
    typeof value.all !== 'boolean' ||
    !Array.isArray(value.devices) ||
    value.devices.length === 0 ||
    !isCount(value.devices_total) ||
    value.devices_total < value.devices.length
  )
    return unavailable();
  return {
    steps: value.steps,
    all: value.all,
    devices: value.devices.map(parseMissingDevice),
    devicesTotal: value.devices_total,
  };
}

/** The body of `GET /v1/monitoring/capacity`; a malformed body is `unavailable`, malformed points are left out. */
export function parseCapacity(body: unknown): Capacity {
  const { points, window } = parseSeries(body);
  const record = body as Record<string, unknown>;
  if (
    !Array.isArray(record.available) ||
    !Array.isArray(record.devices) ||
    typeof record.devices_truncated !== 'boolean'
  )
    return unavailable();
  return {
    window,
    points,
    available: parsePoints({ points: record.available }),
    devices: record.devices.map(parseDevice),
    truncated: record.devices_truncated,
    totalMissing: parseTotalMissing(record.total_missing),
  };
}

/** The series name of the total line. */
export const TOTAL_LINE = 'total';

/** The most device lines the chart draws beside the total: with more devices it draws the total alone, the devices
 *  stay a matter of the page "Devices" (a calm chart, 06-web.md section 12.3c). With the total these are the four
 *  series colours of the charts (`chart-series-1` … `-4`), so every line has a colour of its own. */
export const DEVICE_LINES = 3;

/** The chart of the capacity answer: x the steps of the total, the total line and - for at most `DEVICE_LINES`
 *  devices - one line per device in the hub's order, each value at its step (a step a line does not name is a gap). */
export function capacityChartData(capacity: Capacity): ChartData {
  const x = capacity.points.map(([at]) => at);
  const line = (metric: string, points: readonly Point[]) => {
    const byTime = new Map(points);
    return { metric, values: x.map((at) => byTime.get(at) ?? null) };
  };
  const devices = capacity.devices.length <= DEVICE_LINES ? capacity.devices : [];
  return {
    x: x.map((at) => at / 1000),
    series: [line(TOTAL_LINE, capacity.points), ...devices.map((item) => line(item.deviceId, item.points))],
  };
}

/** One person of the runner-usage answer: every figure the hub's. */
export interface RunnerPerson {
  readonly userId: string;
  readonly coreSeconds: number;
  readonly measuredSeconds: number;
  /** Null where the person's sessions measured nothing. */
  readonly sessionCoreSeconds: number | null;
  /** Null where the person's work VMs measured nothing. */
  readonly workvmCoreSeconds: number | null;
  readonly sessions: number;
  readonly workvms: number;
  readonly meanCores: number;
  /** Share 0..1 of everybody's core-seconds. */
  readonly share: number;
}

export interface RunnerTotal {
  readonly people: number;
  /** Null when nothing was measured. */
  readonly coreSeconds: number | null;
  readonly measuredSeconds: number;
  readonly sessions: number;
  readonly workvms: number;
  /** Null when nothing was measured. */
  readonly meanCores: number | null;
}

/** A span of the window, Unix ms `[from, to)`, that the hub has not computed yet: its use is in no figure. */
export interface PendingSpan {
  readonly from: number;
  readonly to: number;
}

export interface RunnerUsage {
  readonly window: HubWindow;
  /** The span still being computed (the rollup pass lags), null when the figures count the whole window. */
  readonly pending: PendingSpan | null;
  /** One page in the hub's order (the most consumed first). */
  readonly people: readonly RunnerPerson[];
  /** `before` of the next page, null at the end. */
  readonly nextBefore: string | null;
  /** The figures of everybody, whatever the page holds. */
  readonly total: RunnerTotal;
}

function timeOf(value: unknown): number {
  const parsed = isText(value) ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : unavailable();
}

function parsePending(value: unknown): PendingSpan | null {
  // a hub before the field sends none: it counted the whole window
  if (value === undefined || value === null) return null;
  if (!isRecord(value)) return unavailable();
  return { from: timeOf(value.from), to: timeOf(value.to) };
}

function parsePerson(item: unknown): RunnerPerson {
  if (
    !isRecord(item) ||
    !isText(item.user_id) ||
    !isAmount(item.core_seconds) ||
    !isCount(item.measured_seconds) ||
    !amountOrNull(item.session_core_seconds) ||
    !amountOrNull(item.workvm_core_seconds) ||
    !isCount(item.sessions) ||
    !isCount(item.workvms) ||
    !isAmount(item.mean_cores) ||
    !isAmount(item.share) ||
    item.share > 1
  )
    return unavailable();
  return {
    userId: item.user_id,
    coreSeconds: item.core_seconds,
    measuredSeconds: item.measured_seconds,
    sessionCoreSeconds: item.session_core_seconds,
    workvmCoreSeconds: item.workvm_core_seconds,
    sessions: item.sessions,
    workvms: item.workvms,
    meanCores: item.mean_cores,
    share: item.share,
  };
}

function parseTotal(item: unknown): RunnerTotal {
  if (
    !isRecord(item) ||
    !isCount(item.people) ||
    !amountOrNull(item.core_seconds) ||
    !isCount(item.measured_seconds) ||
    !isCount(item.sessions) ||
    !isCount(item.workvms) ||
    !amountOrNull(item.mean_cores)
  )
    return unavailable();
  return {
    people: item.people,
    coreSeconds: item.core_seconds,
    measuredSeconds: item.measured_seconds,
    sessions: item.sessions,
    workvms: item.workvms,
    meanCores: item.mean_cores,
  };
}

/** The body of `GET /v1/monitoring/runner-usage`; a malformed body, person or total is `unavailable`. */
export function parseRunnerUsage(body: unknown): RunnerUsage {
  // the window is read as the capacity's (`parseSeries` asks for `points`, which this answer does not carry)
  if (!isRecord(body) || !Array.isArray(body.people)) return unavailable();
  const { window } = parseSeries({ ...body, points: [] });
  const next = body.next_before ?? null;
  if (!(next === null || isText(next))) return unavailable();
  return {
    window,
    pending: parsePending(body.pending),
    people: body.people.map(parsePerson),
    nextBefore: next,
    total: parseTotal(body.total),
  };
}

/** Reads the free device capacity of `org` over `range`. */
export async function loadCapacity(context: RequestsContext, org: string, range: string): Promise<Capacity> {
  return parseCapacity(await context.client.request('GET', capacityTarget(org, range)));
}

/** Reads one page of the runner capacity per person of `org` over `range` (`runnerUsageTarget`). */
export async function loadRunnerUsage(
  context: RequestsContext,
  org: string,
  range: string,
  before: string | null,
  limit: number,
): Promise<RunnerUsage> {
  return parseRunnerUsage(await context.client.request('GET', runnerUsageTarget(org, range, before, limit)));
}

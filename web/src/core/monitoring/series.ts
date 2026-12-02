// Time series of the monitoring charts (03-api.md section 4.11, 08-monitoring.md section 6): ranges 15 min, 1 h, 6 h
// from the raw samples (7 h retention since HOT-37: an hour of margin for clocks and latency, `step` >= 15 s) and 24 h, 7, 30, 90 days from the 5-minute rollups
// (`step` >= 300 s). Each range has a fixed step (at most a few hundred points per series); the window is aligned to
// the step so that repeated requests ask for the same buckets. A chart shows one or two metrics of one entity, each
// read with its own request; the network counters are shown as rates (bytes per second between buckets).
import { HubError } from '../net/signedFetch';
import { formatTime } from '../encoding/time';
import { isRecord } from '../registry';
import type { EntityKind } from './overview';

export interface Range {
  readonly id: string;
  readonly seconds: number;
  /** Bucket size in seconds. */
  readonly step: number;
  /** Read from the rollups (older than the raw retention). */
  readonly rollup: boolean;
}

export const RANGES: readonly Range[] = [
  { id: '15m', seconds: 900, step: 15, rollup: false },
  { id: '1h', seconds: 3600, step: 15, rollup: false },
  { id: '6h', seconds: 21_600, step: 60, rollup: false },
  { id: '24h', seconds: 86_400, step: 300, rollup: true },
  { id: '7d', seconds: 604_800, step: 1800, rollup: true },
  { id: '30d', seconds: 2_592_000, step: 7200, rollup: true },
  { id: '90d', seconds: 7_776_000, step: 21_600, rollup: true },
];

export const DEFAULT_RANGE = '1h';

/** The range with `id` (the default range for an unknown one). */
export function rangeOf(id: string | null): Range {
  return RANGES.find((range) => range.id === id) ?? RANGES.find((range) => range.id === DEFAULT_RANGE)!;
}

export interface SeriesWindow {
  /** Unix ms, inclusive. */
  readonly from: number;
  /** Unix ms, exclusive. */
  readonly to: number;
  readonly step: number;
}

/** The window of `range` that ends with the bucket holding `now`. */
export function seriesWindow(range: Range, now: number): SeriesWindow {
  const stepMs = range.step * 1000;
  const to = (Math.floor(now / stepMs) + 1) * stepMs;
  return { from: to - range.seconds * 1000, to, step: range.step };
}

export type Metric =
  | 'cpu_ratio'
  | 'mem_used_bytes'
  | 'mem_limit_bytes'
  | 'disk_used_bytes'
  | 'disk_limit_bytes'
  | 'net_rx_bytes'
  | 'net_tx_bytes'
  | 'mem_total_bytes'
  | 'mem_available_bytes'
  | 'mem_psi_some_avg10'
  | 'mem_psi_full_avg10'
  | 'mem_psi_some_total_usec'
  | 'mem_psi_full_total_usec'
  | 'oom_kills_total'
  | CpuMetric;

/** The CPU health series of a VM and a work VM, measured inside the guest (CPU-HEALTH, 08-monitoring.md section 1). */
export type CpuMetric = 'cpu_busy_ratio' | 'cpu_psi_some_avg10' | 'cpu_psi_some_total_usec' | 'load1' | 'vcpus';

/**
 * The unit of each CPU health series: shares 0…1 (`ratio`), the stall time in microseconds as a counter (`counter`),
 * the 1-minute load (`load`, a plain number) and the vCPUs (`count`).
 */
export const CPU_METRIC_UNITS: Readonly<Record<CpuMetric, 'ratio' | 'counter' | 'load' | 'count'>> = {
  cpu_busy_ratio: 'ratio',
  cpu_psi_some_avg10: 'ratio',
  cpu_psi_some_total_usec: 'counter',
  load1: 'load',
  vcpus: 'count',
};

/**
 * A series of a chart that is no metric of `GET /v1/monitoring/series`: the bytes of one job and the cores it used
 * between two points (`core/monitoring/job.ts`).
 */
export type JobSeries = 'job_bytes' | 'job_cores';

/**
 * `stall`: a counter of microseconds shown as the share of each second spent stalled (the rate of the counter over
 * 1 000 000); `load`: a plain number with two decimals (the load and the vCPUs it is compared with).
 */
export type ChartUnit = 'cores' | 'bytes' | 'rate' | 'ratio' | 'load' | 'stall';

export interface ChartSpec {
  readonly id: 'cpu' | 'memory' | 'disk' | 'network' | 'available' | 'pressure' | 'busy' | 'load' | 'stall';
  readonly unit: ChartUnit;
  readonly metrics: readonly Metric[];
}

export const CHARTS: readonly ChartSpec[] = [
  { id: 'cpu', unit: 'cores', metrics: ['cpu_ratio'] },
  { id: 'memory', unit: 'bytes', metrics: ['mem_used_bytes', 'mem_limit_bytes'] },
  { id: 'disk', unit: 'bytes', metrics: ['disk_used_bytes', 'disk_limit_bytes'] },
  { id: 'network', unit: 'rate', metrics: ['net_rx_bytes', 'net_tx_bytes'] },
];

/** The memory health charts of a VM and a work VM, measured inside the guest (08-monitoring.md section 4.1). */
export const MEMORY_CHARTS: readonly ChartSpec[] = [
  { id: 'available', unit: 'bytes', metrics: ['mem_available_bytes', 'mem_total_bytes'] },
  { id: 'pressure', unit: 'ratio', metrics: ['mem_psi_some_avg10', 'mem_psi_full_avg10'] },
];

/**
 * The CPU health charts of a VM and a work VM, measured inside the guest (CPU-HEALTH): the busy share with the CPU
 * pressure, the load with the vCPUs, and the stall time as its share of each second.
 */
export const CPU_CHARTS: readonly ChartSpec[] = [
  { id: 'busy', unit: 'ratio', metrics: ['cpu_busy_ratio', 'cpu_psi_some_avg10'] },
  { id: 'load', unit: 'load', metrics: ['load1', 'vcpus'] },
  { id: 'stall', unit: 'stall', metrics: ['cpu_psi_some_total_usec'] },
];

/** The charts of an entity: every entity has `CHARTS`, a VM and a work VM also `MEMORY_CHARTS` and `CPU_CHARTS`. */
export const chartsOf = (kind: EntityKind): readonly ChartSpec[] =>
  kind === 'vm' || kind === 'workvm' ? [...CHARTS, ...MEMORY_CHARTS, ...CPU_CHARTS] : CHARTS;

export interface SeriesRequest {
  readonly kind: EntityKind;
  readonly id: string;
  readonly metric: Metric;
  readonly window: SeriesWindow;
}

/** The store key of a series request. */
export const seriesKey = (request: SeriesRequest): string =>
  [request.kind, request.id, request.metric, request.window.from, request.window.to, request.window.step].join(' ');

export function seriesTarget(request: SeriesRequest): string {
  const query = new URLSearchParams({
    entity_kind: request.kind,
    entity_id: request.id,
    metric: request.metric,
    from: formatTime(request.window.from),
    to: formatTime(request.window.to),
    step: String(request.window.step),
  });
  return `/v1/monitoring/series?${query.toString()}`;
}

/** `[unix ms, value]`. */
export type Point = readonly [number, number | null];

/** The points of a series response; a malformed body is `unavailable`, malformed points are left out. */
export function parsePoints(body: unknown): Point[] {
  if (!isRecord(body) || !Array.isArray(body.points)) throw new HubError('unavailable', 200);
  const points: Point[] = [];
  for (const item of body.points) {
    if (!Array.isArray(item) || typeof item[0] !== 'string') continue;
    const at = Date.parse(item[0]);
    const value: unknown = item[1];
    if (Number.isNaN(at) || (value !== null && (typeof value !== 'number' || !Number.isFinite(value)))) continue;
    points.push([at, value as number | null]);
  }
  return points;
}

/**
 * Counter values → bytes per second since the previous point with a value (the average over a gap); null for the
 * first value, for buckets without one and after a counter reset (a smaller value: the device restarted).
 */
export function counterRates(points: readonly Point[]): Point[] {
  let before: readonly [number, number] | null = null;
  return points.map(([at, value]): Point => {
    if (value === null) return [at, null];
    const rate = before === null || value < before[1] ? null : (value - before[1]) / ((at - before[0]) / 1000);
    before = [at, value];
    return [at, rate];
  });
}

export interface ChartSeries {
  /**
   * The metric of a monitoring chart; another chart names its series so (a provider of "My subscriptions", a
   * `JobSeries` of a job's timeline).
   */
  readonly metric: string;
  readonly values: readonly (number | null)[];
}

export interface ChartData {
  /** Unix seconds of the buckets (uPlot's x axis). */
  readonly x: readonly number[];
  readonly series: readonly ChartSeries[];
}

/** Microseconds per second: the rate of a stall counter over this is the share of each second spent stalled. */
const USEC_PER_SECOND = 1_000_000;

/** The points a chart of `unit` shows of a metric's points: counters as rates (`rate`) or as stalled shares (`stall`). */
function shownPoints(unit: ChartUnit, raw: readonly Point[]): readonly Point[] {
  if (unit === 'rate') return counterRates(raw);
  if (unit === 'stall')
    return counterRates(raw).map(([at, value]): Point => [at, value === null ? null : value / USEC_PER_SECOND]);
  return raw;
}

/**
 * The data of a chart from the points of its metrics (same window, so the same buckets): x from the first metric,
 * values aligned by bucket time (rates for the `rate` unit, stalled shares for the `stall` unit).
 */
export function chartData(spec: ChartSpec, points: Readonly<Partial<Record<Metric, readonly Point[]>>>): ChartData {
  const shown = spec.metrics.map((metric) => {
    const raw = points[metric] ?? [];
    return { metric, points: shownPoints(spec.unit, raw) };
  });
  const times = [...new Set(shown.flatMap((item) => item.points.map(([at]) => at)))].sort((a, b) => a - b);
  return {
    x: times.map((at) => at / 1000),
    series: shown.map((item) => {
      const byTime = new Map(item.points.map(([at, value]) => [at, value]));
      return { metric: item.metric, values: times.map((at) => byTime.get(at) ?? null) };
    }),
  };
}

/** The newest non-null value of a series, null if none. */
export function lastValue(values: readonly (number | null)[]): number | null {
  for (let index = values.length - 1; index >= 0; index -= 1) {
    const value = values[index]!;
    if (value !== null) return value;
  }
  return null;
}

/** Whether any series has a value. */
export const hasData = (data: ChartData): boolean => data.series.some((item) => lastValue(item.values) !== null);

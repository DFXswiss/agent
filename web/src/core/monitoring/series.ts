// Time series of the monitoring charts (03-api.md section 4.11, 08-monitoring.md section 6): the charts ask the hub for a
// range by its ID (`range=`, the ranges 15 min, 1 h, 6 h, 24 h, 7, 30, 90 days) and the hub answers the window of that
// range – its step, its start and end, and whether it read the raw samples or the 5-minute rollups – with the points. A
// chart shows one or two metrics of one entity: the first metric is read by the range, every further one with the
// window the hub answered for the first (`from`/`to`/`step`), so all metrics of a chart share its buckets
// (`loadChart` of `core/store/slices/monitoring.ts`). The network chart reads the hub's rate metrics (`net_rx_rate`,
// `net_tx_rate`: bytes per second between buckets). The client knows a range only by its ID (`RANGES`, the buttons of
// the range switch); its length, step and source are the hub's (`agent_hub.monitoring.read.RANGES`).
import { formatTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { EntityKind } from './overview';

/** A range of a chart switch: its ID (the label `monitoring.range.<id>`). */
export interface Range {
  readonly id: string;
}

export const RANGES: readonly Range[] = ['15m', '1h', '6h', '24h', '7d', '30d', '90d'].map((id) => ({ id }));

export const DEFAULT_RANGE = '1h';

/** The range with `id` (the default range for an unknown one). */
export function rangeOf(id: string | null): Range {
  return RANGES.find((range) => range.id === id) ?? RANGES.find((range) => range.id === DEFAULT_RANGE)!;
}

export type Metric =
  | 'cpu_ratio'
  | 'mem_used_bytes'
  | 'mem_limit_bytes'
  | 'disk_used_bytes'
  | 'disk_limit_bytes'
  | 'net_rx_rate'
  | 'net_tx_rate'
  | 'guest_mem_available_bytes'
  | 'guest_mem_total_bytes'
  | CpuMetric;

/** The CPU health series of a VM and a work VM, measured inside the guest (CPU-HEALTH, 08-monitoring.md section 1). */
export type CpuMetric =
  'cpu_busy_ratio' | 'cpu_job_busy_ratio' | 'cpu_psi_some_avg10' | 'cpu_psi_some_total_usec' | 'load1';

/**
 * The unit of each CPU health series: shares 0…1 (`ratio`), the CPU pressure in percent 0…100 (`psi`), the stall time
 * in microseconds as a counter (`counter`) and the 1-minute load (`load`, a plain number).
 */
export const CPU_METRIC_UNITS: Readonly<Record<CpuMetric, 'ratio' | 'psi' | 'counter' | 'load'>> = {
  cpu_busy_ratio: 'ratio',
  cpu_job_busy_ratio: 'ratio',
  cpu_psi_some_avg10: 'psi',
  cpu_psi_some_total_usec: 'counter',
  load1: 'load',
};

/**
 * A series of a chart that is no metric of `GET /v1/monitoring/series`: the bytes of one job, the VM's available bytes
 * and memory pressure during it, and the cores the job used between two points (`core/monitoring/job.ts`).
 */
export type JobSeries = 'job_bytes' | 'available_bytes' | 'psi_some_avg10' | 'psi_full_avg10' | 'job_cores';

/**
 * `ratio`: a share 0…1; `psi`: a pressure share in percent 0…100 as the kernel reports it; `load`: a plain number with
 * two decimals.
 */
export type ChartUnit = 'cores' | 'bytes' | 'rate' | 'ratio' | 'psi' | 'load';

export interface ChartSpec {
  readonly id: 'cpu' | 'memory' | 'disk' | 'network' | 'inside' | 'busy' | 'wait' | 'load';
  readonly unit: ChartUnit;
  readonly metrics: readonly Metric[];
}

export const CHARTS: readonly ChartSpec[] = [
  { id: 'cpu', unit: 'cores', metrics: ['cpu_ratio'] },
  { id: 'memory', unit: 'bytes', metrics: ['mem_used_bytes', 'mem_limit_bytes'] },
  { id: 'disk', unit: 'bytes', metrics: ['disk_used_bytes', 'disk_limit_bytes'] },
  { id: 'network', unit: 'rate', metrics: ['net_rx_rate', 'net_tx_rate'] },
];

/**
 * The CPU health charts of a VM and a work VM, measured inside the guest (CPU-HEALTH): the CPU pressure and the load,
 * and for a work VM first the busy share with the busy share of its job limit. A workgroup VM has no busy chart: its
 * `cpu` chart (`cpu_ratio`) is already the guest's busy time, while a work VM's is the host's cost of the VM. The stall
 * counter (`cpu_psi_some_total_usec`) has no chart of its own: `wait` shows the CPU pressure.
 */
export function cpuCharts(kind: 'vm' | 'workvm'): readonly ChartSpec[] {
  const pressure: readonly ChartSpec[] = [
    { id: 'wait', unit: 'psi', metrics: ['cpu_psi_some_avg10'] },
    { id: 'load', unit: 'load', metrics: ['load1'] },
  ];
  if (kind === 'vm') return pressure;
  return [{ id: 'busy', unit: 'ratio', metrics: ['cpu_busy_ratio', 'cpu_job_busy_ratio'] }, ...pressure];
}

/**
 * The memory inside a VM and a work VM over time (08-monitoring.md section 1.1): `MemAvailable` against `MemTotal`. The
 * `memory` chart of a VM is the host's footprint of it, the row shows only the newest value inside.
 */
export const INSIDE_CHART: ChartSpec = {
  id: 'inside',
  unit: 'bytes',
  metrics: ['guest_mem_available_bytes', 'guest_mem_total_bytes'],
};

/** The charts of an entity: every entity has `CHARTS`, a VM and a work VM also the memory inside and `cpuCharts`. */
export const chartsOf = (kind: EntityKind): readonly ChartSpec[] =>
  kind === 'vm' || kind === 'workvm' ? [...CHARTS, INSIDE_CHART, ...cpuCharts(kind)] : CHARTS;

export interface SeriesRequest {
  readonly kind: EntityKind;
  readonly id: string;
  readonly metric: Metric;
  /** The ID of the range (`RANGES`); the hub answers its window. */
  readonly range: string;
}

/** The store key of a series request. */
export const seriesKey = (request: SeriesRequest): string =>
  [request.kind, request.id, request.metric, request.range].join(' ');

/** The window the hub answered for a range: its start and end (unix ms), its step (s) and whether it was read from the
 *  5-minute rollups. */
export interface HubWindow {
  /** Unix ms, inclusive. */
  readonly from: number;
  /** Unix ms, exclusive. */
  readonly to: number;
  readonly step: number;
  readonly rollup: boolean;
}

/** The target of a series request: by its range, or – for a further metric of a chart – with the window the hub
 *  answered for the chart's first metric, so that both have the same buckets. */
export function seriesTarget(request: SeriesRequest, window: HubWindow | null = null): string {
  const query = new URLSearchParams({ entity_kind: request.kind, entity_id: request.id, metric: request.metric });
  if (window === null) query.set('range', request.range);
  else {
    query.set('from', formatTime(window.from));
    query.set('to', formatTime(window.to));
    query.set('step', String(window.step));
  }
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

/** The points and the window of a response of `GET /v1/monitoring/series`; a malformed body or window is
 *  `unavailable`. */
export function parseSeries(body: unknown): { readonly points: Point[]; readonly window: HubWindow } {
  const points = parsePoints(body);
  const record = body as Record<string, unknown>;
  const from = typeof record.from === 'string' ? Date.parse(record.from) : NaN;
  const to = typeof record.to === 'string' ? Date.parse(record.to) : NaN;
  const { step, rollup } = record;
  if (Number.isNaN(from) || Number.isNaN(to) || !Number.isSafeInteger(step) || typeof rollup !== 'boolean') {
    throw new HubError('unavailable', 200);
  }
  return { points, window: { from, to, step: step as number, rollup } };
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

/**
 * The data of a chart from the points of its metrics (same window, so the same buckets): x from the first metric,
 * values aligned by bucket time.
 */
export function chartData(spec: ChartSpec, points: Readonly<Partial<Record<Metric, readonly Point[]>>>): ChartData {
  const shown = spec.metrics.map((metric) => ({ metric, points: points[metric] ?? [] }));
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

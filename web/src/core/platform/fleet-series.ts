// The charts of the platform overview (06-web.md section 7.6; 03-api.md section 4.11; contracts/changes/FLEET-STATE.md):
// the platform's load, the devices behind it and the work it carries over time (`GET /v1/platform/fleet/series`), and
// the course of one device's CPU, memory, disk and load (`GET /v1/platform/fleet/{device}/series`), each for a range of
// the other charts (`CAPACITY_RANGES`, 1 h to 90 days).
//
// The hub computes every figure (the load of the platform weighted by the cores of the measured devices, the counts,
// the core hours) in a background pass; this module only reads the answers and lays the steps out for the shared chart.
// A step without a figure stays a gap (null), never a zero, and so does a step the pass has not computed yet
// (`computed: false`), whatever counts it carries. A malformed answer is `unavailable`. Nothing here keeps an answer:
// the page holds the newest one of its range while the chart is open (`useHubRead`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import type { ChartData, HubWindow } from '../monitoring/series';

/** One step of the platform's series: Unix ms of its start and the hub's figures of that step. */
export interface FleetStep {
  readonly at: number;
  /** The platform's load in percent (0-100), null where no device was measured or the step is not computed. */
  readonly load: number | null;
  /** The devices that reported a load measurement in the step, and those of them with a load figure. */
  readonly devices: number | null;
  readonly measured: number | null;
  /** The CPU cores of the measured devices. */
  readonly cores: number | null;
  /** The CPU core hours the sessions and work VMs of the platform used in the step. */
  readonly coreHours: number | null;
}

export interface FleetSeries {
  readonly window: HubWindow;
  readonly steps: readonly FleetStep[];
}

/** One step of a device's series: its CPU, memory, disk and load in percent, each null where it has no figure. */
export interface DeviceStep {
  readonly at: number;
  readonly cpu: number | null;
  readonly memory: number | null;
  readonly disk: number | null;
  readonly load: number | null;
}

export interface DeviceSeries {
  readonly window: HubWindow;
  readonly steps: readonly DeviceStep[];
}

const unavailable = (): never => {
  throw new HubError('unavailable', 200);
};

const timeOf = (value: unknown): number => (typeof value === 'string' ? Date.parse(value) : NaN);

/** A share in percent, null where the hub has none; anything else is no figure (null). */
const percentOf = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 100 ? value : null;

/** A count or an amount, null where the hub has none. */
const amountOf = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;

function windowOf(body: Record<string, unknown>): HubWindow {
  const from = timeOf(body.from);
  const to = timeOf(body.to);
  if (Number.isNaN(from) || Number.isNaN(to) || !Number.isSafeInteger(body.step) || (body.step as number) <= 0) {
    return unavailable();
  }
  return { from, to, step: body.step as number, rollup: false };
}

/** The steps of an answer in their order; a step without a valid time is left out, and a step the hub's pass has not
 *  computed yet reads as `empty` (every figure a gap). */
function stepsOf<T extends { readonly at: number }>(
  body: Record<string, unknown>,
  read: (item: Record<string, unknown>, at: number) => T,
  empty: (at: number) => T,
): T[] {
  if (!Array.isArray(body.points)) return unavailable();
  const steps: T[] = [];
  for (const item of body.points) {
    if (!isRecord(item)) continue;
    const at = timeOf(item.ts);
    if (Number.isNaN(at)) continue;
    steps.push(item.computed === false ? empty(at) : read(item, at));
  }
  return steps.sort((a, b) => a.at - b.at);
}

/** The body of `GET /v1/platform/fleet/series`. */
export function parseFleetSeries(body: unknown): FleetSeries {
  if (!isRecord(body)) return unavailable();
  return {
    window: windowOf(body),
    steps: stepsOf(
      body,
      (item, at) => ({
        at,
        load: percentOf(item.load_pct),
        devices: amountOf(item.devices),
        measured: amountOf(item.measured),
        cores: amountOf(item.cores),
        coreHours: amountOf(item.core_hours),
      }),
      (at) => ({ at, load: null, devices: null, measured: null, cores: null, coreHours: null }),
    ),
  };
}

/** The body of `GET /v1/platform/fleet/{device}/series`. */
export function parseDeviceSeries(body: unknown): DeviceSeries {
  if (!isRecord(body)) return unavailable();
  return {
    window: windowOf(body),
    steps: stepsOf(
      body,
      (item, at) => ({
        at,
        cpu: percentOf(item.cpu_pct),
        memory: percentOf(item.memory_pct),
        disk: percentOf(item.disk_pct),
        load: percentOf(item.load_pct),
      }),
      (at) => ({ at, cpu: null, memory: null, disk: null, load: null }),
    ),
  };
}

export const fleetSeriesTarget = (range: string): string =>
  `/v1/platform/fleet/series?${new URLSearchParams({ range }).toString()}`;

export const deviceSeriesTarget = (device: string, range: string): string =>
  `/v1/platform/fleet/${encodeURIComponent(device)}/series?${new URLSearchParams({ range }).toString()}`;

/** Reads the platform's series over `range` (the key is the shared read's and names nothing here). */
export async function loadFleetSeries(context: RequestsContext, _key: string, range: string): Promise<FleetSeries> {
  return parseFleetSeries(await context.client.request('GET', fleetSeriesTarget(range)));
}

/** Reads the series of `device` over `range`. */
export async function loadDeviceSeries(context: RequestsContext, device: string, range: string): Promise<DeviceSeries> {
  return parseDeviceSeries(await context.client.request('GET', deviceSeriesTarget(device, range)));
}

const seconds = (steps: readonly { readonly at: number }[]): number[] => steps.map((step) => step.at / 1000);

/** The chart of the platform's load: one line, the total, a step without a figure a gap. */
export function loadChartData(series: FleetSeries): ChartData {
  return { x: seconds(series.steps), series: [{ metric: 'load', values: series.steps.map((step) => step.load) }] };
}

/** The chart of the devices behind the load: those that reported and those of them with a load figure, so a device
 *  without a figure is told and never hidden in the line of the load. */
export function devicesChartData(series: FleetSeries): ChartData {
  return {
    x: seconds(series.steps),
    series: [
      { metric: 'devices', values: series.steps.map((step) => step.devices) },
      { metric: 'measured', values: series.steps.map((step) => step.measured) },
    ],
  };
}

/** The chart of the work carried: the core hours the sessions and work VMs used per step. */
export function workChartData(series: FleetSeries): ChartData {
  return {
    x: seconds(series.steps),
    series: [{ metric: 'core_hours', values: series.steps.map((step) => step.coreHours) }],
  };
}

/** The lines of a device's chart, in their order. */
export const DEVICE_LINES = ['load', 'cpu', 'memory', 'disk'] as const;

/** The chart of one device: its load, CPU, memory and disk in percent per step. */
export function deviceChartData(series: DeviceSeries): ChartData {
  return {
    x: seconds(series.steps),
    series: DEVICE_LINES.map((metric) => ({ metric, values: series.steps.map((step) => step[metric]) })),
  };
}

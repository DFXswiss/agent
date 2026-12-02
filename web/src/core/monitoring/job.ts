// The memory and CPU timeline of one ended job of a work VM or test run (JOB-TIMELINE; 08-monitoring.md section 4.1,
// 03-api.md section 4.11): `GET /v1/monitoring/job?id=<tr-… or j-…>` answers the job's own bytes and the VM's
// MemAvailable and memory pressure per point since the job started, the peak and whether the OOM killer ended it;
// `404 not_found` means the job has no timeline (a run of an older work image, a hub before this change). A point whose
// values but the offset are all null was missed; any null value (also `job_bytes` of a job outside a cgroup) is a gap in
// its chart, never a zero and never an interpolated value.
//
// Every point also carries the job's CPU time so far (`job_cpu_usec`, the cgroup's `usage_usec`), so two neighbouring
// points give the cores the job used between them: the CPU time between them over the time between them. A pair with a
// missed point (no CPU time) is a gap, never 0; a CPU time that fell is no value either. The VM's memory pressure (PSI
// `some`/`full` avg10, percent 0…100 like the kernel reports it) of every point has its own chart
// (`jobPressureChartData`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { ChartData } from './series';

/**
 * `[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]`; null = not measured at that
 * point; the two pressures in percent (0…100). A point of five values (an earlier form, never released) is malformed.
 */
export type JobSample = readonly [number, number | null, number | null, number | null, number | null, number | null];

export interface JobTimeline {
  readonly job_id: string;
  readonly run_id: string | null;
  readonly workvm_id: string | null;
  readonly session_id: string | null;
  readonly task_id: string | null;
  readonly wg_id: string | null;
  readonly started_at: string;
  readonly ended_at: string;
  readonly interval_ms: number;
  readonly step_ms: number;
  readonly peak_bytes: number | null;
  readonly oom_kills: number | null;
  /** Whether the OOM killer ended the job; null when the VM could not tell (no `memory.events` of the job). */
  readonly oom_killed: boolean | null;
  readonly samples: readonly JobSample[];
}

/** The request target of the timeline of job `id`. */
export const jobTarget = (id: string): string => `/v1/monitoring/job?${new URLSearchParams({ id }).toString()}`;

const isText = (value: unknown): value is string => typeof value === 'string';
const isTime = (value: unknown): value is string => isText(value) && !Number.isNaN(Date.parse(value));
const isAmount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const amountOrNull = (value: unknown): value is number | null => value === null || isAmount(value);
const textOrNull = (value: unknown): value is string | null => value === null || isText(value);

const IDS = ['run_id', 'workvm_id', 'session_id', 'task_id', 'wg_id'] as const;

function isJobSample(value: unknown): value is JobSample {
  return Array.isArray(value) && value.length === 6 && isAmount(value[0]) && value.slice(1).every(amountOrNull);
}

/** The body of `GET /v1/monitoring/job`; a malformed body is `unavailable`, malformed points are left out. */
export function parseJobTimeline(body: unknown): JobTimeline {
  if (
    !isRecord(body) ||
    !isText(body.job_id) ||
    !isTime(body.started_at) ||
    !isTime(body.ended_at) ||
    !isAmount(body.interval_ms) ||
    !isAmount(body.step_ms) ||
    !amountOrNull(body.peak_bytes) ||
    !amountOrNull(body.oom_kills) ||
    !(body.oom_killed === null || typeof body.oom_killed === 'boolean') ||
    !Array.isArray(body.samples) ||
    !IDS.every((field) => textOrNull(body[field] ?? null))
  ) {
    throw new HubError('unavailable', 200);
  }
  const ids = Object.fromEntries(IDS.map((field) => [field, body[field] ?? null])) as Pick<
    JobTimeline,
    (typeof IDS)[number]
  >;
  return {
    job_id: body.job_id,
    ...ids,
    started_at: body.started_at,
    ended_at: body.ended_at,
    interval_ms: body.interval_ms,
    step_ms: body.step_ms,
    peak_bytes: body.peak_bytes,
    oom_kills: body.oom_kills,
    oom_killed: body.oom_killed,
    samples: body.samples.filter(isJobSample),
  };
}

/** The peak of the job's bytes: the hub's `peak_bytes`, else the largest measured point, null without any. */
export function jobPeak(timeline: JobTimeline): number | null {
  if (timeline.peak_bytes !== null) return timeline.peak_bytes;
  const measured = timeline.samples.map((sample) => sample[1]).filter((value): value is number => value !== null);
  return measured.length === 0 ? null : Math.max(...measured);
}

const ordered = (timeline: JobTimeline): JobSample[] => [...timeline.samples].sort((a, b) => a[0] - b[0]);

/** The x axis of the timeline's points in unix seconds (start + offset). */
const axis = (timeline: JobTimeline, samples: readonly JobSample[]): number[] => {
  const start = Date.parse(timeline.started_at);
  return samples.map((sample) => (start + sample[0]) / 1000);
};

/** The chart of the timeline: x in unix seconds (start + offset), the job's bytes and the VM's available bytes. */
export function jobChartData(timeline: JobTimeline): ChartData {
  const samples = ordered(timeline);
  return {
    x: axis(timeline, samples),
    series: [
      { metric: 'job_bytes', values: samples.map((sample) => sample[1]) },
      { metric: 'available_bytes', values: samples.map((sample) => sample[2]) },
    ],
  };
}

/**
 * The chart of the VM's memory pressure during the job: x as in `jobChartData`, PSI `some` and `full` avg10 (percent
 * 0…100).
 */
export function jobPressureChartData(timeline: JobTimeline): ChartData {
  const samples = ordered(timeline);
  return {
    x: axis(timeline, samples),
    series: [
      { metric: 'psi_some_avg10', values: samples.map((sample) => sample[3]) },
      { metric: 'psi_full_avg10', values: samples.map((sample) => sample[4]) },
    ],
  };
}

/** The highest memory pressure (PSI `some` avg10, percent) during the job, null without a measured point. */
export function jobPeakPressure(timeline: JobTimeline): number | null {
  const measured = timeline.samples.map((sample) => sample[3]).filter((value): value is number => value !== null);
  return measured.length === 0 ? null : Math.max(...measured);
}

/**
 * The cores the job used between each point and the one before it (the CPU time between them in microseconds over the
 * time between them): null for the first point, for a pair with a missed point (no CPU time), for a CPU time that fell
 * and for two points at the same offset.
 */
export function jobCores(samples: readonly JobSample[]): (number | null)[] {
  return samples.map((sample, index) => {
    const before = index === 0 ? null : samples[index - 1]!;
    if (before === null || before[5] === null || sample[5] === null) return null;
    const elapsedUsec = (sample[0] - before[0]) * 1000;
    if (elapsedUsec <= 0 || sample[5] < before[5]) return null;
    return (sample[5] - before[5]) / elapsedUsec;
  });
}

/** The chart of the job's CPU use: x as in `jobChartData`, the cores between each point and the one before it. */
export function jobCpuChartData(timeline: JobTimeline): ChartData {
  const samples = ordered(timeline);
  return { x: axis(timeline, samples), series: [{ metric: 'job_cores', values: jobCores(samples) }] };
}

/** The most cores the job used between two points, null without any. */
export function jobPeakCores(timeline: JobTimeline): number | null {
  const measured = jobCores(ordered(timeline)).filter((value): value is number => value !== null);
  return measured.length === 0 ? null : Math.max(...measured);
}

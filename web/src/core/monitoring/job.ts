// The memory timeline of one ended job of a work VM or test run (08-monitoring.md section 4.1, 03-api.md section 4.11):
// `GET /v1/monitoring/job?id=<tr-… or j-…>` answers the job's own bytes and the VM's MemAvailable and memory pressure
// per point since the job started, the peak and whether the OOM killer ended it; `404 not_found` means the job has no
// timeline (a run of an older work image, a hub before this change). A point whose `job_bytes` is null was missed: the
// chart draws a gap there, never a zero and never an interpolated value.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { ChartData } from './series';

/** `[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10]`; null = not measured at that point. */
export type JobSample = readonly [number, number | null, number | null, number | null, number | null];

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
  return Array.isArray(value) && value.length === 5 && isAmount(value[0]) && value.slice(1).every(amountOrNull);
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

/** The chart of the timeline: x in unix seconds (start + offset), the job's bytes and the VM's available bytes. */
export function jobChartData(timeline: JobTimeline): ChartData {
  const start = Date.parse(timeline.started_at);
  const samples = [...timeline.samples].sort((a, b) => a[0] - b[0]);
  return {
    x: samples.map((sample) => (start + sample[0]) / 1000),
    series: [
      { metric: 'job_bytes', values: samples.map((sample) => sample[1]) },
      { metric: 'mem_available_bytes', values: samples.map((sample) => sample[2]) },
    ],
  };
}

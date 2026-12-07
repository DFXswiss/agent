// The memory and CPU timeline of one ended job of a work VM or test run (JOB-TIMELINE; 08-monitoring.md section 4.1,
// 03-api.md section 4.11): `GET /v1/monitoring/job?id=<tr-… or j-…>` answers the job's own bytes and the VM's
// MemAvailable and memory pressure per point since the job started, the peak and whether the OOM killer ended it;
// `404 not_found` means the job has no timeline (a run of an older work image, a hub before this change). A point whose
// values but the offset are all null was missed; any null value (also `job_bytes` of a job outside a cgroup) is a gap in
// its chart, never a zero and never an interpolated value.
//
// The hub orders the points and computes what this view shows of them (E-58): `cores` per point (the cores the job used
// since the point before it; null where that is not known, never 0) and the `summary` (peak, highest pressure, most
// cores, missed points); the client only charts and formats them. The VM's memory pressure (PSI `some`/`full` avg10,
// percent 0…100 like the kernel reports it) of every point has its own chart (`jobPressureChartData`).
//
// The module loads with the timeline panel (`ui/screens/monitoring/JobMemoryPanel.tsx`), not with the first load of the
// app (06-web.md section 12.2): `loadJob` reads a timeline into the slice `monitoring` (`jobs`) when the user opens it.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { JobEntry, MonitoringContext, MonitoringState } from '../store/slices/monitoring';
import { sendErrorCode } from '../tasks/send';
import type { ChartData } from './series';

/**
 * `[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]`; null = not measured at that
 * point; the two pressures in percent (0…100). A point of five values (an earlier form, never released) is malformed.
 */
export type JobSample = readonly [number, number | null, number | null, number | null, number | null, number | null];

/** What the hub computed of the points (E-58): null where no point measured the value. */
export interface JobSummary {
  readonly points: number;
  readonly missing: number;
  readonly max_job_bytes: number | null;
  readonly min_available_bytes: number | null;
  readonly max_psi_some_avg10: number | null;
  readonly max_job_cores: number | null;
  /** The cgroup's peak, else the largest measured job bytes. */
  readonly peak_bytes: number | null;
  readonly oom_killed: boolean | null;
}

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
  /** The points in time order (the hub orders them). */
  readonly samples: readonly JobSample[];
  /** Per point the cores the job used since the point before it, null where not known (the hub's, E-58). */
  readonly cores: readonly (number | null)[];
  readonly summary: JobSummary;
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

const SUMMARY_AMOUNTS = [
  'max_job_bytes',
  'min_available_bytes',
  'max_psi_some_avg10',
  'max_job_cores',
  'peak_bytes',
] as const;

function isJobSummary(value: unknown): value is JobSummary {
  return (
    isRecord(value) &&
    isAmount(value.points) &&
    isAmount(value.missing) &&
    SUMMARY_AMOUNTS.every((field) => amountOrNull(value[field])) &&
    (value.oom_killed === null || typeof value.oom_killed === 'boolean')
  );
}

/**
 * The body of `GET /v1/monitoring/job`; a malformed body is `unavailable`, and so is a malformed point, since `cores`
 * goes point by point with `samples`.
 */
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
    !body.samples.every(isJobSample) ||
    !Array.isArray(body.cores) ||
    body.cores.length !== body.samples.length ||
    !body.cores.every(amountOrNull) ||
    !isJobSummary(body.summary) ||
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
    samples: body.samples,
    cores: body.cores,
    summary: body.summary,
  };
}

const NO_JOB: JobEntry = { status: 'loading', code: null, timeline: null };

/** The memory timeline entry of job `id` (loading before the first read). */
export const jobEntry = (state: MonitoringState, id: string): JobEntry => state.jobs[id] ?? NO_JOB;

/**
 * Reads the memory timeline of job `id` (`GET /v1/monitoring/job`) into the slice: a loaded timeline is not read again
 * (the job has ended), a missing one and a failed read are read again on the next call - the runner hands a timeline
 * to the hub a few seconds after the job's end, so "none yet" right after the end is no final answer.
 */
export async function loadJob(context: MonitoringContext, id: string): Promise<void> {
  const { store } = context;
  const generation = store.generation;
  const put = (entry: JobEntry) =>
    store.update('monitoring', (state) => ({ ...state, jobs: { ...state.jobs, [id]: entry } }));
  const previous = store.getState().monitoring.jobs[id];
  if (previous?.status === 'ready' || previous?.status === 'loading') return;
  put(NO_JOB);
  try {
    const timeline = parseJobTimeline(await context.client.request('GET', jobTarget(id)));
    if (store.generation === generation) put({ status: 'ready', code: null, timeline });
  } catch (error) {
    if (store.generation !== generation) return;
    const missing = error instanceof HubError && error.code === 'not_found';
    put({ status: missing ? 'missing' : 'error', code: missing ? null : sendErrorCode(error), timeline: null });
  }
}

/** The x axis of the timeline's points in unix seconds (start + offset). */
const axis = (timeline: JobTimeline): number[] => {
  const start = Date.parse(timeline.started_at);
  return timeline.samples.map((sample) => (start + sample[0]) / 1000);
};

/** The chart of the timeline: x in unix seconds (start + offset), the job's bytes and the VM's available bytes. */
export function jobChartData(timeline: JobTimeline): ChartData {
  const { samples } = timeline;
  return {
    x: axis(timeline),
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
  const { samples } = timeline;
  return {
    x: axis(timeline),
    series: [
      { metric: 'psi_some_avg10', values: samples.map((sample) => sample[3]) },
      { metric: 'psi_full_avg10', values: samples.map((sample) => sample[4]) },
    ],
  };
}

/** The chart of the job's CPU use: x as in `jobChartData`, the hub's cores per point. */
export function jobCpuChartData(timeline: JobTimeline): ChartData {
  return { x: axis(timeline), series: [{ metric: 'job_cores', values: [...timeline.cores] }] };
}

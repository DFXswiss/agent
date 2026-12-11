// The monitor of a task (ADR-940 sections 6 to 8, `contracts/common.json#/$defs/monitor`): the task's organization and
// workgroup, the hub's state with its
// reason, the interval and the bounds of the brakes, the times of the last run, success and hit, the last run, the open
// hits (digests only), the wakes of the last hour and the cost of the UTC day - plaintext metadata the hub reads from
// its database at request time. The web shows these values as the hub answers them and computes none of its own
// (CONTRIBUTING.md "The frontend shows what the database holds"); nothing here keeps an answer across loads.
//
// - `monitorOf(value)`: a `monitor` of the contract, else null.
// - `loadTaskMonitor`: `GET /v1/tasks/{task}/monitor`; null for `404 not_found` (a task that never had the mode).
// - `setMonitorPaused`: `PUT /v1/tasks/{task}/monitor {paused}` (writers of the workgroup); the monitor after it.
// - `loadMonitors`: `GET /v1/monitors`, the monitors of the tasks the user reads, the newest change first (at most 100);
//   items off the contract are left out.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

export const MONITOR_STATES = ['running', 'degraded', 'stale', 'paused', 'off'] as const;
export type MonitorState = (typeof MONITOR_STATES)[number];
export const MONITOR_REASONS = ['person', 'wake_cap', 'cost_cap', 'error', 'timeout'] as const;
export type MonitorReason = (typeof MONITOR_REASONS)[number];
export const RUN_STATES = ['ordered', 'ok', 'error', 'timeout'] as const;
export type RunState = (typeof RUN_STATES)[number];
export const SEVERITIES = ['info', 'warn', 'critical'] as const;

export interface MonitorRun {
  readonly run_id: string;
  readonly state: RunState;
  readonly error_code: string | null;
  readonly ordered_at: string;
  readonly ended_at: string | null;
  readonly hits: number | null;
}

export interface MonitorHit {
  readonly digest: string;
  readonly severity: (typeof SEVERITIES)[number];
  readonly opened_at: string;
  readonly acked: boolean;
  readonly muted_until: string | null;
}

export interface Monitor {
  readonly task_id: string;
  readonly org_id: string;
  readonly wg_id: string;
  readonly state: MonitorState;
  readonly reason: MonitorReason | null;
  readonly state_at: string;
  readonly interval_s: number;
  readonly wakes_per_hour: number;
  readonly daily_cost_cap_micro_usd: number;
  readonly check_version: number | null;
  readonly last_started_at: string | null;
  readonly last_ok_at: string | null;
  readonly last_hit_at: string | null;
  readonly last_error_code: string | null;
  readonly last_run: MonitorRun | null;
  readonly open_hits: readonly MonitorHit[];
  readonly wakes_last_hour: number;
  readonly cost_today_micro_usd: number;
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isTime = (value: unknown): boolean => isText(value) && !Number.isNaN(Date.parse(value));
const isTimeOrNull = (value: unknown): boolean => value === null || isTime(value);
const isTextOrNull = (value: unknown): boolean => value === null || isText(value);
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isCountOrNull = (value: unknown): boolean => value === null || isCount(value);
const oneOf =
  (values: readonly string[]) =>
  (value: unknown): boolean =>
    values.includes(value as string);

function isRun(value: unknown): value is MonitorRun {
  return (
    isRecord(value) &&
    isText(value.run_id) &&
    oneOf(RUN_STATES)(value.state) &&
    isTextOrNull(value.error_code) &&
    isTime(value.ordered_at) &&
    isTimeOrNull(value.ended_at) &&
    isCountOrNull(value.hits)
  );
}

function isHit(value: unknown): value is MonitorHit {
  return (
    isRecord(value) &&
    isText(value.digest) &&
    oneOf(SEVERITIES)(value.severity) &&
    isTime(value.opened_at) &&
    typeof value.acked === 'boolean' &&
    isTimeOrNull(value.muted_until)
  );
}

/** The checks of the fields of a `monitor`, by field. */
const FIELDS: Readonly<Record<keyof Monitor, (value: unknown) => boolean>> = {
  task_id: isText,
  org_id: isText,
  wg_id: isText,
  state: oneOf(MONITOR_STATES),
  reason: (value) => value === null || oneOf(MONITOR_REASONS)(value),
  state_at: isTime,
  interval_s: isCount,
  wakes_per_hour: isCount,
  daily_cost_cap_micro_usd: isCount,
  check_version: isCountOrNull,
  last_started_at: isTimeOrNull,
  last_ok_at: isTimeOrNull,
  last_hit_at: isTimeOrNull,
  last_error_code: isTextOrNull,
  last_run: (value) => value === null || isRun(value),
  open_hits: (value) => Array.isArray(value) && value.every(isHit),
  wakes_last_hour: isCount,
  cost_today_micro_usd: isCount,
};

/** A `monitor` of the contract (its fields, nothing else), else null. */
export function monitorOf(value: unknown): Monitor | null {
  if (!isRecord(value)) return null;
  const entries = Object.entries(FIELDS);
  if (!entries.every(([name, check]) => check(value[name]))) return null;
  return Object.fromEntries(entries.map(([name]) => [name, value[name]])) as unknown as Monitor;
}

const monitorPath = (task: string) => `/v1/tasks/${encodeURIComponent(task)}/monitor`;

/** The `monitor` of an answer; an answer off the contract is `unavailable`. */
function answered(answer: unknown): Monitor {
  const monitor = isRecord(answer) ? monitorOf(answer.monitor) : null;
  if (monitor === null) throw new HubError('unavailable', 200);
  return monitor;
}

/** The task's monitor, null for a task that never had the mode monitor on (`404 not_found`). */
export async function loadTaskMonitor(context: RequestsContext, task: string): Promise<Monitor | null> {
  try {
    return answered(await context.client.request('GET', monitorPath(task)));
  } catch (error) {
    if (error instanceof HubError && error.status === 404 && error.code === 'not_found') return null;
    throw error;
  }
}

/** Pauses (`true`) or resumes (`false`) the task's monitor; the monitor as the hub answers it after the change. */
export async function setMonitorPaused(context: RequestsContext, task: string, paused: boolean): Promise<Monitor> {
  return answered(await context.client.request('PUT', monitorPath(task), { body: { paused } }));
}

/** The monitors of the tasks the user reads, in the hub's order; items off the contract are left out. */
export async function loadMonitors(context: RequestsContext): Promise<Monitor[]> {
  const answer = await context.client.request('GET', '/v1/monitors');
  if (!isRecord(answer) || !Array.isArray(answer.monitors)) throw new HubError('unavailable', 200);
  return answer.monitors.map(monitorOf).filter((item): item is Monitor => item !== null);
}

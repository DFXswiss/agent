// The checks of a task's pull request heads on the platform's own CI (ADR-691, 16-ci-runners.md section 18.1): the CI
// area of the device that runs a check writes the event `ci.check` whenever the check's state changes; the header's
// `ref` is the run (one head as the CI controller follows it), the hub binds a run to its device and task.
//
// - `parseCiCheck`: the decrypted body checked against `contracts/events/objects.json` (`body_ci_check`: every field
//   required, no other field); anything else is null and is left out (never rendered);
// - `selectCiRuns`: the runs of one task, each with the latest valid body per check in scope order, newest run first;
//   a body that names another head than the run's first one is left out (a run is one head); an older run of the
//   same head by the same device (a restarted controller follows the head again under a new run) names the newest
//   one (`replaced_by`);
// - `pullCiChecks`: reads the newest pages of the task's `ci.check` events, or of one run's, into the store (the live
//   channel adds the later ones);
// - `ciFailed` / `runState`: whether a check is red and the state of a whole run (red as soon as one check is red,
//   green only when every check passed - like the aggregated commit status `agent/ci`).
//
// `log` of an ended check is its log reference: `{bytes, kept: "nowhere"}` since the hub stores no full log
// (ADR-080 addendum of 2026-12-12), or the encrypted log of a check that ended before, named by `log` (its `ref`
// the `job_id`), read and shown as text only by `core/logs` and `ui/logs/LogView` (never HTML, at most one 256 KiB
// page in the DOM).
import { parseTime } from '../encoding/time';
import { isUuid7 } from '../encoding/ids';
import {
  type Check,
  count,
  integer,
  type LogRef,
  logRef,
  matches,
  nullable,
  oneOf,
  pattern,
  sortedEntries,
  time,
} from '../chat/shape';
import type { TestSummary } from '../chat/testrun';
import type { ScopeEvents } from '../store/slices/events';
import type { StoreState } from '../store/store';
import { pullOnce, type TasksContext } from '../tasks/pull';

export const CI_CHECK_KIND = 'ci.check';

export const CI_STATES = [
  'held',
  'queued',
  'running',
  'passed',
  'failed',
  'timed_out',
  'cancelled',
  'error',
  'superseded',
] as const;
export type CiState = (typeof CI_STATES)[number];
/** The states of a check that has not ended yet. */
export const CI_OPEN: ReadonlySet<CiState> = new Set(['held', 'queued', 'running']);

export const CI_REASONS = [
  'superseded',
  'closed',
  'stopped',
  'cancelled',
  'credit_exhausted',
  'vm_lost',
  'transfer_failed',
  'start_failed',
  'workvm_unavailable',
  'timeout',
  'limit_exceeded',
  'runner_restarted',
  'archive_missing',
  'checks_unavailable',
  'lifetime',
  'disk_full',
  'other',
] as const;
export type CiReason = (typeof CI_REASONS)[number];

/** `body_ci_check`: one state of one check of a head. */
export interface CiCheck {
  readonly repo: string;
  readonly number: number;
  readonly sha: string;
  readonly check: string;
  readonly state: CiState;
  readonly reason: CiReason | null;
  readonly check_id: string | null;
  /** The job whose output `log` holds: the log's `ref` (04-crypto.md section 4.12). */
  readonly job_id: string | null;
  readonly queued_at: string;
  readonly started_at: string | null;
  readonly ended_at: string | null;
  readonly duration_ms: number | null;
  readonly exit_code: number | null;
  readonly summary: TestSummary | null;
  readonly log: LogRef | null;
  /**
   * The failure tail of a red check: the last 8 KiB of the output of its one step, secrets masked by the runner (ADR-080
   * clarification of 2026-12-16); null for every other check. An event of a runner before it has no field: read as
   * null (`parseCiCheck`).
   */
  readonly tail: string | null;
}

/** The largest failure tail of the contract (`body_ci_check.tail`: at most 8192 characters). */
export const TAIL_MAX = 8192;

const SUMMARY_SHAPE: Readonly<Record<keyof TestSummary, Check>> = {
  passed: nullable(count),
  failed: nullable(count),
  skipped: nullable(count),
  errors: nullable(count),
};

const SHAPE: Readonly<Record<Exclude<keyof CiCheck, 'tail'>, Check>> = {
  repo: pattern(/^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/),
  number: integer(1, 2147483647),
  sha: pattern(/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/),
  check: pattern(/^[a-z0-9][a-z0-9_-]{0,39}$/),
  state: oneOf(...CI_STATES),
  reason: nullable(oneOf(...CI_REASONS)),
  check_id: nullable(pattern(/^ck-[0-9a-f]{12}$/)),
  job_id: nullable(pattern(/^j-[0-9a-f]{12}$/)),
  queued_at: time,
  started_at: nullable(time),
  ended_at: nullable(time),
  duration_ms: nullable(count),
  exit_code: nullable(integer(0, 255)),
  summary: (value) => value === null || matches(value, SUMMARY_SHAPE),
  log: logRef,
};

const validTail = (value: unknown): value is string | null =>
  value === null || (typeof value === 'string' && value.length > 0 && value.length <= TAIL_MAX);

/**
 * A `ci.check` body, or null when it does not follow the contract. `tail` is the one optional field (absent from an
 * event of a runner before it, read as null); every other field is required and no other is allowed.
 */
export function parseCiCheck(body: unknown): CiCheck | null {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return null;
  const { tail, ...rest } = body as Record<string, unknown>;
  const found = tail === undefined ? null : tail;
  if (!validTail(found) || !matches(rest, SHAPE)) return null;
  return { ...(rest as unknown as Omit<CiCheck, 'tail'>), tail: found };
}

/** One run: a head of a pull request as the CI controller followed it, with the latest state of each check. */
export interface CiRun {
  readonly run: string;
  readonly wg: string;
  readonly task: string;
  readonly repo: string;
  readonly number: number;
  readonly sha: string;
  readonly queued_at: string;
  /** The latest body of each check, in the order the checks were first reported. */
  readonly checks: readonly CiCheck[];
  /**
   * The newest run of the same head by the same device when this one is older: a restarted CI controller follows a
   * head again under a new run and never ends the old one (ADR-691), so only the newest run of a head counts. A run of
   * another device never replaces one.
   */
  readonly replaced_by: string | null;
}

/** Whether a check ended red: anything but open and `passed` (a superseded check did not pass either). */
export const ciFailed = (check: Pick<CiCheck, 'state'>): boolean =>
  !CI_OPEN.has(check.state) && check.state !== 'passed';

export type RunState = 'failed' | 'running' | 'passed';

/** A run is red as soon as one check is red, green only when every check passed, else it runs (fail-closed). */
export function runState(run: Pick<CiRun, 'checks'>): RunState {
  if (run.checks.some(ciFailed)) return 'failed';
  return run.checks.length > 0 && run.checks.every((check) => check.state === 'passed') ? 'passed' : 'running';
}

/** The checks of one run at most: the limit of `.agent/ci.json` (16-ci-runners.md section 18.1); more are left out. */
export const CHECKS_MAX = 20;

const sameHead = (a: CiCheck, b: Pick<CiRun, 'repo' | 'number' | 'sha'>) =>
  a.repo === b.repo && a.number === b.number && a.sha === b.sha;

function collectRuns(scope: ScopeEvents | undefined, wg: string, task: string): readonly CiRun[] {
  const runs = new Map<string, { head: CiCheck; author: string; checks: Map<string, CiCheck> }>();
  for (const entry of sortedEntries(scope)) {
    if (entry.status !== 'verified' || entry.header!.kind !== CI_CHECK_KIND || entry.header!.task !== task) continue;
    const ref = entry.header!.ref as string;
    const body = parseCiCheck(entry.body);
    if (body === null || !isUuid7(ref)) continue;
    const known = runs.get(ref);
    if (known === undefined) {
      runs.set(ref, { head: body, author: entry.header!.author as string, checks: new Map([[body.check, body]]) });
    } else if (sameHead(body, known.head) && (known.checks.has(body.check) || known.checks.size < CHECKS_MAX)) {
      known.checks.set(body.check, body);
    }
  }
  const sorted = [...runs.entries()]
    .map(([run, { head, author, checks }], index) => ({ index, run, head, author, checks: [...checks.values()] }))
    .sort((a, b) => parseTime(b.head.queued_at) - parseTime(a.head.queued_at) || b.index - a.index);
  const newest = new Map<string, string>();
  return sorted.map(({ run, head, author, checks }) => {
    // only a run of the same device replaces an older one (a restarted controller); another device's run never does
    const key = `${author} ${head.repo} ${head.number} ${head.sha}`;
    const first = newest.get(key);
    if (first === undefined) newest.set(key, run);
    return {
      run,
      wg,
      task,
      repo: head.repo,
      number: head.number,
      sha: head.sha,
      queued_at: head.queued_at,
      checks,
      replaced_by: first ?? null,
    };
  });
}

/** A selector of the runs of `task` (newest first), memoized on the workgroup's scope. */
export function selectCiRuns(wg: string, task: string): (state: StoreState) => readonly CiRun[] {
  let last: { scope: unknown; runs: readonly CiRun[] } | null = null;
  return (state) => {
    const scope = state.events[wg];
    if (last !== null && last.scope === scope) return last.runs;
    last = { scope, runs: collectRuns(scope, wg, task) };
    return last.runs;
  };
}

/** Pages of `ci.check` events read at most when a view opens (newest first; the live channel adds later ones). */
export const CI_PAGES = 4;

/**
 * Reads the newest `ci.check` events of `task` into the store; with `run` also the pages of that run, which may be
 * older than the task's newest (the task's newest pages hold a newer run of its head, `replaced_by`).
 */
export async function pullCiChecks(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  run?: string,
): Promise<number> {
  const query = { kinds: [CI_CHECK_KIND], task, pages: CI_PAGES };
  const pulls = [pullOnce(context, org, wg, query)];
  if (run !== undefined) pulls.push(pullOnce(context, org, wg, { ...query, ref: run }));
  const counts = await Promise.all(pulls);
  return counts.reduce((sum, count) => sum + count, 0);
}

/** The `run` parameter of a page address when it is a run ID, else null (anything else is ignored). */
export function runParam(search: string): string | null {
  const value = new URLSearchParams(search).get('run');
  return value !== null && isUuid7(value) ? value : null;
}

// The test runs of a session (ADR-080, 13-work-vm.md section 12): the operation `test.run` runs a command in a fresh
// VM and writes the event `test.run` when the run starts (`running`) and when it ends.
//
// - `parseTestRun`: the decrypted body checked against `contracts/events/objects.json` (`body_test_run`: every field
//   required but the optional `resources` of ADR-390, `tail` and the command's measures, no other field); anything
//   else is null and the chat shows a neutral row instead of content;
// - `parseTestRunResult`: the operation's result (`result_test_run` of `contracts/ops/objects.json`) for the card;
// - the timeline keeps the latest item per run through `latestRuns` of `workvm.ts` (the session panel's list of the
//   runs was a second rendering of them and is gone, ADR-642);
// - `summaryCounts` / `runFailed`: the parts of the summary text ("Tests: 3 failed, 12 passed") and whether the run
//   is red;
// - `shownRun`: state and reason as shown – a run whose own last event still says `running` while the hub ended its
//   operation `failed` with `device_failed` is cancelled by the device failure (the hub cannot write the encrypted run
//   event, so the operation state wins; ADR-087 section 5).
import {
  type Check,
  COMMAND_MEASURES,
  type CommandMeasures,
  count,
  flag,
  type LogRef,
  logRef,
  matches,
  nullable,
  oldSize,
  oneOf,
  packageCpus,
  pattern,
  resources,
  text,
  time,
  uuid,
  integer,
  type WorkvmResources,
  type WorkvmSize,
} from './shape';
import type { OperationRow } from '../store/slices/operations';

export const TEST_RUN_KIND = 'test.run';
export const TEST_RUN_TYPE = 'test.run';

export const TEST_KINDS = ['lint', 'format', 'unit', 'integration', 'security', 'custom'] as const;
export type TestKind = (typeof TEST_KINDS)[number];
export const TEST_STATES = ['running', 'passed', 'failed', 'error', 'timed_out', 'cancelled'] as const;
export type TestState = (typeof TEST_STATES)[number];
export const TEST_REASONS = [
  'credit_exhausted',
  'restart',
  'start_failed',
  'transfer_failed',
  'vm_lost',
  'cancelled',
  'vault_helper',
  'vault_refused',
  'lifetime',
  'disk_full',
] as const;
export type TestReason = (typeof TEST_REASONS)[number];

/** The counts of a summary line the runner recognised; each null when the line does not name it. */
export interface TestSummary {
  readonly passed: number | null;
  readonly failed: number | null;
  readonly skipped: number | null;
  readonly errors: number | null;
}

/** `result_test_run`: the result of the operation. */
export interface TestRunResult {
  readonly run_id: string;
  readonly state: TestState;
  readonly exit_code: number | null;
  readonly duration_ms: number;
  readonly ready_ms: number;
  readonly summary: TestSummary | null;
  readonly log: LogRef | null;
  /** The output's last part: only in results and events written before 2026-12-12 - the hub stores no output
   * since (owner decision of 2026-12-12, `stored_result_test_run`). */
  readonly tail?: string;
  readonly reason: TestReason | null;
  /** The declared need, the size and the reason (optional, ADR-390). */
  readonly resources?: WorkvmResources;
  /** The hard lifetime of the run's VM while the hub names one (optional, ADR-1849). */
  readonly lifetime?: TestRunLifetime;
}

/** `test_run_lifetime` (ADR-1849): the bound from the VM's allocation, its deadline, whether it ended the run and
 * whether the VM's deletion is confirmed. */
export interface TestRunLifetime {
  readonly limit_seconds: number;
  readonly deadline_at: string;
  readonly reached: boolean;
  readonly cleanup: 'deleted' | 'pending';
}

/** `body_test_run`: the result fields plus the run's parameters and times; `command` is the program name only since
 * 2026-12-12, with the whole command's measures (`CommandMeasures`). */
export interface TestRun extends Omit<TestRunResult, 'lifetime'>, CommandMeasures {
  readonly operation_id: string;
  readonly kind: TestKind;
  readonly command: string;
  readonly cwd: string;
  /** The size name of a run written before the VM packages (history); a run written since names `cpus`,
   *  `memory_mib` and `disk_gib` instead (owner rule of 2026-12-14); exactly one of the two. */
  readonly size?: WorkvmSize;
  readonly cpus?: number;
  readonly memory_mib?: number;
  readonly disk_gib?: number;
  readonly started_at: string;
  readonly ended_at: string | null;
}

const SUMMARY_SHAPE: Readonly<Record<keyof TestSummary, Check>> = {
  passed: nullable(count),
  failed: nullable(count),
  skipped: nullable(count),
  errors: nullable(count),
};

const LIFETIME_SHAPE: Readonly<Record<keyof TestRunLifetime, Check>> = {
  limit_seconds: integer(1, 5400),
  deadline_at: time,
  reached: flag,
  cleanup: oneOf('deleted', 'pending'),
};

const lifetime: Check = (value) => matches(value, LIFETIME_SHAPE);

const RESULT_SHAPE: Readonly<Record<Exclude<keyof TestRunResult, 'resources' | 'tail' | 'lifetime'>, Check>> = {
  run_id: pattern(/^tr-[0-9a-f]{12}$/),
  state: oneOf(...TEST_STATES),
  exit_code: nullable(integer(0, 255)),
  duration_ms: count,
  ready_ms: count,
  summary: (value) => value === null || matches(value, SUMMARY_SHAPE),
  log: logRef,
  reason: nullable(oneOf(...TEST_REASONS)),
};

const OPTIONAL = { resources, tail: text(8192) };
/** The optional fields of the operation's result: the event `test.run` carries no `lifetime` (`body_test_run`). */
const RESULT_OPTIONAL = { ...OPTIONAL, lifetime };

const PACKAGE_FIELDS = ['cpus', 'memory_mib', 'disk_gib'] as const;
const RUN_OPTIONAL = {
  ...OPTIONAL,
  ...COMMAND_MEASURES,
  size: oldSize,
  cpus: packageCpus,
  memory_mib: integer(1, 4194304),
  disk_gib: integer(1, 65536),
};

const RUN_SHAPE: Readonly<
  Record<
    Exclude<
      keyof TestRun,
      'resources' | 'tail' | 'lifetime' | keyof CommandMeasures | 'size' | (typeof PACKAGE_FIELDS)[number]
    >,
    Check
  >
> = {
  ...RESULT_SHAPE,
  operation_id: uuid,
  kind: oneOf(...TEST_KINDS),
  command: text(4096),
  cwd: text(4096),
  started_at: time,
  ended_at: nullable(time),
};

/** The size of a run: the old size name alone, or all of `cpus`, `memory_mib` and `disk_gib` (`TestRun.size`). */
const sized = (body: Record<string, unknown>): boolean =>
  Object.hasOwn(body, 'size')
    ? PACKAGE_FIELDS.every((key) => !Object.hasOwn(body, key))
    : PACKAGE_FIELDS.every((key) => Object.hasOwn(body, key));

/** A `test.run` body, or null when it does not follow the contract. */
export const parseTestRun = (body: unknown): TestRun | null =>
  matches(body, RUN_SHAPE, RUN_OPTIONAL) && sized(body) ? (body as unknown as TestRun) : null;

/** A `test.run` operation result, or null when it does not follow the contract. */
export const parseTestRunResult = (result: unknown): TestRunResult | null =>
  matches(result, RESULT_SHAPE, RESULT_OPTIONAL) ? (result as unknown as TestRunResult) : null;

/** Whether the run ended red: anything but `running` and `passed`. */
export const runFailed = (run: Pick<TestRunResult, 'state'>): boolean =>
  run.state !== 'running' && run.state !== 'passed';

/** The operation error code of a test run cancelled by a device failure (`contracts/enums/operation-error-codes.json`). */
export const DEVICE_FAILED = 'device_failed';

export interface ShownRun {
  readonly state: TestState;
  readonly reason: TestReason | typeof DEVICE_FAILED | null;
  /** The run's own event still says `running`, but the device that ran it failed. */
  readonly deviceFailed: boolean;
}

/** State and reason of a run as shown, with its operation row when known (module comment). */
export function shownRun(
  run: Pick<TestRunResult, 'state' | 'reason'>,
  operation: Pick<OperationRow, 'state' | 'error_code'> | null | undefined,
): ShownRun {
  const deviceFailed =
    run.state === 'running' && operation?.state === 'failed' && operation.error_code === DEVICE_FAILED;
  return deviceFailed
    ? { state: 'cancelled', reason: DEVICE_FAILED, deviceFailed }
    : { state: run.state, reason: run.reason, deviceFailed };
}

const SUMMARY_ORDER = ['failed', 'errors', 'passed', 'skipped'] as const;
export type SummaryPart = (typeof SUMMARY_ORDER)[number];

/** The non-zero counts of a summary, red ones first (`[["failed", 3], ["passed", 12]]`); empty without counts. */
export function summaryCounts(summary: TestSummary | null): [SummaryPart, number][] {
  if (summary === null) return [];
  return SUMMARY_ORDER.filter((part) => (summary[part] ?? 0) > 0).map((part) => [part, summary[part]!]);
}

// The work VM events of a session (13-work-vm.md sections 8 and 10, ADR-059 decisions 8-10):
//
// - `parseWorkvmRun` / `parseWorkvmState`: the decrypted body checked against `contracts/events/objects.json`
//   (`body_workvm_run`, `body_workvm_state`: every field required except the optional `log`, `resources`, `output`
//   and command measures of a run and `requested_at` of a state, no other field); anything else is null and the chat
//   shows a neutral row;
// - `resourcesText`: the size a job got and why (ADR-390) as a translation key and its values; `sizeText`: the size
//   of a VM - its cores, in packages of 1 CPU core, 2 GiB RAM, 15 GiB disk (owner rule of 2026-12-14), or the old size name of a
//   record written before (history);
// - `latestRuns`: a job (and a test run, `testrun.ts`) is written when it starts and again when it is final; the
//   timeline keeps only the latest item per `job_id` / `run_id`, so a running item is replaced by the final one;
// - `workvmRuntime`: the runtime of a set of work VMs (KONZEPT idea 46): `runtime_ms` of a VM's `deleted` or
//   `stopped` event, or `now − started_at` while it is created;
// - `selectWorkvmStates`: the valid `workvm.state` bodies of a task and of one of its sessions (every VM the session
//   wrote a state event of or ran a job in, with all events of that VM in the task), memoized on the scope's events;
// - `selectWorkvmRequests` and `workvmPanel`: the state of the session's work VM for the session panel – `starting`
//   while a `workvm.request` operation of the session is open or an implicit start wrote `starting` and no VM of the
//   session runs (with the countdown to the 10 s target of KONZEPT §3), `running`, `stopped` (paused session),
//   `deleted` (the last VM, with its reason) or `none`.
import { parseTime } from '../encoding/time';
import { isRecord } from '../registry';
import {
  type Check,
  COMMAND_MEASURES,
  type CommandMeasures,
  count,
  flag,
  integer,
  type LogRef,
  logRef,
  matches,
  nullable,
  oldSize,
  oneOf,
  pattern,
  resources,
  sortedEntries,
  text,
  time,
  type WorkvmResources,
  type WorkvmSize,
} from './shape';
import { parseTestRun, TEST_RUN_KIND } from './testrun';
import { FINAL_STATES, type OperationRow } from '../store/slices/operations';
import type { ScopeEvents } from '../store/slices/events';
import type { StoreState } from '../store/store';
import '../i18n/lazy/workvm';

export const RUN_KIND = 'workvm.run';
export const STATE_KIND = 'workvm.state';

export const RUN_STATES = ['running', 'exited', 'killed', 'timed_out', 'lost'] as const;
export type RunState = (typeof RUN_STATES)[number];

export const VM_STATES = ['created', 'deleted', 'starting', 'stopped'] as const;
export type VmState = (typeof VM_STATES)[number];
export const VM_REASONS = [
  'released',
  'idle',
  'session_ended',
  'task_closed',
  'failed',
  'restart',
  'session_paused',
  'credit_exhausted',
  'resized',
] as const;
export type VmReason = (typeof VM_REASONS)[number];

/** `body_workvm_run`; `command` is the program name only since 2026-12-12, with the whole command's measures
 * (`CommandMeasures`). */
export interface WorkvmRun extends CommandMeasures {
  readonly workvm_id: string;
  readonly job_id: string;
  readonly kind: 'exec' | 'browse';
  readonly command: string;
  readonly state: RunState;
  readonly exit_code: number | null;
  readonly started_at: string;
  readonly ended_at: string | null;
  readonly duration_ms: number;
  /** The output: only in events written before 2026-12-12 - the hub stores no output since (owner decision of
   * 2026-12-12, `body_workvm_run`). */
  readonly output?: string;
  readonly output_bytes: number;
  /** The log reference when the output was longer than the event keeps (optional, ADR-080): its size and where it
   * stays, or an encrypted log object the hub stored before 2026-12-12. */
  readonly log?: LogRef | null;
  /** The declared need, the size and the reason of an `exec` job (optional, ADR-390). */
  readonly resources?: WorkvmResources;
}

export interface WorkvmState {
  readonly workvm_id: string;
  readonly state: VmState;
  readonly scope: 'task' | 'session';
  /** The size name of a state written before the VM packages (history); a state written since names only its cores,
   *  memory and disk. */
  readonly size?: WorkvmSize;
  readonly cpus: number;
  readonly memory_mib: number;
  readonly disk_gib: number;
  readonly implicit: boolean;
  readonly reason: VmReason | null;
  readonly started_at: string;
  readonly ended_at: string | null;
  readonly runtime_ms: number;
  /** When the request that obtained the VM came, before its wait in the capacity queue (optional, ADR-477 §6). */
  readonly requested_at?: string;
}

const workvmId = pattern(/^wvm-[0-9a-f]{8}$/);
/** A run's machine: a work VM, or a dedicated Mac (ADR-325: a command on the Mac is a `workvm.run` of its `mac_id`). */
const machineId = pattern(/^(wvm|mac)-[0-9a-f]{8}$/);

const RUN_SHAPE: Readonly<
  Record<Exclude<keyof WorkvmRun, 'log' | 'resources' | 'output' | keyof CommandMeasures>, Check>
> = {
  workvm_id: machineId,
  job_id: pattern(/^j-[0-9a-f]{12}$/),
  kind: oneOf('exec', 'browse'),
  command: text(4096),
  state: oneOf(...RUN_STATES),
  exit_code: nullable(integer(0, 255)),
  started_at: time,
  ended_at: nullable(time),
  duration_ms: count,
  output_bytes: count,
};
const RUN_OPTIONAL = { log: logRef, resources, output: text(65536), ...COMMAND_MEASURES };

const STATE_SHAPE: Readonly<Record<Exclude<keyof WorkvmState, 'requested_at' | 'size'>, Check>> = {
  workvm_id: workvmId,
  state: oneOf(...VM_STATES),
  scope: oneOf('task', 'session'),
  // up to 64: a VM of the old size names had up to 16 cores
  cpus: integer(1, 64),
  memory_mib: integer(512, 262144),
  disk_gib: integer(1, 4096),
  implicit: flag,
  reason: nullable(oneOf(...VM_REASONS)),
  started_at: time,
  ended_at: nullable(time),
  runtime_ms: count,
};

/** A `workvm.run` body, or null when it does not follow the contract. */
export const parseWorkvmRun = (body: unknown): WorkvmRun | null =>
  matches(body, RUN_SHAPE, RUN_OPTIONAL) ? (body as unknown as WorkvmRun) : null;

/** A `workvm.state` body, or null when it does not follow the contract. */
export const parseWorkvmState = (body: unknown): WorkvmState | null =>
  matches(body, STATE_SHAPE, { requested_at: time, size: oldSize }) ? (body as unknown as WorkvmState) : null;

/** How the size of a VM is named: `workvm.state.size.cores` with its cores for a record of the VM packages (owner rule
 *  of 2026-12-14), the label of its old size name for a record written before (history). */
export interface SizeText {
  readonly key: string;
  readonly values: Readonly<Record<string, number>>;
}

export function sizeText(record: { readonly size?: WorkvmSize; readonly cpus?: number }): SizeText {
  if (record.size !== undefined) return { key: `workvm.state.size.${record.size}`, values: {} };
  return { key: 'workvm.state.size.cores', values: { cpus: record.cpus ?? 0 } };
}

/**
 * The line of a job's `resources` (ADR-390): which text (`workvm.resources.<reason>`), the size (`sizeText`; its CPUs
 * and memory are the work VM's own, which `workvm.state.resources` shows) and what the declaration asks for.
 */
export interface ResourcesText {
  readonly key:
    | 'workvm.resources.declared'
    | 'workvm.resources.not_declared'
    | 'workvm.resources.enlarged'
    | 'workvm.resources.requested';
  readonly size: SizeText;
  /** The declaration: `path:line` of each, what it asks for; null without one. */
  readonly need: {
    readonly sources: string;
    readonly cpus: number;
    readonly memory_mib: number;
    readonly disk: number | null;
  } | null;
}

export function resourcesText(given: WorkvmResources): ResourcesText {
  const declared = given.declared;
  return {
    key:
      declared === null
        ? given.reason === 'requested'
          ? 'workvm.resources.requested'
          : 'workvm.resources.not_declared'
        : `workvm.resources.${given.reason === 'enlarged' ? 'enlarged' : 'declared'}`,
    size: sizeText(given),
    need:
      declared === null
        ? null
        : {
            sources: declared.sources.join(', '),
            cpus: declared.cpus,
            memory_mib: declared.memory_mib,
            disk: declared.disk_gib,
          },
  };
}

/**
 * Whether the output is only the tail of the job's output (`output_bytes` counts the whole output in UTF-8); false
 * for a run without stored output.
 */
export const outputTruncated = (run: WorkvmRun): boolean =>
  run.output !== undefined && new TextEncoder().encode(run.output).length < run.output_bytes;

/**
 * The ID a `workvm.run` (`job_id`), `test.run` (`run_id`) or `browser.state` (`browser_id`, one card per browser
 * session, KOR-44) item is replaced by, else undefined.
 */
function runKey(kind: string, body: unknown): string | undefined {
  if (kind === RUN_KIND) return parseWorkvmRun(body)?.job_id;
  if (kind === TEST_RUN_KIND) return parseTestRun(body)?.run_id;
  // the browser ID alone (the body check of `core/browser/shape.ts` stays out of the start of the app)
  if (kind === 'browser.state' && isRecord(body) && typeof body.browser_id === 'string') return body.browser_id;
  return undefined;
}

/**
 * `items` (in timeline order) without the `workvm.run` / `test.run` items that a later item of the same `job_id` /
 * `run_id` replaces; items with an invalid body are kept (the chat shows them as neutral rows).
 */
export function latestRuns<T extends { readonly kind: string; readonly body: unknown }>(items: readonly T[]): T[] {
  const seen = new Set<string>();
  const kept: T[] = [];
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index]!;
    const id = runKey(item.kind, item.body);
    if (id !== undefined) {
      if (seen.has(id)) continue;
      seen.add(id);
    }
    kept.push(item);
  }
  return kept.reverse();
}

export interface Runtime {
  /** Summed runtime in ms. */
  readonly ms: number;
  /** Number of distinct work VMs. */
  readonly vms: number;
  /** Whether one of them is still created (its runtime grows with `now`). */
  readonly running: boolean;
}

/**
 * Per `workvm_id` its current event: a `deleted` event stays (nothing follows a deletion, also when an earlier event
 * arrives late), else the last event in `states` order (scope order: a stopped VM that starts again is `starting`,
 * then `created`).
 */
function currentByVm(states: readonly WorkvmState[]): Map<string, WorkvmState> {
  const byVm = new Map<string, WorkvmState>();
  for (const state of states) {
    if (byVm.get(state.workvm_id)?.state !== 'deleted') byVm.set(state.workvm_id, state);
  }
  return byVm;
}

/** A VM that has ended its running time: `runtime_ms` of the event counts. */
const ended = (state: WorkvmState): boolean => state.state === 'deleted' || state.state === 'stopped';

/**
 * The runtime of the work VMs of `states`: per `workvm_id` the `runtime_ms` of its current `deleted` or `stopped`
 * event, else `now − started_at` of its `created` event (never negative); a VM that is only `starting` has no runtime.
 */
export function workvmRuntime(states: readonly WorkvmState[], now: number): Runtime {
  const byVm = currentByVm(states.filter((state) => state.state !== 'starting'));
  let ms = 0;
  let running = false;
  for (const state of byVm.values()) {
    if (ended(state)) {
      ms += state.runtime_ms;
    } else {
      running = true;
      ms += Math.max(0, now - parseTime(state.started_at));
    }
  }
  return { ms, vms: byVm.size, running };
}

const UNITS: readonly [string, number][] = [
  ['h', 3_600_000],
  ['min', 60_000],
  ['s', 1000],
];

/** `2 h 5 min 3 s`, `4 min`, `0 s`: the non-zero units of the whole seconds (hours are not folded into days). */
export function formatRuntime(ms: number): string {
  let rest = Math.floor(Math.max(0, ms) / 1000) * 1000;
  const parts: string[] = [];
  for (const [symbol, size] of UNITS) {
    const amount = Math.floor(rest / size);
    rest -= amount * size;
    if (amount > 0) parts.push(`${amount} ${symbol}`);
  }
  return parts.length === 0 ? '0 s' : parts.join(' ');
}

export interface WorkvmStates {
  readonly task: readonly WorkvmState[];
  readonly session: readonly WorkvmState[];
}

function collectStates(scope: ScopeEvents | undefined, task: string, session: string): WorkvmStates {
  const all: { session: unknown; body: WorkvmState }[] = [];
  // the VMs of the session: those it wrote a state event of, and those it ran a job in (the task VM another session
  // of the task obtained)
  const own = new Set<string>();
  for (const entry of sortedEntries(scope)) {
    if (entry.status !== 'verified' || entry.header!.task !== task) continue;
    if (entry.header!.kind === RUN_KIND) {
      const run = entry.header!.session === session ? parseWorkvmRun(entry.body) : null;
      if (run !== null) own.add(run.workvm_id);
      continue;
    }
    if (entry.header!.kind !== STATE_KIND) continue;
    const body = parseWorkvmState(entry.body);
    if (body === null) continue;
    all.push({ session: entry.header!.session, body });
    if (entry.header!.session === session) own.add(body.workvm_id);
  }
  return {
    task: all.map((state) => state.body),
    session: all.filter((state) => own.has(state.body.workvm_id)).map((state) => state.body),
  };
}

/** A selector of the valid `workvm.state` bodies of `task` and of `session`, memoized on the scope's events. */
export function selectWorkvmStates(wg: string, task: string, session: string): (state: StoreState) => WorkvmStates {
  let last: { scope: unknown; states: WorkvmStates } | null = null;
  return (state) => {
    const scope = state.events[wg];
    if (last !== null && last.scope === scope) return last.states;
    last = { scope, states: collectStates(scope, task, session) };
    return last.states;
  };
}

export const REQUEST_TYPE = 'workvm.request';

/** A selector of the `workvm.request` operations of `session` (memoized on the operation rows). */
export function selectWorkvmRequests(session: string): (state: StoreState) => readonly OperationRow[] {
  let last: { rows: unknown; requests: readonly OperationRow[] } | null = null;
  return (state) => {
    const rows = state.operations.rows;
    if (last !== null && last.rows === rows) return last.requests;
    const requests = Object.values(rows).filter((row) => row.type === REQUEST_TYPE && row.session_id === session);
    last = { rows, requests };
    return last.requests;
  };
}

/** The ready target of a work VM (KONZEPT §3: under ten seconds). */
export const START_TARGET_MS = 10_000;

export type PanelPhase = 'none' | 'starting' | 'running' | 'stopped' | 'deleted';

export interface WorkvmPanel {
  readonly phase: PanelPhase;
  /** The running VM, else the last VM of the session (by start), else null. */
  readonly vm: WorkvmState | null;
  /** `starting`: time since the oldest open request or implicit start. */
  readonly elapsedMs: number;
  /** `starting`: time left to the 10 s target (never negative). */
  readonly remainingMs: number;
  /** `starting`: the target has passed. */
  readonly overdue: boolean;
}

/**
 * The state of the session's work VM: `states` are the session's `workvm.state` bodies (`selectWorkvmStates`),
 * `requests` its `workvm.request` operations, `now` the browser time. A VM runs while its current event is
 * `created`; it starts while a request is open or its current event is `starting` (an implicit start writes it before
 * the VM exists, ADR-080 section 5); else the last VM is `stopped` (a paused session, it starts again on the next use)
 * or `deleted`.
 */
export function workvmPanel(
  states: readonly WorkvmState[],
  requests: readonly OperationRow[],
  now: number,
): WorkvmPanel {
  const byVm = currentByVm(states);
  let last: WorkvmState | null = null;
  for (const state of byVm.values()) {
    if (last === null || parseTime(state.started_at) >= parseTime(last.started_at)) last = state;
  }
  const current = [...byVm.values()];
  const running = current.find((state) => state.state === 'created') ?? null;
  const idle = { elapsedMs: 0, remainingMs: 0, overdue: false };
  if (running !== null) return { phase: 'running', vm: running, ...idle };
  const open = [
    ...requests.filter((row) => !FINAL_STATES.has(row.state)).map((row) => parseTime(row.created_at)),
    ...current.filter((state) => state.state === 'starting').map((state) => parseTime(state.started_at)),
  ];
  if (open.length > 0) {
    const elapsedMs = Math.max(0, now - Math.min(...open));
    return {
      phase: 'starting',
      vm: last,
      elapsedMs,
      remainingMs: Math.max(0, START_TARGET_MS - elapsedMs),
      overdue: elapsedMs > START_TARGET_MS,
    };
  }
  return { phase: last === null ? 'none' : last.state === 'stopped' ? 'stopped' : 'deleted', vm: last, ...idle };
}

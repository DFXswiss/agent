// The waiting and run time of a task's test runs and work VM jobs (ADR-477 section 6; twin of
// `agent_platform/machines.py`). The hub never sees these: they live in the sealed `test.run` (`ready_ms`: the wait for
// the test VM, `duration_ms`: the run), `workvm.run` (a job of a work VM or a dedicated Mac) and `workvm.state` events
// of the task.
//
// - Test runs, the newest state of each: requested at (its start once the VM was ready minus the wait), waiting
//   (`ready_ms`), run time (while it runs: the time since its start), result (an `error` with reason `vm_lost` is
//   `lost`) and the size it reserved. A run still waiting for its VM has no event yet: it appears once it is ready.
// - Jobs, the newest state of each: a work VM waits from its request (`requested_at` of its state, before any wait in
//   the capacity queue; from an older runner the earliest `started_at`) to its `created` event; the first job of that
//   VM waited for it (requested at = its start minus the wait), later jobs found it ready. Run time `duration_ms`;
//   while it runs, the time since its start. `lost`: the VM was released while the job ran. A job of a dedicated Mac
//   has no work VM size.
// - Summary: counts per result and the summed waiting and run times. The capacity the VMs reserved is the hub's
//   (the `vcpu` and `memory` quantities of the task's equivalent, `./consumption.ts`). A run or VM of the packages of
//   1 CPU core, 2 GiB RAM, 15 GiB disk (owner rule of 2026-12-14) names its own cores and memory; for an older record of a size
//   name they are the hub's (`sizes` of its answer, history): the web keeps no table of sizes. A reservation is never
//   use.
import { parseTime } from '../encoding/time';
import { memoize } from '../store/selectors';
import type { Sizes } from './consumption';
import type { WorkvmRun, WorkvmState } from '../chat/workvm';
import type { TestRun } from '../chat/testrun';

export const LOST = 'lost';

/** A verified body with the time of its event. */
export interface Timed<T> {
  readonly ts: string;
  readonly body: T;
}

export interface TestRunRow {
  readonly runId: string;
  readonly requestedAt: number;
  readonly waitingMs: number;
  readonly runMs: number;
  readonly result: string;
  /** The old size name of a run written before the VM packages (history); null for a run of the packages, which
   *  names its cores itself. */
  readonly size: string | null;
  /** Null for an old size the hub's table does not name. */
  readonly cpus: number | null;
  readonly memoryMib: number | null;
}

export interface JobRow {
  readonly jobId: string;
  readonly workvmId: string;
  readonly requestedAt: number;
  readonly waitingMs: number;
  readonly runMs: number;
  readonly result: string;
  /** The old size name of a VM written before the VM packages (history); null for a VM of the packages and for a job
   *  of a dedicated Mac (or a VM without a state event), which have no `cpus` either. */
  readonly size: string | null;
  readonly cpus: number | null;
  readonly memoryMib: number | null;
}

export interface VmTimes {
  /** The old size name (history); null for a VM of the packages. */
  readonly size: string | null;
  readonly cpus: number;
  readonly memoryMib: number;
  readonly waitingMs: number;
  readonly upMs: number;
}

export interface MachineSummary {
  readonly testRuns: number;
  readonly testResults: Readonly<Record<string, number>>;
  readonly testWaitingMs: number;
  readonly testRunMs: number;
  readonly jobs: number;
  readonly jobResults: Readonly<Record<string, number>>;
  readonly jobWaitingMs: number;
  readonly jobRunMs: number;
  readonly lost: number;
}

export interface Machines {
  readonly testRuns: readonly TestRunRow[];
  readonly jobs: readonly JobRow[];
  readonly summary: MachineSummary;
}

function latest<T>(items: readonly Timed<T>[], key: (body: T) => string): Map<string, T> {
  const found = new Map<string, T>();
  for (const item of items) found.set(key(item.body), item.body);
  return found;
}

/** The parsed times of an event object, by field. */
const parsedTimes = memoize((_owner: object) => new Map<string, number>());

/**
 * `parseTime(text)` of the field `field` of an event (its body or its timed item), once per event object: the tab keeps
 * the objects of its events from one read of them to the next (`collect` of `runtime.ts`), and reads them again at
 * every change of the scope's events (KOR-35).
 */
function timeOf(owner: object, field: string, text: unknown): number {
  const times = parsedTimes(owner);
  let found = times.get(field);
  if (found === undefined) {
    found = parseTime(text);
    times.set(field, found);
  }
  return found;
}

function counts(results: readonly string[]): Record<string, number> {
  const found: Record<string, number> = {};
  for (const result of [...results].sort()) found[result] = (found[result] ?? 0) + 1;
  return found;
}

/**
 * A row of the breakdown as the clock sees it (KOR-35): `fixed` when nothing of it depends on the time - it is built
 * once and keeps its object at every tick -, else `at` builds it for a time; `id` and `requestedAt` order the rows,
 * `moves` when the request time itself moves with the time (the first job of a VM that still waits for it).
 */
type Clocked<R> =
  | { readonly id: string; readonly requestedAt: number; readonly moves: false; readonly fixed: R; readonly at: null }
  | {
      readonly id: string;
      readonly requestedAt: number;
      readonly moves: boolean;
      readonly fixed: null;
      readonly at: (now: number) => R;
    };

/** Newest request first, the higher ID first on the same time (06-web.md section 5.2c). */
const byRequestDesc = (a: { requestedAt: number; id: string }, b: { requestedAt: number; id: string }) =>
  b.requestedAt - a.requestedAt || (a.id < b.id ? 1 : -1);

/**
 * The rows of `clocked` (in their order, `ordered`) at `now`; `previous` is the answer of an earlier tick, returned as
 * it is when no row depends on the time, so a list without a running row keeps its array (and the view renders
 * nothing anew).
 */
function rowsAt<R extends { readonly requestedAt: number }>(
  clocked: readonly Clocked<R>[],
  now: number,
  previous: readonly R[] | null,
): readonly R[] {
  if (previous !== null && clocked.every((item) => item.at === null)) return previous;
  const rows = clocked.map((item) => ({ id: item.id, row: item.at === null ? item.fixed : item.at(now) }));
  // the order of `clocked` holds unless a row's request time moves with the clock
  if (clocked.some((item) => item.moves))
    rows.sort((a, b) =>
      byRequestDesc({ requestedAt: a.row.requestedAt, id: a.id }, { requestedAt: b.row.requestedAt, id: b.id }),
    );
  return rows.map((item) => item.row);
}

/** `clocked` in the order of the rows (by the request time at any time; `rowsAt` orders a moving one anew). */
function ordered<R>(clocked: Clocked<R>[]): Clocked<R>[] {
  return clocked.sort(byRequestDesc);
}

/** The test runs of `items` as clocked rows (module comment); `sizes`: the hub's cores and memory of each size. */
function clockedTestRuns(items: readonly Timed<TestRun>[], sizes: Sizes): Clocked<TestRunRow>[] {
  const clocked = [...latest(items, (run) => run.run_id).values()].map((run): Clocked<TestRunRow> => {
    // a run of the packages names its cores and memory; an older run its size name, with the hub's figures
    const capacity =
      run.cpus !== undefined && run.memory_mib !== undefined
        ? { cpus: run.cpus, memoryMib: run.memory_mib }
        : run.size === undefined
          ? undefined
          : sizes[run.size];
    const started = timeOf(run, 'started_at', run.started_at);
    // it starts once its VM is ready: it was requested `ready_ms` earlier
    const requestedAt = started - run.ready_ms;
    const row = (runMs: number): TestRunRow => ({
      runId: run.run_id,
      requestedAt,
      waitingMs: run.ready_ms,
      runMs,
      result: run.state === 'error' && run.reason === 'vm_lost' ? LOST : run.state,
      size: run.size ?? null,
      cpus: capacity?.cpus ?? null,
      memoryMib: capacity?.memoryMib ?? null,
    });
    // while it runs, its run time grows
    return run.state === 'running'
      ? { id: run.run_id, requestedAt, moves: false, fixed: null, at: (now) => row(Math.max(0, now - started)) }
      : { id: run.run_id, requestedAt, moves: false, fixed: row(run.duration_ms), at: null };
  });
  return ordered(clocked);
}

/** A work VM as its states tell it, before the time is applied (`vmTimesAt`). */
interface OpenVm {
  requested: number;
  ready: number | null;
  since: number | null;
  ended: number | null;
  up: number;
  state: WorkvmState;
}

/** Whether the waiting time of a VM grows with the clock: it was never ready and has not ended (it still waits). */
const waits = (vm: OpenVm): boolean => vm.ready === null && vm.ended === null;

/** Per work VM its size, waiting time and the time it was up after ready (module comment). */
export function vmTimes(states: readonly Timed<WorkvmState>[], now: number): Map<string, VmTimes> {
  return vmTimesAt(openVms(states), now);
}

/** The work VMs of `states` with their times up to their newest state (read once; `vmTimesAt` applies a time). */
function openVms(states: readonly Timed<WorkvmState>[]): ReadonlyMap<string, OpenVm> {
  const open = new Map<string, OpenVm>();
  for (const item of states) {
    const { ts, body } = item;
    // the request, before any wait in the capacity queue; from an older runner the earliest `started_at`
    const asked = timeOf(item, 'requested_at', body.requested_at ?? body.started_at);
    const vm = open.get(body.workvm_id) ?? {
      requested: asked,
      ready: null,
      since: null,
      ended: null,
      up: 0,
      state: body,
    };
    vm.requested = Math.min(vm.requested, asked);
    vm.state = body;
    if (body.state === 'created') {
      vm.ready ??= timeOf(item, 'ts', ts);
      vm.since ??= timeOf(item, 'ts', ts);
    } else if (body.state === 'deleted' || body.state === 'stopped') {
      // its end; an end the state does not name is the time of the event
      vm.ended = timeOf(item, 'ended_at', body.ended_at ?? ts);
      if (vm.since !== null) {
        vm.up += Math.max(0, vm.ended - vm.since);
        vm.since = null;
      }
    }
    open.set(body.workvm_id, vm);
  }
  return open;
}

/** The times of the VMs of `open` at `now` (module comment). */
function vmTimesAt(open: ReadonlyMap<string, OpenVm>, now: number): Map<string, VmTimes> {
  const found = new Map<string, VmTimes>();
  for (const [id, vm] of open) {
    // a VM never ready waited until it ended (a failed start) or still waits
    const until = vm.ready ?? vm.ended ?? now;
    found.set(id, {
      size: vm.state.size ?? null,
      cpus: vm.state.cpus,
      memoryMib: vm.state.memory_mib,
      waitingMs: Math.max(0, until - vm.requested),
      upMs: vm.up + (vm.since === null ? 0 : Math.max(0, now - vm.since)),
    });
  }
  return found;
}

/**
 * The jobs of `items` as clocked rows (module comment): `vmsAt` gives the VMs' times at a time, `waiting` whether the
 * waiting time of a VM grows with the clock. While a job runs its run time grows to `now` (the runner writes its state
 * only at its start and its end). Each job's start is read once (not at every comparison of the sort).
 */
function clockedJobs(
  items: readonly Timed<WorkvmRun>[],
  vmsAt: (now: number) => ReadonlyMap<string, VmTimes>,
  waiting: (workvm: string) => boolean,
): Clocked<JobRow>[] {
  const all = [...latest(items, (job) => job.job_id).values()].map((job) => ({
    job,
    started: timeOf(job, 'started_at', job.started_at),
  }));
  const first = new Map<string, string>();
  for (const { job } of [...all].sort((a, b) => a.started - b.started || (a.job.job_id < b.job.job_id ? -1 : 1)))
    if (!first.has(job.workvm_id)) first.set(job.workvm_id, job.job_id);
  const clocked = all.map(({ job, started }): Clocked<JobRow> => {
    const isFirst = first.get(job.workvm_id) === job.job_id;
    const row = (now: number): JobRow => {
      const vm = vmsAt(now).get(job.workvm_id) ?? null;
      const waited = vm !== null && isFirst ? vm.waitingMs : 0;
      return {
        jobId: job.job_id,
        workvmId: job.workvm_id,
        requestedAt: started - waited,
        waitingMs: waited,
        runMs: job.state === 'running' ? Math.max(0, now - started) : job.duration_ms,
        result: job.state,
        size: vm?.size ?? null,
        cpus: vm?.cpus ?? null,
        memoryMib: vm?.memoryMib ?? null,
      };
    };
    // the first job of a VM that still waits for it: its waiting time, and so its request time, grow with the clock
    const moves = isFirst && waiting(job.workvm_id);
    const fixed = row(0);
    return moves || job.state === 'running'
      ? { id: job.job_id, requestedAt: fixed.requestedAt, moves, fixed: null, at: row }
      : { id: job.job_id, requestedAt: fixed.requestedAt, moves: false, fixed, at: null };
  });
  return ordered(clocked);
}

/** Whether a figure of the machines still grows with the time: by the newest state of each, a test run or a job runs,
 * or a work VM starts or is up. An ended one stays ended, so the tab's clock stops once everything has ended. */
export function stillRunning(
  runs: readonly Timed<TestRun>[],
  jobs: readonly Timed<WorkvmRun>[],
  states: readonly Timed<WorkvmState>[],
): boolean {
  return (
    [...latest(runs, (run) => run.run_id).values()].some((run) => run.state === 'running') ||
    [...latest(jobs, (job) => job.job_id).values()].some((job) => job.state === 'running') ||
    [...latest(states, (vm) => vm.workvm_id).values()].some((vm) => vm.state === 'created' || vm.state === 'starting')
  );
}

/** The test runs, the jobs and their summary (module comment). */
export function machines(
  runs: readonly Timed<TestRun>[],
  jobs: readonly Timed<WorkvmRun>[],
  states: readonly Timed<WorkvmState>[],
  now: number,
  sizes: Sizes,
): Machines {
  return machineClock(runs, jobs, states, sizes).at(now);
}

/** The figures of the machines at any time, read once from their events (`machineClock`). */
export interface MachineClock {
  /** The test runs, the jobs and their summary at `now`, the same as `machines(…, now)`. */
  readonly at: (now: number) => Machines;
  /** The times of the work VMs at `now`, the same as `vmTimes(states, now)`. */
  readonly vms: (now: number) => ReadonlyMap<string, VmTimes>;
}

/** `fn` remembering its last answer (a tick asks for the same time more than once). */
function last<T>(fn: (now: number) => T): (now: number) => T {
  let found: { now: number; value: T } | null = null;
  return (now) => {
    if (found?.now !== now) found = { now, value: fn(now) };
    return found.value;
  };
}

const sum = (values: readonly number[]) => values.reduce((total, value) => total + value, 0);

/**
 * The figures of the machines (`machines`) for the tab's clock (KOR-35): the events are read, parsed and ordered once
 * per change of them, and a tick recomputes only what grows with the time - a running test run or job, the first job
 * of a VM that still waits for it, the VMs' times and the sums. Every other row keeps its object, and a list without
 * such a row keeps its array, so the breakdown renders nothing anew at a tick (06-web.md section 5.2c: the figures
 * tick while a machine runs). Before, each tick of the volume task's clock (a work VM up) rebuilt and sorted all of
 * its ten thousand events and re-rendered every row: the main thread was busy longer than the tick.
 */
export function machineClock(
  runs: readonly Timed<TestRun>[],
  jobs: readonly Timed<WorkvmRun>[],
  states: readonly Timed<WorkvmState>[],
  sizes: Sizes,
): MachineClock {
  const open = openVms(states);
  const vms = last((now) => vmTimesAt(open, now));
  const clockedRuns = clockedTestRuns(runs, sizes);
  // a job of a dedicated Mac (or of a VM without a state event) has no VM to wait for
  const clockedJobRows = clockedJobs(jobs, vms, (workvm) => {
    const vm = open.get(workvm);
    return vm !== undefined && waits(vm);
  });
  // what no tick changes: the number of rows, their results and the losses
  const fixedRuns = clockedRuns.flatMap((item) => (item.fixed === null ? [] : [item.fixed]));
  const fixedJobs = clockedJobRows.flatMap((item) => (item.fixed === null ? [] : [item.fixed]));
  const result = (item: Clocked<TestRunRow> | Clocked<JobRow>) => (item.fixed ?? item.at(0)).result;
  const testResults = counts(clockedRuns.map(result));
  const jobResults = counts(clockedJobRows.map(result));
  const lost = [...clockedRuns, ...clockedJobRows].filter((item) => result(item) === LOST).length;
  const fixed = {
    testWaitingMs: sum(fixedRuns.map((run) => run.waitingMs)),
    testRunMs: sum(fixedRuns.map((run) => run.runMs)),
    jobWaitingMs: sum(fixedJobs.map((job) => job.waitingMs)),
    jobRunMs: sum(fixedJobs.map((job) => job.runMs)),
  };
  let previous: { testRuns: readonly TestRunRow[]; jobs: readonly JobRow[] } | null = null;
  const at = (now: number): Machines => {
    const testRuns = rowsAt(clockedRuns, now, previous?.testRuns ?? null);
    const found = rowsAt(clockedJobRows, now, previous?.jobs ?? null);
    previous = { testRuns, jobs: found };
    // the sums: the fixed rows' once, the growing rows' at `now`
    const grown = <R>(clocked: readonly Clocked<R>[]) =>
      clocked.flatMap((item) => (item.at === null ? [] : [item.at(now)]));
    const runsNow = grown(clockedRuns);
    const jobsNow = grown(clockedJobRows);
    return {
      testRuns,
      jobs: found,
      summary: {
        testRuns: testRuns.length,
        testResults,
        testWaitingMs: fixed.testWaitingMs + sum(runsNow.map((run) => run.waitingMs)),
        testRunMs: fixed.testRunMs + sum(runsNow.map((run) => run.runMs)),
        jobs: found.length,
        jobResults,
        jobWaitingMs: fixed.jobWaitingMs + sum(jobsNow.map((job) => job.waitingMs)),
        jobRunMs: fixed.jobRunMs + sum(jobsNow.map((job) => job.runMs)),
        lost,
      },
    };
  };
  return { at, vms };
}

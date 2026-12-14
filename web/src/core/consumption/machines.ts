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

function counts(results: readonly string[]): Record<string, number> {
  const found: Record<string, number> = {};
  for (const result of [...results].sort()) found[result] = (found[result] ?? 0) + 1;
  return found;
}

const byRequestDesc = (a: { requestedAt: number; id: string }, b: { requestedAt: number; id: string }) =>
  b.requestedAt - a.requestedAt || (a.id < b.id ? 1 : -1);

/** The test runs (module comment), newest request first; `sizes`: the hub's cores and memory of each size. */
export function testRunRows(items: readonly Timed<TestRun>[], now: number, sizes: Sizes): TestRunRow[] {
  const rows = [...latest(items, (run) => run.run_id).values()].map((run): TestRunRow => {
    // a run of the packages names its cores and memory; an older run its size name, with the hub's figures
    const capacity =
      run.cpus !== undefined && run.memory_mib !== undefined
        ? { cpus: run.cpus, memoryMib: run.memory_mib }
        : run.size === undefined
          ? undefined
          : sizes[run.size];
    const started = parseTime(run.started_at);
    return {
      runId: run.run_id,
      // it starts once its VM is ready: it was requested `ready_ms` earlier
      requestedAt: started - run.ready_ms,
      waitingMs: run.ready_ms,
      // while it runs, its run time grows
      runMs: run.state === 'running' ? Math.max(0, now - started) : run.duration_ms,
      result: run.state === 'error' && run.reason === 'vm_lost' ? LOST : run.state,
      size: run.size ?? null,
      cpus: capacity?.cpus ?? null,
      memoryMib: capacity?.memoryMib ?? null,
    };
  });
  return rows.sort((a, b) => byRequestDesc({ ...a, id: a.runId }, { ...b, id: b.runId }));
}

/** Per work VM its size, waiting time and the time it was up after ready (module comment). */
export function vmTimes(states: readonly Timed<WorkvmState>[], now: number): Map<string, VmTimes> {
  type Open = { requested: number; ready: number | null; since: number | null; ended: number | null; up: number };
  const open = new Map<string, Open & { state: WorkvmState }>();
  for (const { ts, body } of states) {
    // the request, before any wait in the capacity queue; from an older runner the earliest `started_at`
    const asked = parseTime(body.requested_at ?? body.started_at);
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
      vm.ready ??= parseTime(ts);
      vm.since ??= parseTime(ts);
    } else if (body.state === 'deleted' || body.state === 'stopped') {
      // its end; an end the state does not name is the time of the event
      vm.ended = parseTime(body.ended_at ?? ts);
      if (vm.since !== null) {
        vm.up += Math.max(0, vm.ended - vm.since);
        vm.since = null;
      }
    }
    open.set(body.workvm_id, vm);
  }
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

/** The jobs (module comment), newest request first; while a job runs its run time grows to `now` (the runner writes
 * its state only at its start and its end). */
export function jobRows(items: readonly Timed<WorkvmRun>[], vms: ReadonlyMap<string, VmTimes>, now: number): JobRow[] {
  const all = [...latest(items, (job) => job.job_id).values()];
  const first = new Map<string, string>();
  const started = (job: WorkvmRun) => parseTime(job.started_at);
  for (const job of [...all].sort((a, b) => started(a) - started(b) || (a.job_id < b.job_id ? -1 : 1)))
    if (!first.has(job.workvm_id)) first.set(job.workvm_id, job.job_id);
  const rows = all.map((job): JobRow => {
    const vm = vms.get(job.workvm_id) ?? null;
    const waited = vm !== null && first.get(job.workvm_id) === job.job_id ? vm.waitingMs : 0;
    return {
      jobId: job.job_id,
      workvmId: job.workvm_id,
      requestedAt: started(job) - waited,
      waitingMs: waited,
      runMs: job.state === 'running' ? Math.max(0, now - started(job)) : job.duration_ms,
      result: job.state,
      size: vm?.size ?? null,
      cpus: vm?.cpus ?? null,
      memoryMib: vm?.memoryMib ?? null,
    };
  });
  return rows.sort((a, b) => byRequestDesc({ ...a, id: a.jobId }, { ...b, id: b.jobId }));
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
  const testRuns = testRunRows(runs, now, sizes);
  const vms = vmTimes(states, now);
  const found = jobRows(jobs, vms, now);
  const sum = (values: readonly number[]) => values.reduce((total, value) => total + value, 0);
  return {
    testRuns,
    jobs: found,
    summary: {
      testRuns: testRuns.length,
      testResults: counts(testRuns.map((run) => run.result)),
      testWaitingMs: sum(testRuns.map((run) => run.waitingMs)),
      testRunMs: sum(testRuns.map((run) => run.runMs)),
      jobs: found.length,
      jobResults: counts(found.map((job) => job.result)),
      jobWaitingMs: sum(found.map((job) => job.waitingMs)),
      jobRunMs: sum(found.map((job) => job.runMs)),
      lost: [...testRuns, ...found].filter((row) => row.result === LOST).length,
    },
  };
}

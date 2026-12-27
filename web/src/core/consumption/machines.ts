// The waiting and run time of a task's test runs (ADR-477 section 6; twin of `agent_platform/machines.py`). The hub
// never sees these: they live in the sealed `test.run` events of the task (`ready_ms`: the wait for the test VM,
// `duration_ms`: the run). A work VM is not logged (ADR-3022): its measured runtime, CPU and memory are the hub's
// (`workvms` of `./consumption.ts`), and of its jobs only those stored before that are known (`storedJobs`).
//
// - Test runs, the newest state of each: requested at (its start once the VM was ready minus the wait), waiting
//   (`ready_ms`), run time (while it runs: the time since its start), result (an `error` with reason `vm_lost` is
//   `lost`) and the size it reserved. A run still waiting for its VM has no event yet: it appears once it is ready.
// - Summary: counts per result and the summed waiting and run times. The capacity the VMs reserved is the hub's
//   (the `vcpu` and `memory` quantities of the task's equivalent, `./consumption.ts`). A run of the packages of
//   1 CPU core, 2 GiB RAM, 15 GiB disk (owner rule of 2026-12-14) names its own cores and memory; for an older record of a size
//   name they are the hub's (`sizes` of its answer, history): the web keeps no table of sizes. A reservation is never
//   use.
// - Stored jobs (`workvm.run`), the newest state of each: started at, run time and result. Nothing follows them, so
//   nothing of them grows: a job whose newest state is `running` never got its end recorded (`UNENDED`), and its run
//   time is not known. A list and sums of them end with the release that stopped recording; every view says so.
import { parseTime } from '../encoding/time';
import type { Sizes } from './consumption';
import type { TestRun } from '../chat/testrun';
import type { WorkvmRun } from '../chat/workvm';

export const LOST = 'lost';
/** The result of a stored job whose end was never recorded. */
export const UNENDED = 'unended';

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

export interface MachineSummary {
  readonly testRuns: number;
  readonly testResults: Readonly<Record<string, number>>;
  readonly testWaitingMs: number;
  readonly testRunMs: number;
  readonly lost: number;
}

export interface Machines {
  readonly testRuns: readonly TestRunRow[];
  readonly summary: MachineSummary;
}

/** A stored job of a work VM or a dedicated Mac. */
export interface JobRow {
  readonly jobId: string;
  /** The work VM or the dedicated Mac it ran on. */
  readonly machineId: string;
  readonly startedAt: number;
  /** Null when its end was never recorded (`UNENDED`). */
  readonly runMs: number | null;
  readonly result: string;
}

export interface StoredJobs {
  /** Newest start first. */
  readonly rows: readonly JobRow[];
  readonly results: Readonly<Record<string, number>>;
  /** The summed run time of the jobs whose end was recorded. */
  readonly runMs: number;
}

/** The newest body of each `key` of `items` (in log order). */
function latest<T>(items: readonly Timed<T>[], key: (body: T) => string): Map<string, T> {
  const found = new Map<string, T>();
  for (const item of items) found.set(key(item.body), item.body);
  return found;
}

const runId = (run: TestRun) => run.run_id;

function counts(results: readonly string[]): Record<string, number> {
  const found: Record<string, number> = {};
  for (const result of [...results].sort()) found[result] = (found[result] ?? 0) + 1;
  return found;
}

/** A row as the clock sees it (KOR-35): `at` builds it for a time while the run grows; an ended run is built once and
 * keeps its object at every tick (`at` null). */
interface Clocked {
  readonly row: TestRunRow;
  readonly at: ((now: number) => TestRunRow) | null;
}

/** Newest request first, the higher ID first on the same time (06-web.md section 5.2c). */
const byRequestDesc = (a: Clocked, b: Clocked) =>
  b.row.requestedAt - a.row.requestedAt || (a.row.runId < b.row.runId ? 1 : -1);

/** The test runs of `items` as clocked rows (module comment); `sizes`: the hub's cores and memory of each size. */
function clockedTestRuns(items: readonly Timed<TestRun>[], sizes: Sizes): Clocked[] {
  return [...latest(items, runId).values()]
    .map((run): Clocked => {
      // a run of the packages names its cores and memory; an older run its size name, with the hub's figures
      const capacity =
        run.cpus !== undefined && run.memory_mib !== undefined
          ? { cpus: run.cpus, memoryMib: run.memory_mib }
          : run.size === undefined
            ? undefined
            : sizes[run.size];
      const started = parseTime(run.started_at);
      const row = (runMs: number): TestRunRow => ({
        runId: run.run_id,
        // it starts once its VM is ready: it was requested `ready_ms` earlier
        requestedAt: started - run.ready_ms,
        waitingMs: run.ready_ms,
        runMs,
        result: run.state === 'error' && run.reason === 'vm_lost' ? LOST : run.state,
        size: run.size ?? null,
        cpus: capacity?.cpus ?? null,
        memoryMib: capacity?.memoryMib ?? null,
      });
      // while it runs, its run time grows
      return run.state === 'running'
        ? { row: row(0), at: (now) => row(Math.max(0, now - started)) }
        : { row: row(run.duration_ms), at: null };
    })
    .sort(byRequestDesc);
}

/** Whether a test run still runs by its newest state: its figures grow, so the tab's clock ticks. */
export function stillRunning(runs: readonly Timed<TestRun>[]): boolean {
  return [...latest(runs, runId).values()].some((run) => run.state === 'running');
}

/** The test runs and their summary at `now` (module comment). */
export function machines(runs: readonly Timed<TestRun>[], now: number, sizes: Sizes): Machines {
  return machineClock(runs, sizes)(now);
}

const sum = (values: readonly number[]) => values.reduce((total, value) => total + value, 0);

/** The jobs stored before work VMs stopped being logged, and their sums (module comment). */
export function storedJobs(items: readonly Timed<WorkvmRun>[]): StoredJobs {
  const rows = [...latest(items, (job) => job.job_id).values()]
    .map((job): JobRow => {
      const ended = job.state !== 'running';
      return {
        jobId: job.job_id,
        machineId: job.workvm_id,
        startedAt: parseTime(job.started_at),
        runMs: ended ? job.duration_ms : null,
        result: ended ? job.state : UNENDED,
      };
    })
    .sort((a, b) => b.startedAt - a.startedAt || (a.jobId < b.jobId ? 1 : -1));
  return { rows, results: counts(rows.map((row) => row.result)), runMs: sum(rows.map((row) => row.runMs ?? 0)) };
}

/**
 * The figures of the test runs (`machines`) at any time for the tab's clock (KOR-35): the events are read, parsed and
 * ordered once per change of them, and a tick recomputes only a running run and the sum. Every other row keeps its
 * object, and a list without a running row keeps its array, so the breakdown renders nothing anew at a tick
 * (06-web.md section 5.2c: the figures tick while a run runs).
 */
export function machineClock(runs: readonly Timed<TestRun>[], sizes: Sizes): (now: number) => Machines {
  const clocked = clockedTestRuns(runs, sizes);
  const fixed = clocked.map((item) => item.row);
  const grows = clocked.some((item) => item.at !== null);
  const testResults = counts(fixed.map((row) => row.result));
  const lost = fixed.filter((row) => row.result === LOST).length;
  const testWaitingMs = sum(fixed.map((row) => row.waitingMs));
  return (now) => {
    const testRuns = grows ? clocked.map((item) => (item.at === null ? item.row : item.at(now))) : fixed;
    return {
      testRuns,
      summary: {
        testRuns: testRuns.length,
        testResults,
        testWaitingMs,
        testRunMs: sum(testRuns.map((row) => row.runMs)),
        lost,
      },
    };
  };
}

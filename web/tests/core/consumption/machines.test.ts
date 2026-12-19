// U-WEB-consumption-machines (ADR-477 section 6): the waiting and run time of test runs and work VM jobs, with the
// size a run reserved from the hub's table of sizes (the reserved capacity is the hub's, not computed here) - the
// twin of tests/platform/tool/test_machines.py: the owner's run that waited 12 min 16 s and ran 9 s, a lost run and a
// lost job, the first job of a work VM that waited for it, a VM still starting, a stopped and restarted VM, a failed
// start and a job of a dedicated Mac.
import { describe, expect, it } from 'vitest';
import type { TestRun } from '../../../src/core/chat/testrun';
import type { WorkvmRun, WorkvmState } from '../../../src/core/chat/workvm';
import { machineClock, machines, stillRunning, type Timed, vmTimes } from '../../../src/core/consumption/machines';

const NOW = Date.parse('2026-12-02T12:00:00.000Z');
const MIN = 60_000;
const at = (minutes: number) => new Date(NOW - minutes * MIN).toISOString();

const run = (runId: string, changes: Partial<TestRun> = {}): TestRun =>
  ({
    run_id: runId,
    state: 'passed',
    reason: null,
    size: 'standard',
    started_at: at(30),
    ready_ms: 736_065,
    duration_ms: 9066,
    ...changes,
  }) as TestRun;

const state = (vm: string, kind: WorkvmState['state'], started: number, changes: Partial<WorkvmState> = {}) =>
  ({
    workvm_id: vm,
    state: kind,
    size: 'large',
    cpus: 8,
    memory_mib: 16384,
    started_at: at(started),
    ended_at: null,
    ...changes,
  }) as WorkvmState;

const job = (jobId: string, vm: string, started: number, changes: Partial<WorkvmRun> = {}) =>
  ({
    job_id: jobId,
    workvm_id: vm,
    state: 'exited',
    started_at: at(started),
    duration_ms: MIN,
    ...changes,
  }) as WorkvmRun;

const timed = <T>(minutes: number, body: T): Timed<T> => ({ ts: at(minutes), body });
/** A record of the VM packages: it names its cores, no old size name. */
const withoutSize = <T extends { size?: unknown }>(body: T): T => {
  const copy = { ...body };
  delete copy.size;
  return copy;
};
/** The hub's `sizes` (a size it does not name has no cores and memory). */
const SIZES = { standard: { cpus: 4, memoryMib: 8192 }, xlarge: { cpus: 16, memoryMib: 32768 } };

describe('whether something still runs', () => {
  it('reads the newest state of each machine, so the clock stops once everything has ended', () => {
    const first = run('tr-000000000001');
    const runs = [timed(30, { ...first, state: 'running' as const, duration_ms: 0 }), timed(17, first)];
    const jobs = [
      timed(9, job('j-000000000001', 'wvm-0000000a', 9, { state: 'running' })),
      timed(8, job('j-000000000001', 'wvm-0000000a', 9)),
    ];
    const vms = [timed(10, state('wvm-0000000a', 'created', 10)), timed(2, state('wvm-0000000a', 'deleted', 10))];
    // a test run, a job and a work VM that each ran once: nothing runs any more
    expect(stillRunning(runs, jobs, vms)).toBe(false);
    expect(stillRunning([runs[0]!], [], [])).toBe(true);
    expect(stillRunning([], [jobs[0]!], [])).toBe(true);
    expect(stillRunning([], [], [vms[0]!])).toBe(true);
    expect(stillRunning([], [], [timed(1, state('wvm-0000000b', 'starting', 1))])).toBe(true);
    expect(stillRunning([], [], [vms[0]!, timed(1, state('wvm-0000000a', 'stopped', 10))])).toBe(false);
  });
});

describe('test runs', () => {
  it("shows the owner's run, a lost one and their summary", () => {
    const first = run('tr-000000000001');
    const found = machines(
      [
        timed(30, { ...first, state: 'running', duration_ms: 0 }),
        timed(17, first),
        timed(10, run('tr-000000000002', { state: 'error', reason: 'vm_lost', started_at: at(12), size: 'xlarge' })),
        timed(5, run('tr-000000000003', { state: 'failed', started_at: at(6), ready_ms: 1000, duration_ms: 2000 })),
        // the same request time: the higher ID first
        timed(4, run('tr-000000000004', { started_at: at(6), ready_ms: 0, duration_ms: 0 })),
      ],
      [],
      [],
      NOW,
      SIZES,
    );
    expect(found.testRuns.map((row) => [row.runId, row.result])).toEqual([
      ['tr-000000000004', 'passed'],
      ['tr-000000000003', 'failed'],
      ['tr-000000000002', 'lost'],
      ['tr-000000000001', 'passed'],
    ]);
    expect(found.testRuns[3]).toEqual({
      runId: 'tr-000000000001',
      requestedAt: NOW - 30 * MIN - 736_065, // it started once its VM was ready, 12 min 16 s later
      waitingMs: 736_065,
      runMs: 9066,
      result: 'passed',
      size: 'standard',
      cpus: 4,
      memoryMib: 8192,
    });
    const summary = found.summary;
    expect(summary.testResults).toEqual({ failed: 1, lost: 1, passed: 2 });
    expect([summary.testRuns, summary.testWaitingMs, summary.testRunMs, summary.lost]).toEqual([
      4,
      736_065 * 2 + 1000,
      9066 * 2 + 2000,
      1,
    ]);
    expect(found.testRuns[2]).toMatchObject({ size: 'xlarge', cpus: 16, memoryMib: 32768 });
    // a size the hub's table does not name: the run keeps its size, without cores and memory
    const large = machines([timed(5, run('tr-000000000009', { size: 'large' }))], [], [], NOW, SIZES).testRuns[0];
    expect(large).toMatchObject({ size: 'large', cpus: null, memoryMib: null });
  });
});

describe('work VM jobs', () => {
  const vm = 'wvm-0a1b2c3d';
  const other = 'wvm-0000000b';
  const waiting = 'wvm-0000000c';
  const failed = 'wvm-0000000d';
  const states = [
    timed(40, state(vm, 'starting', 40)),
    timed(38, state(vm, 'created', 40)), // ready after 2 min
    timed(20, state(vm, 'stopped', 40, { ended_at: at(20) })),
    timed(10, state(vm, 'created', 40)), // started again: up until now
    timed(30, state(other, 'created', 30, { size: 'standard', cpus: 4, memory_mib: 8192 })),
    timed(15, state(other, 'deleted', 30, { size: 'standard', cpus: 4, memory_mib: 8192, ended_at: at(15) })),
    timed(5, state(waiting, 'starting', 5)), // still waiting for a slot
    timed(9, state(failed, 'starting', 9)),
    timed(8, state(failed, 'deleted', 9, { reason: 'failed', ended_at: at(8) })), // its start failed after a minute
    timed(10, state(vm, 'created', 40)), // a repeated event of the running VM changes nothing
    // a stop of a VM that was not up adds nothing
    timed(7, state(other, 'stopped', 30, { size: 'standard', cpus: 4, memory_mib: 8192, ended_at: at(7) })),
  ];

  it('lets only the first job of a VM wait for it and counts a lost job', () => {
    const found = machines(
      [],
      [
        timed(37, job('j-000000000001', vm, 37)),
        timed(36, job('j-000000000001', vm, 37, { state: 'lost', duration_ms: 30_000 })),
        timed(25, job('j-000000000002', vm, 25)),
        timed(29, job('j-000000000003', other, 29, { state: 'killed' })),
        timed(3, job('j-000000000004', 'mac-0a1b2c3d', 3, { state: 'running', duration_ms: 1000 })),
        // the same start as job 2: the lower ID came first, the higher one is listed first
        timed(25, job('j-000000000005', vm, 25)),
      ],
      states,
      NOW,
      SIZES,
    );
    const rows = new Map(found.jobs.map((row) => [row.jobId, row]));
    expect(found.jobs.map((row) => row.jobId)).toEqual([
      'j-000000000004',
      'j-000000000005',
      'j-000000000002',
      'j-000000000003',
      'j-000000000001',
    ]);
    expect(rows.get('j-000000000001')).toMatchObject({
      waitingMs: 2 * MIN,
      result: 'lost',
      runMs: 30_000,
      cpus: 8,
      requestedAt: NOW - 37 * MIN - 2 * MIN,
    });
    expect(rows.get('j-000000000002')!.waitingMs).toBe(0);
    expect(rows.get('j-000000000003')!.waitingMs).toBe(0);
    // a running job's run time grows to now (its state names only the duration of its first write)
    expect(rows.get('j-000000000004')).toMatchObject({
      size: null,
      cpus: null,
      memoryMib: null,
      waitingMs: 0,
      runMs: 3 * MIN,
    });
    const summary = found.summary;
    expect(summary.jobResults).toEqual({ exited: 2, killed: 1, lost: 1, running: 1 });
    expect([summary.jobs, summary.jobWaitingMs, summary.jobRunMs, summary.lost]).toEqual([
      5,
      2 * MIN,
      30_000 + 3 * MIN + 3 * MIN,
      1,
    ]);
  });

  it('knows per VM its waiting time and the time it was up', () => {
    const vms = vmTimes(states, NOW);
    expect([vms.get(vm)!.waitingMs, vms.get(vm)!.upMs]).toEqual([2 * MIN, 28 * MIN]);
    expect([vms.get(other)!.waitingMs, vms.get(other)!.upMs]).toEqual([0, 15 * MIN]);
    expect([vms.get(waiting)!.waitingMs, vms.get(waiting)!.upMs]).toEqual([5 * MIN, 0]);
    expect([vms.get(failed)!.waitingMs, vms.get(failed)!.upMs]).toEqual([MIN, 0]);
  });
});

it('orders the same whatever the order of the events', () => {
  const runs = [
    timed(5, run('tr-000000000003', { started_at: at(6) })),
    timed(4, run('tr-000000000004', { started_at: at(6) })),
  ];
  const vm = 'wvm-0a1b2c3d';
  const jobs = [timed(25, job('j-000000000002', vm, 25)), timed(25, job('j-000000000005', vm, 25))];
  const states = [timed(30, state(vm, 'created', 31))];
  const forward = machines(runs, jobs, states, NOW, SIZES);
  const backward = machines([...runs].reverse(), [...jobs].reverse(), states, NOW, SIZES);
  expect(backward.testRuns.map((row) => row.runId)).toEqual(forward.testRuns.map((row) => row.runId));
  expect(backward.jobs).toEqual(forward.jobs);
  // the first job of the VM by start, then ID, waited for it
  expect(forward.jobs.map((row) => [row.jobId, row.waitingMs])).toEqual([
    ['j-000000000005', 0],
    ['j-000000000002', MIN],
  ]);
});

it('lets a running run grow and a queued VM wait from its request', () => {
  const running = run('tr-000000000005', { state: 'running', started_at: at(2), ready_ms: 30_000, duration_ms: 0 });
  const found = machines([timed(2, running)], [], [], NOW, SIZES);
  expect([found.testRuns[0]!.runMs, found.testRuns[0]!.result]).toEqual([2 * MIN, 'running']);
  // a VM that waited 10 min in the capacity queue: its row (`started_at`) came after the wait, its request before
  const vm = 'wvm-0000000f';
  const states = [
    timed(20, state(vm, 'created', 21, { requested_at: at(31) })),
    timed(10, state(vm, 'deleted', 21, { ended_at: at(10) })),
  ];
  const times = vmTimes(states, NOW).get(vm)!;
  expect([times.waitingMs, times.upMs]).toEqual([11 * MIN, 10 * MIN]);
});

it('names the cores and memory of a run and a VM of the packages, without a size name', () => {
  const packaged = withoutSize(run('tr-000000000006', { cpus: 2, memory_mib: 4096 }));
  // a run that names its cores but not its memory, and no size name: nothing to show
  const partial = withoutSize(run('tr-000000000007', { cpus: 2, started_at: at(40) }));
  const rows = machines([timed(5, packaged), timed(4, partial)], [], [], NOW, SIZES).testRuns;
  expect(rows[0]).toMatchObject({ runId: 'tr-000000000006', size: null, cpus: 2, memoryMib: 4096 });
  expect(rows[1]).toMatchObject({ runId: 'tr-000000000007', size: null, cpus: null, memoryMib: null });
  const vm = 'wvm-00000010';
  const times = vmTimes([timed(4, withoutSize(state(vm, 'created', 5, { cpus: 1, memory_mib: 2048 })))], NOW);
  expect(times.get(vm)).toMatchObject({ size: null, cpus: 1, memoryMib: 2048 });
});

it('takes the time of the event for an end the state does not name', () => {
  const vm = 'wvm-0000000e';
  const found = vmTimes([timed(4, state(vm, 'created', 5)), timed(1, state(vm, 'deleted', 5))], NOW).get(vm)!;
  expect([found.waitingMs, found.upMs]).toEqual([MIN, 3 * MIN]);
});

describe('the clock of the tab (KOR-35)', () => {
  const vm = 'wvm-0a1b2c3d';
  const states = [timed(40, state(vm, 'starting', 40)), timed(38, state(vm, 'created', 40))];
  const ended = [run('tr-000000000001'), run('tr-000000000002', { started_at: at(20) })].map((body) => timed(5, body));
  const jobs = [timed(37, job('j-000000000001', vm, 37)), timed(25, job('j-000000000002', vm, 25))];

  it('keeps the rows and their arrays at a tick when nothing grows, while a VM is up', () => {
    const clock = machineClock(ended, jobs, states, SIZES);
    const first = clock.at(NOW);
    const later = clock.at(NOW + MIN);
    expect(later.testRuns).toBe(first.testRuns);
    expect(later.jobs).toBe(first.jobs);
    expect(later).toEqual(machines(ended, jobs, states, NOW + MIN, SIZES));
    // the VM's time still grows
    expect(clock.vms(NOW + MIN).get(vm)!.upMs - clock.vms(NOW).get(vm)!.upMs).toBe(MIN);
    expect(clock.vms(NOW + MIN)).toEqual(vmTimes(states, NOW + MIN));
  });

  it('applies the time only to a running row and keeps every other row', () => {
    const running = timed(2, run('tr-000000000003', { state: 'running', started_at: at(2), duration_ms: 0 }));
    const runningJob = timed(1, job('j-000000000003', 'mac-0a1b2c3d', 1, { state: 'running', duration_ms: 0 }));
    const clock = machineClock([...ended, running], [...jobs, runningJob], states, SIZES);
    const first = clock.at(NOW);
    const later = clock.at(NOW + MIN);
    expect(later.testRuns).not.toBe(first.testRuns);
    expect(later.testRuns.map((row, index) => row === first.testRuns[index])).toEqual([false, true, true]);
    expect([first.testRuns[0]!.runMs, later.testRuns[0]!.runMs]).toEqual([2 * MIN, 3 * MIN]);
    expect([first.jobs[0]!.runMs, later.jobs[0]!.runMs]).toEqual([MIN, 2 * MIN]);
    expect(later.jobs.slice(1)).toEqual(first.jobs.slice(1));
    expect(later.summary.testRunMs - first.summary.testRunMs).toBe(MIN);
    expect(later.summary.jobRunMs - first.summary.jobRunMs).toBe(MIN);
    expect(later).toEqual(machines([...ended, running], [...jobs, runningJob], states, NOW + MIN, SIZES));
  });

  it('orders anew when the first job of a VM that still waits moves back with the clock', () => {
    const waiting = 'wvm-0000000c';
    const ready = 'wvm-0000000b';
    const vms = [
      timed(10, state(waiting, 'starting', 10)), // never ready: it waits from its request until now
      timed(20, state(ready, 'created', 20)),
    ];
    const both = [timed(5, job('j-00000000000a', waiting, 5)), timed(16, job('j-00000000000b', ready, 16))];
    const clock = machineClock([], both, vms, SIZES);
    // now: requested 15 min ago (started 5 min ago after 10 min of waiting), before the other job's 16 min
    expect(clock.at(NOW).jobs.map((row) => [row.jobId, row.waitingMs])).toEqual([
      ['j-00000000000a', 10 * MIN],
      ['j-00000000000b', 0],
    ]);
    // two minutes later it waited 12 min: requested 17 min ago, after the other one
    expect(clock.at(NOW + 2 * MIN).jobs.map((row) => [row.jobId, row.waitingMs])).toEqual([
      ['j-00000000000b', 0],
      ['j-00000000000a', 12 * MIN],
    ]);
    expect(clock.at(NOW + 2 * MIN)).toEqual(machines([], both, vms, NOW + 2 * MIN, SIZES));
    expect(clock.at(NOW + 2 * MIN).summary.jobWaitingMs).toBe(12 * MIN);
  });
});

it('is empty when nothing ran', () => {
  expect(machines([], [], [], NOW, SIZES)).toEqual({
    testRuns: [],
    jobs: [],
    summary: {
      testRuns: 0,
      testResults: {},
      testWaitingMs: 0,
      testRunMs: 0,
      jobs: 0,
      jobResults: {},
      jobWaitingMs: 0,
      jobRunMs: 0,
      lost: 0,
    },
  });
});

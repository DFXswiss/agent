// U-WEB-consumption-machines (ADR-477 section 6): the waiting and run time of test runs, with the size a run reserved
// from the hub's table of sizes (the reserved capacity is the hub's, not computed here) - the twin of
// tests/platform/tool/test_machines.py: the owner's run that waited 12 min 16 s and ran 9 s, a lost run and a running
// one; and the work VM jobs stored before work VMs stopped being logged (ADR-3022).
import { describe, expect, it } from 'vitest';
import type { TestRun } from '../../../src/core/chat/testrun';
import type { WorkvmRun } from '../../../src/core/chat/workvm';
import { machineClock, machines, stillRunning, storedJobs, type Timed } from '../../../src/core/consumption/machines';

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
  it('reads the newest state of each run, so the clock stops once everything has ended', () => {
    const first = run('tr-000000000001');
    const runs = [timed(30, { ...first, state: 'running' as const, duration_ms: 0 }), timed(17, first)];
    expect(stillRunning(runs)).toBe(false);
    expect(stillRunning([runs[0]!])).toBe(true);
    expect(stillRunning([])).toBe(false);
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
    const large = machines([timed(5, run('tr-000000000009', { size: 'large' }))], NOW, SIZES).testRuns[0];
    expect(large).toMatchObject({ size: 'large', cpus: null, memoryMib: null });
  });
});

it('orders the same whatever the order of the events', () => {
  const runs = [
    timed(5, run('tr-000000000003', { started_at: at(6) })),
    timed(4, run('tr-000000000004', { started_at: at(6) })),
  ];
  const forward = machines(runs, NOW, SIZES).testRuns.map((row) => row.runId);
  expect(forward).toEqual(['tr-000000000004', 'tr-000000000003']);
  expect(machines([...runs].reverse(), NOW, SIZES).testRuns.map((row) => row.runId)).toEqual(forward);
});

it('names the cores and memory of a run of the packages, without a size name', () => {
  const packaged = withoutSize(run('tr-000000000006', { cpus: 2, memory_mib: 4096 }));
  // a run that names its cores but not its memory, and no size name: nothing to show
  const partial = withoutSize(run('tr-000000000007', { cpus: 2, started_at: at(40) }));
  const rows = machines([timed(5, packaged), timed(4, partial)], NOW, SIZES).testRuns;
  expect(rows[0]).toMatchObject({ runId: 'tr-000000000006', size: null, cpus: 2, memoryMib: 4096 });
  expect(rows[1]).toMatchObject({ runId: 'tr-000000000007', size: null, cpus: null, memoryMib: null });
});

describe('the clock of the tab (KOR-35)', () => {
  const ended = [run('tr-000000000001'), run('tr-000000000002', { started_at: at(20) })].map((body) => timed(5, body));

  it('keeps the rows and their array at a tick when nothing grows', () => {
    const clock = machineClock(ended, SIZES);
    expect(clock(NOW + MIN).testRuns).toBe(clock(NOW).testRuns);
    expect(clock(NOW + MIN)).toEqual(machines(ended, NOW + MIN, SIZES));
  });

  it('applies the time only to a running row and keeps every other row', () => {
    const running = timed(2, run('tr-000000000003', { state: 'running', started_at: at(2), duration_ms: 0 }));
    const clock = machineClock([...ended, running], SIZES);
    const first = clock(NOW);
    const later = clock(NOW + MIN);
    expect(later.testRuns).not.toBe(first.testRuns);
    expect(later.testRuns.map((row, index) => row === first.testRuns[index])).toEqual([false, true, true]);
    expect([first.testRuns[0]!.runMs, later.testRuns[0]!.runMs]).toEqual([2 * MIN, 3 * MIN]);
    expect(first.testRuns[0]!.result).toBe('running');
    expect(later.summary.testRunMs - first.summary.testRunMs).toBe(MIN);
  });
});

describe('the stored jobs', () => {
  const job = (jobId: string, changes: Partial<WorkvmRun> = {}): WorkvmRun =>
    ({
      job_id: jobId,
      workvm_id: 'wvm-0a1b2c3d',
      state: 'exited',
      started_at: at(30),
      duration_ms: 5000,
      ...changes,
    }) as WorkvmRun;

  it('count the newest state of each; one whose end was never recorded has no run time', () => {
    const first = job('j-000000000001');
    const found = storedJobs([
      timed(30, { ...first, state: 'running', duration_ms: 0 }),
      timed(29, first),
      timed(20, job('j-000000000002', { state: 'lost', started_at: at(20), duration_ms: 1000 })),
      timed(10, job('j-000000000003', { state: 'running', workvm_id: 'mac-0000000a', started_at: at(20) })),
    ]);
    expect(found.rows.map((row) => [row.jobId, row.machineId, row.runMs, row.result])).toEqual([
      ['j-000000000003', 'mac-0000000a', null, 'unended'],
      ['j-000000000002', 'wvm-0a1b2c3d', 1000, 'lost'],
      ['j-000000000001', 'wvm-0a1b2c3d', 5000, 'exited'],
    ]);
    expect(found.rows[2]!.startedAt).toBe(NOW - 30 * MIN);
    expect([found.runMs, found.results]).toEqual([6000, { exited: 1, lost: 1, unended: 1 }]);
  });

  it('order the same whatever the order of the events, and are empty without any', () => {
    const jobs = [timed(5, job('j-000000000001')), timed(4, job('j-000000000002'))];
    const ids = (items: typeof jobs) => storedJobs(items).rows.map((row) => row.jobId);
    expect(ids(jobs)).toEqual(['j-000000000002', 'j-000000000001']);
    expect(ids([...jobs].reverse())).toEqual(ids(jobs));
    expect(storedJobs([])).toEqual({ rows: [], results: {}, runMs: 0 });
  });
});

it('is empty when nothing ran', () => {
  expect(machines([], NOW, SIZES)).toEqual({
    testRuns: [],
    summary: { testRuns: 0, testResults: {}, testWaitingMs: 0, testRunMs: 0, lost: 0 },
  });
});

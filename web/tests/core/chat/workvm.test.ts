// The work VM events (13-work-vm.md sections 8 and 10, ADR-080): the body checks of `workvm.run` (with its optional
// `log`) and `workvm.state` (also `starting` and `stopped`) against the contract, the latest item per job and per test
// run, the truncated output, the h/min/s text of a runtime, the memoized selector of the requests and the panel phases
// (from the measured work VMs, ADR-3022).
import { describe, expect, it } from 'vitest';
import { isStoredLog } from '../../../src/core/chat/shape';
import {
  formatRuntime,
  latestRuns,
  outputTruncated,
  parseWorkvmRun,
  parseWorkvmState,
  selectWorkvmRequests,
  sizeText,
  START_TARGET_MS,
  workvmPanel,
  type WorkvmRun,
  type WorkvmState,
} from '../../../src/core/chat/workvm';
import { createStore } from '../../../src/core/store';
import { state as browserState } from '../browser/world';
import type { WorkvmRow } from '../../../src/core/consumption/consumption';
import { type OperationRow, putOperations } from '../../../src/core/store/slices/operations';

const run = (overrides: Partial<Record<keyof WorkvmRun, unknown>> = {}): WorkvmRun =>
  ({
    workvm_id: 'wvm-0123abcd',
    job_id: 'j-0123456789ab',
    kind: 'exec',
    command: 'make test',
    state: 'exited',
    exit_code: 0,
    started_at: '2026-11-21T12:00:00.000Z',
    ended_at: '2026-11-21T12:00:02.500Z',
    duration_ms: 2500,
    output: 'ok\n',
    output_bytes: 3,
    ...overrides,
  }) as WorkvmRun;

const vmState = (overrides: Partial<Record<keyof WorkvmState, unknown>> = {}): WorkvmState =>
  ({
    workvm_id: 'wvm-0123abcd',
    state: 'created',
    scope: 'task',
    size: 'standard',
    cpus: 4,
    memory_mib: 8192,
    disk_gib: 50,
    implicit: false,
    reason: null,
    started_at: '2026-11-21T12:00:00.000Z',
    ended_at: null,
    runtime_ms: 0,
    ...overrides,
  }) as WorkvmState;

describe('parseWorkvmRun', () => {
  it('accepts a contract body, also a running one', () => {
    expect(parseWorkvmRun(run())).toEqual(run());
    const running = run({ state: 'running', exit_code: null, ended_at: null, kind: 'browse' });
    expect(parseWorkvmRun(running)).toBe(running);
    expect(parseWorkvmRun(run({ command: '😀'.repeat(4096) }))).not.toBeNull();
  });

  it('accepts the optional log, also null', () => {
    const log = { object_id: OBJECT, bytes: 300_000, stored_bytes: 300_000, truncated: false };
    expect(parseWorkvmRun({ ...run(), log })).not.toBeNull();
    expect(parseWorkvmRun({ ...run(), log: null })).not.toBeNull();
  });

  it('accepts the log reference since the ADR-080 addendum: the size and where the output stays', () => {
    for (const kept of ['machine', 'nowhere']) {
      expect(parseWorkvmRun({ ...run(), log: { bytes: 70_000, kept } })).not.toBeNull();
    }
    const stored = { object_id: OBJECT, bytes: 1, stored_bytes: 1, truncated: false };
    expect(isStoredLog(stored)).toBe(true);
    expect(isStoredLog({ bytes: 1, kept: 'nowhere' })).toBe(false);
  });

  it.each([
    ['kept at the hub', { bytes: 1, kept: 'hub' }],
    ['without its place', { bytes: 1 }],
    ['with negative bytes', { bytes: -1, kept: 'nowhere' }],
    ['with a stored size beside its place', { bytes: 1, kept: 'machine', stored_bytes: 1 }],
    ['not an object', 'x'],
    ['a missing field', { object_id: OBJECT, bytes: 1, stored_bytes: 1 }],
    ['an extra field', { object_id: OBJECT, bytes: 1, stored_bytes: 1, truncated: false, more: 1 }],
    ['a bad object id', { object_id: 'x', bytes: 1, stored_bytes: 1, truncated: false }],
    ['negative bytes', { object_id: OBJECT, bytes: -1, stored_bytes: 1, truncated: false }],
    ['a non-boolean truncated', { object_id: OBJECT, bytes: 1, stored_bytes: 1, truncated: 'no' }],
  ])('refuses a log that is %s', (_, log) => {
    expect(parseWorkvmRun({ ...run(), log })).toBeNull();
  });

  it.each([
    ['not an object', null],
    ['an array', []],
    ['a missing field', (({ output_bytes: _, ...rest }) => rest)(run())],
    ['an extra field', { ...run(), extra: 1 }],
    ['a bad workvm id', run({ workvm_id: 'wvm-XYZ' })],
    ['a bad job id', run({ job_id: 'j-1' })],
    ['a non-string job id', run({ job_id: 7 })],
    ['an unknown kind', run({ kind: 'shell' })],
    ['an unknown state', run({ state: 'done' })],
    ['a long command', run({ command: 'x'.repeat(4097) })],
    ['a non-string command', run({ command: 1 })],
    ['an exit code above 255', run({ exit_code: 256 })],
    ['a negative exit code', run({ exit_code: -1 })],
    ['a fractional duration', run({ duration_ms: 1.5 })],
    ['a bad start', run({ started_at: '2026-11-21' })],
    ['a bad end', run({ ended_at: 'later' })],
    ['a long output', run({ output: 'x'.repeat(65537) })],
    ['negative output bytes', run({ output_bytes: -1 })],
  ])('refuses %s', (_, body) => {
    expect(parseWorkvmRun(body)).toBeNull();
  });
});

describe('parseWorkvmState', () => {
  it('accepts created, starting, stopped and deleted bodies', () => {
    expect(parseWorkvmState(vmState())).toEqual(vmState());
    expect(parseWorkvmState(vmState({ state: 'starting', implicit: true }))).not.toBeNull();
    const stopped = vmState({ state: 'stopped', reason: 'session_paused', runtime_ms: 5 });
    expect(parseWorkvmState(stopped)).toBe(stopped);
    expect(parseWorkvmState(vmState({ state: 'deleted', reason: 'credit_exhausted' }))).not.toBeNull();
    const deleted = vmState({
      state: 'deleted',
      reason: 'idle',
      ended_at: '2026-11-21T12:30:00.000Z',
      runtime_ms: 1_800_000,
      implicit: true,
      scope: 'session',
      size: 'xlarge',
    });
    expect(parseWorkvmState(deleted)).toBe(deleted);
    // a newer runner names when the request came (ADR-477 section 6)
    expect(parseWorkvmState(vmState({ requested_at: '2026-11-23T10:00:00.000Z' }))).not.toBeNull();
  });

  it.each([
    ['not an object', 'x'],
    ['a requested-at that is no time', vmState({ requested_at: 'soon' })],
    ['an unknown state', vmState({ state: 'paused' })],
    ['an unknown scope', vmState({ scope: 'org' })],
    ['an unknown size', vmState({ size: 'huge' })],
    ['too many cpus', vmState({ cpus: 65 })],
    ['too little memory', vmState({ memory_mib: 256 })],
    ['no disk', vmState({ disk_gib: 0 })],
    ['a non-boolean implicit', vmState({ implicit: 'yes' })],
    ['an unknown reason', vmState({ reason: 'bored' })],
    ['a missing runtime', (({ runtime_ms: _, ...rest }) => rest)(vmState())],
  ])('refuses %s', (_, body) => {
    expect(parseWorkvmState(body)).toBeNull();
  });
});

describe('sizeText', () => {
  it('names an old size by its label, a VM of the packages by its cores, and no cores as zero', () => {
    expect(sizeText({ size: 'large', cpus: 8 })).toEqual({ key: 'workvm.state.size.large', values: {} });
    expect(sizeText({ cpus: 2 })).toEqual({ key: 'workvm.state.size.cores', values: { cpus: 2 } });
    // a record that names neither (the type allows it): zero cores rather than a missing value in the sentence
    expect(sizeText({})).toEqual({ key: 'workvm.state.size.cores', values: { cpus: 0 } });
  });
});

describe('outputTruncated', () => {
  it('compares the UTF-8 size of the tail with the total', () => {
    expect(outputTruncated(run({ output: 'ä', output_bytes: 2 }))).toBe(false);
    expect(outputTruncated(run({ output: 'tail', output_bytes: 100_000 }))).toBe(true);
    // a body as the hub stores it since 2026-12-12: no output, so nothing of it is cut
    const { output: _, ...stored } = run({ output_bytes: 100_000 });
    expect(parseWorkvmRun(stored)).toEqual(stored);
    expect(outputTruncated(stored as WorkvmRun)).toBe(false);
    // since 2026-12-12 the command is its program name with the whole command's size, SHA-256 and line count
    const measured = { ...stored, command: 'npm', command_bytes: 8, command_sha256: 'a'.repeat(64), command_lines: 1 };
    expect(parseWorkvmRun(measured)).toEqual(measured);
    expect(parseWorkvmRun({ ...measured, command_sha256: 'npm test' })).toBeNull();
    expect(parseWorkvmRun({ ...measured, command_lines: -1 })).toBeNull();
  });
});

describe('latestRuns', () => {
  it('keeps the latest item of a job, other items and invalid bodies in place', () => {
    const items = [
      { kind: 'workvm.run', body: run({ state: 'running', exit_code: null, ended_at: null }), id: 1 },
      { kind: 'session.output', body: { text: 'x' }, id: 2 },
      { kind: 'workvm.run', body: run({ job_id: 'j-bbbbbbbbbbbb', state: 'running' }), id: 3 },
      { kind: 'workvm.run', body: null, id: 4 },
      { kind: 'workvm.run', body: null, id: 5 },
      { kind: 'workvm.run', body: run(), id: 6 },
    ];
    expect(latestRuns(items).map((item) => item.id)).toEqual([2, 3, 4, 5, 6]);
    expect(latestRuns([])).toEqual([]);
  });

  it('keeps the latest item of a test run, and keeps jobs and runs apart', () => {
    // no name that starts with `test`: `vitest list` would name its calls as tests
    const runIn = (state: string) => ({ ...testRunBody(), state });
    const items = [
      { kind: 'test.run', body: runIn('running'), id: 1 },
      { kind: 'workvm.run', body: run(), id: 2 },
      { kind: 'test.run', body: { broken: true }, id: 3 },
      { kind: 'test.run', body: runIn('failed'), id: 4 },
    ];
    expect(latestRuns(items).map((item) => item.id)).toEqual([2, 3, 4]);
  });

  it('keeps the latest state of a browser session as its one card', () => {
    const browser = (id: string, state: string) => ({ ...browserState({ browser_id: id, state }) });
    const items = [
      { kind: 'browser.state', body: browser('br-0123456789ab', 'starting'), id: 1 },
      { kind: 'browser.state', body: browser('br-ba9876543210', 'open'), id: 2 },
      { kind: 'browser.state', body: { broken: true }, id: 3 },
      { kind: 'browser.state', body: browser('br-0123456789ab', 'open'), id: 4 },
    ];
    expect(latestRuns(items).map((item) => item.id)).toEqual([2, 3, 4]);
  });
});

describe('formatRuntime', () => {
  it.each([
    [0, '0 s'],
    [-5, '0 s'],
    [999, '0 s'],
    [45_000, '45 s'],
    [240_000, '4 min'],
    [7_503_400, '2 h 5 min 3 s'],
    [90_000_000, '25 h'],
  ])('formats %d ms as %s', (ms, text) => {
    expect(formatRuntime(ms)).toBe(text);
  });
});

const OBJECT = '0190f000-0000-7000-8000-00000000f001';
const testRunBody = () => ({
  run_id: 'tr-0123456789ab',
  operation_id: '0190f000-0000-7000-8000-00000000c009',
  kind: 'unit',
  command: 'npm test',
  cwd: '/workspace',
  size: 'standard',
  state: 'passed',
  exit_code: 0,
  started_at: '2026-11-21T12:00:00.000Z',
  ended_at: '2026-11-21T12:01:00.000Z',
  duration_ms: 60_000,
  ready_ms: 4_000,
  summary: null,
  log: null,
  tail: '',
  reason: null,
});

const WG = 'wg';
const TASK = 'task-1';
const T0 = Date.parse('2026-11-21T12:00:00.000Z');
const request = (overrides: Partial<OperationRow> = {}): OperationRow => ({
  operation_id: '0190f000-0000-7000-8000-00000000c001',
  org_id: 'org',
  wg_id: WG,
  task_id: TASK,
  session_id: 'a',
  device_id: 'd1',
  actor_id: 'd1',
  type: 'workvm.request',
  state: 'executing',
  error_code: null,
  retryable: false,
  duplicate_of: null,
  attempt: 1,
  params_event_id: null,
  result_event_id: null,
  created_at: '2026-11-21T12:00:00.000Z',
  decided_at: null,
  started_at: null,
  finished_at: null,
  ...overrides,
});

describe('selectWorkvmRequests', () => {
  it('selects the work VM requests of the session, memoized on the rows', () => {
    const store = createStore();
    const select = selectWorkvmRequests('a');
    expect(select(store.getState())).toEqual([]);
    const own = request();
    putOperations(store, [
      own,
      request({ operation_id: '0190f000-0000-7000-8000-00000000c002', session_id: 'b' }),
      request({ operation_id: '0190f000-0000-7000-8000-00000000c003', type: 'workvm.release' }),
    ]);
    const requests = select(store.getState());
    expect(requests).toEqual([own]);
    expect(select(store.getState())).toBe(requests);
  });
});

describe('workvmPanel', () => {
  const measured = (workvmId: string, lastAt: number): WorkvmRow => ({
    workvmId,
    sessionId: 'a',
    measuredMs: 60_000,
    lastAt,
    cpu: null,
    memory: null,
  });

  it('is none without a measured VM and without an open request', () => {
    expect(workvmPanel([], [request({ state: 'failed' })], T0)).toEqual({
      phase: 'none',
      vm: null,
      elapsedMs: 0,
      remainingMs: 0,
      overdue: false,
    });
  });

  it('counts down to the target while a request is open, from the oldest open request', () => {
    const open = [
      request({ created_at: '2026-11-21T12:00:02.000Z' }),
      request({ operation_id: 'x', state: 'received' }),
    ];
    expect(workvmPanel([], open, T0 + 3_500)).toEqual({
      phase: 'starting',
      vm: null,
      elapsedMs: 3_500,
      remainingMs: START_TARGET_MS - 3_500,
      overdue: false,
    });
    expect(workvmPanel([], open, T0 - 1_000).elapsedMs).toBe(0);
    const late = workvmPanel([], open, T0 + 12_000);
    expect(late.remainingMs).toBe(0);
    expect(late.overdue).toBe(true);
  });

  it('names the VM measured last, also while a new one starts', () => {
    const older = measured('wvm-0000000a', T0 - 90_000);
    const newer = measured('wvm-0000000b', T0 - 30_000);
    for (const rows of [
      [older, newer],
      [newer, older],
    ]) {
      expect(workvmPanel(rows, [], T0)).toMatchObject({ phase: 'measured', vm: newer });
      expect(workvmPanel(rows, [request()], T0)).toMatchObject({ phase: 'starting', vm: newer });
    }
  });
});

// The test runs of a session (ADR-080): the body check of `test.run` and of the `test.run` operation result against
// the contracts, the red state and the summary parts.
import { describe, expect, it } from 'vitest';
import {
  parseTestRun,
  parseTestRunResult,
  runFailed,
  shownRun,
  summaryCounts,
  TEST_REASONS,
  type TestRun,
} from '../../../src/core/chat/testrun';
import de from '../../../src/core/i18n/lazy/testrun.de.json';
import en from '../../../src/core/i18n/lazy/testrun.en.json';

const OBJECT = '0190f000-0000-7000-8000-00000000f001';
const LOG = { object_id: OBJECT, bytes: 10, stored_bytes: 10, truncated: false };

const body = (overrides: Partial<Record<keyof TestRun, unknown>> = {}): TestRun =>
  ({
    run_id: 'tr-0123456789ab',
    operation_id: '0190f000-0000-7000-8000-00000000c009',
    kind: 'unit',
    command: 'npm test',
    cwd: '/workspace',
    size: 'standard',
    state: 'failed',
    exit_code: 1,
    started_at: '2026-11-21T12:00:00.000Z',
    ended_at: '2026-11-21T12:01:00.000Z',
    duration_ms: 60_000,
    ready_ms: 4_000,
    summary: { passed: 12, failed: 3, skipped: null, errors: 0 },
    log: LOG,
    tail: 'FAIL x\n',
    reason: null,
    ...overrides,
  }) as TestRun;

const result = (overrides: Record<string, unknown> = {}) => {
  const { operation_id: _o, kind: _k, command: _c, cwd: _w, size: _s, started_at: _a, ended_at: _e, ...rest } = body();
  return { ...rest, ...overrides };
};

describe('parseTestRun', () => {
  it('accepts a contract body, also a running one without summary and log', () => {
    expect(parseTestRun(body())).toEqual(body());
    const running = body({ state: 'running', exit_code: null, ended_at: null, summary: null, log: null, tail: '' });
    expect(parseTestRun(running)).toBe(running);
    expect(parseTestRun(body({ state: 'error', reason: 'start_failed', kind: 'custom' }))).not.toBeNull();
  });

  it.each([
    ['not an object', null],
    ['a missing field', (({ cwd: _, ...rest }) => rest)(body())],
    ['an extra field', { ...body(), extra: 1 }],
    ['a bad run id', body({ run_id: 'j-0123456789ab' })],
    ['a bad operation id', body({ operation_id: 'op' })],
    ['an unknown kind', body({ kind: 'smoke' })],
    ['an unknown state', body({ state: 'green' })],
    ['an unknown reason', body({ reason: 'bored' })],
    ['an unknown size', body({ size: 'huge' })],
    ['a long command', body({ command: 'x'.repeat(4097) })],
    ['a long tail', body({ tail: 'x'.repeat(8193) })],
    ['a summary with a missing count', body({ summary: { passed: 1, failed: 0, skipped: 0 } })],
    ['a summary with a negative count', body({ summary: { passed: -1, failed: 0, skipped: 0, errors: 0 } })],
    ['a bad log', body({ log: { object_id: OBJECT } })],
    ['a bad start', body({ started_at: 'now' })],
  ])('refuses %s', (_, value) => {
    expect(parseTestRun(value)).toBeNull();
  });
});

describe('parseTestRunResult', () => {
  it('accepts a body and a result without the tail, as the hub stores them since 2026-12-12', () => {
    const { tail: _, ...stored } = body();
    expect(parseTestRun(stored)).toEqual(stored);
  });

  it('accepts the command measures in a body but not in a result', () => {
    const measures = { command: 'pytest', command_bytes: 9, command_sha256: 'b'.repeat(64), command_lines: 1 };
    expect(parseTestRun({ ...body(), ...measures })).not.toBeNull();
    expect(parseTestRun({ ...body(), ...measures, command_bytes: -1 })).toBeNull();
    expect(parseTestRunResult({ ...result(), command_lines: 1 })).toBeNull();
  });

  it('accepts the operation result and refuses the event body', () => {
    expect(parseTestRunResult(result())).toEqual(result());
    expect(parseTestRunResult(body())).toBeNull();
    expect(parseTestRunResult(result({ ready_ms: -1 }))).toBeNull();
  });
});

describe('the lifetime of a run (ADR-1849)', () => {
  const lifetime = { limit_seconds: 5400, deadline_at: '2026-11-21T13:30:00.000Z', reached: true, cleanup: 'deleted' };
  const ended = { state: 'timed_out', exit_code: null, reason: 'lifetime' };

  it('accepts a result with the lifetime and the reason lifetime', () => {
    const bounded = result({ ...ended, lifetime });
    expect(parseTestRunResult(bounded)).toEqual(bounded);
    expect(
      parseTestRunResult(result({ lifetime: { ...lifetime, limit_seconds: 1, cleanup: 'pending' } })),
    ).not.toBeNull();
    expect(parseTestRunResult(result({ lifetime: { ...lifetime, reached: false } }))).not.toBeNull();
    expect(parseTestRun(body(ended))).not.toBeNull();
  });

  it.each([
    ['a limit of 0', { ...lifetime, limit_seconds: 0 }],
    ['a limit of 5401', { ...lifetime, limit_seconds: 5401 }],
    ['an unknown cleanup', { ...lifetime, cleanup: 'gone' }],
    ['a missing key', (({ reached: _, ...rest }) => rest)(lifetime)],
    ['an extra key', { ...lifetime, extra: 1 }],
    ['a bad deadline', { ...lifetime, deadline_at: 'soon' }],
    ['no object', 5400],
  ])('refuses a result with %s', (_, value) => {
    expect(parseTestRunResult(result({ ...ended, lifetime: value }))).toBeNull();
  });

  it('refuses an event body with the lifetime: the event test.run carries none', () => {
    expect(parseTestRun({ ...body(ended), lifetime })).toBeNull();
  });

  it('names the reason lifetime in English and German, like every reason of a run', () => {
    for (const texts of [en, de] as Record<string, string>[]) {
      for (const reason of TEST_REASONS) expect(texts[`reason.${reason}`], reason).toBeTruthy();
    }
    expect(en['reason.lifetime']).toBe("the VM's lifetime of 90 minutes ended");
  });
});

describe('the result files of a run (ADR-2488)', () => {
  const files = { count: 2, bytes: 10, missing_count: 1, reason: null, kept_until: '2026-12-25T09:30:00.000Z' };
  const from = { run_id: 'tr-0123456789ab', present: false, count: 0, missing_count: 0, reason: null };

  it('accepts a result with its files and the earlier runs', () => {
    const whole = result({ files, files_from: [from, { ...from, present: true, reason: 'limit' }] });
    expect(parseTestRunResult(whole)).toEqual(whole);
    expect(parseTestRunResult(result({ files: { ...files, reason: 'not_kept', kept_until: null } }))).not.toBeNull();
  });

  it.each([
    ['a path', { files: { ...files, entries: [] } }],
    ['an unknown reason', { files: { ...files, reason: 'other' } }],
    ['no list of runs', { files_from: from }],
    ['a run of another form', { files_from: [{ ...from, run_id: 'j-0123456789ab' }] }],
    ['too many runs', { files_from: Array.from({ length: 33 }, () => from) }],
  ])('refuses a result with %s', (_, value) => {
    expect(parseTestRunResult(result(value))).toBeNull();
  });

  it('refuses an event body with files: the event test.run carries none', () => {
    expect(parseTestRun({ ...body(), files })).toBeNull();
  });
});

describe('shownRun', () => {
  const failed = { state: 'failed', error_code: 'device_failed' };
  const running = body({ state: 'running', reason: null });

  it('shows a running run whose operation failed with device_failed as cancelled by the device failure', () => {
    expect(shownRun(running, failed)).toEqual({ state: 'cancelled', reason: 'device_failed', deviceFailed: true });
    expect(runFailed(shownRun(running, failed))).toBe(true);
  });

  it('keeps the run as its event says otherwise', () => {
    const own = { state: 'running', reason: null, deviceFailed: false };
    expect(shownRun(running, undefined)).toEqual(own);
    expect(shownRun(running, null)).toEqual(own);
    expect(shownRun(running, { state: 'executing', error_code: null })).toEqual(own);
    expect(shownRun(running, { state: 'failed', error_code: 'timeout' })).toEqual(own);
    // a run that ended on its own keeps its result, whatever the operation says
    expect(shownRun(body({ state: 'error', reason: 'restart' }), failed)).toEqual({
      state: 'error',
      reason: 'restart',
      deviceFailed: false,
    });
  });
});

describe('runFailed and summaryCounts', () => {
  it.each([
    ['running', false],
    ['passed', false],
    ['failed', true],
    ['error', true],
    ['timed_out', true],
    ['cancelled', true],
  ])('%s is red: %s', (state, red) => {
    expect(runFailed({ state: state as TestRun['state'] })).toBe(red);
  });

  it('lists the non-zero counts, red ones first', () => {
    expect(summaryCounts(null)).toEqual([]);
    expect(summaryCounts({ passed: 12, failed: 3, skipped: null, errors: 0 })).toEqual([
      ['failed', 3],
      ['passed', 12],
    ]);
    expect(summaryCounts({ passed: 1, failed: null, skipped: 2, errors: 4 })).toEqual([
      ['errors', 4],
      ['passed', 1],
      ['skipped', 2],
    ]);
    expect(summaryCounts({ passed: null, failed: null, skipped: null, errors: null })).toEqual([]);
  });
});

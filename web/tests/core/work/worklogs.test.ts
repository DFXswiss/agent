// Time logging and estimates in the web client (ADR-906 section 9; WM-17): the units, the hub's answers in their form
// (the contract's fixtures), the state of a log - nothing voided or replaced is dropped -, who may correct a log, and the
// checks a log passes before it is sent.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  ESTIMATE_MAX,
  formatDuration,
  isWorkLog,
  type LogInput,
  logProblem,
  logState,
  mayCorrect,
  noteOf,
  parseDuration,
  parseSums,
  parseTaskTime,
  parseWorkLogPage,
  remainingAfter,
  type WorkLog,
} from '../../../src/core/work/worklogs';
import type { ScopeEvents } from '../../../src/core/store/slices/events';

describe('the remaining estimate a new log leaves (the hub rule)', () => {
  const input = (over: Partial<LogInput>): LogInput => ({
    startedAt: 0,
    seconds: 3600,
    note: '',
    adjust: 'auto',
    ...over,
  });
  it('sets, leaves, and lowers it by the logged time within 0 and the bound, from the original without a remaining one', () => {
    const before = { original: 28800, remaining: 21600, spent: 0 };
    expect(remainingAfter(before, input({ adjust: 'set', remaining: 600 }), 0)).toBe(600);
    expect(remainingAfter(before, input({ adjust: 'leave' }), 0)).toBe(21600);
    expect(remainingAfter(before, input({}), 0)).toBe(18000);
    expect(remainingAfter({ ...before, remaining: null }, input({}), 0)).toBe(25200);
    expect(remainingAfter({ ...before, remaining: 1800 }, input({}), 0)).toBe(0);
    expect(remainingAfter({ original: null, remaining: null, spent: 0 }, input({}), 0)).toBeNull();
    // a correction counts the difference to the replaced log: shorter raises it again, never above the bound
    expect(remainingAfter(before, input({ seconds: 1800 }), 3600)).toBe(23400);
    expect(remainingAfter({ ...before, remaining: ESTIMATE_MAX }, input({ seconds: 60 }), 3600)).toBe(ESTIMATE_MAX);
  });
});

const FIXTURES = join(import.meta.dirname, '../../../../contracts/fixtures/api');
const fixture = (path: string): unknown => JSON.parse(readFileSync(join(FIXTURES, path), 'utf8'));

const ME = '01930011-0000-7000-8000-000000000011';
const OTHER = '01930012-0000-7000-8000-000000000012';

const log = (over: Partial<WorkLog> = {}): WorkLog => ({
  worklog_id: '01930031-0000-7000-8000-000000000031',
  user_id: ME,
  started_at: '2026-12-14T08:00:00.000Z',
  seconds: 3600,
  created_at: '2026-12-14T10:00:00.000Z',
  created_by: ME,
  voided_at: null,
  voided_by: null,
  replaces_id: null,
  ...over,
});

describe('the units of time', () => {
  it('writes seconds with a day of 8 hours and a week of 5 days', () => {
    expect(formatDuration(0)).toBe('0m');
    expect(formatDuration(59)).toBe('0m');
    expect(formatDuration(60)).toBe('1m');
    expect(formatDuration(5400)).toBe('1h 30m');
    expect(formatDuration(8 * 3600)).toBe('1d');
    expect(formatDuration(5 * 8 * 3600 + 8 * 3600 + 3600 + 60)).toBe('1w 1d 1h 1m');
    expect(formatDuration(604800)).toBe('4w 1d');
  });

  it('reads what it writes, a bare number as minutes, and nothing else', () => {
    for (const seconds of [60, 5400, 28800, 172800, 604800, 999999960]) {
      expect(parseDuration(formatDuration(seconds))).toBe(seconds);
    }
    expect(parseDuration('90')).toBe(5400);
    expect(parseDuration(' 2H 15m ')).toBe(8100);
    expect(parseDuration('1h30m')).toBe(5400);
    // a sum no number holds exactly
    expect(parseDuration('99999999999999999w')).toBeNull();
    for (const bad of ['', 'h', '1.5h', '-1h', '1y', '1h and 2m', 'one hour']) expect(parseDuration(bad)).toBeNull();
  });
});

describe('the answers of the hub', () => {
  it('takes the contract valid page and refuses the invalid ones', () => {
    const page = parseWorkLogPage(fixture('task-worklogs.response/valid/basic.json'));
    expect(page?.logs.map((item) => item.worklog_id)).toEqual([
      '01930032-0000-7000-8000-000000000032',
      '01930031-0000-7000-8000-000000000031',
    ]);
    expect(page?.time).toEqual({ original: 28800, remaining: 23400, spent: 5400 });
    expect(parseWorkLogPage(fixture('task-worklogs.response/valid/empty.json'))?.logs).toEqual([]);
    for (const name of ['missing-time', 'log-too-short']) {
      expect(parseWorkLogPage(fixture(`task-worklogs.response/invalid/${name}.json`)), name).toBeNull();
    }
  });

  it('checks the time of a row and the sums of the per-reader object', () => {
    expect(parseTaskTime({ original: null, remaining: null, spent: 0 })).toEqual({
      original: null,
      remaining: null,
      spent: 0,
    });
    expect(parseTaskTime({ original: 1000000000, remaining: null, spent: 0 })).toBeNull();
    expect(parseTaskTime(null)).toBeNull();
    expect(parseWorkLogPage(null)).toBeNull();
    expect(
      parseWorkLogPage({ worklogs: [], next_before: 3, time: { original: null, remaining: null, spent: 0 } }),
    ).toBeNull();
    expect(parseSums(null)).toBeNull();
    expect(parseTaskTime({ original: 1, remaining: 1, spent: -1 })).toBeNull();
    // a sum over children may pass the bound of one estimate
    expect(parseSums({ original: 1000000000, remaining: null, spent: 7 })).toEqual({
      original: 1000000000,
      remaining: null,
      spent: 7,
    });
    expect(parseSums({ original: 1.5, remaining: null, spent: 7 })).toBeNull();
  });

  it('refuses a log out of its bounds', () => {
    expect(isWorkLog(log())).toBe(true);
    expect(isWorkLog(log({ seconds: 59 }))).toBe(false);
    expect(isWorkLog(log({ seconds: 604801 }))).toBe(false);
    expect(isWorkLog({ ...log(), voided_at: 3 })).toBe(false);
  });
});

describe('a log as the hub holds it', () => {
  it('is live, voided, or replaced by the log that names it - none is dropped', () => {
    const old = log({ voided_at: '2026-12-14T10:00:00.000Z', voided_by: ME });
    const correction = log({ worklog_id: '01930032-0000-7000-8000-000000000032', replaces_id: old.worklog_id });
    const voided = log({ worklog_id: '01930033-0000-7000-8000-000000000033', voided_at: old.voided_at, voided_by: ME });
    const logs = [correction, old, voided];
    expect(logs.map((item) => logState(item, logs))).toEqual(['live', 'replaced', 'voided']);
    // the correction on another page: the old log reads as voided, never as live
    expect(logState(old, [old])).toBe('voided');
  });

  it('is corrected by its person as a writer, by another person only as an admin, and never once voided', () => {
    expect(mayCorrect(log(), ME, true, false)).toBe(true);
    expect(mayCorrect(log(), ME, false, true)).toBe(false);
    expect(mayCorrect(log({ user_id: OTHER }), ME, true, false)).toBe(false);
    expect(mayCorrect(log({ user_id: OTHER }), ME, true, true)).toBe(true);
    expect(mayCorrect(log({ voided_at: '2026-12-14T10:00:00.000Z', voided_by: ME }), ME, true, true)).toBe(false);
    expect(mayCorrect(log(), null, true, true)).toBe(false);
  });
});

describe('a log before it is sent', () => {
  const input = (over: Partial<LogInput> = {}): LogInput => ({
    startedAt: Date.parse('2026-12-14T08:00:00.000Z'),
    seconds: 3600,
    note: '',
    adjust: 'auto',
    ...over,
  });

  it('names the first problem, or none', () => {
    expect(logProblem(input())).toBeNull();
    expect(logProblem(input({ seconds: 59 }))).toBe('seconds');
    expect(logProblem(input({ seconds: 604801 }))).toBe('seconds');
    expect(logProblem(input({ seconds: 60 }))).toBeNull();
    expect(logProblem(input({ seconds: 604800 }))).toBeNull();
    expect(logProblem(input({ startedAt: Date.parse('1899-12-31T23:00:00.000Z') }))).toBe('started');
    expect(logProblem(input({ startedAt: Number.NaN }))).toBe('started');
    expect(logProblem(input({ note: 'x'.repeat(500) }))).toBeNull();
    expect(logProblem(input({ note: 'x'.repeat(501) }))).toBe('note');
    expect(logProblem(input({ adjust: 'set', remaining: -1 }))).toBe('remaining');
    expect(logProblem(input({ adjust: 'set', remaining: 0 }))).toBeNull();
  });
});

describe('the sealed note of a log', () => {
  const entry = (seq: number, status: string, ref: string, body: unknown) => ({
    scopeSeq: seq,
    status,
    header: { kind: 'task.worklog', ref },
    body,
  });
  const scope = (entries: unknown[]) =>
    ({ entries: new Map(entries.map((item, index) => [index, item])) }) as unknown as ScopeEvents;
  const ID = '01930031-0000-7000-8000-000000000031';

  it('is the newest verified event of the log, locked while that one is not opened', () => {
    expect(noteOf(undefined, ID)).toBeNull();
    expect(noteOf(scope([]), ID)).toBeNull();
    expect(
      noteOf(scope([entry(1, 'verified', ID, { note: 'first' }), entry(2, 'verified', ID, { note: 'second' })]), ID),
    ).toBe('second');
    expect(noteOf(scope([entry(1, 'verified', ID, { note: 'first' }), entry(2, 'locked', ID, null)]), ID)).toBe(
      'locked',
    );
    // a pending event decides nothing; another log's note is not this one's
    expect(noteOf(scope([entry(1, 'verified', ID, { note: 'kept' }), entry(2, 'pending', ID, null)]), ID)).toBe('kept');
    expect(noteOf(scope([entry(1, 'verified', OTHER, { note: 'other' })]), ID)).toBeNull();
  });
});

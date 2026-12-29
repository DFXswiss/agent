// The checks of the platform's own CI (ADR-691): the body check of `ci.check` against the contract (also every
// fixture of `contracts/fixtures/events/ci.check`), the state of a check and of a run (fail-closed), the runs of a
// task among the events a view and the store hold, and the run parameter of a page address (`runs.test.ts`: the reads).
import { describe, expect, it } from 'vitest';
import {
  CHECKS_MAX,
  CI_CHECK_KIND,
  type CiCheck,
  ciFailed,
  ciRuns,
  parseCiCheck,
  runParam,
  runState,
  selectCiEntries,
  TAIL_MAX,
} from '../../../src/core/ci/checks';
import { HIDDEN_KINDS } from '../../../src/core/chat/timeline';
import { createStore } from '../../../src/core/store';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import type { StoreState } from '../../../src/core/store/store';

const WG = '0190f000-0000-7000-8000-0000000000b1';
const TASK = '0190f000-0000-7000-8000-000000000001';
const RUN = '0190f000-0000-7000-8000-00000000e001';
const NEXT = '0190f000-0000-7000-8000-00000000e002';
const SHA = 'a'.repeat(40);
const FIXTURES: Record<string, unknown> = import.meta.glob('../../../../contracts/fixtures/events/ci.check/*/*.json', {
  eager: true,
  import: 'default',
});

const body = (overrides: Partial<Record<keyof CiCheck, unknown>> = {}): CiCheck =>
  ({
    repo: 'example-org/example-repo',
    number: 7,
    sha: SHA,
    check: 'unit',
    state: 'passed',
    reason: null,
    check_id: 'ck-0123456789ab',
    job_id: 'j-0123456789ab',
    queued_at: '2026-12-06T12:00:00.000Z',
    started_at: '2026-12-06T12:00:20.000Z',
    ended_at: '2026-12-06T12:02:25.000Z',
    duration_ms: 125_000,
    exit_code: 0,
    summary: { passed: 3, failed: 0, skipped: null, errors: null },
    log: { object_id: '0190f000-0000-7000-8000-00000000f001', bytes: 10, stored_bytes: 10, truncated: false },
    tail: null,
    ...overrides,
  }) as CiCheck;

let seq = 1;
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const OTHER_DEVICE = '0190f000-0000-7000-8000-0000000000d2';

function entry(
  value: unknown,
  options: { ref?: string; task?: string; kind?: string; status?: string; author?: string } = {},
) {
  const at = seq++;
  const header = {
    kind: options.kind ?? CI_CHECK_KIND,
    task: options.task ?? TASK,
    ref: options.ref ?? RUN,
    author: options.author ?? DEVICE,
  };
  return {
    org: 'org',
    scopeId: WG,
    scopeSeq: at,
    receivedAt: null,
    event: { header },
    status: options.status ?? 'verified',
    code: null,
    header,
    body: value,
  } as unknown as EventEntry;
}

describe('parseCiCheck', () => {
  it('accepts every valid fixture of the contract and refuses every invalid one', () => {
    const fixtures = Object.entries(FIXTURES);
    expect(fixtures.length).toBeGreaterThanOrEqual(10);
    for (const [path, instance] of fixtures) {
      expect(parseCiCheck(instance) !== null, path).toBe(path.includes('/valid/'));
    }
  });

  it('refuses anything off the contract: free text, markup, other fields, a wrong type', () => {
    expect(parseCiCheck(body())).toEqual(body());
    for (const bad of [
      body({ repo: '<img src=x onerror=alert(1)>' }),
      body({ check: '<b>unit</b>' }),
      body({ state: 'green' }),
      body({ reason: 'the VM said <b>no</b>' }),
      body({ sha: 'HEAD' }),
      body({ number: 0 }),
      body({ check_id: 'tr-0123456789ab' }),
      body({ job_id: 'ck-0123456789ab' }),
      body({ exit_code: 256 }),
      body({ summary: { passed: '3' } }),
      body({ log: '<script>alert(1)</script>' }),
      { ...body(), command: 'pytest' },
      { ...body(), queued_at: undefined },
      body({ tail: '' }),
      body({ tail: 'x'.repeat(TAIL_MAX + 1) }),
      body({ tail: 5 }),
      null,
      'x',
      [],
    ]) {
      expect(parseCiCheck(bad)).toBeNull();
    }
  });

  it('reads the failure tail of a red check, and an event of an older runner without the field as null', () => {
    const red = body({ state: 'failed', exit_code: 1, tail: 'FAIL x\nTOKEN=[masked]\n' });
    expect(parseCiCheck(red)).toEqual(red);
    const { tail: _left, ...older } = body();
    expect(parseCiCheck(older)).toEqual(body({ tail: null }));
    expect(parseCiCheck(body({ tail: 'x'.repeat(TAIL_MAX) }))?.tail).toHaveLength(TAIL_MAX);
  });
});

describe('states', () => {
  it('a check is red when it ended other than passed; open ones are not', () => {
    expect(['held', 'queued', 'running', 'passed'].map((state) => ciFailed({ state } as CiCheck))).toEqual([
      false,
      false,
      false,
      false,
    ]);
    for (const state of ['failed', 'timed_out', 'cancelled', 'error', 'superseded']) {
      expect(ciFailed({ state } as CiCheck)).toBe(true);
    }
  });

  it('a run is red at once, green only when every check passed, else in progress', () => {
    const run = (...states: string[]) => runState({ checks: states.map((state) => body({ state })) });
    expect(run('passed', 'passed')).toBe('passed');
    expect(run('passed', 'running')).toBe('running');
    expect(run('held', 'held')).toBe('running');
    expect(run('failed', 'running')).toBe('failed');
    expect(run('superseded', 'passed')).toBe('failed');
    expect(run()).toBe('running');
  });
});

/** The runs of the task the store holds. */
const runsOf = (state: StoreState) => ciRuns([], selectCiEntries(WG, TASK)(state), WG, TASK);

describe('ciRuns', () => {
  it('keeps the latest valid body per check, newest run first, and leaves out what does not belong', () => {
    const store = createStore();
    putEvents(store, WG, [
      entry(body({ state: 'held', check_id: null, job_id: null, log: null })),
      entry(body({ check: 'lint', state: 'held', check_id: null, job_id: null, log: null })),
      entry(body({ state: 'running', job_id: null, log: null })),
      entry(body()),
      entry(body({ check: 'lint', state: 'failed', exit_code: 1 })),
      // another head under the same run, a body off the contract, another task, kind, an unverified event, a bad ref
      entry(body({ sha: 'b'.repeat(40), state: 'error' })),
      entry({ ...body(), command: 'x' }),
      entry(body({ state: 'error' }), { task: '0190f000-0000-7000-8000-000000000002' }),
      entry(body({ state: 'error' }), { kind: 'test.run' }),
      entry(body({ state: 'error' }), { status: 'unverifiable' }),
      entry(body({ state: 'error' }), { ref: 'not-a-run' }),
      entry(body({ queued_at: '2026-12-06T13:00:00.000Z', sha: 'c'.repeat(40), state: 'queued' }), { ref: NEXT }),
    ]);
    const runs = runsOf(store.getState());
    expect(runs.map((run) => run.run)).toEqual([NEXT, RUN]);
    const [next, first] = runs;
    expect(next!.sha).toBe('c'.repeat(40));
    expect(first).toMatchObject({ wg: WG, task: TASK, repo: 'example-org/example-repo', number: 7, sha: SHA });
    expect(first!.checks.map((check) => [check.check, check.state])).toEqual([
      ['unit', 'passed'],
      ['lint', 'failed'],
    ]);
  });

  it('selects the same events until one of them changes', () => {
    const store = createStore();
    putEvents(store, WG, [entry(body({ state: 'running' }))]);
    const select = selectCiEntries(WG, TASK);
    const first = select(store.getState());
    expect(first).toHaveLength(1);
    expect(select(store.getState())).toBe(first);
    putEvents(store, WG, [entry(body(), { kind: 'test.run' })]);
    expect(select(store.getState())).toBe(first);
    putEvents(store, WG, [entry(body())]);
    expect(select(store.getState())).toHaveLength(2);
    expect(selectCiEntries('other-wg', TASK)(store.getState())).toEqual([]);
  });

  it('keeps the events a view holds after the store lost them, and takes a newer state of the store', () => {
    const held = [entry(body({ state: 'running' })), entry(body({ check: 'lint' }))];
    const later = entry(body({ state: 'failed' }));
    const [run] = ciRuns(held, [later], WG, TASK);
    expect(run!.checks.map((check) => [check.check, check.state])).toEqual([
      ['unit', 'failed'],
      ['lint', 'passed'],
    ]);
  });

  it('knows a run only while every event of it could be read and belongs to it', () => {
    const known = (value: unknown, options: Parameters<typeof entry>[1] = {}) =>
      ciRuns([entry(body()), entry(value, options)], [], WG, TASK).find((run) => run.run === RUN)!.known;
    expect(known(body({ check: 'lint' }))).toBe(true);
    // an event of another run, task or kind says nothing of this one
    expect(known(body(), { ref: NEXT, status: 'unverifiable' })).toBe(true);
    expect(known(null, { task: '0190f000-0000-7000-8000-000000000002' })).toBe(true);
    // one that did not verify or cannot be opened, a body off the contract, one of another head
    for (const status of ['unverifiable', 'locked', 'pending']) expect(known(body(), { status })).toBe(false);
    expect(known({ ...body(), command: 'x' })).toBe(false);
    expect(known(body({ sha: 'b'.repeat(40) }))).toBe(false);
  });

  it('knows no run while an event without a usable run could belong to it', () => {
    const passed = [entry(body()), entry(body(), { ref: NEXT })];
    const states = (held: readonly EventEntry[], live: readonly EventEntry[]) =>
      ciRuns(held, live, WG, TASK).map(({ known, checking }) => ({ known, checking }));
    const unread = Array.from({ length: 2 }, () => ({ known: false, checking: false }));
    const reading = Array.from({ length: 2 }, () => ({ known: false, checking: true }));
    const cut = (event: unknown, status = 'unverifiable') =>
      ({ ...entry(null, { status }), event, header: null }) as unknown as EventEntry;
    const named = { kind: CI_CHECK_KIND, task: TASK, author: DEVICE };
    const lost = [
      null,
      { header: null },
      { header: {} },
      { header: named },
      { header: { ...named, ref: 'not-a-run' } },
      { header: { ...named, ref: null } },
      { header: { ...named, task: null, ref: RUN } },
      { header: { ...named, kind: 7, ref: RUN } },
    ];
    for (const event of lost) {
      const store = createStore();
      putEvents(store, WG, [cut(event)]);
      // both among the events of the hub's list and as one the live channel adds
      expect(states([...passed, cut(event)], []), JSON.stringify(event)).toEqual(unread);
      expect(states(passed, selectCiEntries(WG, TASK)(store.getState())), JSON.stringify(event)).toEqual(unread);
      expect(states([...passed, cut(event, 'pending')], [])).toEqual(reading);
      expect(states([...passed, cut(event, 'pending'), cut(event)], [])).toEqual(unread);
    }
    // a verified one that names no run is left out, so it takes the state away as well
    expect(states([...passed, entry(body({ state: 'failed' }), { ref: 'not-a-run' })], [])).toEqual(unread);
    // the hub's list holds only events of this task: one whose unproven header says otherwise may still be a check of it
    const other = { status: 'unverifiable', task: '0190f000-0000-7000-8000-000000000002' };
    expect(states([...passed, entry(null, other)], [])).toEqual(unread);
  });

  it('takes nothing from the store that names another kind or task', () => {
    const store = createStore();
    const other = { task: '0190f000-0000-7000-8000-000000000002' };
    putEvents(store, WG, [
      ...['unverifiable', 'pending', 'verified'].flatMap((status) => [
        entry(null, { ...other, status }),
        entry(null, { kind: 'test.run', status }),
      ]),
      { ...entry(null, { status: 'unverifiable' }), event: { header: { kind: 'test.run' } } } as unknown as EventEntry,
      { ...entry(null, { status: 'unverifiable' }), event: { header: other } } as unknown as EventEntry,
    ]);
    expect(selectCiEntries(WG, TASK)(store.getState())).toEqual([]);
  });

  it('takes an event that did not verify from the store too, and says while one is still being checked', () => {
    const read = (...live: EventEntry[]) => {
      const store = createStore();
      putEvents(store, WG, live);
      const { known, checking } = runsOf(store.getState())[0]!;
      return { known, checking };
    };
    const failed = body({ check: 'lint', state: 'failed' });
    expect(read(entry(body()))).toEqual({ known: true, checking: false });
    expect(read(entry(body()), entry(failed, { status: 'unverifiable' }))).toEqual({ known: false, checking: false });
    expect(read(entry(body()), entry(failed, { status: 'pending' }))).toEqual({ known: false, checking: true });
    // one that will not be read decides, and another task says nothing of this run
    const both = [entry(failed, { status: 'pending' }), entry(failed, { status: 'locked' })];
    expect(read(entry(body()), ...both)).toEqual({ known: false, checking: false });
    const other = { status: 'unverifiable', task: '0190f000-0000-7000-8000-000000000002' };
    expect(read(entry(body()), entry(failed, other))).toEqual({ known: true, checking: false });
    // an event the view holds stays read while the store checks it once more
    const held = entry(body());
    const again = { ...held, status: 'pending', header: null, body: null } as unknown as EventEntry;
    expect(ciRuns([held], [again], WG, TASK)[0]).toMatchObject({ known: true, checking: false });
  });

  it('names the newest run of the same head in every older one (a restarted controller)', () => {
    const store = createStore();
    const third = '0190f000-0000-7000-8000-00000000e003';
    putEvents(store, WG, [
      entry(body({ state: 'held', check_id: null, job_id: null, log: null }), { ref: RUN }),
      entry(body({ sha: 'b'.repeat(40) }), { ref: third }),
      entry(body({ queued_at: '2026-12-06T13:00:00.000Z' }), { ref: NEXT }),
    ]);
    const runs = runsOf(store.getState());
    // the order of the hub: by the ID of the run
    expect(runs.map((run) => [run.run, run.replaced_by])).toEqual([
      [third, null],
      [NEXT, null],
      [RUN, NEXT],
    ]);
  });

  it('keeps at most the limit of checks of one run, and later states of those', () => {
    const store = createStore();
    const names = Array.from({ length: CHECKS_MAX + 1 }, (_, index) => `c${index}`);
    putEvents(store, WG, [
      ...names.map((check) => entry(body({ check, state: 'running' }))),
      entry(body({ check: 'c0', state: 'passed' })),
    ]);
    const [run] = runsOf(store.getState());
    expect(run!.checks.map((check) => check.check)).toEqual(names.slice(0, CHECKS_MAX));
    expect(run!.checks[0]!.state).toBe('passed');
    expect(run!.known).toBe(false); // the check left out may have failed
  });

  it('never lets a run of another device replace one: both stay', () => {
    const store = createStore();
    putEvents(store, WG, [
      entry(body(), { ref: RUN }),
      entry(body({ queued_at: '2026-12-06T13:00:00.000Z', state: 'failed' }), { ref: NEXT, author: OTHER_DEVICE }),
    ]);
    const runs = runsOf(store.getState());
    expect(runs.map((run) => [run.run, run.replaced_by])).toEqual([
      [NEXT, null],
      [RUN, null],
    ]);
  });
});

describe('the chat', () => {
  it('never shows a check: the tab "CI" does', () => {
    expect(HIDDEN_KINDS.has(CI_CHECK_KIND)).toBe(true);
  });
});

describe('runParam', () => {
  it('takes a run ID and ignores anything else', () => {
    expect(runParam(`?tab=ci&run=${RUN}`)).toBe(RUN);
    expect(runParam('?tab=ci&run=<script>')).toBeNull();
    expect(runParam('?tab=ci')).toBeNull();
  });
});

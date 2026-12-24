// The overview of the release as the hub answers it, and the one function that locks the approval
// (`core/release/overview.ts`, ADR-1821 section 12): a strict form, exactly one reason in a fixed order, and an
// exception that holds only for a person who may give one and only while it names every open check of exactly the head.
import { describe, expect, it } from 'vitest';
import {
  checkUrl,
  covers,
  type ExceptedCheck,
  type Exception,
  loadOverview,
  lockOf,
  overviewOf,
  type ReleaseOverview,
} from '../../../src/core/release/overview';
import { releaseOverview } from '../deploy/targets-hub';

const HEAD = '2'.repeat(40);
const BASE = '1'.repeat(40);
const RED = ['platform / unit', 'release gate'];
const of = (state: ExceptedCheck['state'], ...names: string[]): ExceptedCheck[] =>
  names.map((name) => ({ name, state }));
const FAILED = of('failed', ...RED);
const answered = (checks: ExceptedCheck[]) => checks.map((check) => ({ ...check, run: null }));
const read = (change: Record<string, unknown> = {}): ReleaseOverview => overviewOf(releaseOverview(change), 2274);
const red = (change: Record<string, unknown> = {}) =>
  read({
    checks: answered(FAILED),
    checks_state: 'red',
    open: RED,
    exception: { reason: null, checks: [] },
    lock: 'checks_red',
    ...change,
  });

describe('the answer', () => {
  it('reads what the release brings', async () => {
    const asked: string[] = [];
    const client = {
      request: (method: string, target: string) => {
        asked.push(`${method} ${target}`);
        return Promise.resolve(releaseOverview());
      },
    };
    const found = await loadOverview({ client } as never, 'w g', 2274);
    expect(asked).toEqual(['GET /v1/workgroups/w%20g/release-overview?repo=DFXswiss%2Fagent&number=2274']);
    expect(found.brings!.pulls).toHaveLength(2);
    expect(found.brings!.migrations).toEqual([{ series: 'hub', name: '20261219080000_release' }]);
    expect(checkUrl(found.checks[0]!.run!)).toBe('https://github.com/DFXswiss/agent/runs/11');
  });

  it('knows that the hub has read nothing of this head yet', () => {
    const none = { read_at: null, pulls: null, pulls_total: null, migrations: null, switches: null };
    expect(read({ ...none, base: null }).brings).toBeNull();
  });

  it.each([
    ['another pull request', { pull: 1 }],
    ['no head', { head: 'x' }],
    ['a base out of form', { base: 'main' }],
    ['a lock out of form', { lock: 'No!' }],
    ['an unknown state', { checks_state: 'purple' }],
    ['a part of the read', { read_at: null }],
    ['a time out of form', { read_at: 'today' }],
    ['a total below the list', { pulls_total: 1 }],
    ['no list', { pulls: {} }],
    ['a pull request out of form', { pulls: [{ number: 0, title: null }], pulls_total: 1 }],
    ['a title out of form', { pulls: [{ number: 1, title: 7 }], pulls_total: 1 }],
    ['an unknown series', { migrations: [{ series: 'web', names: [] }] }],
    ['an empty name', { switches: [''] }],
    ['an unknown check state', { checks: [{ name: 'a', state: 'odd', run: null }] }],
    ['a run out of form', { checks: [{ name: 'a', state: 'passed', run: -1 }] }],
    ['an open check without a name', { open: [''] }],
    ['an exception out of form', { exception: true }],
    ['an unknown reason against the exception', { exception: { reason: 'because', checks: [] } }],
    ['no names of the required checks', { exception: { reason: 'github_requires_checks', checks: null } }],
  ])('refuses %s', (_name, change) => {
    expect(() => read(change)).toThrow('unavailable');
  });

  it('refuses what is no object', () => {
    expect(() => overviewOf(null, 2274)).toThrow('unavailable');
  });
});

describe('the lock', () => {
  const lock = (change: Partial<Parameters<typeof lockOf>[0]> = {}) =>
    lockOf({ open: true, expired: false, head: HEAD, base: BASE, overview: read(), exception: null, ...change });

  it('names exactly one reason, in its order', () => {
    expect(lock()).toBeNull();
    expect(lock({ open: false, expired: true, overview: null })).toBe('not_open');
    expect(lock({ expired: true, overview: null })).toBe('expired');
    expect(lock({ overview: null })).toBe('overview_unread');
    expect(lock({ head: '9'.repeat(40), base: '9'.repeat(40) })).toBe('stale_head');
    expect(lock({ base: '9'.repeat(40) })).toBe('stale_base');
    expect(lock({ base: '9'.repeat(40), overview: read({ base: null, lock: 'facts_missing' }) })).toBe('facts_missing');
    expect(lock({ overview: read({ lock: 'checks_running' }) })).toBe('checks_running');
  });

  it.each(['checks_red', 'checks_missing', 'checks_running'])(
    'opens for %s only with an exception that names every open check of this head',
    (code) => {
      const exception: Exception = { head: HEAD, checks: FAILED };
      const held = (change: Record<string, unknown> = {}) => red({ lock: code, ...change });
      expect(lock({ overview: held() })).toBe(code);
      expect(lock({ overview: held(), exception })).toBeNull();
      // a further open check and a new head take the tick away, one that passed since does not
      const further = { checks: answered([...FAILED, ...of('failed', 'x')]), open: [...RED, 'x'] };
      expect(lock({ overview: held(further), exception })).toBe(code);
      expect(lock({ overview: held({ open: [...RED, 'x'] }), exception })).toBe(code);
      expect(lock({ overview: held({ open: [RED[0]] }), exception })).toBeNull();
      expect(covers({ head: '9'.repeat(40), checks: FAILED }, held())).toBe(false);
      expect(covers({ head: HEAD, checks: [FAILED[0]!] }, held())).toBe(false);
      // checks the hub cannot name take no exception
      expect(lock({ overview: held({ open: [], exception: null }), exception })).toBe(code);
    },
  );

  it.each([
    ['running', 'failed', false],
    ['missing', 'failed', false],
    ['failed', 'running', true],
    ['running', 'running', true],
    ['running', 'skipped', true],
  ] as const)('keeps the tick on a check seen %s that is %s now: %s', (seen, now, kept) => {
    const overview = red({ checks: answered(of(now, ...RED)) });
    expect(covers({ head: HEAD, checks: of(seen, ...RED) }, overview)).toBe(kept);
  });

  it('names why this person can give no exception, also with the tick', () => {
    const exception: Exception = { head: HEAD, checks: FAILED };
    for (const reason of ['exception_not_admin', 'github_rules_unread', 'github_requires_checks']) {
      const overview = red({ exception: { reason, checks: [] } });
      expect(lock({ overview })).toBe(reason);
      expect(lock({ overview, exception })).toBe(reason);
      expect(covers(exception, overview)).toBe(false);
    }
  });

  it('lifts nothing but the checks', () => {
    const exception: Exception = { head: HEAD, checks: FAILED };
    expect(covers({ head: HEAD, checks: [] }, read())).toBe(false);
    expect(covers({ head: HEAD, checks: [] }, red({ open: [] }))).toBe(false);
    for (const code of ['checks_unread', 'checks_unclear', 'frozen', 'review_missing', 'github_blocked'])
      expect(lock({ overview: red({ lock: code }), exception })).toBe(code);
  });
});

// The overview of the release as the hub answers it, and the one function that locks the approval
// (`core/release/overview.ts`, ADR-1821 section 12): a strict form, exactly one reason in a fixed order, and an
// exception that holds only for a person who may give one and only while it names every open check of exactly the head.
import { describe, expect, it } from 'vitest';
import { loadChecks, loadSigned } from '../../../src/core/release/confirm';
import {
  checkUrl,
  conditionsTotal,
  covers,
  type ExceptedCheck,
  type Exception,
  isWhole,
  loadEntries,
  loadOverview,
  loadPart,
  lockOf,
  openChecks,
  overviewOf,
  ownOffer,
  PARTS,
  type ReleaseOverview,
} from '../../../src/core/release/overview';
import { limited, paged, releaseOverview } from '../deploy/targets-hub';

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
  const NONE = { read_at: null, pulls: null, pulls_total: null, migrations: null, switches: null };
  const PATH = 'GET /v1/workgroups/w%20g/release-overview?repo=DFXswiss%2Fagent&number=2274';
  /** A hub that answers `answer` in short and page by page, each page changed by `change`, and what it was asked. */
  const hubOf = (answer: Record<string, unknown>, change: Record<string, unknown> = {}) => {
    const asked: string[] = [];
    const request = (method: string, target: string) => {
      asked.push(`${method} ${target}`);
      const query = new URLSearchParams(target.split('?')[1]);
      const page = query.has('part') ? paged(answer, query) : limited(answer, Number(query.get('limit')));
      return Promise.resolve({ ...page, ...change });
    };
    return { asked, context: { client: { request } } as never };
  };

  it('reads the first entries of what the release brings, with the number of all of them', async () => {
    const { asked, context } = hubOf(releaseOverview());
    const first = await loadOverview(context, 'w g', 2274, 1);
    expect(asked).toEqual([`${PATH}&limit=1&conditions=1`]);
    expect(first.brings!.pulls).toHaveLength(1);
    expect(first.brings!.migrations).toEqual([{ series: 'hub', name: '20261219080000_release' }]);
    expect(first.totals).toEqual({ checks: 1, notPassed: 0, open: 0, required: 0, migrations: 1, switches: 1 });
    expect(checkUrl(first.checks[0]!.run!)).toBe('https://github.com/DFXswiss/agent/runs/11');
  });

  it.each([
    ['no totals', { checks_total: undefined }],
    ['fewer checks than listed', { checks_total: 1 }],
    ['fewer open checks than named', { open_total: 1 }],
    ['no number of the checks that did not pass', { checks_not_passed: null }],
    ['more checks that did not pass than checks', { checks_not_passed: 3 }],
    ['no number of required checks', { exception: { reason: null, checks: [] } }],
    ['no number of migrations', { migrations_total: undefined }],
    ['fewer migrations than listed', { migrations_total: 0 }],
    ['fewer switches than listed', { switches_total: 0 }],
  ])('refuses a short answer with %s', async (_name, change) => {
    const { context } = hubOf(releaseOverview({ checks: answered(FAILED), open: RED }), change);
    await expect(loadOverview(context, 'w', 2274, 10)).rejects.toThrow('unavailable');
  });

  it('counts nothing of what the hub has not read, and refuses a number of it', async () => {
    const { totals } = await loadOverview(hubOf(releaseOverview(NONE)).context, 'w', 2274, 10);
    expect(totals).toEqual({ checks: 1, notPassed: 0, open: 0, required: 0, migrations: 0, switches: 0 });
    for (const change of [{ switches_total: 0 }, { migrations_total: 0 }]) {
      const wrong = hubOf(releaseOverview(NONE), change);
      await expect(loadOverview(wrong.context, 'w', 2274, 10)).rejects.toThrow('unavailable');
    }
  });

  it('reads one list after the other, page by page, and passes over an empty one', async () => {
    const migrations = [
      { series: 'hub', names: ['a', 'b'] },
      { series: 'runner', names: ['c'] },
    ];
    const { asked, context } = hubOf(releaseOverview({ checks: [], migrations }));
    const found: string[] = [];
    let at: string | null = null;
    do {
      const page = await loadEntries(context, 'w g', 2274, { parts: PARTS, at, limit: 2 });
      found.push(`${page.part} ${page.entries.length} of ${page.total}`);
      at = page.next;
    } while (at !== null);
    expect(found).toEqual(['pulls 2 of 2', 'migrations 2 of 3', 'migrations 1 of 3', 'switches 1 of 1']);
    const ask = (part: string, before = '') => `${PATH}&part=${part}&limit=2${before}`;
    expect(asked).toEqual([
      ask('checks'),
      ask('pulls'),
      ask('migrations'),
      ask('migrations', '&before=2'),
      ask('switches'),
    ]);
  });

  it('ends with the checks while the hub has not read what the commit brings', async () => {
    const { context } = hubOf(releaseOverview(NONE));
    const page = await loadEntries(context, 'w', 2274, { parts: PARTS, at: null, limit: 50 });
    expect(page).toMatchObject({ part: 'checks', total: 1, known: false, next: null });
    const pulls = await loadEntries(context, 'w', 2274, { parts: ['pulls'], at: null, limit: 50 });
    expect(pulls).toMatchObject({ entries: [], total: 0, known: false, next: null });
  });

  it.each([
    ['another list', { part: 'switches' }],
    ['a time out of form', { read_at: 'today' }],
    ['a time of another type', { read_at: 7 }],
    ['an empty place of the next page', { next_before: '' }],
    ['a place of another type', { next_before: 7 }],
    ['fewer than it lists', { total: 1 }],
    ['entries of what is not read', { read_at: null }],
    ['a total of what is not read', { read_at: null, pulls: null }],
    ['a further page of what is not read', { read_at: null, pulls: null, total: null, next_before: 'x' }],
    ['another pull request', { pull: 1 }],
  ])('refuses a page with %s', async (_name, change) => {
    const { context } = hubOf(releaseOverview(), change);
    const page = loadPart(context, 'w', 2274, { part: 'pulls', before: null, limit: 50 });
    await expect(page).rejects.toThrow('unavailable');
  });

  it('reads the checks a person confirms from the first page of the checks', async () => {
    const checks = answered([...of('passed', 'a'), ...FAILED]);
    const answer = releaseOverview({ checks, open: RED, exception: { reason: null, checks: [] } });
    const { asked, context } = hubOf(answer);
    const found = await loadChecks(context, 'w g', 2274);
    expect(asked).toEqual([`${PATH}&part=checks&limit=50`]);
    expect(found).toMatchObject({ head: HEAD, open: RED, exception: { reason: null, checks: [] }, lock: null });
    expect(openChecks(found)).toEqual(FAILED);
    const other = hubOf(answer, { part: 'pulls' });
    await expect(loadChecks(other.context, 'w', 2274)).rejects.toThrow('unavailable');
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
    ['an own act out of form', { own: { act: 'close', refusal: null, conditions: [] } }],
    ['an own act without the right', { own: { act: 'merge', refusal: null, conditions: [], node_id: null } }],
    [
      'an own act without its node ID',
      {
        own: {
          act: 'merge',
          refusal: null,
          conditions: [],
          right: { account_id: 42, role: 'admin', read_at: null, reason: null },
        },
      },
    ],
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
      // a further open check and a new head take the confirmation away, one that passed since does not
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
  ] as const)('keeps the confirmation of a check seen %s that is %s now: %s', (seen, now, kept) => {
    const overview = red({ checks: answered(of(now, ...RED)) });
    expect(covers({ head: HEAD, checks: of(seen, ...RED) }, overview)).toBe(kept);
  });

  it('names why this person can give no exception, also with the open checks confirmed', () => {
    const exception: Exception = { head: HEAD, checks: FAILED };
    for (const reason of ['exception_not_admin', 'github_rules_unread', 'github_requires_checks']) {
      const overview = red({ exception: { reason, checks: [] } });
      expect(lock({ overview })).toBe(reason);
      expect(lock({ overview, exception })).toBe(reason);
      expect(covers(exception, overview)).toBe(false);
    }
  });

  it('counts the open checks a short answer does not name: one more than confirmed holds the release', async () => {
    const names = Array.from({ length: 12 }, (_item, index) => `platform / part ${index}`);
    const checks = of('failed', ...names);
    const shown = async (open: string[]) => {
      const answer = releaseOverview({
        checks: answered(of('failed', ...open)),
        checks_state: 'red',
        open,
        lock: 'checks_red',
        exception: { reason: null, checks: [] },
      });
      return loadOverview({ client: { request: () => Promise.resolve(limited(answer, 10)) } } as never, 'w', 2274, 10);
    };
    const overview = await shown(names);
    expect([overview.open.length, overview.totals.open]).toEqual([10, 12]);
    expect(covers({ head: HEAD, checks }, overview)).toBe(true);
    expect(covers({ head: HEAD, checks: checks.slice(0, 11) }, overview)).toBe(false);
    expect(covers({ head: HEAD, checks }, await shown([...names, 'platform / part 99']))).toBe(false);
  });

  it('lifts nothing but the checks', () => {
    const exception: Exception = { head: HEAD, checks: FAILED };
    expect(covers({ head: HEAD, checks: [] }, read())).toBe(false);
    expect(covers({ head: HEAD, checks: [] }, red({ open: [] }))).toBe(false);
    for (const code of ['checks_unread', 'checks_unclear', 'frozen', 'github_behind', 'github_blocked'])
      expect(lock({ overview: red({ lock: code }), exception })).toBe(code);
  });
});

describe("the person's own act", () => {
  const right = { account_id: 42, role: 'admin', read_at: '2026-12-28T10:00:00.000Z', reason: null };
  const own = (change: Record<string, unknown> = {}) => ({
    act: 'merge',
    refusal: null,
    conditions: ['checks_red'],
    right,
    node_id: 'PR_kwDOexample2274' as string | null,
    ...change,
  });
  const offer = (value: unknown, change: Partial<Parameters<typeof ownOffer>[0]> = {}) =>
    ownOffer({
      open: true,
      expired: false,
      head: HEAD,
      base: BASE,
      overview: read({ own: value }),
      lock: 'checks_red',
      granted: true,
      connected: true,
      ...change,
    });

  it('is read with the right, and an older hub names none', () => {
    expect(read({ own: own() }).own).toEqual(own());
    expect(read().own).toBeNull();
    expect(offer(undefined)).toBeNull();
    expect(offer(own(), { overview: null })).toBeNull();
  });

  const PATH = '/v1/workgroups/w/release-overview?repo=DFXswiss%2Fagent&number=2274';
  const many = Array.from({ length: 12 }, (_, at) => `failed: platform / job-${at}`);
  /** A hub whose release has an own act with `conditions`; its page of the checks is changed by `change`. */
  const hub = (conditions: string[], change: Record<string, unknown> = {}) => {
    const answer = releaseOverview({ own: own({ conditions }) });
    const asked: string[] = [];
    const request = (_method: string, target: string) => {
      asked.push(target);
      const query = new URLSearchParams(target.split('?')[1]);
      return Promise.resolve(
        query.has('part')
          ? { ...paged(answer, query), ...change }
          : limited(answer, Number(query.get('limit')), query.get('conditions')),
      );
    };
    return { asked, context: { client: { request } } as never };
  };

  it('is read with the first of its conditions and the number of all, which is never below them', async () => {
    const { asked, context } = hub(many);
    const found = (await loadOverview(context, 'w', 2274, 10)).own!;
    expect([found.conditions, conditionsTotal(found), isWhole(found)]).toEqual([many.slice(0, 10), 12, false]);
    expect(asked).toEqual([`${PATH}&limit=10&conditions=10`]);
    // without a number the list is whole
    const all = read({ own: own() }).own!;
    expect([conditionsTotal(all), isWhole(all)]).toEqual([1, true]);
    for (const total of [0, null, '1'])
      expect(() => read({ own: own({ conditions_total: total }) })).toThrow('unavailable');
  });

  it('is signed with every condition: a longer list is read whole, of the same head alone', async () => {
    const long = hub(many);
    expect((await loadSigned(long.context, 'w', 2274, 10)).own!.conditions).toEqual(many);
    expect(long.asked).toEqual([`${PATH}&limit=10&conditions=10`, `${PATH}&part=checks&limit=1`]);
    // what the first answer lists whole is not read twice, nor is anything read where no act is offered
    const short = hub(many.slice(0, 10));
    expect((await loadSigned(short.context, 'w', 2274, 10)).own!.conditions).toHaveLength(10);
    expect(short.asked).toHaveLength(1);
    const none = { client: { request: () => Promise.resolve(limited(releaseOverview(), 10)) } } as never;
    expect((await loadSigned(none, 'w', 2274, 10)).own).toBeNull();
    for (const change of [{ head: '9'.repeat(40) }, { part: 'pulls' }]) {
      const moved = hub(many, change);
      await expect(loadSigned(moved.context, 'w', 2274, 10)).rejects.toThrow('unavailable');
    }
  });

  it('is offered where no exception lifts the lock, or without a merge grant of the platform', () => {
    expect(offer(own())).toEqual(own());
    // open checks this person may except: the approval itself releases, and no GitHub account is asked for
    const overview = read({ own: own(), exception: { reason: null, checks: [] } });
    expect(offer(own(), { overview })).toBeNull();
    expect(offer(own(), { overview, granted: false })).toEqual(own());
    expect(offer(own(), { overview, lock: 'github_blocked' })).toEqual(own());
    expect(offer(own(), { lock: null })).toBeNull();
    expect(offer(own(), { lock: null, granted: false })).toEqual(own());
    expect(offer(own({ refusal: 'right_missing' }))).toBeNull();
  });

  it('merges only with an account the person connected themselves', () => {
    expect(offer(own(), { connected: false })).toBeNull();
    expect(offer(own(), { connected: false, granted: false })).toBeNull();
    const rollout = own({ act: 'rollout', conditions: ['merged_on_github'] });
    expect(offer(rollout, { connected: false, open: false })).toEqual(rollout);
  });

  it('is not offered for a text that expired or names another head or base', () => {
    expect(offer(own(), { expired: true })).toBeNull();
    expect(offer(own(), { head: '9'.repeat(40) })).toBeNull();
    expect(offer(own(), { base: '9'.repeat(40) })).toBeNull();
    // the hub has not read the base: the text's own counts
    expect(offer(own(), { overview: read({ own: own(), base: null }) })).toEqual(own());
  });

  it('rolls out only what is no longer open, whatever main stands at', () => {
    const rollout = own({ act: 'rollout', conditions: ['merged_on_github'] });
    expect(offer(rollout)).toBeNull();
    expect(offer(rollout, { open: false, base: '9'.repeat(40) })).toEqual(rollout);
    expect(offer(own(), { open: false })).toBeNull();
  });
});

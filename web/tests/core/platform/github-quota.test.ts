// U-WEB-platform (GitHub quota, the owner's order of 2026-12-27): the targets of `GET /v1/platform/github-quota` and of
// its identities, the hub's answer line by line with its zeros and gaps, the free share of all identities and whether it
// is the current one as the hub names them, lines and rows in the order the hub gives them and in no other (E-101), one
// series per identity, and a malformed answer as `unavailable`.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  loadGitHubQuota,
  loadQuotaIdentities,
  parseGitHubQuota as parsePage,
  parseQuotaIdentities as parseRows,
  quotaChart,
} from '../../../src/core/platform/github-quota';
import type { RequestsContext } from '../../../src/core/requests/client';

const LINE = {
  identity: 'installation:31',
  kind: 'installation',
  app: 'dfx-agent',
  account: 'example-org',
  now: { limit: 6750, remaining: 0, percent: 0, reset_at: '2026-12-27T11:00:00.000Z' },
  held: 12,
  values: [null, 0],
};
const OTHER = { ...LINE, identity: 'account:7', kind: 'account', app: null, now: null, held: 0, values: [100, 0.1] };
const TO = '2026-12-27T11:00:00.000Z';
/** A share that neither the sums beside it nor the rows give: a browser that worked one out would show another (E-101). */
const FREE = { limit: 18_500, remaining: 6450, percent: 36.4, usable: 1, live: 3, reset_at: TO };
const KEPT = {
  state: 'current',
  as_of: '2026-12-27T10:59:50.000Z',
  valid_until: '2026-12-27T11:00:20.000Z',
  then: 'behind',
  read_at: '2026-12-27T10:59:55.000Z',
};
/** The browser's clock when it asks: two hours behind the hub's. */
const ASKED = Date.parse('2026-12-27T08:59:55.000Z');
/** The hub's word holds 25 seconds from its answer on. */
const UNTIL = ASKED + 25_000;
const parseGitHubQuota = (body: unknown) => parsePage(body, ASKED);
const parseQuotaIdentities = (body: unknown) => parseRows(body, ASKED);
const row = (identity: string, percent: number | null = null) => ({
  identity,
  kind: identity.split(':')[0],
  app: null,
  account: null,
  now: percent === null ? null : { limit: 1000, remaining: percent * 10, percent, reset_at: TO },
});
const ANSWER = {
  to: TO,
  times: [60, 120],
  lines: [LINE, OTHER],
  free: FREE,
  kept: KEPT,
  overview: { identities: [row('installation:31', 0), row('account:7')], more: false },
  held: 12,
  scarcest: 'installation:31',
  next_after: null,
};
const NOT_CURRENT = { ...ANSWER, free: null, scarcest: null };
const BEHIND = { ...KEPT, state: 'behind', valid_until: null, then: null };

beforeEach(() => vi.useFakeTimers({ now: ASKED, toFake: ['Date'] }));
afterEach(() => vi.useRealTimers());

describe('the GitHub quota over time', () => {
  it('keeps the figures of the hub: a zero stays a zero and a gap a gap', () => {
    const found = parseGitHubQuota(ANSWER);
    expect(found.lines.map((line) => line.values)).toEqual([
      [null, 0],
      [100, 0.1],
    ]);
    expect(found.overview.identities.map((item) => item.now)).toEqual([{ percent: 0, resetAt: Date.parse(TO) }, null]);
    expect([found.held, found.overview.more, found.after]).toEqual([12, false, null]);
    expect(quotaChart(found)).toEqual({
      x: [60, 120],
      series: [
        { metric: 'installation:31', values: [null, 0] },
        { metric: 'account:7', values: [100, 0.1] },
      ],
    });
  });

  it("keeps the hub's free share of all identities, and none while the hub names none", () => {
    const free = { percent: 36.4, usable: 1, live: 3, resetAt: Date.parse(TO) };
    expect(parseGitHubQuota(ANSWER).free).toEqual(free);
    expect(parseGitHubQuota({ ...NOT_CURRENT, kept: { ...KEPT, state: 'none' } }).free).toBeNull();
    // all live identities are usable: as many as there are, not more
    expect(parseGitHubQuota({ ...ANSWER, free: { ...FREE, usable: 3 } }).free?.usable).toBe(3);
  });

  it('tells a kept figure that is not the current one from the word that no identity has a live window', () => {
    const asOf = Date.parse(KEPT.as_of);
    for (const state of ['none', 'renewing'])
      expect(parseGitHubQuota({ ...NOT_CURRENT, kept: { ...KEPT, state } }).kept).toEqual({
        state,
        asOf,
        until: UNTIL,
        then: 'behind',
      });
    // what follows is the hub's word as well
    expect(parseGitHubQuota({ ...ANSWER, kept: { ...KEPT, then: 'renewing' } }).kept.then).toBe('renewing');
    // only a pass of the hub's job ends this one
    const behind = { state: 'behind', asOf, until: null, then: null };
    expect(parseGitHubQuota({ ...NOT_CURRENT, kept: BEHIND }).kept).toEqual(behind);
    // a job that never ran has no time
    const never = parseGitHubQuota({ ...NOT_CURRENT, kept: { ...BEHIND, as_of: null } });
    expect([never.kept, never.free]).toEqual([{ ...behind, asOf: null }, null]);
  });

  it("counts how long the hub's word holds from its own clock and from before the request went out", async () => {
    const client = {
      request: () => {
        vi.setSystemTime(ASKED + 4000); // a slow answer makes it hold no longer
        return Promise.resolve(ANSWER);
      },
    };
    const found = await loadGitHubQuota({ client } as unknown as RequestsContext, '1h');
    expect(found.kept.until).toBe(UNTIL);
  });

  it('asks the hub for the period', async () => {
    const asked: string[] = [];
    const client = {
      request: (method: string, target: string) => {
        asked.push(`${method} ${target}`);
        return Promise.resolve(ANSWER);
      },
    };
    await loadGitHubQuota({ client } as unknown as RequestsContext, '90d');
    expect(asked).toEqual(['GET /v1/platform/github-quota?range=90d']);
  });

  /** A hub that answers page by page, by the `after` of the request. */
  const paged = (pages: Record<string, unknown>) => {
    const asked: string[] = [];
    const client = {
      request: (_method: string, target: string) => {
        const { searchParams } = new URL(target, 'https://hub.test');
        const after = searchParams.get('after') ?? '';
        asked.push(`${after} ${searchParams.get('to') ?? ''}`);
        return Promise.resolve(pages[after]);
      },
    };
    return { asked, load: () => loadGitHubQuota({ client } as unknown as RequestsContext, '1h') };
  };

  it("shows the lines of every page in the hub's order and the window of the first, with its figures of all", async () => {
    // an order no sort by a name, a kind or a share would give: the browser keeps what it gets (E-101)
    const last = { ...LINE, identity: 'installation:32', values: [20, 10] };
    const moved = { ...NOT_CURRENT, kept: { ...KEPT, state: 'renewing' } };
    const { asked, load } = paged({
      '': { ...ANSWER, lines: [OTHER], next_after: 'account:7' },
      // a pass of the hub's job between two pages: the figures stay those of the first one
      'account:7': { ...moved, to: 'x', lines: [last], next_after: 'installation:32' },
      'installation:32': { ...ANSWER, lines: [LINE] },
    });
    const found = await load();
    expect(asked).toEqual([' ', `account:7 ${TO}`, `installation:32 ${TO}`]);
    expect(found.lines.map((line) => [line.identity, line.values])).toEqual([
      ['account:7', [100, 0.1]],
      ['installation:32', [20, 10]],
      ['installation:31', [null, 0]],
    ]);
    expect([found.held, found.kept.state, found.free?.percent]).toEqual([12, 'current', 36.4]);
  });

  it("keeps the rows in the hub's order, also where another one would look right", () => {
    const identities = [row('account:9', 80), row('account:1'), row('installation:3', 0), row('account:2', 80)];
    const found = parseGitHubQuota({ ...ANSWER, overview: { identities, more: true } });
    expect(found.overview.identities.map((item) => item.identity)).toEqual(identities.map((item) => item.identity));
    expect(found.overview.more).toBe(true);
  });

  it('refuses a page that leads back to itself and one of another window', async () => {
    const page = { ...ANSWER, next_after: 'account:7' };
    await expect(paged({ '': page, 'account:7': page }).load()).rejects.toThrow(HubError);
    const moved = { ...ANSWER, times: [120, 180] };
    await expect(paged({ '': page, 'account:7': moved }).load()).rejects.toThrow(HubError);
  });

  it('refuses a page with another number of steps that begins at the same time', async () => {
    const longer = { ...ANSWER, times: [60, 120, 180], lines: [{ ...LINE, values: [null, 0, 0] }] };
    const { asked, load } = paged({ '': { ...ANSWER, next_after: 'account:7' }, 'account:7': longer });
    await expect(load()).rejects.toThrow(HubError);
    expect(asked).toHaveLength(2);
  });

  it.each([
    ['no object', null],
    ['no end of the window', { ...ANSWER, to: undefined }],
    ['no times', { ...ANSWER, times: 'x' }],
    ['a time that is no count', { ...ANSWER, times: [60, -1] }],
    ['no lines', { ...ANSWER, lines: null }],
    ['no count of held requests', { ...ANSWER, held: 1.5 }],
    ['a next page that is no text', { ...ANSWER, next_after: undefined }],
    ['no word on the free share', { ...ANSWER, free: undefined }],
    ['a free share above 100', { ...ANSWER, free: { ...FREE, percent: 101 } }],
    ['a free share without its reset', { ...ANSWER, free: { ...FREE, reset_at: null } }],
    ['no count of usable identities', { ...ANSWER, free: { ...FREE, usable: undefined } }],
    ['no count of live identities', { ...ANSWER, free: { ...FREE, live: -1 } }],
    ['a free share of no live identity', { ...ANSWER, free: { ...FREE, usable: 0, live: 0 } }],
    ['more usable identities than live ones', { ...ANSWER, free: { ...FREE, usable: 4 } }],
    ['a line that is no object', { ...ANSWER, lines: [1] }],
    ['a line without an identity', { ...ANSWER, lines: [{ ...LINE, identity: 1 }] }],
    ['an unknown kind', { ...ANSWER, lines: [{ ...LINE, kind: 'robot' }] }],
    ['an App that is no text', { ...ANSWER, lines: [{ ...LINE, app: 1 }] }],
    ['an account that is no text', { ...ANSWER, lines: [{ ...LINE, account: 1 }] }],
    ['no values', { ...ANSWER, lines: [{ ...LINE, values: 'x' }] }],
    ['a value too few', { ...ANSWER, lines: [{ ...LINE, values: [0] }] }],
    ['a value above 100', { ...ANSWER, lines: [{ ...LINE, values: [0, 101] }] }],
    ['no word on whether the figures are the current ones', { ...ANSWER, kept: undefined }],
    ['an unknown word on it', { ...ANSWER, kept: { ...KEPT, state: 'stale' } }],
    ['current figures without their time', { ...ANSWER, kept: { ...KEPT, as_of: null } }],
    ['a time that is none', { ...ANSWER, kept: { ...KEPT, as_of: 'x' } }],
    ['current figures without their end', { ...ANSWER, kept: { ...KEPT, valid_until: null } }],
    ['no word on what follows that end', { ...ANSWER, kept: { ...KEPT, then: null } }],
    ['an unknown word on what follows', { ...ANSWER, kept: { ...KEPT, then: 'stale' } }],
    ['what follows a state without an end', { ...NOT_CURRENT, kept: { ...BEHIND, then: 'renewing' } }],
    ["no clock of the hub's", { ...ANSWER, kept: { ...KEPT, read_at: undefined } }],
    ['an end of what only a pass ends', { ...NOT_CURRENT, kept: { ...BEHIND, valid_until: TO } }],
    ['no free share beside "current"', { ...ANSWER, free: null }],
    ['a free share the hub no longer keeps', { ...ANSWER, kept: BEHIND }],
    ['no rows', { ...ANSWER, overview: undefined }],
    ['rows that are no list', { ...ANSWER, overview: { identities: 1, more: false } }],
    ['no word on further rows', { ...ANSWER, overview: { identities: [] } }],
  ])('refuses %s', (_name, body) => {
    expect(() => parseGitHubQuota(body)).toThrow(HubError);
  });

  it.each([
    ['a row that is no object', 1],
    ['a current figure that is no object', { ...row('account:7'), now: 1 }],
    ['no word on the current figure', { ...row('account:7'), now: undefined }],
    ['a current share below 0', { ...row('account:7'), now: { ...LINE.now, percent: -1 } }],
    ['a reset that is no text', { ...row('account:7'), now: { ...LINE.now, reset_at: 1 } }],
    ['a reset that is no time', { ...row('account:7'), now: { ...LINE.now, reset_at: 'x' } }],
  ])('refuses %s, in the overview and in the full list', (_name, item) => {
    const identities = [item];
    expect(() => parseGitHubQuota({ ...ANSWER, overview: { identities, more: false } })).toThrow(HubError);
    expect(() => parseQuotaIdentities({ kept: KEPT, identities, next_after: null })).toThrow(HubError);
  });
});

describe('every GitHub identity of a period', () => {
  /** A hub that answers the n-th request with the n-th page, the last one again after that. */
  const hub = (...pages: unknown[]) => {
    const asked: string[] = [];
    const client = {
      request: (method: string, target: string) => {
        asked.push(`${method} ${target}`);
        const next = pages[Math.min(asked.length, pages.length) - 1];
        return next instanceof Error ? Promise.reject(next) : Promise.resolve(next);
      },
    };
    const load = (sort: 'scarcest' | 'name') =>
      loadQuotaIdentities({ client } as unknown as RequestsContext, '7d', sort);
    return { asked, load };
  };
  const page = (identities: readonly unknown[], after: string | null, asOf = KEPT.as_of) => ({
    kept: { ...KEPT, as_of: asOf },
    identities,
    next_after: after,
  });
  const LATER = '2026-12-27T11:00:00.000Z';
  const TARGET = 'GET /v1/platform/github-quota/identities?range=7d';

  it("reads page after page in the hub's order, which it asks for and keeps", async () => {
    const { asked, load } = hub(
      page([row('key:0', 90), row('account:7')], 'account:7'),
      page([row('app:3', 0), row('account:2', 90)], null),
    );
    const found = await load('name');
    expect(found.identities.map((item) => item.identity)).toEqual(['key:0', 'account:7', 'app:3', 'account:2']);
    expect(found.kept).toEqual({ state: 'current', asOf: Date.parse(KEPT.as_of), until: UNTIL, then: 'behind' });
    expect(asked).toEqual([`${TARGET}&sort=name`, `${TARGET}&sort=name&after=account%3A7`]);
  });

  it('reads on when a pass of the hub comes between two pages: they are of one order', async () => {
    const { asked, load } = hub(
      page([row('account:1', 1)], '5.100'),
      page([row('account:2', 0)], '5.200', LATER),
      page([row('account:3', 9)], null, LATER),
    );
    const found = await load('scarcest');
    expect(found.identities.map((item) => item.identity)).toEqual(['account:1', 'account:2', 'account:3']);
    expect(found.kept.asOf).toBe(Date.parse(KEPT.as_of)); // the first page's word
    expect(asked).toHaveLength(3);
  });

  it('starts again once when the hub no longer keeps the order, and only then', async () => {
    const gone = new HubError('conflict', 409);
    const { asked, load } = hub(
      page([row('account:1', 1)], '5.100'),
      gone,
      page([row('account:2', 2)], '6.100', LATER),
      page([row('account:1', 9)], null, LATER),
    );
    expect((await load('scarcest')).identities.map((item) => item.identity)).toEqual(['account:2', 'account:1']);
    expect(asked.map((target) => new URL(target.slice(4), 'https://hub.test').searchParams.get('after'))).toEqual([
      null,
      '5.100',
      null,
      '6.100',
    ]);
    const never = hub(page([row('account:1', 1)], '5.100'), gone, page([row('account:1', 1)], '6.100'), gone);
    await expect(never.load('scarcest')).rejects.toBe(gone);
    expect(never.asked).toHaveLength(4);
    const down = hub(new HubError('unavailable', 503));
    await expect(down.load('scarcest')).rejects.toThrow(HubError);
    expect(down.asked).toHaveLength(1);
  });

  it('refuses a list that names one identity twice or that leads back to itself', async () => {
    const twice = hub(page([row('account:1', 1), row('account:1', 1)], null));
    await expect(twice.load('scarcest')).rejects.toThrow(HubError);
    expect(twice.asked).toHaveLength(1);
    const endless = hub(page([row('account:1', 1)], '5.100'));
    await expect(endless.load('scarcest')).rejects.toThrow(HubError);
    expect(endless.asked).toHaveLength(2);
  });

  it.each([
    ['no object', null],
    ['no list', { kept: KEPT, identities: null, next_after: null }],
    ['a next page that is no text', { kept: KEPT, identities: [], next_after: 1 }],
    ['no word on the kept order', { identities: [], next_after: null }],
  ])('refuses %s', (_name, body) => {
    expect(() => parseQuotaIdentities(body)).toThrow(HubError);
  });
});

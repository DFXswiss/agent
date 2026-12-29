// U-WEB-subscriptions (KOR-75, ADR-103): "Who used how much" – the answer of `GET /v1/me/subscriptions/usage` checked
// subscription by subscription and person by person (a malformed one left out, nothing twice), the request target of
// each period, the span of chosen days and the short token numbers.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  dayOf,
  dayStart,
  formatTokens,
  loadUsage,
  MAX_DAYS,
  parseUsage,
  rangeOf,
  usageTarget,
} from '../../../src/core/subscriptions/usage';
import type { RequestsContext } from '../../../src/core/requests/client';

const SUB = '0190f000-0000-7000-8000-000000000501';
const OTHER = '0190f000-0000-7000-8000-000000000502';
const ME = '0190f000-0000-7000-8000-0000000000a1';
const ADA = '0190f000-0000-7000-8000-0000000000a2';

const person = (user: string, overrides: Record<string, unknown> = {}) => ({
  user_id: user,
  requests: 2,
  input_tokens: 100,
  output_tokens: 20,
  cache_read_tokens: 1000,
  cache_write_tokens: 30,
  tokens: 1150,
  sessions: 1,
  token_share: 0.5,
  estimated_percent: 20,
  ...overrides,
});

const { user_id: _user, token_share: _share, estimated_percent: _estimated, ...TOTAL } = person(ME);

const entry = (overrides: Record<string, unknown> = {}) => ({
  subscription_id: SUB,
  owner_id: ME,
  primary: false,
  own: true,
  since: '2026-11-26T10:00:00.000Z',
  until: '2026-11-26T13:00:00.000Z',
  measured: { used_percent: 40, resets_at: '2026-11-26T15:00:00.000Z', fetched_at: '2026-11-26T12:55:00.000Z' },
  total: TOTAL,
  people: [person(ME), person(ADA, { estimated_percent: null })],
  ...overrides,
});

const PEOPLE_TOTAL = {
  people: 0,
  requests: 0,
  input_tokens: 0,
  output_tokens: 0,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  tokens: 0,
  sessions: 0,
  quota_percent: null,
};

/** An answer with its subscriptions and the people across them (none unless given). */
const body = (period: string, subscriptions: unknown, people: unknown = [], total: unknown = PEOPLE_TOTAL) => ({
  period,
  subscriptions,
  people,
  people_total: total,
});

/** One person across subscriptions as the hub sends it. */
const overall = (user: string, overrides: Record<string, unknown> = {}) => ({
  ...person(user),
  quota_percent: 60,
  quota_share: 0.6,
  token_share: 0.7,
  subscriptions: [
    { subscription_id: SUB, provider: 'openai', tokens: 1000, token_share: 0.75, estimated_percent: 30 },
    { subscription_id: OTHER, tokens: 150, token_share: 0.5, estimated_percent: null },
  ],
  ...overrides,
});

describe('parseUsage: the people across subscriptions', () => {
  it('reads every person with the consumption, the shares and the subscriptions, in the hub order', () => {
    const total = { ...PEOPLE_TOTAL, people: 2, tokens: 2300, sessions: 2, quota_percent: 80 };
    const found = parseUsage(
      body('five_hour', [entry()], [overall(ME), overall(ADA, { quota_percent: 20, quota_share: 0.2 })], total),
    );
    expect(found.people.map((p) => [p.userId, p.quotaPercent, p.quotaShare, p.tokenShare, p.tokens])).toEqual([
      [ME, 60, 0.6, 0.7, 1150],
      [ADA, 20, 0.2, 0.7, 1150],
    ]);
    expect(found.people[0]!.subscriptions).toEqual([
      { subscriptionId: SUB, provider: 'openai', address: null, tokens: 1000, tokenShare: 0.75, estimatedPercent: 30 },
      // an older hub names no provider: none, never guessed
      { subscriptionId: OTHER, provider: null, address: null, tokens: 150, tokenShare: 0.5, estimatedPercent: null },
    ]);
    expect(found.people[0]!.subscriptionsTotal).toBe(2);
    expect(found.peopleTotal).toMatchObject({ people: 2, tokens: 2300, sessions: 2, quotaPercent: 80 });
  });

  it('reads the numbers of an answer to `people`, and counts the rows of a whole one', () => {
    const cut = parseUsage({
      ...body('week', [], [overall(ME, { subscriptions_total: 12 })]),
      subscriptions_total: 14,
      subscriptions_unused: 2,
    });
    expect([cut.subscriptionsTotal, cut.subscriptionsUnused]).toEqual([14, 2]);
    expect(cut.people[0]!.subscriptions).toHaveLength(2);
    expect(cut.people[0]!.subscriptionsTotal).toBe(12);
    const whole = parseUsage(body('week', [entry(), entry({ subscription_id: OTHER, people: [] })]));
    expect([whole.subscriptionsTotal, whole.subscriptionsUnused]).toEqual([2, 1]);
  });

  it("reads the sealed address a person's subscription of another owner carries, a malformed one as none", () => {
    const use = { subscription_id: OTHER, tokens: 1, token_share: 1, estimated_percent: null };
    const sealed = { org_id: ADA, epoch: 3, sealed: 'c2VhbGVk' };
    const found = parseUsage({
      ...body(
        'week',
        [],
        [
          overall(ME, {
            subscriptions: [
              { ...use, address: { sealed } },
              { ...use, address: 'a@example.com' },
            ],
          }),
        ],
      ),
      subscriptions_total: 1,
    });
    expect(found.people[0]!.subscriptions.map((item) => item.address)).toEqual([
      { orgId: ADA, epoch: 3, sealed: 'c2VhbGVk' },
      null,
    ]);
  });

  it('reads a person without a measured window, above one full subscription and a total without consumption', () => {
    const found = parseUsage(
      body(
        'range',
        [],
        [overall(ME, { quota_percent: null, quota_share: null }), overall(ADA, { quota_percent: 250 })],
      ),
    );
    expect(found.people.map((p) => [p.quotaPercent, p.quotaShare])).toEqual([
      [null, null],
      [250, 0.6],
    ]);
    expect(found.peopleTotal.quotaPercent).toBeNull();
  });

  it('leaves out a malformed person or subscription of a person, and a person twice', () => {
    const found = parseUsage(
      body(
        'week',
        [],
        [
          overall(ME, {
            subscriptions: [
              { subscription_id: SUB, tokens: 1, token_share: 1, estimated_percent: 1 },
              { subscription_id: 1, tokens: 1, token_share: 1, estimated_percent: 1 },
              { subscription_id: SUB, tokens: -1, token_share: 1, estimated_percent: 1 },
              { subscription_id: SUB, tokens: 1, token_share: 2, estimated_percent: 1 },
              { subscription_id: SUB, tokens: 1, token_share: 1, estimated_percent: 'a' },
              'x',
            ],
          }),
          overall(ME),
          overall(ADA, { quota_percent: -1 }),
          overall(ADA, { quota_percent: 'a' }),
          overall(ADA, { quota_share: 2 }),
          overall(ADA, { quota_share: 'a' }),
          overall(ADA, { token_share: 2 }),
          overall(ADA, { tokens: -1 }),
          overall(ADA, { subscriptions: null }),
          { ...overall(ADA), user_id: 1 },
          'x',
        ],
      ),
    );
    expect(found.people.map((p) => p.userId)).toEqual([ME]);
    expect(found.people[0]!.subscriptions).toHaveLength(1);
  });

  it('refuses an answer without the people or with a malformed total', () => {
    const malformed = [
      { period: 'week', subscriptions: [] },
      { period: 'week', subscriptions: [], people: {}, people_total: PEOPLE_TOTAL },
      { period: 'week', subscriptions: [], people: [] },
      body('week', [], [], null),
      body('week', [], [], { ...PEOPLE_TOTAL, people: -1 }),
      body('week', [], [], { ...PEOPLE_TOTAL, quota_percent: 'a' }),
      body('week', [], [], { ...PEOPLE_TOTAL, tokens: undefined }),
    ];
    for (const item of malformed) expect(() => parseUsage(item)).toThrow(HubError);
  });
});

describe('parseUsage', () => {
  it('reads every subscription and person', () => {
    const found = parseUsage(body('five_hour', [entry()]));
    expect(found.period).toBe('five_hour');
    const [first] = found.subscriptions;
    expect(first).toMatchObject({
      subscriptionId: SUB,
      ownerId: ME,
      primary: false,
      own: true,
      since: Date.parse('2026-11-26T10:00:00.000Z'),
      measured: { usedPercent: 40, resetsAt: Date.parse('2026-11-26T15:00:00.000Z') },
      total: { requests: 2, inputTokens: 100, outputTokens: 20, cacheReadTokens: 1000, cacheWriteTokens: 30 },
    });
    expect(first!.people.map((p) => [p.userId, p.tokenShare, p.estimatedPercent, p.tokens, p.sessions])).toEqual([
      [ME, 0.5, 20, 1150, 1],
      [ADA, 0.5, null, 1150, 1],
    ]);
  });

  it('keeps the total of an own and of a workspace subscription only (ADR-896)', () => {
    const OTHER = '0190f000-0000-7000-8000-000000000509';
    const found = parseUsage({
      period: 'week',
      people: [],
      people_total: PEOPLE_TOTAL,
      subscriptions: [
        entry({ workspace: false }),
        entry({ subscription_id: OTHER, owner_id: ADA, own: false, workspace: true }),
        // another owner's outside the workspace, and one of an older hub without `workspace`: no total
        entry({ subscription_id: `${OTHER.slice(0, -1)}8`, owner_id: ADA, own: false, workspace: false }),
        entry({ subscription_id: `${OTHER.slice(0, -1)}7`, owner_id: ADA, own: false }),
        // an own one is never one of the workspace
        entry({ subscription_id: `${OTHER.slice(0, -1)}6`, workspace: true }),
      ],
    }).subscriptions;
    expect(found.map((item) => [item.own, item.workspace, item.total !== null])).toEqual([
      [true, false, true],
      [false, true, true],
      [false, false, false],
      [false, false, false],
      [true, false, true],
    ]);
  });

  it("reads the address of another owner's subscription and none of an own one (ADR-1892 section 6e)", () => {
    const address = { sealed: { org_id: ADA, epoch: 2, sealed: 'c2VhbGVk' } };
    const other = (last: number, overrides: Record<string, unknown>) =>
      entry({ subscription_id: `${OTHER.slice(0, -1)}${last}`, owner_id: ADA, own: false, ...overrides });
    const entries = [entry({ address }), other(5, { address }), other(6, { address: { sealed: 'x' } }), other(7, {})];
    expect(parseUsage(body('week', entries)).subscriptions.map((item) => item.address)).toEqual([
      null,
      { orgId: ADA, epoch: 2, sealed: 'c2VhbGVk' },
      null,
      null,
    ]);
  });

  it('leaves out what is malformed and never shows anything twice', () => {
    const found = parseUsage({
      period: 'week',
      people: [],
      people_total: PEOPLE_TOTAL,
      subscriptions: [
        entry({
          people: [
            person(ME),
            person(ME),
            person(ADA, { token_share: 2 }),
            person(ADA, { estimated_percent: 'a' }),
            person(ADA, { tokens: -1 }),
            { user_id: 1 },
            'x',
          ],
          measured: { used_percent: 'x' },
          total: { requests: 1 },
        }),
        entry(),
        entry({ subscription_id: OTHER, own: false, total: TOTAL, measured: null, primary: true }),
        entry({ subscription_id: 3 }),
        entry({ since: 'never' }),
        entry({ own: 'yes' }),
        entry({ people: null }),
        null,
      ],
    });
    expect(found.subscriptions.map((s) => s.subscriptionId)).toEqual([SUB, OTHER]);
    const [first, second] = found.subscriptions;
    expect(first!.people.map((p) => p.userId)).toEqual([ME]);
    expect(first!.measured).toBeNull();
    expect(first!.total).toBeNull();
    // another owner's subscription never carries a total
    expect([second!.own, second!.total, second!.primary]).toEqual([false, null, true]);
  });

  it('refuses a malformed answer', () => {
    for (const body of [null, {}, { period: 'month', subscriptions: [] }, { period: 'week', subscriptions: {} }]) {
      expect(() => parseUsage(body)).toThrow(HubError);
    }
  });
});

describe('periods and days', () => {
  it('builds the request target of each period', () => {
    expect(usageTarget('five_hour')).toBe('/v1/me/subscriptions/usage?period=five_hour');
    expect(usageTarget('week')).toBe('/v1/me/subscriptions/usage?period=week');
    const since = Date.parse('2026-11-01T00:00:00.000Z');
    const until = Date.parse('2026-11-08T00:00:00.000Z');
    expect(usageTarget('range', { since, until })).toBe(
      '/v1/me/subscriptions/usage?period=range&since=2026-11-01T00%3A00%3A00.000Z&until=2026-11-08T00%3A00%3A00.000Z',
    );
    expect(usageTarget('range')).toBe('/v1/me/subscriptions/usage?period=range');
    expect(usageTarget('week', undefined, 'sub')).toBe('/v1/me/subscriptions/usage?period=week&subscription=sub');
    expect(usageTarget('week', undefined, 'sub', 10)).toBe(
      '/v1/me/subscriptions/usage?period=week&subscription=sub&by_session=10',
    );
    // without a subscription the hub lists no session
    expect(usageTarget('week', undefined, undefined, 10)).toBe('/v1/me/subscriptions/usage?period=week');
    expect(usageTarget('week', undefined, undefined, undefined, 8)).toBe(
      '/v1/me/subscriptions/usage?period=week&people=8',
    );
    // of one subscription every person is listed
    expect(usageTarget('week', undefined, 'sub', undefined, 8)).toBe(
      '/v1/me/subscriptions/usage?period=week&subscription=sub',
    );
  });

  it('asks a hub that refuses the subscription once more without it, and passes every other failure on', async () => {
    const calls: string[] = [];
    let failure = new HubError('request_invalid', 400);
    const context = {
      client: {
        request: async (_method: string, target: string) => {
          calls.push(target);
          if (target.includes('subscription=')) throw failure;
          return body('week', []);
        },
      },
    } as unknown as RequestsContext;
    expect((await loadUsage(context, 'week', undefined, 'sub')).subscriptions).toEqual([]);
    expect(calls).toEqual([
      '/v1/me/subscriptions/usage?period=week&subscription=sub',
      '/v1/me/subscriptions/usage?period=week',
    ]);
    failure = new HubError('unavailable', 503);
    await expect(loadUsage(context, 'week', undefined, 'sub')).rejects.toBe(failure);
    expect(calls).toHaveLength(3);
  });

  it('names the provider of every subscription, and guesses none for an older hub', () => {
    const found = parseUsage(
      body('week', [entry({ provider: 'openai' }), entry({ subscription_id: OTHER, provider: undefined })]),
    );
    expect(found.subscriptions.map((item) => item.provider)).toEqual(['openai', null]);
  });

  it('turns chosen days into a span of local midnights', () => {
    const since = dayStart('2026-11-01')!;
    expect(new Date(since).getHours()).toBe(0);
    expect(dayOf(since)).toBe('2026-11-01');
    const span = rangeOf('2026-11-01', '2026-11-07')!;
    expect(span.since).toBe(since);
    expect(dayOf(span.until)).toBe('2026-11-08');
    expect(rangeOf('2026-11-01', '2026-11-01')).not.toBeNull(); // one day
    expect(rangeOf('2026-11-07', '2026-11-01')).toBeNull(); // backwards
    expect(rangeOf('2026-01-01', '2026-11-01')).toBeNull(); // longer than MAX_DAYS
    expect(rangeOf('x', '2026-11-01')).toBeNull();
    expect(rangeOf('2026-11-01', '')).toBeNull();
    expect(dayStart('2026-02-30')).toBeNull();
    expect(MAX_DAYS).toBe(92);
  });

  it('writes token counts short', () => {
    expect(formatTokens(950, 'en')).toBe('950');
    expect(formatTokens(12_345, 'en')).toBe('12.3K');
    expect(formatTokens(4_100_000, 'en')).toBe('4.1M');
    // German does not shorten thousands; they are grouped like the chart axis
    expect(formatTokens(2_500, 'de')).toBe('2.500');
  });

  it('loads through the client', async () => {
    const calls: string[] = [];
    const context = {
      client: {
        request: async (_method: string, target: string) => {
          calls.push(target);
          return body('week', []);
        },
      },
    } as unknown as RequestsContext;
    expect(await loadUsage(context, 'week')).toEqual({
      period: 'week',
      subscriptions: [],
      subscriptionsTotal: 0,
      subscriptionsUnused: 0,
      people: [],
      peopleTotal: {
        people: 0,
        requests: 0,
        inputTokens: 0,
        outputTokens: 0,
        cacheReadTokens: 0,
        cacheWriteTokens: 0,
        tokens: 0,
        sessions: 0,
        quotaPercent: null,
      },
    });
    expect(calls).toEqual(['/v1/me/subscriptions/usage?period=week']);
  });
});

describe('loadUsage: a chosen span is ordered (SUB-USAGE-ORDER)', () => {
  const span = { since: Date.parse('2026-11-01T00:00:00.000Z'), until: Date.parse('2026-11-08T00:00:00.000Z') };
  const asked = '/v1/me/subscriptions/usage?period=range&since=2026-11-01T00%3A00%3A00.000Z&until=2026-11-08T00%3A00%3A00.000Z'; // prettier-ignore
  const one = asked.replace('period=range', 'period=range&subscription=sub');
  const waiting = (name: string) => ({
    period: 'range',
    subscriptions: null,
    people: null,
    people_total: null,
    order: { id: name.repeat(22), state: 'waiting' },
  });

  /** A hub that answers each target in turn; an error is thrown. */
  const hub = (answers: (target: string, turn: number) => unknown) => {
    const calls: string[] = [];
    const request = async (_method: string, target: string) => {
      calls.push(target);
      const found = answers(target, calls.length - 1);
      if (found instanceof Error) throw found;
      return found;
    };
    return { calls, context: { client: { request } } as unknown as RequestsContext };
  };

  afterEach(() => {
    vi.useRealTimers();
  });

  it('asks again with the order of the newest answer until the figures are there', async () => {
    vi.useFakeTimers();
    const { calls, context } = hub((_target, turn) => [waiting('a'), waiting('b'), body('range', [entry()])][turn]);
    const read = loadUsage(context, 'range', span);
    await vi.runAllTimersAsync();
    expect((await read).subscriptions).toHaveLength(1);
    expect(calls).toEqual(['new', 'a'.repeat(22), 'b'.repeat(22)].map((order) => `${asked}&order=${order}`));
  });

  it('stops once the read was replaced', async () => {
    const { calls, context } = hub(() => waiting('a'));
    await expect(loadUsage(context, 'range', span, undefined, () => false)).rejects.toMatchObject({
      code: 'unavailable',
    });
    expect(calls).toHaveLength(1);
  });

  it('asks an older hub without the order, and one that knows neither parameter without both', async () => {
    const unknown = new HubError('request_invalid', 400);
    const before = hub((target) => (target.includes('order=') ? unknown : body('range', [])));
    await loadUsage(before.context, 'range', span, 'sub');
    expect(before.calls).toEqual([`${one}&order=new`, one]);
    const oldest = hub((target) => (/order=|subscription=/.test(target) ? unknown : body('range', [])));
    await loadUsage(oldest.context, 'range', span, 'sub');
    expect(oldest.calls).toEqual([`${one}&order=new`, one, asked]);
  });

  it('leaves out only the number of sessions first, so that an older hub still answers the sessions', async () => {
    const unknown = new HubError('request_invalid', 400);
    const listed = [entry()];
    const older = hub((target) => (target.includes('by_session=') ? unknown : body('week', listed)));
    const answer = await loadUsage(older.context, 'week', undefined, 'sub', undefined, 10);
    expect(older.calls).toEqual([
      '/v1/me/subscriptions/usage?period=week&subscription=sub&by_session=10',
      '/v1/me/subscriptions/usage?period=week&subscription=sub',
    ]);
    expect(answer.subscriptions).toHaveLength(1);
    // only a hub that does not know the subscription either is asked for all of them
    const oldest = hub((target) => (target.includes('subscription=') ? unknown : body('week', listed)));
    await loadUsage(oldest.context, 'week', undefined, 'sub', undefined, 10);
    expect(oldest.calls).toHaveLength(3);
    expect(oldest.calls.at(-1)).toBe('/v1/me/subscriptions/usage?period=week');
  });

  it('passes a refused value and every other failure on at once', async () => {
    for (const failure of [
      new HubError('request_invalid', 400, { pointers: ['/since'] }),
      // a refusal; a passing failure (a 503) is asked again by the read itself (`ordered`)
      new HubError('forbidden', 403),
    ]) {
      const { calls, context } = hub(() => failure);
      await expect(loadUsage(context, 'range', span, 'sub')).rejects.toBe(failure);
      expect(calls).toHaveLength(1);
    }
  });
});

// U-WEB-costs (ADR-1010, 03-api.md section 4.11b): the client's check of the hub's cost monitoring answers - every
// field named as the hub sends it, real and computed apart, the hub's shares, counts, orders and buckets as they are;
// a malformed answer as a whole is `unavailable`, a malformed row of a list is left out; the request targets of every
// period, scope and page; and the reads over the client, which pass a refusal of the hub (the feature off: `404
// not_found`; no member: `403`) through as it is.
import { describe, expect, it, vi } from 'vitest';
import {
  overviewTarget,
  parseOverview,
  parsePerson,
  PEOPLE_SORTS,
  personTarget,
  readOverview,
  readPerson,
  sortOf,
  TASK_SORTS,
} from '../../../src/core/costs/costs';
import type { CostQuery } from '../../../src/core/costs/period';
import { HubError } from '../../../src/core/net/signedFetch';
import { ADA, BOB, ORG, overview, person, personAnswer, personTask, shared, TASK_A, TASK_B, topTask } from './fixtures';

type Json = Record<string, unknown>;

/** A copy of `body` with the value at the dotted `path` replaced (`undefined` removes it). */
function changed(body: unknown, path: string, value: unknown): Json {
  const copy = structuredClone(body) as Json;
  const keys = path.split('.');
  let at: Json = copy;
  for (const key of keys.slice(0, -1)) at = at[key] as Json;
  if (value === undefined) delete at[keys.at(-1)!];
  else at[keys.at(-1)!] = value;
  return copy;
}

const unavailable = (body: unknown, parse: (body: unknown) => unknown = parseOverview) =>
  expect(() => parse(body)).toThrow(new HubError('unavailable', 200));

const WEEK: CostQuery = { period: '7d', from: null, to: null, bucket: null, tz: 'Europe/Zurich' };

describe('the overview', () => {
  it('names every field of the hub as it is: real and computed apart, the hub shares, counts and order', () => {
    const found = parseOverview(overview({ peopleMore: 5, tasksMore: 2 }));
    expect(found.orgId).toBe(ORG);
    expect(found.period).toBe('7d');
    expect([found.from, found.to, found.at]).toEqual([
      Date.parse('2026-12-05T00:00:00.000Z'),
      Date.parse('2026-12-12T00:00:00.000Z'),
      Date.parse('2026-12-12T00:00:00.000Z'),
    ]);
    expect(found.bucket).toBe('day');
    expect(found.timeZone).toBe('UTC');
    expect(found.recordedSince).toBe(Date.parse('2026-12-08T00:00:00.000Z'));
    expect(found.egressThrough).toBe(Date.parse('2026-12-11T18:00:00.000Z'));
    expect(found.totals).toEqual({
      realMicroUsd: 12_340_000,
      computedMicroUsd: 56_780_000,
      real: { tokens: 12_340_000, runtime: 0 },
      computed: {
        tokens: 30_000_000,
        vcpu: 10_000_000,
        memory: 8_000_000,
        disk: 4_000_000,
        mac: 3_000_000,
        egress: 1_780_000,
      },
      spreadMicroUsd: 2_000_000,
      heldMs: 7_200_000,
      tokens: 4_500_000,
      unpriced: ['egress'],
      tasks: 12,
      people: 7,
      withoutTask: { realMicroUsd: 340_000, charges: 3 },
    });
    // a quantity in the unit of its price, also a fraction of it
    expect(
      found.byType.computed.map((row) => [row.type, row.share, row.quantity, row.unit, row.unpricedQuantity]),
    ).toEqual([
      ['tokens', 0.53, 4_500_000, 'tokens', 0],
      ['vcpu', 0.18, 250.5, 'vcpu_hour', 0],
      ['egress', 0.03, 20, 'gib', 5.5],
    ]);
    // a real type carries no quantity without a price
    expect(found.byType.real[0]).toEqual({
      type: 'tokens',
      amountMicroUsd: 12_340_000,
      share: 1,
      quantity: 4_000_000,
      unit: 'tokens',
      unpricedQuantity: 0,
    });
    expect(found.models).toEqual([
      {
        modelId: 'model-large',
        tokens: 4_000_000,
        computedMicroUsd: 25_000_000,
        share: 0.83,
        realMicroUsd: 12_340_000,
      },
      { modelId: null, tokens: 500_000, computedMicroUsd: 5_000_000, share: 0.17, realMicroUsd: 0 },
    ]);
    // the hub's order, its shares and counts
    expect(found.people.map((item) => item.userId)).toEqual([ADA, BOB]);
    expect(found.people[0]).toEqual({
      userId: ADA,
      realMicroUsd: 9_000_000,
      computedMicroUsd: 40_000_000,
      realShare: 0.25,
      computedShare: 0.5,
      tasks: 3,
      computed: { tokens: 6, vcpu: 5, memory: 4, disk: 3, mac: 2, egress: 1 },
      real: { tokens: 9_000_000, runtime: 0 },
    });
    expect(found.peopleMore).toBe(5);
    expect(found.peopleTruncated).toBe(false);
    expect(found.topTasks).toEqual([
      {
        taskId: TASK_A,
        number: 41,
        wgId: found.topTasks[0]!.wgId,
        readable: true,
        responsibleId: ADA,
        realMicroUsd: 1_500_000,
        computedMicroUsd: 7_250_000,
      },
      expect.objectContaining({ taskId: TASK_B, readable: false, responsibleId: BOB }),
    ]);
    expect(found.tasksMore).toBe(2);
    expect(found.tasksTruncated).toBe(false);
    expect(found.series.buckets).toEqual([
      Date.parse('2026-12-10T00:00:00.000Z'),
      Date.parse('2026-12-11T00:00:00.000Z'),
    ]);
    expect(found.series.computed.tokens).toEqual([10_000_000, 20_000_000]);
    expect(found.series.real.tokens).toEqual([6_000_000, 6_340_000]);
    expect(found.rates!.marketPrices!.map((price) => [price.priceId, price.resource, price.unit])).toEqual([
      [1, 'vcpu', 'vcpu_hour'],
      [2, 'memory', 'gib_hour'],
    ]);
    expect(found.rates!.tokenBases).toEqual(['provider', 'list_price']);
    expect(found.rates!.priceListVersions).toEqual([3]);
  });

  it('leaves out a malformed market price', () => {
    const body = overview();
    const prices = body.rates.market_prices as unknown[];
    const found = parseOverview({ ...body, rates: { ...body.rates, market_prices: [{ price_id: 'bad' }, ...prices] } });
    expect(found.rates!.marketPrices!.map((price) => price.priceId)).toEqual([1, 2]);
  });

  it("reads no market prices from a member's answer, which leaves them out (they are an admin's)", () => {
    const body = overview();
    const { market_prices: _admins, ...rates } = body.rates;
    const found = parseOverview({ ...body, rates });
    expect(found.rates).toEqual({ marketPrices: null, tokenBases: ['provider', 'list_price'], priceListVersions: [3] });
    // an admin's answer in a span without a price in force: an empty list, not none
    expect(parseOverview({ ...body, rates: { ...rates, market_prices: [] } }).rates!.marketPrices).toEqual([]);
  });

  it('takes an empty period as zeros and empty lists', () => {
    const body = overview({ real: 0, computed: 0, people: [], topTasks: [] });
    const found = parseOverview({ ...body, models: [], by_type: { computed: [], real: [] } });
    expect([found.totals.realMicroUsd, found.totals.computedMicroUsd]).toEqual([0, 0]);
    expect([found.people, found.topTasks, found.models, found.byType.computed]).toEqual([[], [], [], []]);
  });

  it('marks the models the hub cut, in both answers; absent: not cut', () => {
    expect(parseOverview({ ...overview(), models_truncated: true }).modelsTruncated).toBe(true);
    expect(parseOverview(overview()).modelsTruncated).toBe(false);
    expect(parsePerson({ ...personAnswer(ADA, []), models_truncated: true }).modelsTruncated).toBe(true);
    expect(parsePerson(personAnswer(ADA, [])).modelsTruncated).toBe(false);
  });

  it("reads the hub's caps and count of models in both answers; absent: none", () => {
    const found = parseOverview(overview());
    expect(found.limits).toEqual({ people: 10_000, tasks: 1_000, models: 1_000 });
    expect(found.modelsCount).toBe(2);
    const person = parsePerson({ ...personAnswer(ADA, []), models_count: 7 });
    // a person's answer names no cap of people
    expect([person.modelsCount, person.limits]).toEqual([7, { people: null, tasks: 50, models: 1_000 }]);
    const bare = parsePerson({ ...personAnswer(ADA, []), limits: undefined, models_count: undefined });
    expect([bare.limits, bare.modelsCount]).toEqual([{ people: null, tasks: null, models: null }, 0]);
    const partial = parseOverview({ ...overview(), limits: { people: 'many', models: 5 } });
    expect(partial.limits).toEqual({ people: null, tasks: null, models: 5 });
  });

  it('marks the full lists the hub cut, and reads absent counts of more rows as none', () => {
    const found = parseOverview(
      overview({ extra: { people_truncated: true, tasks_truncated: true, people_more: null, tasks_more: 'x' } }),
    );
    expect([found.peopleTruncated, found.tasksTruncated, found.peopleMore, found.tasksMore]).toEqual([
      true,
      true,
      0,
      0,
    ]);
  });

  it('reads no list of unpriced types as none', () => {
    expect(parseOverview(changed(overview(), 'totals.unpriced', null)).totals.unpriced).toEqual([]);
    expect(parseOverview(changed(overview(), 'totals.unpriced', ['disk', 3])).totals.unpriced).toEqual(['disk']);
  });

  it('names no start of the exact recording and no egress cursor the hub does not send', () => {
    const found = parseOverview({ ...overview(), recorded_since: null, egress_through: 'never' });
    expect([found.recordedSince, found.egressThrough]).toEqual([null, null]);
  });

  it('takes a missing list of the hub as an empty one and missing rates as none', () => {
    const body = overview();
    delete (body as Json).by_person;
    const found = parseOverview({ ...body, models: 'none', rates: null, by_type: { computed: null, real: [] } });
    expect([found.people, found.models, found.byType.computed]).toEqual([[], [], []]);
    expect(found.rates).toBeNull();
    expect(
      parseOverview({ ...overview(), rates: { token_bases: ['provider', 4, ''], price_list_versions: [2, -1] } }).rates,
    ).toEqual({
      // no market prices: the answer of a member who is no admin
      marketPrices: null,
      tokenBases: ['provider'],
      priceListVersions: [2],
    });
  });

  it.each([
    ['no object', null],
    ['no organization', changed(overview(), 'org_id', undefined)],
    ['an empty period', changed(overview(), 'period', '')],
    ['no time zone', changed(overview(), 'time_zone', 3)],
    ['no start', changed(overview(), 'from', 'yesterday')],
    ['no end', changed(overview(), 'to', undefined)],
    ['no time of the answer', changed(overview(), 'at', null)],
    ['an unknown bucket', changed(overview(), 'bucket', 'week')],
    ['no totals', changed(overview(), 'totals', [])],
    ['no real split', changed(overview(), 'totals.real', null)],
    ['a negative real amount', changed(overview(), 'totals.real.runtime_micro_usd', -1)],
    ['no computed split', changed(overview(), 'totals.computed.disk_micro_usd', undefined)],
    ['no spread part', changed(overview(), 'totals.computed.spread_micro_usd', 1.5)],
    ['no tokens', changed(overview(), 'totals.tokens', '1')],
    ['no real total', changed(overview(), 'totals.real_micro_usd', undefined)],
    ['no held time', changed(overview(), 'totals.held_ms', null)],
    ['no count of tasks', changed(overview(), 'totals.tasks', undefined)],
    ['no count of people', changed(overview(), 'totals.people', -2)],
    ['no charges without a task', changed(overview(), 'totals.without_task', undefined)],
    ['no amount without a task', changed(overview(), 'totals.without_task.real_micro_usd', null)],
    ['no course', changed(overview(), 'series', undefined)],
    ['no buckets', changed(overview(), 'series.buckets', null)],
    ['a bucket that is no time', changed(overview(), 'series.buckets', ['x', '2026-12-11T00:00:00.000Z'])],
    ['no computed course', changed(overview(), 'series.computed', [])],
    ['no real course', changed(overview(), 'series.real', undefined)],
    ['a computed line of another length', changed(overview(), 'series.computed.vcpu', [1])],
    ['a computed line with a negative value', changed(overview(), 'series.computed.mac', [0, -3])],
    ['no real line', changed(overview(), 'series.real.runtime', undefined)],
    ['no split by type', changed(overview(), 'by_type', null)],
  ])('refuses an answer with %s as unavailable', (_name, body) => {
    unavailable(body);
  });

  it('leaves out a malformed row of a list, nothing else', () => {
    const bad = [
      null,
      { ...person(ADA, 1, 1, 1), user_id: '' },
      { ...person(ADA, 1, 1, 1), real_share: 1.5 },
      { ...person(ADA, 1, 1, 1), computed: { tokens: 1 } },
      { ...person(ADA, 1, 1, 1), real: null },
      { ...person(ADA, 1, 1, 1), tasks: undefined },
    ];
    const tasks = [
      'x',
      { ...topTask(TASK_A, 1, true, ADA), responsible_id: null },
      { ...topTask(TASK_A, 1, true, ADA), readable: 'yes' },
      { ...topTask(TASK_A, 1, true, ADA), number: -1 },
      { ...topTask(TASK_A, 1, true, ADA), task_id: '' },
      { ...topTask(TASK_A, 1, true, ADA), real_micro_usd: undefined },
    ];
    const types = [
      7,
      { type: '', amount_micro_usd: 1, share: 0.5, quantity: 1, unit: 'GiB' },
      { type: 'disk', amount_micro_usd: 1, share: 2, quantity: 1, unit: 'GiB' },
      { type: 'disk', amount_micro_usd: 1, share: 0.5, quantity: 1, unit: '' },
      { type: 'disk', amount_micro_usd: 1, share: 0.5, quantity: 1, unit: 'GiB', unpriced_quantity: -1 },
      { type: 'disk', amount_micro_usd: null, share: 0.5, quantity: 1, unit: 'GiB' },
      { type: 'disk', amount_micro_usd: 1, share: 0.5, quantity: Number.NaN, unit: 'GiB' },
      { type: 'disk', amount_micro_usd: 1.5, share: 0.5, quantity: 1, unit: 'GiB' },
    ];
    const models = [
      false,
      { model_id: 5, tokens: 1, computed_micro_usd: 1, share: 0.5, real_micro_usd: 0 },
      { model_id: 'm', tokens: -1, computed_micro_usd: 1, share: 0.5, real_micro_usd: 0 },
      { model_id: 'm', tokens: 1, computed_micro_usd: 1, share: null, real_micro_usd: 0 },
    ];
    const body = overview({
      people: [...bad, person(BOB, 1, 2, 1)],
      topTasks: [...tasks, topTask(TASK_B, 2, false, BOB)],
    });
    const found = parseOverview({
      ...body,
      by_type: { computed: types, real: [] },
      models: [...models, { model_id: 'ok', tokens: 1, computed_micro_usd: 1, share: 0, real_micro_usd: 0 }],
    });
    expect(found.people.map((item) => item.userId)).toEqual([BOB]);
    expect(found.topTasks.map((item) => item.taskId)).toEqual([TASK_B]);
    expect(found.byType.computed).toEqual([]);
    expect(found.models.map((item) => item.modelId)).toEqual(['ok']);
  });
});

describe("one person's tasks", () => {
  it('names the figures and the tasks of the person; a task the caller does not read has its figures only', () => {
    const found = parsePerson(
      personAnswer(
        ADA,
        [
          personTask(TASK_A, 41, true),
          personTask(TASK_B, 42, false),
          {
            ...personTask(TASK_B, 43, false),
            computed: undefined,
            real: undefined,
            held_ms: undefined,
            tokens: undefined,
          },
        ],
        'c2',
      ),
    );
    expect(found.userId).toBe(ADA);
    expect(found.next).toBe('c2');
    // the page names no rates: they are the overview's
    expect(found.rates).toBeNull();
    // the person's own count of tasks, without the people and the charges without a task of the overview
    expect([found.totals.tasks, found.totals.people, found.totals.withoutTask]).toEqual([12, null, null]);
    expect(found.totals.realMicroUsd).toBe(1_000_000);
    expect(found.tasks[0]).toEqual({
      taskId: TASK_A,
      number: 41,
      wgId: found.tasks[0]!.wgId,
      readable: true,
      state: 'idle',
      status: null,
      realMicroUsd: 2_000_000,
      computedMicroUsd: 3_000_000,
      computed: { tokens: 60, vcpu: 50, memory: 40, disk: 30, mac: 20, egress: 10 },
      real: { tokens: 2_000_000, runtime: 0 },
      heldMs: 3_600_000,
      tokens: 120_000,
    });
    expect(found.tasks[1]).toEqual({
      taskId: TASK_B,
      number: 42,
      wgId: found.tasks[1]!.wgId,
      readable: false,
      state: null,
      status: null,
      realMicroUsd: 10,
      computedMicroUsd: 20,
      computed: { tokens: 0, vcpu: 0, memory: 0, disk: 0, mac: 0, egress: 0 },
      real: { tokens: 10, runtime: 0 },
      heldMs: 0,
      tokens: 5,
    });
    // a split the hub does not send is none
    expect(found.tasks[2]).toMatchObject({ number: 43, computed: null, real: null, heldMs: null, tokens: null });
  });

  it('ends at the last page and leaves out a malformed task', () => {
    const found = parsePerson(personAnswer(ADA, [null, { ...personTask(TASK_A, 1, true), wg_id: 3 }], null));
    expect([found.next, found.tasks]).toEqual([null, []]);
  });

  it('refuses an answer without the person or without its totals as unavailable', () => {
    unavailable(changed(personAnswer(ADA, []), 'user_id', undefined), parsePerson);
    unavailable(changed(personAnswer(ADA, []), 'totals', undefined), parsePerson);
    // the person's totals must count the person's tasks
    unavailable(changed(personAnswer(ADA, []), 'totals.tasks', undefined), parsePerson);
    // the people and the charges without a task of the overview are not read for one person
    expect(parsePerson({ ...shared(), user_id: ADA, tasks: [], next: null }).totals.people).toBeNull();
  });
});

describe('the requests', () => {
  it('ask the overview for the period, the bucket and the time zone; a chosen span with its times', () => {
    expect(overviewTarget(ORG, WEEK)).toBe(`/v1/orgs/${ORG}/costs?period=7d&tz=Europe%2FZurich`);
    const span: CostQuery = {
      period: 'range',
      from: '2026-12-01T00:00:00.000Z',
      to: '2026-12-02T00:00:00.000Z',
      bucket: 'hour',
      tz: 'UTC',
    };
    expect(overviewTarget(ORG, span, 'people')).toBe(
      `/v1/orgs/${ORG}/costs?period=range&from=2026-12-01T00%3A00%3A00.000Z&to=2026-12-02T00%3A00%3A00.000Z&bucket=hour&tz=UTC&people=all`,
    );
    expect(overviewTarget(ORG, WEEK, 'tasks')).toBe(`/v1/orgs/${ORG}/costs?period=7d&tz=Europe%2FZurich&tasks=all`);
  });

  it('ask the hub for its order of a full list, and never for the default one', () => {
    expect(overviewTarget(ORG, WEEK, 'people', 'tasks_desc')).toBe(
      `/v1/orgs/${ORG}/costs?period=7d&tz=Europe%2FZurich&people=all&people_sort=tasks_desc`,
    );
    expect(overviewTarget(ORG, WEEK, 'tasks', 'number_asc')).toContain('&tasks=all&tasks_sort=number_asc');
    expect(overviewTarget(ORG, WEEK, 'tasks', 'computed_desc')).toBe(overviewTarget(ORG, WEEK, 'tasks'));
    // the models in an order: the overview's first rows with `models_sort`
    expect(overviewTarget(ORG, WEEK, 'models', 'tokens_desc')).toBe(
      `/v1/orgs/${ORG}/costs?period=7d&tz=Europe%2FZurich&models_sort=tokens_desc`,
    );
    expect(overviewTarget(ORG, WEEK, 'models', 'computed_desc')).toBe(overviewTarget(ORG, WEEK));
    // the first rows of the overview are always the hub's default order
    expect(overviewTarget(ORG, WEEK, 'top', 'real_asc')).toBe(overviewTarget(ORG, WEEK));
    expect(personTarget(ORG, ADA, WEEK, 'c 1', 'real_asc')).toBe(
      `/v1/orgs/${ORG}/costs/people/${ADA}?period=7d&tz=Europe%2FZurich&sort=real_asc&before=c+1`,
    );
    expect(personTarget(ORG, ADA, WEEK, null, 'computed_desc')).toBe(personTarget(ORG, ADA, WEEK));
    // the person's models in an order: `models_sort`, the default order leaves the address as it is
    expect(personTarget(ORG, ADA, WEEK, null, null, 'tokens_asc')).toBe(
      `/v1/orgs/${ORG}/costs/people/${ADA}?period=7d&tz=Europe%2FZurich&models_sort=tokens_asc`,
    );
    expect(personTarget(ORG, ADA, WEEK, null, null, 'computed_desc')).toBe(personTarget(ORG, ADA, WEEK));
    expect([sortOf(TASK_SORTS, 'number_desc'), sortOf(TASK_SORTS, 'tasks_desc'), sortOf(PEOPLE_SORTS, '')]).toEqual([
      'number_desc',
      'computed_desc',
      'computed_desc',
    ]);
  });

  it("ask one person's tasks from the hub's cursor on", () => {
    expect(personTarget(ORG, ADA, WEEK)).toBe(`/v1/orgs/${ORG}/costs/people/${ADA}?period=7d&tz=Europe%2FZurich`);
    expect(personTarget('o/1', 'u 1', WEEK, 'c 2')).toBe(
      '/v1/orgs/o%2F1/costs/people/u%201?period=7d&tz=Europe%2FZurich&before=c+2',
    );
  });

  it('read over the client and pass a refusal of the hub through as it is', async () => {
    const request = vi.fn(async (_method: string, target: string): Promise<unknown> => {
      if (target.includes('/people/')) return personAnswer(BOB, [], null);
      return overview();
    });
    const context = { client: { request } } as never;
    expect((await readOverview(context, overviewTarget(ORG, WEEK))).people).toHaveLength(2);
    expect((await readPerson(context, personTarget(ORG, BOB, WEEK, 'c1'))).userId).toBe(BOB);
    expect(request.mock.calls.map((call) => call.slice(0, 2))).toEqual([
      ['GET', overviewTarget(ORG, WEEK)],
      ['GET', personTarget(ORG, BOB, WEEK, 'c1')],
    ]);
    // the feature off (the paths answer like unknown paths) and a caller who is no member
    request.mockRejectedValueOnce(new HubError('not_found', 404));
    await expect(readOverview(context, overviewTarget(ORG, WEEK))).rejects.toMatchObject({
      code: 'not_found',
      status: 404,
    });
    request.mockRejectedValueOnce(new HubError('forbidden', 403));
    await expect(readPerson(context, personTarget(ORG, ADA, WEEK))).rejects.toMatchObject({ code: 'forbidden' });
    request.mockResolvedValueOnce({ totals: {} });
    await expect(readOverview(context, overviewTarget(ORG, WEEK, 'people'))).rejects.toMatchObject({
      code: 'unavailable',
    });
  });
});

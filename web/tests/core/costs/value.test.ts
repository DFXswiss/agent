// U-WEB-ai-value (ADR-1164, contract change AI-VALUE): the client and the shared contract of the AI value overview agree
// - every valid fixture of the hub, web and tool tests (contracts/fixtures/api/org-costs-value.response/valid) is read
// with every row, a malformed answer is `unavailable` and a malformed row is left out; every request the client sends
// (each view, list and order) is a request the contract allows; the save of the settings sends the contract's body and
// reads the rows written; a typed price becomes micro-USD without rounding.
import { readdirSync, readFileSync } from 'node:fs';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it, vi } from 'vitest';
import {
  ASSUMPTIONS,
  FACTOR_REASONS,
  METHOD_ASSUMPTIONS,
  parseStoredSettings,
  parseValue,
  PLANS,
  priceOf,
  readStoredSettings,
  priceText,
  readValue,
  readValueModels,
  readValuePeople,
  readValueSubscriptions,
  readValueTasks,
  saveValueSettings,
  subscriptionsTarget,
  TIERS,
  VALUE_VIEWS,
  valuePartTarget,
  valueSorts,
  valueTarget,
} from '../../../src/core/costs/value';
import { PROGRAMS } from '../../../src/core/credentials/subscriptions';
import { HubError } from '../../../src/core/net/signedFetch';
import { ORG } from './fixtures';

const CONTRACTS = new URL('../../../../contracts/', import.meta.url);
const json = (path: string): Record<string, unknown> =>
  JSON.parse(readFileSync(new URL(path, CONTRACTS), 'utf8')) as Record<string, unknown>;
const fixtures = (dir: string): [string, Record<string, unknown>][] =>
  readdirSync(new URL(`fixtures/api/${dir}/`, CONTRACTS)).map((name) => [name, json(`fixtures/api/${dir}/${name}`)]);

const RESPONSE = 'api/org-costs-value.response.json';

function schema(path: string) {
  const ajv = new Ajv2020({ strict: false });
  ajv.addSchema(json('common.json'));
  // the provider of a subscription (SUB-PROVIDER)
  ajv.addSchema(json('api/objects.json'));
  // the settings name the tiers of the answer's schema
  if (path !== RESPONSE) ajv.addSchema(json(RESPONSE));
  return ajv.compile(json(path));
}

/** The admin's answer of the contract's fixtures, changed by `patch`. */
const admin = (patch: Record<string, unknown> = {}) => ({
  ...json('fixtures/api/org-costs-value.response/valid/admin.json'),
  ...patch,
});

const unavailable = (body: unknown) => {
  expect(() => parseValue(body)).toThrow(HubError);
  try {
    parseValue(body);
  } catch (error) {
    expect((error as HubError).code).toBe('unavailable');
  }
};

const VALID = fixtures('org-costs-value.response/valid');
const READERS = {
  tasks: readValueTasks,
  people: readValuePeople,
  models: readValueModels,
  subscriptions: readValueSubscriptions,
};

describe('the shared fixtures of the contract', () => {
  it.each(VALID.filter(([, body]) => body.part !== undefined))('reads the page %s with every row', async (_n, body) => {
    const part = body.part as keyof typeof READERS;
    const found = await READERS[part]({ client: { request: async () => body } } as never, 'target');
    expect(found.rows).toHaveLength((body[part] as unknown[]).length);
    expect(found).toMatchObject({ next: body.next_before, timeZone: body.time_zone });
  });

  it.each(VALID.filter(([, body]) => body.part === undefined))('reads the answer %s with every row', (_name, body) => {
    const found = parseValue(body);
    for (const key of ['tasks', 'people', 'models', 'tiers'] as const)
      expect(found[key]).toHaveLength((body[key] as unknown[]).length);
    expect(found.assumptions).toEqual(body.assumptions);
    // a member's answer has no subscriptions (they are an admin's): none, not an empty list
    const listed = body.subscriptions as unknown[] | undefined;
    expect(found.subscriptions?.length ?? null).toBe(listed?.length ?? null);
    expect(found.series.buckets).toHaveLength((body.series as { buckets: unknown[] }).buckets.length);
  });

  it.each(fixtures('org-costs-value.response/invalid'))(
    'the invalid fixture %s is one the contract refuses',
    (_n, body) => {
      expect(schema('api/org-costs-value.response.json')(body)).toBe(false);
    },
  );

  it('names every field of the admin answer', () => {
    const found = parseValue(admin());
    expect(found).toMatchObject({
      orgId: '01930000-0000-7000-8000-000000000001',
      period: '7d',
      bucket: 'day',
      timeZone: 'Europe/Zurich',
      from: Date.parse('2026-12-07T12:00:00.000Z'),
      recordedSince: Date.parse('2026-12-12T10:00:00.000Z'),
      totals: { tokens: 30_000_000, spreadTokens: 10_000_000, tasks: 2, people: 2 },
      api: { valueMicroUsd: 90_000_000, perMillionMicroUsd: 3_000_000, spreadMicroUsd: 30_000_000 },
      subscription: { valueMicroUsd: 60_000_000, costMicroUsd: 60_000_000, subscriptions: 3, pricedSubscriptions: 2 },
      factor: 1.5,
      factorReason: null,
      unassigned: { subscriptions: 1, activeDays: 7 },
      subscriptionsTruncated: false,
      tasksMore: 0,
      tasksTruncated: false,
      peopleTruncated: false,
      modelsCount: 2,
      modelsTruncated: false,
      limits: { tasks: 10, people: 10, models: 1000, subscriptions: 1000 },
    });
    expect(found.api.bases).toEqual(['list_price', 'subscription_equivalent']);
    expect(found.tiers[0]).toEqual({
      tier: 'max_20x',
      subscriptions: 2,
      activeDays: 9,
      monthlyPriceMicroUsd: 200_000_000,
      priceValidFrom: Date.parse('2026-12-14T09:00:00.000Z'),
      priceChanges: 0,
      costMicroUsd: 60_000_000,
      share: 1,
    });
    expect(found.tiers[1]).toMatchObject({ tier: 'team_premium', monthlyPriceMicroUsd: null, priceValidFrom: null });
    expect(found.subscriptions![0]).toMatchObject({ ownerId: '01930000-0000-7000-8000-000000000005', pool: false });
    expect(found.subscriptions![1]).toMatchObject({ tier: null, countedBy: 'served', ownerId: null, pool: true });
    expect(found.subscriptions!.map((row) => row.provider)).toEqual(['claude', 'openai']);
    // an older hub names none, and none is guessed
    const older = (admin().subscriptions as object[]).map((row) => ({ ...row, provider: undefined }));
    expect(parseValue(admin({ subscriptions: older })).subscriptions!.map((row) => row.provider)).toEqual([null, null]);
    expect(found.tasks[1]).toMatchObject({ number: 43, readable: false, subscriptionMicroUsd: 20_000_000 });
    expect(found.models[1]).toMatchObject({ modelId: null, apiShare: 0.1111111111111111 });
    expect(found.series.subscription).toEqual([0, 0, 0, 0, 10_000_000, 10_000_000, 20_000_000, 20_000_000]);
  });

  it('reads the sealed address of each subscription, and null of a malformed one', () => {
    const sent = json('fixtures/api/org-costs-value.response/valid/subscription-addresses.json');
    const wire = sent.subscriptions as { address: { sealed: { org_id: string; epoch: number; sealed: string } } }[];
    expect(parseValue(sent).subscriptions!.map((row) => row.address)).toEqual(
      wire.map(({ address: { sealed } }) => ({ orgId: sealed.org_id, epoch: sealed.epoch, sealed: sealed.sealed })),
    );
    expect(parseValue(admin()).subscriptions!.map((row) => row.address)).toEqual([null, null]);
    // a malformed address leaves the row and its figures
    const [first] = admin().subscriptions as object[];
    const found = parseValue(admin({ subscriptions: [{ ...first, address: { sealed: null } }] }));
    expect(found.subscriptions!.map((row) => row.address)).toEqual([null]);
  });

  it('reads the plans offered for each record, the first provider without the field, an unknown plan left out', () => {
    const both = json('fixtures/api/org-costs-value.response/valid/both-programs.json');
    const listed = both.subscriptions as { offered_tiers: string[] }[];
    expect(parseValue(both).subscriptions!.map((row) => row.offeredTiers)).toEqual(
      listed.map((row) => row.offered_tiers),
    );
    // together the plans of both providers are the tier list, in its order
    expect(listed.flatMap((row) => row.offered_tiers)).toEqual([...TIERS]);
    // a hub from before the second program names none: it takes the first provider's plans
    expect(parseValue(admin()).subscriptions![0]!.offeredTiers).toEqual(TIERS.slice(0, 6));
    const newer = { ...both, subscriptions: [{ ...listed[1], offered_tiers: ['openai_plus', 'openai_next'] }] };
    expect(parseValue(newer).subscriptions![0]!.offeredTiers).toEqual(['openai_plus']);
  });

  it('reads the marks of a cut list', () => {
    const found = parseValue(
      admin({ tasks_truncated: true, people_truncated: true, models_truncated: true, subscriptions_truncated: true }),
    );
    expect([found.tasksTruncated, found.peopleTruncated, found.modelsTruncated, found.subscriptionsTruncated]).toEqual([
      true,
      true,
      true,
      true,
    ]);
  });
});

describe('a malformed answer', () => {
  it.each([
    ['no object', null],
    ['no totals', admin({ totals: undefined })],
    ['no org', admin({ org_id: '' })],
    ['a bucket of its own', admin({ bucket: 'week' })],
    ['a time that is none', admin({ from: 'yesterday' })],
    ['a time that is no text', admin({ to: 5 })],
    ['a negative amount', admin({ tasks_more: -1 })],
    ['a fraction of a micro-dollar', admin({ models_count: 1.5 })],
    ['a factor of text', admin({ factor: '1.5' })],
    ['no reason for the factor', admin({ factor_reason: undefined })],
    ['a reason that is no text', admin({ factor: null, factor_reason: 5 })],
    ['a list that is none', admin({ tasks: {} })],
    ['a tier list that is none', admin({ tiers: null })],
    ['a column of another length', admin({ series: { ...(admin().series as object), api: [1] } })],
    ['a column that is none', admin({ series: { ...(admin().series as object), tokens: null } })],
    ['no limits', admin({ limits: null })],
    ['a subscription list that is none', admin({ subscriptions: 'all' })],
  ])('is unavailable: %s', (_name, body) => unavailable(body));

  it('leaves out a malformed row and an assumption without a sentence, and reads the rest', () => {
    const body = admin();
    const found = parseValue({
      ...body,
      tasks: [...(body.tasks as unknown[]), { task_id: 'x' }, 7, { ...(body.tasks as object[])[0], readable: 'yes' }],
      people: [...(body.people as unknown[]), { ...(body.people as object[])[0], api_share: 2 }],
      models: [...(body.models as unknown[]), { ...(body.models as object[])[0], model_id: '' }],
      tiers: [...(body.tiers as unknown[]), { ...(body.tiers as object[])[0], tier: 'gold' }],
      subscriptions: [
        ...(body.subscriptions as unknown[]),
        { ...(body.subscriptions as object[])[0], counted_by: 'x' },
      ],
      assumptions: [...(body.assumptions as string[]), 'unknown_code', 5],
      api: { ...(body.api as object), bases: ['list_price', 3] },
    });
    expect(found.tasks).toHaveLength(2);
    expect(found.people).toHaveLength(2);
    expect(found.models).toHaveLength(2);
    expect(found.tiers).toHaveLength(2);
    expect(found.subscriptions).toHaveLength(2);
    expect(found.assumptions).toEqual(body.assumptions);
    expect(found.api.bases).toEqual(['list_price']);
  });

  it.each([
    ['no-tokens.json', 'no_subscriptions'],
    ['no-priced-subscription.json', 'no_priced_subscription'],
    ['subscription-cost-zero.json', 'subscription_cost_zero'],
    ['no-tokens-with-cost.json', 'no_tokens'],
  ])('reads the hub reason of the fixture %s why there is no factor', (name, reason) => {
    const found = parseValue(json(`fixtures/api/org-costs-value.response/valid/${name}`));
    expect(found.factor).toBeNull();
    expect(found.factorReason).toBe(reason);
  });

  it('reads a reason of a newer hub as `other`, never as one of the known reasons', () => {
    expect(parseValue(admin({ factor: null, factor_reason: 'a_newer_code' })).factorReason).toBe('other');
  });

  it('reads no rows of a field that is no list where the answer may leave it out', () => {
    expect(parseValue(admin({ assumptions: undefined })).assumptions).toEqual([]);
  });

  it('reads a row with a time of its own', () => {
    const found = parseValue(
      admin({ subscriptions: [{ ...(admin().subscriptions as object[])[0], created_at: 'x' }] }),
    );
    expect(found.subscriptions).toEqual([]);
  });
});

describe('the lists of the contract', () => {
  it('are the closed lists of the schema', () => {
    const defs = json('api/org-costs-value.response.json').$defs as Record<string, { enum: string[] }>;
    expect([...TIERS]).toEqual(defs.tier!.enum);
    // every tier is a plan of exactly one agent program, the programs in the order of the pages
    expect(Object.keys(PLANS)).toEqual(PROGRAMS);
    expect(PROGRAMS.flatMap((program) => PLANS[program])).toEqual(TIERS);
    const properties = json('api/org-costs-value.response.json').properties as Record<
      string,
      { items: { enum: string[] } }
    >;
    expect([...ASSUMPTIONS]).toEqual(properties.assumptions!.items.enum);
    // the reasons why there is no factor: the string branch of `factor_reason` (the other branch is null)
    const reason = (properties as unknown as Record<string, { anyOf: { enum?: string[] }[] }>).factor_reason!;
    expect([...FACTOR_REASONS]).toEqual(reason.anyOf.find((branch) => branch.enum !== undefined)!.enum);
    // the method's codes are the ones every answer carries (ADR-1164 section 5): ten, each a code of the list
    expect(METHOD_ASSUMPTIONS).toHaveLength(11);
    // every answer carries them: the admin fixture names each
    expect(admin().assumptions).toEqual(expect.arrayContaining([...METHOD_ASSUMPTIONS]));
    for (const code of METHOD_ASSUMPTIONS) expect(ASSUMPTIONS).toContain(code);
    expect(VALUE_VIEWS).toEqual(['subscription', 'api']);
  });
});

describe('the requests of the client', () => {
  const query = { period: 'range', from: '2026-12-01T00:00:00.000Z', to: '2026-12-02T00:00:00.000Z', bucket: 'hour', tz: 'Europe/Zurich' } as const; // prettier-ignore
  const params = (target: string) => Object.fromEntries(new URL(target, 'https://hub.example').searchParams);

  it('ask the overview in the view order of every list, the API view in the hub default', () => {
    expect(params(valueTarget(ORG, query, 'subscription', 5))).toEqual({
      period: 'range',
      from: query.from,
      to: query.to,
      bucket: 'hour',
      tz: 'Europe/Zurich',
      tasks_sort: 'subscription_desc',
      people_sort: 'subscription_desc',
      models_sort: 'subscription_desc',
      limit: '5',
    });
    const api = valueTarget(ORG, query, 'api', 5);
    expect(api.startsWith(`/v1/orgs/${ORG}/costs/value?`)).toBe(true);
    expect(params(api)).toEqual({
      period: 'range',
      from: query.from,
      to: query.to,
      bucket: 'hour',
      tz: 'Europe/Zurich',
      limit: '5',
    });
  });

  it('ask one page of a full list in its order, from a cursor on', () => {
    expect(params(valuePartTarget(ORG, query, 'tasks', 'number_asc', 'c2'))).toMatchObject({
      part: 'tasks',
      tasks_sort: 'number_asc',
      before: 'c2',
    });
    expect(params(valuePartTarget(ORG, query, 'people', 'subscription_desc'))).toMatchObject({
      part: 'people',
      people_sort: 'subscription_desc',
    });
    // the hub's default order is not sent, and no other list is asked for
    const models = params(valuePartTarget(ORG, query, 'models', 'api_desc'));
    expect(models.part).toBe('models');
    expect([models.models_sort, models.tasks_sort, models.before]).toEqual([undefined, undefined, undefined]);
    const subscriptions = params(subscriptionsTarget(ORG, query, 'c3'));
    expect(subscriptions).toMatchObject({ part: 'subscriptions', before: 'c3' });
  });

  it('offer the orders of each list and view, the default first', () => {
    expect(valueSorts('api', 'tasks')).toEqual([
      'api_desc',
      'api_asc',
      'tokens_desc',
      'tokens_asc',
      'number_desc',
      'number_asc',
    ]);
    expect(valueSorts('subscription', 'people')).toEqual([
      'subscription_desc',
      'subscription_asc',
      'tasks_desc',
      'tasks_asc',
    ]);
    expect(valueSorts('subscription', 'models')).toEqual(['subscription_desc', 'subscription_asc']);
  });

  it('are requests the contract allows, in every view, list and order', () => {
    const check = schema('api/org-costs-value.request.json');
    const targets = VALUE_VIEWS.flatMap((view) => [
      valueTarget(ORG, query, view, 1),
      valueTarget(ORG, { ...query, period: 'today', from: null, to: null, bucket: null }, view, 5),
      subscriptionsTarget(ORG, query),
      ...(['tasks', 'people', 'models'] as const).flatMap((part) =>
        valueSorts(view, part).map((sort) => valuePartTarget(ORG, query, part, sort)),
      ),
    ]);
    for (const target of targets) expect(check(params(target)), JSON.stringify(check.errors)).toBe(true);
  });

  it('read the answer of a target', async () => {
    const request = vi.fn(async () => admin());
    const found = await readValue({ client: { request } } as never, 'target');
    expect(request).toHaveBeenCalledWith('GET', 'target');
    expect(found.factor).toBe(1.5);
  });
});

describe('the stored settings', () => {
  it.each(fixtures('org-costs-value-settings.response/valid'))('reads the stored settings %s', (_name, body) => {
    const found = parseStoredSettings(body);
    expect(Object.keys(found.prices)).toHaveLength((body.prices as unknown[]).length);
    expect(Object.keys(found.tiers)).toHaveLength((body.assignments as unknown[]).length);
  });

  it('names the newest price per tier and the newest tier per subscription, a malformed row left out', () => {
    const body = json('fixtures/api/org-costs-value-settings.response/valid/basic.json');
    const found = parseStoredSettings({
      ...body,
      prices: [...(body.prices as unknown[]), { tier: 'gold', monthly_price_micro_usd: 1 }],
      assignments: [...(body.assignments as unknown[]), { subscription_id: 'b', tier: null }, { tier: 'pro' }],
    });
    expect(found).toEqual({
      prices: { max_20x: 200_000_000, team_premium: null },
      tiers: { '01a26000-0000-7000-8000-00000000000a': 'max_20x', b: null },
      // these rows name no address
      addresses: { '01a26000-0000-7000-8000-00000000000a': null, b: null },
    });
  });

  it.each(['org-costs-value-settings.response', 'org-costs-value-settings-put.response'])(
    'names the address of each assigned subscription as %s sends it',
    (answer) => {
      const id = '01a26000-0000-7000-8000-00000000000a';
      const body = json(`fixtures/api/${answer}/valid/assignment-address.json`);
      const [row] = body.assignments as [{ address: { sealed: { org_id: string; epoch: number; sealed: string } } }];
      const { org_id: orgId, epoch, sealed } = row.address.sealed;
      expect(parseStoredSettings(body).addresses).toEqual({ [id]: { orgId, epoch, sealed } });
      const malformed = { ...row, address: { sealed: null } };
      expect(parseStoredSettings({ ...body, assignments: [malformed] }).addresses).toEqual({ [id]: null });
    },
  );

  it('is unavailable without its lists', () => {
    expect(() => parseStoredSettings({ prices: [] })).toThrow(HubError);
    expect(() => parseStoredSettings(null)).toThrow(HubError);
  });

  it('is read from the route the contract names, with no parameter', async () => {
    const check = schema('api/org-costs-value-settings.request.json');
    expect(check({})).toBe(true);
    const request = vi.fn(async () => json('fixtures/api/org-costs-value-settings.response/valid/empty.json'));
    const found = await readStoredSettings({ client: { request } } as never, ORG);
    expect(request).toHaveBeenCalledWith('GET', `/v1/orgs/${ORG}/costs/value/settings`);
    expect(found).toEqual({ prices: {}, tiers: {}, addresses: {} });
  });
});

describe('the save of the settings', () => {
  const check = schema('api/org-costs-value-settings-put.request.json');

  it('sends the prices and the assignments as the contract names them and reads the rows written', async () => {
    const request = vi.fn(async (_method: string, _target: string, _options: { body: unknown }) => ({
      ...json('fixtures/api/org-costs-value-settings-put.response/valid/basic.json'),
    }));
    const written = await saveValueSettings({ client: { request } } as never, ORG, {
      prices: [
        { tier: 'max_20x', monthlyPriceMicroUsd: 200_000_000 },
        { tier: 'pro', monthlyPriceMicroUsd: null },
      ],
      assignments: [{ subscriptionId: '01a26000-0000-7000-8000-00000000000a', tier: 'max_20x' }],
    });
    const [method, target, options] = request.mock.calls[0]!;
    expect([method, target]).toEqual(['PUT', `/v1/orgs/${ORG}/costs/value/settings`]);
    expect(options.body).toEqual({
      prices: [
        { tier: 'max_20x', monthly_price_micro_usd: 200_000_000 },
        { tier: 'pro', monthly_price_micro_usd: null },
      ],
      assignments: [{ subscription_id: '01a26000-0000-7000-8000-00000000000a', tier: 'max_20x' }],
    });
    expect(check(options.body), JSON.stringify(check.errors)).toBe(true);
    const basic = json('fixtures/api/org-costs-value-settings-put.response/valid/basic.json').written;
    expect(written).toEqual(basic);
  });

  it('sends every tier of both providers as the contract takes it', async () => {
    const request = vi.fn(async (_method: string, _target: string, _options: { body: unknown }) => ({
      written: { prices: TIERS.length, assignments: 0 },
    }));
    await saveValueSettings({ client: { request } } as never, ORG, {
      prices: TIERS.map((tier) => ({ tier, monthlyPriceMicroUsd: 100_000_000 })),
    });
    expect(check(request.mock.calls[0]![2].body), JSON.stringify(check.errors)).toBe(true);
  });

  it('sends only what changes, and the answer without its rows written is unavailable', async () => {
    const request = vi.fn(async (_method: string, _target: string, _options: { body: unknown }) => ({ written: null }));
    await expect(
      saveValueSettings({ client: { request } } as never, ORG, { assignments: [{ subscriptionId: 'a', tier: null }] }),
    ).rejects.toMatchObject({ code: 'unavailable' });
    expect(request.mock.calls[0]![2].body).toEqual({ assignments: [{ subscription_id: 'a', tier: null }] });
  });
});

describe('a price typed in US dollars', () => {
  it.each([
    ['200', 200_000_000],
    [' 19.99 ', 19_990_000],
    ['19,99', 19_990_000],
    ['0.000001', 1],
    ['0', 0],
    ['', null],
    ['  ', null],
    ['-1', undefined],
    ['1.0000001', undefined],
    ['twenty', undefined],
    ['1e3', undefined],
  ] as const)('%j is %j micro-USD', (input, micro) => expect(priceOf(input)).toBe(micro));

  it.each([
    [200_000_000, '200'],
    [19_990_000, '19.99'],
    [1, '0.000001'],
    [0, '0'],
    [null, ''],
  ] as const)('%j is the field %j', (micro, text) => {
    expect(priceText(micro)).toBe(text);
    if (micro !== null) expect(priceOf(text)).toBe(micro);
  });
});

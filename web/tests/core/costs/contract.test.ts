// U-WEB-costs (ADR-1010, contract change COST-MON): the client and the shared contract of the cost monitoring agree -
// the answers the tests of the pages use are answers the contracts allow (contracts/api/org-costs.response.json,
// org-costs-person.response.json), and every valid fixture of the hub, web and tool tests
// (contracts/fixtures/api/org-costs*.response/valid) is read by the client with every one of its rows.
import { readdirSync, readFileSync } from 'node:fs';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';
import {
  MODEL_SORTS,
  overviewTarget,
  parseOverview,
  parsePerson,
  partTarget,
  PEOPLE_SORTS,
  personTarget,
  readModels,
  readPeople,
  readPersonTasks,
  readTasks,
  TASK_SORTS,
} from '../../../src/core/costs/costs';
import type { PageRead } from '../../../src/core/costs/pages';
import { ADA, answered, ORG, overview, personAnswer, personTask, TASK_A, TASK_B } from './fixtures';

const CONTRACTS = new URL('../../../../contracts/', import.meta.url);
const json = (path: string): Record<string, unknown> =>
  JSON.parse(readFileSync(new URL(path, CONTRACTS), 'utf8')) as Record<string, unknown>;
const valid = (dir: string): [string, Record<string, unknown>][] =>
  readdirSync(new URL(`fixtures/api/${dir}/valid/`, CONTRACTS)).map((name) => [
    name,
    json(`fixtures/api/${dir}/valid/${name}`),
  ]);
/** The valid whole answers of `dir`, and its valid pages of one list (`?part=`). */
const whole = (dir: string) => valid(dir).filter(([, body]) => body.part === undefined);
const pages = (dir: string) => valid(dir).filter(([, body]) => body.part !== undefined);

function schema(path: string) {
  const ajv = new Ajv2020({ strict: false });
  ajv.addSchema(json('common.json'));
  return ajv.compile(json(path));
}

describe('the answers of the page tests', () => {
  it('are overviews the contract allows', () => {
    const check = schema('api/org-costs.response.json');
    const { market_prices: _admins, ...memberRates } = overview().rates;
    for (const body of [
      overview(),
      overview({ real: 0, computed: 0, people: [], topTasks: [] }),
      overview({ extra: { rates: memberRates } }),
    ])
      expect(check(body), JSON.stringify(check.errors)).toBe(true);
  });

  it("are pages of one person's tasks the contract allows", () => {
    const check = schema('api/org-costs-person.response.json');
    const body = personAnswer(ADA, [personTask(TASK_A, 41, true), personTask(TASK_B, 42, false)], 'c2');
    expect(check(body), JSON.stringify(check.errors)).toBe(true);
    for (const part of ['tasks', 'models'])
      expect(check(answered(`/?part=${part}`, body)), JSON.stringify(check.errors)).toBe(true);
  });

  it('are pages of the lists of the organization the contract allows', () => {
    const check = schema('api/org-costs.response.json');
    for (const part of ['people', 'tasks', 'models'])
      expect(check(answered(`/?part=${part}`, overview())), JSON.stringify(check.errors)).toBe(true);
  });
});

describe('the requests of the client', () => {
  const query = { period: 'range', from: '2026-12-01T00:00:00.000Z', to: '2026-12-02T00:00:00.000Z', bucket: 'hour', tz: 'Europe/Zurich' } as const; // prettier-ignore
  const params = (target: string) => Object.fromEntries(new URL(target, 'https://hub.example').searchParams);

  it('are overview requests the contract allows, with every order of the full lists and of the models', () => {
    const check = schema('api/org-costs.request.json');
    const targets = [
      overviewTarget(ORG, query, 3),
      ...PEOPLE_SORTS.map((sort) => partTarget(ORG, null, query, 'people', sort)),
      ...TASK_SORTS.map((sort) => partTarget(ORG, null, query, 'tasks', sort)),
      ...MODEL_SORTS.map((sort) => partTarget(ORG, null, query, 'models', sort)),
    ];
    for (const target of targets) expect(check(params(target)), JSON.stringify(check.errors)).toBe(true);
  });

  it("are requests of one person's tasks the contract allows, in every order and from a cursor", () => {
    const check = schema('api/org-costs-person.request.json');
    const cursor = '2000_1000_500_0190f000-0000-7000-8000-0000000000d1';
    expect(check(params(personTarget(ORG, ADA, query, 10))), JSON.stringify(check.errors)).toBe(true);
    for (const sort of TASK_SORTS) {
      const target = partTarget(ORG, ADA, query, 'tasks', sort, cursor);
      expect(check(params(target)), JSON.stringify(check.errors)).toBe(true);
    }
  });

  it("are requests of one person's models the contract allows, in every order of the models", () => {
    const check = schema('api/org-costs-person.request.json');
    for (const sort of MODEL_SORTS) {
      const target = partTarget(ORG, ADA, query, 'models', sort);
      expect(check(params(target)), JSON.stringify(check.errors)).toBe(true);
    }
  });
});

describe('the shared fixtures of the contract', () => {
  it.each(whole('org-costs.response'))('reads the overview %s with every row', (_name, body) => {
    const found = parseOverview(body);
    expect(found.people).toHaveLength((body.by_person as unknown[]).length);
    expect(found.topTasks).toHaveLength((body.top_tasks as unknown[]).length);
    expect(found.models).toHaveLength((body.models as unknown[]).length);
    const types = body.by_type as Record<string, unknown[]>;
    expect([found.byType.computed.length, found.byType.real.length]).toEqual([
      types.computed!.length,
      types.real!.length,
    ]);
    // a member's answer has no market prices (they are an admin's): the client reads none, not an empty list
    const rates = body.rates as Record<string, unknown[] | undefined>;
    expect(found.rates!.marketPrices?.length ?? null).toBe(rates.market_prices?.length ?? null);
  });

  it.each(whole('org-costs-person.response'))("reads one person's page %s with every task", (_name, body) => {
    const found = parsePerson(body);
    expect(found.userId).toBe(body.user_id);
    expect(found.tasks).toHaveLength((body.tasks as unknown[]).length);
    const types = body.by_type as Record<string, unknown[]>;
    expect(found.byType.computed).toHaveLength(types.computed!.length);
  });

  /** Reads `body` as the page a target of the client is answered with. */
  const read = (reader: PageRead<unknown>, body: unknown) =>
    reader({ client: { request: async () => body } } as never, 'target');

  it.each(pages('org-costs.response'))('reads the page %s with its rows, span and cursor', async (_n, body) => {
    const [reader, key] = {
      people: [readPeople, 'by_person'] as const,
      tasks: [readTasks, 'top_tasks'] as const,
      models: [readModels, 'models'] as const,
    }[body.part as 'people' | 'tasks' | 'models'];
    const found = await read(reader, body);
    expect(found.rows).toHaveLength((body[key] as unknown[]).length);
    expect(found).toMatchObject({ next: body.next_before, timeZone: body.time_zone });
    expect([found.from, found.to]).toEqual([Date.parse(body.from as string), Date.parse(body.to as string)]);
  });

  it.each(pages('org-costs-person.response'))("reads the page %s of one person's list", async (_name, body) => {
    const found = await read(body.part === 'tasks' ? readPersonTasks : readModels, body);
    expect(found.rows).toHaveLength((body[body.part as string] as unknown[]).length);
    expect(found.next).toBe(body.next_before);
  });
});

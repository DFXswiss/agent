// U-WEB-costs (ADR-1010, contract change COST-MON): the client and the shared contract of the cost monitoring agree -
// the answers the tests of the pages use are answers the contracts allow (contracts/api/org-costs.response.json,
// org-costs-person.response.json), and every valid fixture of the hub, web and tool tests
// (contracts/fixtures/api/org-costs*.response/valid) is read by the client with every one of its rows.
import { readdirSync, readFileSync } from 'node:fs';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';
import { parseOverview, parsePerson } from '../../../src/core/costs/costs';
import { ADA, overview, personAnswer, personTask, TASK_A, TASK_B } from './fixtures';

const CONTRACTS = new URL('../../../../contracts/', import.meta.url);
const json = (path: string): Record<string, unknown> =>
  JSON.parse(readFileSync(new URL(path, CONTRACTS), 'utf8')) as Record<string, unknown>;
const valid = (dir: string): [string, Record<string, unknown>][] =>
  readdirSync(new URL(`fixtures/api/${dir}/valid/`, CONTRACTS)).map((name) => [
    name,
    json(`fixtures/api/${dir}/valid/${name}`),
  ]);

function schema(path: string) {
  const ajv = new Ajv2020({ strict: false });
  ajv.addSchema(json('common.json'));
  return ajv.compile(json(path));
}

describe('the answers of the page tests', () => {
  it('are overviews the contract allows', () => {
    const check = schema('api/org-costs.response.json');
    for (const body of [overview(), overview({ real: 0, computed: 0, people: [], topTasks: [] })])
      expect(check(body), JSON.stringify(check.errors)).toBe(true);
  });

  it("are pages of one person's tasks the contract allows", () => {
    const check = schema('api/org-costs-person.response.json');
    const body = personAnswer(ADA, [personTask(TASK_A, 41, true), personTask(TASK_B, 42, false)], 'c2');
    expect(check(body), JSON.stringify(check.errors)).toBe(true);
  });
});

describe('the shared fixtures of the contract', () => {
  it.each(valid('org-costs.response'))('reads the overview %s with every row', (_name, body) => {
    const found = parseOverview(body);
    expect(found.people).toHaveLength((body.by_person as unknown[]).length);
    expect(found.topTasks).toHaveLength((body.top_tasks as unknown[]).length);
    expect(found.models).toHaveLength((body.models as unknown[]).length);
    const types = body.by_type as Record<string, unknown[]>;
    expect([found.byType.computed.length, found.byType.real.length]).toEqual([
      types.computed!.length,
      types.real!.length,
    ]);
    const rates = body.rates as Record<string, unknown[]>;
    expect(found.rates!.marketPrices).toHaveLength(rates.market_prices!.length);
  });

  it.each(valid('org-costs-person.response'))("reads one person's page %s with every task", (_name, body) => {
    const found = parsePerson(body);
    expect(found.userId).toBe(body.user_id);
    expect(found.tasks).toHaveLength((body.tasks as unknown[]).length);
    const types = body.by_type as Record<string, unknown[]>;
    expect(found.byType.computed).toHaveLength(types.computed!.length);
  });
});

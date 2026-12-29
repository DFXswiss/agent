// U-WEB-billing (KOR-31): the organization's credit and consumption, the charges of a task, prices of the price list
// in force, and the formats of amounts and runtimes.
import { describe, expect, it } from 'vitest';
import {
  formatRuntime,
  formatUsd,
  loadBillingPage,
  loadOrgBilling,
  loadTaskChargesPage,
  loadTaskChargesPeople,
  orgBilling,
  people,
  customerPrices,
  sessionCharges,
} from '../../../src/core/billing/billing';
import { HubError } from '../../../src/core/net/signedFetch';
import { credWorld } from '../credentials/world';
import { BILLING, PEOPLE, SHOWN, totals } from './world';

describe('org billing', () => {
  it('parses the answer and drops malformed rows', () => {
    const found = orgBilling(BILLING);
    expect(found).toMatchObject({ balanceMicroUsd: 4_551_800, exhausted: false, active: true, version: 1 });
    expect(found?.tokenPrices).toEqual([{ label: 'deepseek/flash', input: 0.6, output: 2.4 }]);
    expect(found?.hourly).toEqual([
      { size: 'session', usd: 0.36 },
      { size: 'large', usd: 0.72 },
    ]);
    expect(found?.credits.map((entry) => [entry.kind, entry.reason])).toEqual([
      ['grant', 'hi'],
      ['start', null],
    ]);
    expect(found?.days).toEqual([
      {
        day: '2026-11-21',
        tokensMicroUsd: 445_200,
        runtimeMicroUsd: 3000,
        totalMicroUsd: 448_200,
        tokens: 1_100_000,
        runtimeMs: 30_000,
      },
    ]);
    expect(found?.workgroups.map((row) => row.wgId)).toEqual(['wg-1']);
    expect(found?.people).toBeNull();
  });

  it('reads the consumption per person when the hub sends it (ADR-083)', () => {
    const found = orgBilling({ ...BILLING, people: PEOPLE });
    expect(found?.people).toEqual([
      {
        userId: 'u-1',
        tokensMicroUsd: 445_200,
        runtimeMicroUsd: 3000,
        totalMicroUsd: 448_200,
        tokens: 1_100_000,
        runtimeMs: 30_000,
      },
      {
        userId: null,
        tokensMicroUsd: 445_200,
        runtimeMicroUsd: 3000,
        totalMicroUsd: 448_200,
        tokens: 1_100_000,
        runtimeMs: 30_000,
      },
    ]);
    expect(people(undefined)).toBeNull();
    expect(people([])).toEqual([]);
  });

  it('reads the totals of the whole lists and the course of the days, and nothing of a malformed one', () => {
    const found = orgBilling({ ...BILLING, totals: { credits: 12, days: 1, workgroups: 10_001, people: 'x' } });
    // a count past the bound of the hub (10 001) stays: the link says "more than" that bound
    expect(found?.totals).toEqual({ credits: 12, days: 1, workgroups: 10_001 });
    expect(found?.series).toEqual([{ day: '2026-11-21', tokensMicroUsd: 445_200, runtimeMicroUsd: 3000 }]);
    expect(orgBilling({ ...BILLING, totals: undefined })?.totals).toEqual({});
    const series = { days: ['2026-11-21'], tokens_micro_usd: [1], runtime_micro_usd: [2] };
    for (const wrong of [
      undefined,
      { ...series, days: 'x' },
      { ...series, tokens_micro_usd: null },
      { ...series, runtime_micro_usd: 3 },
      { ...series, runtime_micro_usd: [] },
      { ...series, days: [5] },
    ])
      expect(orgBilling({ ...BILLING, series: wrong })?.series).toEqual([]);
  });

  it('accepts an answer without price list and lists, and refuses malformed answers', () => {
    const bare = { balance_micro_usd: 0, exhausted: false, billing_active: false, price_list: null };
    expect(orgBilling(bare)).toMatchObject({ version: null, tokenPrices: [], hourly: [], credits: [], days: [] });
    for (const wrong of [
      null,
      {},
      { balance_micro_usd: 'x' },
      { ...bare, exhausted: 1 },
      { ...bare, billing_active: 1 },
    ]) {
      expect(orgBilling(wrong)).toBeNull();
    }
  });

  it("shows the hub's customer prices, without rows of another form", () => {
    const none = { tokenPrices: [], packageUsdPerHour: null, macUsdPerHour: null, macPackages: null, hourly: [] };
    expect(customerPrices(null)).toEqual(none);
    expect(customerPrices({ tokens: {}, hourly: 1 })).toEqual(none);
    expect(customerPrices({ per_package_hour: '1.5', mac_usd_per_hour: 'x', mac_packages: 2.5 })).toEqual(none);
    expect(customerPrices({ mac_packages: 0 })).toEqual(none);
    expect(
      customerPrices({
        tokens: [{ model: 'm', input_usd_per_million: 1, output_usd_per_million: 'x' }],
        hourly: [{ size: 's', usd_per_hour: 'x' }],
      }),
    ).toEqual(none);
    // the price list of the VM packages (owner rules of 2026-12-14): one price per package and hour and the hour of a
    // dedicated Mac as the price of a number of packages - the hub's figures, shown unchanged (rule E-58)
    expect(
      customerPrices({ tokens: [], per_package_hour: 1.25, mac_usd_per_hour: 8.75, mac_packages: 7, hourly: [] }),
    ).toEqual({ tokenPrices: [], packageUsdPerHour: 1.25, macUsdPerHour: 8.75, macPackages: 7, hourly: [] });
    // the document of the list is not read: only the hub computes the customer prices
    expect(orgBilling({ ...BILLING, price_list: { ...BILLING.price_list, customer: undefined } })).toMatchObject({
      version: 1,
      tokenPrices: [],
      hourly: [],
    });
  });

  it('shows the figures of the shared fixture unchanged (the hub test produces them, the tool prints them)', () => {
    const found = orgBilling(SHOWN);
    expect(found?.tokenPrices).toEqual(
      SHOWN.price_list.customer.tokens.map((row) => ({
        label: row.model,
        input: row.input_usd_per_million,
        output: row.output_usd_per_million,
      })),
    );
    expect(found?.hourly).toEqual(
      SHOWN.price_list.customer.hourly.map((row) => ({ size: row.size, usd: row.usd_per_hour })),
    );
    expect(found?.days.map((row) => row.totalMicroUsd)).toEqual(SHOWN.days.map((row) => row.total_micro_usd));
    expect(found?.people?.map((row) => row.totalMicroUsd)).toEqual(SHOWN.people.map((row) => row.total_micro_usd));
  });
});

describe('task charges', () => {
  it('parses sessions and refuses malformed answers', () => {
    expect([{ session_id: 's1', ...totals }, { ...totals }, { session_id: 's2' }].map(sessionCharges)).toEqual([
      {
        sessionId: 's1',
        tokensMicroUsd: 445_200,
        runtimeMicroUsd: 3000,
        totalMicroUsd: 448_200,
        tokens: 1_100_000,
        runtimeMs: 30_000,
      },
      null,
      null,
    ]);
  });
});

describe('loaders', () => {
  it('loads org billing and task charges, refusing malformed answers', async () => {
    const t = await credWorld();
    const targets: string[] = [];
    t.client.on('GET /v1/orgs/o%2F1/billing', (_body, target) => {
      targets.push(String(target));
      return BILLING;
    });
    expect((await loadOrgBilling(t.context, 'o/1', 10)).version).toBe(1);
    expect(targets).toEqual(['/v1/orgs/o%2F1/billing?limit=10']);
    t.client.on('GET /v1/orgs/o%2F1/billing', () => ({}));
    await expect(loadOrgBilling(t.context, 'o/1', 10)).rejects.toBeInstanceOf(HubError);
    t.client.on('GET /v1/tasks/t1/charges', () => null);
    await expect(loadTaskChargesPage(t.context, 't1', null)).rejects.toBeInstanceOf(HubError);
    t.client.on('GET /v1/tasks/t1/charges', () => ({ sessions: [] }));
    await expect(loadTaskChargesPage(t.context, 't1', null)).rejects.toBeInstanceOf(HubError);
  });

  it('reads one list of the billing page by page with the total of the hub', async () => {
    const t = await credWorld();
    const targets: string[] = [];
    t.client.on('GET /v1/orgs/o1/billing', (_body, target) => {
      targets.push(String(target));
      return { part: 'credits', credits: BILLING.credits, next_before: 'c', total: 12 };
    });
    const page = await loadBillingPage(t.context, 'o1', 'credits', null, 50);
    expect(page.rows.map((row) => row.kind)).toEqual(['grant', 'start']);
    expect(page).toMatchObject({ nextBefore: 'c', truncated: false, total: 12 });
    t.client.on('GET /v1/orgs/o1/billing', (_body, target) => {
      targets.push(String(target));
      return { part: 'token_prices', token_prices: BILLING.price_list.customer.tokens, next_before: null, total: 1 };
    });
    expect(await loadBillingPage(t.context, 'o1', 'token_prices', 'c', 50)).toEqual({
      rows: [{ label: 'deepseek/flash', input: 0.6, output: 2.4 }],
      nextBefore: null,
      truncated: false,
      total: 1,
    });
    expect(targets).toEqual([
      '/v1/orgs/o1/billing?part=credits&limit=50',
      '/v1/orgs/o1/billing?part=token_prices&limit=50&before=c',
    ]);
    // an answer without the list asked for
    await expect(loadBillingPage(t.context, 'o1', 'people', null, 50)).rejects.toBeInstanceOf(HubError);
  });

  it('reads the charges of a task page by page, the total from the newest page', async () => {
    const t = await credWorld();
    const counts = { people: PEOPLE, people_total: 12, total: 101 };
    t.client.on('GET /v1/tasks/t%2F1/charges', (_body, target) =>
      String(target).includes('before=')
        ? { sessions: [{ session_id: 's1', ...totals }], next_before: null }
        : { sessions: [{ session_id: 's2', ...totals }, 'x'], total_micro_usd: 9, next_before: 'c1', ...counts },
    );
    const newest = await loadTaskChargesPage(t.context, 't/1', null);
    expect(newest).toMatchObject({
      rows: [{ sessionId: 's2' }],
      nextBefore: 'c1',
      truncated: false,
      totalMicroUsd: 9,
      sessionsTotal: 101,
      peopleTotal: 12,
    });
    // the consumption per person of the whole task comes with the newest page (ADR-083)
    expect(newest.people?.map((row) => row.userId)).toEqual(['u-1', null]);
    expect(await loadTaskChargesPage(t.context, 't/1', 'c1')).toMatchObject({
      rows: [{ sessionId: 's1' }],
      nextBefore: null,
      totalMicroUsd: null,
    });
    expect(t.client.of('GET /v1/tasks/t%2F1/charges').map((call) => call.target)).toEqual([
      '/v1/tasks/t%2F1/charges?people=10&limit=100',
      '/v1/tasks/t%2F1/charges?people=10&before=c1&limit=100',
    ]);
  });

  it('reads the whole list once on a hub without paging', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/tasks/t1/charges', (_body, target) => {
      if (String(target).includes('?')) throw new HubError('request_invalid', 400);
      return { sessions: [{ session_id: 's1', ...totals }], total_micro_usd: 5, truncated: true };
    });
    expect(await loadTaskChargesPage(t.context, 't1', null)).toMatchObject({
      rows: [{ sessionId: 's1' }],
      nextBefore: null,
      truncated: true,
      totalMicroUsd: 5,
    });
    expect(await loadTaskChargesPage(t.context, 't1', 'c')).toEqual({
      rows: [],
      nextBefore: null,
      truncated: false,
      totalMicroUsd: null,
      sessionsTotal: null,
      people: null,
      peopleTotal: null,
    });
  });

  it('keeps the number that says "more than the hub counts", and none for what is no number', async () => {
    const t = await credWorld();
    const answer = { sessions: [], total_micro_usd: 1, next_before: null };
    for (const [total, named] of [
      [10_000, 10_000],
      [10_001, 10_001],
      [-1, null],
      ['7', null],
    ]) {
      t.client.on('GET /v1/tasks/t1/charges', () => ({ ...answer, total, people_total: total }));
      expect(await loadTaskChargesPage(t.context, 't1', null)).toMatchObject({
        sessionsTotal: named,
        peopleTotal: named,
      });
    }
  });

  it('reads the consumption per person of a task page by page', async () => {
    const t = await credWorld();
    const route = 'GET /v1/tasks/t%2F1/charges/people';
    t.client.on(route, () => ({ people: PEOPLE, next_before: 'c1', total: 102 }));
    const page = await loadTaskChargesPeople(t.context, 't/1', null);
    expect(page.rows.map((row) => row.userId)).toEqual(['u-1', null]);
    expect(page).toMatchObject({ nextBefore: 'c1', truncated: false });
    await loadTaskChargesPeople(t.context, 't/1', 'c1');
    expect(t.client.of(route).map((call) => call.target)).toEqual([
      '/v1/tasks/t%2F1/charges/people?limit=100',
      '/v1/tasks/t%2F1/charges/people?before=c1&limit=100',
    ]);
    t.client.on(route, () => ({ people: null }));
    await expect(loadTaskChargesPeople(t.context, 't/1', null)).rejects.toBeInstanceOf(HubError);
  });
});

describe('formats', () => {
  it('shows dollars with cents, small amounts with four decimals', () => {
    expect(formatUsd(4_551_800, 'en')).toBe('$4.55');
    expect(formatUsd(3000, 'en')).toBe('$0.0030');
    expect(formatUsd(0, 'en')).toBe('$0.00');
    expect(formatUsd(-1_500_000, 'en')).toBe('-$1.50');
    expect(formatUsd(1_234_560_000, 'de')).toMatch(/^1\.234,56\s\$$/);
  });

  it('shows runtimes in hours, minutes and seconds', () => {
    expect(formatRuntime(0)).toBe('0 s');
    expect(formatRuntime(30_000)).toBe('30 s');
    expect(formatRuntime(3_600_000)).toBe('1 h');
    expect(formatRuntime(3_723_000)).toBe('1 h 2 min 3 s');
  });
});

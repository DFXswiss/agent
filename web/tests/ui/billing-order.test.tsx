// The order of the tables of the section "Credit and usage" by the heads of their columns
// (`src/ui/settings/sections/billing/index.tsx`); what the tables show: `billing.test.tsx`, `shared-session.test.tsx`.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { BillingSection } from '../../src/ui/settings/sections/billing';
import { BILLING } from '../core/billing/world';
import { putVerified } from '../core/records/fixtures';
import { taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

/** Amounts of a row; the hub's total is a figure of its own, never the sum. */
const amounts = (tokens: number, runtime: number, total: number, ms = 1000) => ({
  tokens_micro_usd: tokens,
  runtime_micro_usd: runtime,
  total_micro_usd: total,
  tokens: 1,
  runtime_ms: ms,
});

/** The section of an organization whose hub answers `billing` over the fixture. */
async function section(billing: Record<string, unknown>, market?: unknown) {
  const t = await taskWorld();
  t.client.on(`GET /v1/orgs/${t.org}/billing`, () => ({ ...BILLING, ...billing }));
  if (market !== undefined) t.client.on(`GET /v1/orgs/${t.org}/market-prices`, () => market);
  act(() => setActiveOrg(t.store, t.org));
  mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
  await screen.findByTestId('billing.usage');
  return t;
}

const keys = (table: string) => screen.getAllByTestId(`${table}.row`).map((row) => row.dataset.key);

/** The rows of `table` after a click on the head of `column`. */
function by(table: string, column: string) {
  fireEvent.click(screen.getAllByTestId(`${table}.sort`).find((head) => head.dataset.column === column)!);
  return keys(table);
}

describe('the order of the usage', () => {
  it('orders the days by the day, their costs and the total of the hub', async () => {
    await section({
      days: [
        { day: '2026-11-20', ...amounts(3, 2, 4) },
        { day: '2026-11-19', ...amounts(1, 3, 5) },
        { day: '2026-11-21', ...amounts(2, 1, 6) },
      ],
    });
    fireEvent.click(screen.getByTestId('billing.days.figures.toggle'));
    expect(keys('billing.days')).toEqual(['2026-11-20', '2026-11-19', '2026-11-21']);
    expect(by('billing.days', 'day')).toEqual(['2026-11-19', '2026-11-20', '2026-11-21']);
    // figures begin with the largest
    expect(by('billing.days', 'tokens')).toEqual(['2026-11-20', '2026-11-21', '2026-11-19']);
    expect(by('billing.days', 'runtime')).toEqual(['2026-11-19', '2026-11-20', '2026-11-21']);
    expect(by('billing.days', 'total')).toEqual(['2026-11-21', '2026-11-19', '2026-11-20']);
  });

  it('orders the workgroups by the name the browser knows, else the ID, and by their time', async () => {
    const t = await section({
      workgroups: [
        { wg_id: 'wg-c', ...amounts(1, 1, 1, 2000) },
        { wg_id: 'wg-a', ...amounts(1, 1, 1, 3000) },
        { wg_id: 'wg-b', ...amounts(1, 1, 1, 1000) },
      ],
    });
    act(() => {
      putVerified(t, 'wg.profile', { wg: 'wg-b' }, { name: 'Alpha' }, t.org);
      putVerified(t, 'wg.profile', { wg: 'wg-c' }, { name: 'Zeta' }, t.org);
    });
    fireEvent.click(screen.getByTestId('billing.usage.by.workgroup'));
    expect(screen.getAllByTestId('billing.workgroups.row')[0]).toHaveTextContent(/^Zeta/);
    expect(by('billing.workgroups', 'workgroup')).toEqual(['wg-b', 'wg-a', 'wg-c']);
    expect(by('billing.workgroups', 'time')).toEqual(['wg-b', 'wg-c', 'wg-a']);
  });

  it('orders the people by what the rows call them', async () => {
    const other = '0190f000-0000-7000-8000-0000000000b0';
    const t = await section({
      people: [
        { user_id: null, ...amounts(1, 1, 1) },
        { user_id: other, ...amounts(1, 1, 1) },
      ],
    });
    fireEvent.click(screen.getByTestId('billing.usage.by.person'));
    putVerified(t, 'member.profile', { ref: other, author: other }, { display_name: 'Zoe' }, t.org);
    expect(await screen.findByText('Zoe')).toBeVisible();
    expect(by('billing.people', 'person')).toEqual(['', other]);
    expect(by('billing.people', 'person')).toEqual([other, '']);
  });
});

describe('the order of the prices and the credit', () => {
  it('orders the prices in force by their name', async () => {
    const price = (model: string) => ({ model, input_usd_per_million: 1, output_usd_per_million: 2 });
    const customer = { tokens: [price('zeta'), price('alpha')], hourly: [] };
    await section({ price_list: { ...BILLING.price_list, customer } });
    expect(keys('billing.prices.models')).toEqual(['tokens-zeta', 'tokens-alpha']);
    expect(by('billing.prices.models', 'item')).toEqual(['tokens-alpha', 'tokens-zeta']);
  });

  it('orders the credit entries by kind, time, amount and balance', async () => {
    const entry = (hour: number, kind: string, amount: number, balance: number) => ({
      at: `2026-11-21T${hour}:00:00.000Z`,
      kind,
      amount_micro_usd: amount,
      balance_micro_usd: balance,
      reason: null,
    });
    await section({ credits: [entry(12, 'grant', 2, 9), entry(11, 'start', 5, 5), entry(13, 'grant', 3, 7)] });
    const [grant, start, later] = keys('billing.credits');
    // "Credit added by DFX" before "Starting credit"
    expect(by('billing.credits', 'kind')).toEqual([grant, later, start]);
    expect(by('billing.credits', 'when')).toEqual([start, grant, later]);
    expect(by('billing.credits', 'amount')).toEqual([start, later, grant]);
    expect(by('billing.credits', 'balance')).toEqual([start, later, grant]);
  });

  it('orders the market prices by resource, price and the day they hold from', async () => {
    const price = (id: number, resource: string, usd: string, day: string) => ({
      price_id: id,
      resource,
      unit: 'vcpu_hour',
      price_usd: usd,
      source: { provider: 'Example', product: 'Example', region: 'Example', url: 'https://example.com/prices' },
      read_on: '2026-12-02',
      valid_from: `2026-12-${day}T00:00:00.000Z`,
      created_at: '2026-12-02T00:00:00.000Z',
    });
    await section(
      {},
      {
        currency: 'USD',
        prices: [price(6, 'vcpu', '0.03', '20'), price(1, 'vcpu', '0.02', '02'), price(2, 'memory', '0.05', '10')],
        in_force: { vcpu: 1, memory: 2, disk: null, egress: null, mac: null },
        // the heads order the rows only while the card holds the whole list
        total: 3,
      },
    );
    await screen.findByTestId('billing.market.prices');
    // the previous rate of a resource stands after the one in force
    expect(by('billing.market.prices', 'resource')).toEqual(['2', '1', '6']);
    expect(by('billing.market.prices', 'price')).toEqual(['2', '6', '1']);
    expect(by('billing.market.prices', 'from')).toEqual(['1', '2', '6']);
  });
});

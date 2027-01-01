// U-WEB-billing (KOR-31): the section "Credit and usage", the credit badge in the header and the task tab "Costs".
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { marketPrices } from '../../src/core/consumption/prices';
import { HubError } from '../../src/core/net/signedFetch';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { routes as billingRoutes } from '../../src/ui/screens/billing/routes';
import { MARKET_ANCHOR } from '../../src/ui/settings/pages';
import { BillingSection, section } from '../../src/ui/settings/sections/billing';
import { CreditBadge, headerItem, REFRESH_MS } from '../../src/ui/shell/header/billing';
import { ChargesTab } from '../../src/ui/task-tabs/charges/ChargesTab';
import { tab } from '../../src/ui/task-tabs/charges';
import { BILLING, SHOWN, totals } from '../core/billing/world';
import { credWorld } from '../core/credentials/world';
import { mount } from './chat-world';
import { readOn } from './reach';

const T = '2026-12-02T00:00:00.000Z';

afterEach(() => {
  vi.useRealTimers();
});

/** The page reads the balance and the prices again when it becomes visible again (the prototype's page has no
 *  "Reload": `useFreshReload`). */
const rereadBilling = () =>
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'));
  });

describe('registration', () => {
  it('registers the section, the header item and the task tab', () => {
    expect(section).toMatchObject({ id: 'billing', order: 66, titleKey: 'billing.title' });
    expect(headerItem).toMatchObject({ id: 'credit', order: 15 });
    expect(tab).toMatchObject({ id: 'charges', order: 35, labelKey: 'billing.tab' });
  });
});

describe('credit and usage', () => {
  it('shows balance, prices, history and usage, a notice when used up, failures and reloads', async () => {
    const t = await credWorld();
    let answer: () => unknown = () => BILLING;
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => answer());
    // without an active org nothing is read and nothing waits: the org is chosen in place (KOR-68)
    mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
    expect(screen.queryByTestId('billing.loading')).toBeNull();
    expect(screen.getByTestId('billing.org.select')).toHaveValue('');
    expect(t.client.of(`GET /v1/orgs/${t.org}/billing`)).toHaveLength(0);
    act(() => setActiveOrg(t.store, t.org));
    expect(await screen.findByTestId('billing.balance')).toHaveTextContent(/^\$4\.55$/);
    // with an active org the header's switch chooses it (the prototype's page has no select and no "Reload")
    expect(screen.queryByTestId('billing.org')).toBeNull();
    expect(screen.queryByTestId('billing.reload')).toBeNull();
    // the credit history's times are relative, the exact time on request (`TimeLabel`)
    expect(screen.getAllByTestId('billing.credits.when')[0]).toHaveAttribute('data-variant', 'relative');
    // the card "This month": the credit left and the payment method (account credit DFX adds)
    expect(screen.getByTestId('billing.month')).toHaveTextContent('This month');
    expect(screen.getByTestId('billing.summary')).toHaveTextContent('Credit left');
    expect(screen.getByTestId('billing.summary')).toHaveTextContent(
      'Payment methodAccount creditDFX adds credit to this account',
    );
    const price = (id: string) => screen.getByTestId('billing.prices').querySelector(`[data-price="${id}"]`);
    expect(price('tokens-deepseek/flash')).toHaveTextContent('deepseek/flash$0.60 per million input tokens');
    expect(price('hour-large')).toHaveTextContent('Virtual computer (large)$0.72 per hour');
    // the price list's version in words behind the card's (i), never a bare number in its count slot (rows only)
    expect(screen.queryByTestId('billing.prices.count')).toBeNull();
    expect(screen.getByTestId('billing.prices.head')).not.toHaveTextContent('1');
    fireEvent.click(screen.getByTestId('billing.prices.info'));
    expect(screen.getByTestId('billing.prices.info.text')).toHaveTextContent(/^Price list version 1$/);
    fireEvent.click(screen.getByTestId('billing.prices.info.close'));
    const grant = screen
      .getAllByTestId('billing.credits.row')
      .find((row) => row.textContent!.includes('Credit added by DFX'));
    expect(grant).toHaveTextContent('hi');
    expect(grant).toHaveTextContent('$2.00');
    expect(grant).toHaveTextContent('$7.00');
    expect(screen.getByTestId('billing.credits')).toHaveTextContent('Starting credit');
    expect(screen.getByTestId('billing.credits')).toHaveTextContent('$5.00');
    // the days as the line chart of the two costs, their exact figures behind a closed line
    expect(screen.getByTestId('billing.days.chart')).toBeVisible();
    expect(screen.queryByTestId('billing.days')).toBeNull();
    fireEvent.click(screen.getByTestId('billing.days.figures.toggle'));
    expect(screen.getAllByTestId('billing.days.row')[0]).toHaveTextContent('2026-11-21$0.45$0.0030');
    // one segmented control groups the usage by workgroup (and person)
    fireEvent.click(screen.getByTestId('billing.usage.by.workgroup'));
    expect(screen.getByTestId('billing.workgroups')).toHaveTextContent('wg-1');
    expect(screen.getByTestId('billing.workgroups')).toHaveTextContent('30 s');
    fireEvent.click(screen.getByTestId('billing.usage.by.day'));
    expect(screen.queryByTestId('billing.exhausted')).toBeNull();
    // every list is shown whole: no link to a list page, and the heads order the rows
    expect(screen.queryByTestId('billing.all.credits.show-all')).toBeNull();
    expect(screen.getAllByTestId('billing.credits.sort').length).toBeGreaterThan(0);
    answer = () => ({ ...BILLING, totals: { ...BILLING.totals, credits: 412 } });
    rereadBilling();
    const all = await screen.findByTestId('billing.all.credits.show-all');
    expect(all).toHaveTextContent('Show all 412');
    expect(all).toHaveAttribute('href', `/o/${t.org}/billing/credits`);
    // ten of many are the newest ones: no order of the page
    expect(screen.queryByTestId('billing.credits.sort')).toBeNull();
    answer = () => ({
      ...BILLING,
      exhausted: true,
      billing_active: false,
      price_list: null,
      credits: [],
      days: [],
      workgroups: [],
    });
    rereadBilling();
    expect(await screen.findByTestId('billing.exhausted')).toHaveTextContent('paused until DFX adds credit');
    expect(screen.getByTestId('billing.inactive')).toBeVisible();
    expect(screen.getByTestId('billing.credits.empty')).toBeVisible();
    expect(screen.getByTestId('billing.days.empty')).toBeVisible();
    expect(screen.queryByTestId('billing.prices')).toBeNull();
    answer = () => {
      throw new HubError('not_found', 404);
    };
    rereadBilling();
    expect(await screen.findByTestId('billing.load-failed')).toHaveAttribute('data-code', 'not_found');
  });

  it("shows the hub's price per package and hour and the Mac's hour as the price of a number of packages", async () => {
    const t = await credWorld();
    // VM packages (owner rules of 2026-12-14): the hub derives both figures; the web shows them unchanged (rule E-58)
    const customer = { tokens: [], per_package_hour: 1.25, mac_usd_per_hour: 8.75, mac_packages: 7, hourly: [] };
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => ({
      ...BILLING,
      price_list: { ...BILLING.price_list, customer },
    }));
    act(() => setActiveOrg(t.store, t.org));
    mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
    const prices = await screen.findByTestId('billing.prices');
    expect(prices.querySelector('[data-price="package"]')).toHaveTextContent(
      'VM package (1 CPU core, 2 GiB RAM and 15 GiB disk)$1.25 per hour, RAM and disk included',
    );
    expect(prices.querySelector('[data-price="mac"]')).toHaveTextContent(
      'Dedicated Mac$8.75 per hour (the price of 7 packages)',
    );
  });

  it("shows the Mac's hour alone when the hub names no number of packages for it", async () => {
    const t = await credWorld();
    const customer = { tokens: [], per_package_hour: 1.25, mac_usd_per_hour: 8.75, hourly: [] };
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => ({
      ...BILLING,
      price_list: { ...BILLING.price_list, customer },
    }));
    act(() => setActiveOrg(t.store, t.org));
    mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
    const prices = await screen.findByTestId('billing.prices');
    expect(prices.querySelector('[data-price="mac"]')).toHaveTextContent(/^Dedicated Mac\$8\.75 per hour$/);
  });

  it('shows the section on the page "Credit and usage" of the organization (/o/:org/billing)', async () => {
    const t = await credWorld();
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => BILLING);
    act(() => setActiveOrg(t.store, t.org));
    mount(
      t,
      billingRoutes.map((route) => ({ path: route.path!, element: route.element })),
      `/o/${t.org}/billing`,
    );
    expect(await screen.findByTestId('settings.page')).toHaveAttribute('data-page', 'billing');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Billing');
    expect(await screen.findByTestId('billing.balance')).toHaveTextContent('$4.55');
    // the page's heading names its one section: "Billing" (the prototype's name) is headed once
    expect(screen.getAllByRole('heading', { name: 'Billing' })).toHaveLength(1);
    expect(screen.queryByRole('heading', { level: 3 })).toBeNull();
    expect(screen.queryByTestId('settings.sign-out')).toBeNull();
  });
});

describe('the figures of the shared fixture', () => {
  it('shows the customer prices and row totals the hub test produces (the tool prints the same)', async () => {
    const t = await credWorld();
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => SHOWN);
    act(() => setActiveOrg(t.store, t.org));
    mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
    const prices = await screen.findByTestId('billing.prices');
    expect(prices).toHaveTextContent(
      'claude-opus-5-5$4.24 per million input tokens · $21.20 per million output tokens',
    );
    expect(prices).toHaveTextContent('deepseek/deepseek-v4.1-flash-1017$0.32 per million input tokens');
    expect(prices).toHaveTextContent('Virtual computer (xlarge)$1.44 per hour');
    expect(within(prices).getAllByTestId('billing.prices.models.row')).toHaveLength(6);
    expect(within(prices).getAllByTestId('billing.prices.computers.row')).toHaveLength(4);
    fireEvent.click(screen.getByTestId('billing.days.figures.toggle'));
    expect(screen.getAllByTestId('billing.days.row')[0]).toHaveTextContent('2026-11-21$0.45$0.0030$0.45');
    // the row's total is the hub's, never a sum of the client
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => ({
      ...SHOWN,
      days: [{ ...SHOWN.days[0], total_micro_usd: 9_000_000 }],
    }));
    rereadBilling();
    await waitFor(() => expect(screen.getAllByTestId('billing.days.row')[0]).toHaveTextContent(/\$9\.00$/));
  });
});

describe('the market prices of the USD equivalent (ADR-477 section 7)', () => {
  const entry = {
    price_id: 1,
    resource: 'vcpu',
    unit: 'vcpu_hour',
    price_usd: '0.02290217',
    source: {
      provider: 'Google Cloud',
      product: 'Compute Engine E2 custom machine type, on-demand',
      region: 'Iowa (us-central1)',
      url: 'https://cloud.google.com/compute/vm-instance-pricing',
    },
    read_on: '2026-12-02',
    valid_from: '2026-12-02T00:00:00.000Z',
    created_at: '2026-12-02T00:00:00.000Z',
  };
  const inForce = { vcpu: 1, memory: null, disk: null, egress: null, mac: null };

  it('shows every price with its source to an admin, nothing to others, and a failure', async () => {
    const t = await credWorld();
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => BILLING);
    // a later vCPU price that is not in force yet
    const next = { ...entry, price_id: 6, price_usd: '0.03', valid_from: '2026-12-20T00:00:00.000Z' };
    let answer: () => unknown = () => ({
      currency: 'USD',
      prices: [next, entry],
      in_force: inForce,
      next_before: null,
      total: 2,
    });
    t.client.on(`GET /v1/orgs/${t.org}/market-prices`, () => answer());
    setActiveOrg(t.store, t.org);
    mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
    const list = await screen.findByTestId('billing.market.prices');
    // the anchor the info sheets of the cost monitoring link to (`MARKET_ANCHOR`): the one place of the list
    expect(screen.getByTestId('billing.market')).toHaveAttribute('id', MARKET_ANCHOR);
    expect(list).toHaveTextContent('$0.02290217 per virtual processor hour');
    expect(list).toHaveTextContent(
      'Google Cloud, Compute Engine E2 custom machine type, on-demand, Iowa (us-central1), read on 2026-12-02 price list',
    );
    const rows = within(list).getAllByTestId('billing.market.prices.row');
    expect(rows.map((row) => row.dataset.price)).toEqual(['6', '1']);
    // the price in force named as it is, the other one as the previous rate (the prototype's words)
    expect(rows[0]).toHaveTextContent('Processing power (previous rate)$0.03 per virtual processor hour');
    expect(rows[1]).toHaveTextContent(/^Processing power\$0\.02290217/);
    const link = within(list).getAllByRole('link')[1]!;
    expect(link).toHaveAttribute('href', 'https://cloud.google.com/compute/vm-instance-pricing');
    expect(link).toHaveAccessibleName(/^Processing power price list of Google Cloud, valid from /);
    expect(screen.getByTestId('billing.market.missing')).toHaveTextContent(
      'No price available for memory, disk, outgoing network traffic, a dedicated Mac.',
    );
    const again = async () => {
      cleanup();
      mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
      await screen.findByTestId('billing.balance');
      await act(async () => undefined);
    };
    // a member who is no admin: the hub answers not_found and nothing is shown
    answer = () => {
      throw new HubError('not_found', 404);
    };
    await again();
    expect(screen.queryByTestId('billing.market')).toBeNull();
    expect(screen.queryByTestId('billing.market.load-failed')).toBeNull();
    // a malformed answer and an empty list
    answer = () => ({ prices: 'x' });
    await again();
    expect(await screen.findByTestId('billing.market.load-failed')).toHaveAttribute('data-code', 'unavailable');
    answer = () => ({ currency: 'USD', prices: [], in_force: { ...inForce, vcpu: null } });
    await again();
    expect(await screen.findByTestId('billing.market.empty')).toBeVisible();
    // an answer that arrives after the section closed changes nothing
    let late: () => void = () => undefined;
    answer = () =>
      new Promise((resolve) => {
        late = () => resolve({ currency: 'USD', prices: [entry], in_force: inForce });
      });
    await again();
    cleanup();
    await act(async () => late());
    expect(screen.queryByTestId('billing.market')).toBeNull();
    answer = () =>
      new Promise((_resolve, reject) => {
        late = () => reject(new HubError('unavailable', 503));
      });
    await again();
    cleanup();
    await act(async () => late());
    expect(screen.queryByTestId('billing.market.load-failed')).toBeNull();
  });

  it('reads the prices again with "Reload" and shows the failure of a re-read, never the earlier list', async () => {
    const t = await credWorld();
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => BILLING);
    let answer: () => unknown = () => {
      throw new HubError('unavailable', 503);
    };
    t.client.on(`GET /v1/orgs/${t.org}/market-prices`, () => answer());
    setActiveOrg(t.store, t.org);
    mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
    expect(await screen.findByTestId('billing.market.load-failed')).toHaveAttribute('data-code', 'unavailable');
    // the failure passed and a price was added: "Reload" shows it
    answer = () => ({ currency: 'USD', prices: [entry], in_force: inForce });
    rereadBilling();
    expect(await screen.findByTestId('billing.market.prices')).toHaveTextContent('Processing power$0.02290217');
    expect(screen.queryByTestId('billing.market.load-failed')).toBeNull();
    // a re-read that fails says so: the earlier list is no longer what the database holds (owner rule 2026-12-10)
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    rereadBilling();
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/market-prices`)).toHaveLength(3));
    expect(await screen.findByTestId('billing.market.load-failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('billing.market.prices')).toBeNull();
  });

  it('reads the balance again while the page is open and when it becomes visible again', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const t = await credWorld();
      t.client.on(`GET /v1/orgs/${t.org}/billing`, () => BILLING);
      t.client.on(`GET /v1/orgs/${t.org}/market-prices`, () => ({ currency: 'USD', prices: [], in_force: inForce }));
      setActiveOrg(t.store, t.org);
      mount(t, [{ path: '/settings', element: <BillingSection /> }], '/settings');
      await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/billing`)).toHaveLength(1));
      // the balance changes with every booking: read again on the interval, never only on mount (owner rule 2026-12-10)
      await act(async () => {
        vi.advanceTimersByTime(REFRESH_MS);
      });
      await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/billing`)).toHaveLength(2));
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/billing`)).toHaveLength(3));
      // a failed re-read shows the failure, never the balance of the earlier read
      t.client.on(`GET /v1/orgs/${t.org}/billing`, () => {
        throw new HubError('unavailable', 503);
      });
      await act(async () => {
        vi.advanceTimersByTime(REFRESH_MS);
      });
      expect(await screen.findByTestId('billing.load-failed')).toHaveAttribute('data-code', 'unavailable');
    } finally {
      vi.useRealTimers();
    }
  });

  it('refuses every malformed entry', () => {
    const body = (prices: unknown[], extra: Record<string, unknown> = {}) => ({ prices, in_force: inForce, ...extra });
    expect(marketPrices(body([entry]))?.prices[0]).toMatchObject({ priceId: 1, url: entry.source.url });
    for (const value of [
      null,
      { prices: [], in_force: null },
      body([{ ...entry, price_id: 0 }]),
      body([{ ...entry, source: null }]),
      body([{ ...entry, unit: '' }]),
      body([{ ...entry, source: { ...entry.source, url: 'http://x' } }]),
      body([{ ...entry, source: { ...entry.source, region: 3 } }]),
      body([entry], { in_force: { vcpu: 'x' } }),
      body([entry], { in_force: { vcpu: 1.5 } }),
    ])
      expect(marketPrices(value)).toBeNull();
  });
});

describe('the list pages of the billing', () => {
  /** The hub's page of one list of 60 rows, 50 on its first page. */
  const paged = (make: (at: number) => unknown) => (_body: unknown, target: unknown) => {
    const query = new URL(String(target), 'http://hub.invalid').searchParams;
    const part = query.get('part');
    if (part === null) return BILLING;
    const from = query.get('before') === null ? 0 : 50;
    const rows = Array.from({ length: from === 0 ? 50 : 10 }, (_, at) => make(from + at));
    return { currency: 'USD', part, [part]: rows, next_before: from === 0 ? 'c1' : null, total: 60 };
  };
  const open = (t: Awaited<ReturnType<typeof credWorld>>, list: string) =>
    mount(
      t,
      billingRoutes.map((route) => ({ path: route.path!, element: route.element })),
      `/o/${t.org}/billing/${list}`,
    );

  it.each([
    [
      'credits',
      'Credit history',
      (at: number) => ({ at: T, kind: 'grant', amount_micro_usd: 1e6, balance_micro_usd: at * 1e6, reason: `r${at}` }),
      'Credit added by DFX',
    ],
    ['days', 'Usage per day (30 days)', (at: number) => ({ day: `day-${at}`, ...totals }), 'day-0'],
    ['workgroups', 'Usage per workgroup (30 days)', (at: number) => ({ wg_id: `wg-${at}`, ...totals }), 'wg-0'],
    [
      'people',
      'Usage per person',
      (at: number) => ({ user_id: at === 0 ? null : `u-${at}`, ...totals }),
      'Not attributed',
    ],
    [
      'prices',
      'Service prices',
      (at: number) => ({ model: `model-${at}`, input_usd_per_million: 1, output_usd_per_million: 2 }),
      'model-0$1.00 per million input tokens',
    ],
  ] as const)('reads every row of %s while the list is scrolled', async (list, title, make, first) => {
    const t = await credWorld();
    t.client.on(`GET /v1/orgs/${t.org}/billing`, paged(make));
    open(t, list);
    const prefix = `billing.list.${list}`;
    expect(await screen.findByTestId(`${prefix}.title`)).toHaveTextContent(title);
    expect(screen.getByTestId(`${prefix}.back`)).toHaveAttribute('href', `/o/${t.org}/billing`);
    const rows = await screen.findByTestId(`${prefix}.rows`);
    expect(rows).toHaveTextContent(first);
    expect(rows.dataset.total).toBe('50');
    readOn(`${prefix}.rows`);
    await waitFor(() => expect(screen.getByTestId(`${prefix}.rows`).dataset.total).toBe('60'));
  });

  it.each([
    [
      'credits',
      (at: number) => ({ at: T, kind: 'grant', amount_micro_usd: 1e6, balance_micro_usd: at * 1e6, reason: `r${at}.` }),
      'r7.',
    ],
    ['days', (at: number) => ({ day: `day-${at}.`, ...totals }), 'day-7.'],
    ['workgroups', (at: number) => ({ wg_id: `wg-${at}.`, ...totals }), 'wg-7.'],
    ['people', (at: number) => ({ user_id: `u-${at}`, ...totals }), null],
    [
      'prices',
      (at: number) => ({ model: `model-${at}.`, input_usd_per_million: 1, output_usd_per_million: at }),
      'model-7.',
    ],
  ] as const)('keeps the order of the hub for %s and searches the list', async (list, make, find) => {
    const t = await credWorld();
    t.client.on(`GET /v1/orgs/${t.org}/billing`, paged(make));
    open(t, list);
    const prefix = `billing.list.${list}`;
    const rows = () => screen.getByTestId(`${prefix}.rows`);
    await waitFor(() => expect(rows().dataset.total).toBe('50'));
    // no order is made here of the pages read so far (KONZEPT E-101): only the lists by time offer one, the hub's
    const timed = list === 'credits' || list === 'days';
    expect(screen.queryByTestId(`${prefix}.sort`) !== null).toBe(timed);
    const asked = t.client.of(`GET /v1/orgs/${t.org}/billing`).map((call) => call.target);
    expect(asked.every((target) => target.includes('sort=newest') === timed)).toBe(true);
    if (find === null) return;
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: find } });
    await waitFor(() => expect(rows().dataset.total).toBe('1'));
  });

  it('reads the days, the credits and the market prices oldest first from the hub, page by page', async () => {
    const t = await credWorld();
    const day = (at: number) => ({ day: `day-${at}`, ...totals });
    const credit = (at: number) => ({
      at: T,
      kind: 'grant',
      amount_micro_usd: 1e6,
      balance_micro_usd: at,
      reason: `r${at}`,
    });
    const price = (at: number) => ({ ...vcpu(at), source: { ...vcpu(at).source, product: `Q${at}` } });
    /** Three rows, two on the first page of each order. */
    const answer = (target: string, make: (at: number) => unknown) => {
      const query = new URL(target, 'http://hub.invalid').searchParams;
      const order = query.get('sort') === 'oldest' ? [1, 2, 3] : [3, 2, 1];
      const first = query.get('before') === null;
      return {
        rows: (first ? order.slice(0, 2) : order.slice(2)).map(make),
        next_before: first ? `c-${query.get('sort')}` : null,
      };
    };
    t.client.on(`GET /v1/orgs/${t.org}/billing`, (_body, target) => {
      const part = new URL(target, 'http://hub.invalid').searchParams.get('part')!;
      const { rows, next_before } = answer(target, part === 'days' ? day : credit);
      return { currency: 'USD', part, [part]: rows, next_before, total: 3 };
    });
    t.client.on(`GET /v1/orgs/${t.org}/market-prices`, (_body, target) => {
      const { rows, next_before } = answer(target, price);
      return { ...market(1), prices: rows, next_before, total: 3 };
    });
    for (const [list, word] of [
      ['days', /day-(\d)/g],
      ['credits', /r(\d)(?!\d)/g],
      ['market-prices', /Q(\d)/g],
    ] as const) {
      open(t, list);
      const prefix = `billing.list.${list}`;
      const order = () =>
        [...(screen.queryByTestId(`${prefix}.rows`)?.textContent ?? '').matchAll(word)].map((found) => found[1]);
      await waitFor(() => expect(order()).toEqual(['3', '2']));
      fireEvent.change(screen.getByTestId(`${prefix}.sort`), { target: { value: 'oldest' } });
      await waitFor(() => expect(order()).toEqual(['1', '2']));
      readOn(`${prefix}.rows`);
      await waitFor(() => expect(order()).toEqual(['1', '2', '3']));
      expect(t.client.calls.at(-1)!.target).toContain('before=c-oldest');
      cleanup();
    }
  });

  it('names the reader "you" and an unknown person neutrally, never by an ID, and finds them by that', async () => {
    const t = await credWorld();
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => ({
      currency: 'USD',
      part: 'people',
      people: [
        { user_id: t.me.id, ...totals },
        { user_id: 'u-1', ...totals },
      ],
      next_before: null,
      total: 2,
    }));
    open(t, 'people');
    const row = (user: string) =>
      screen.getByTestId('billing.list.people.rows').querySelector<HTMLElement>(`[data-user="${user}"]`);
    await waitFor(() => expect(row(t.me.id)).toHaveTextContent(/^You/));
    expect(row('u-1')).toHaveTextContent(/^Member/);
    expect(row('u-1')).not.toHaveTextContent('u-1');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'you' } });
    await waitFor(() => expect(row('u-1')).toBeNull());
    expect(row(t.me.id)).not.toBeNull();
  });

  it('finds a credit entry without a reason by what it is', async () => {
    const t = await credWorld();
    const { credits } = BILLING;
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => ({
      currency: 'USD',
      part: 'credits',
      credits: credits.slice(0, 2),
      next_before: null,
      total: 2,
    }));
    open(t, 'credits');
    const rows = () => screen.getByTestId('billing.list.credits.rows');
    await waitFor(() => expect(rows().dataset.total).toBe('2'));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'starting' } });
    await waitFor(() => expect(rows().dataset.total).toBe('1'));
    expect(rows()).toHaveTextContent('Starting credit');
    // a missing reason is no text the search finds
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'null' } });
    expect(await screen.findByTestId('billing.list.credits.none')).toBeInTheDocument();
  });

  /** A stored market price of vCPU, and the hub's page of `prices` with the price in force. */
  const vcpu = (at: number) => ({
    price_id: at,
    resource: 'vcpu',
    unit: 'vcpu_hour',
    price_usd: '0.5',
    source: { provider: 'P', product: 'Q', region: 'R', url: 'https://example.com/p' },
    read_on: '2026-12-02',
    valid_from: T,
    created_at: T,
  });
  const market = (inForce: number) => ({
    currency: 'USD',
    prices: [vcpu(1), vcpu(2)],
    in_force: { vcpu: inForce, memory: null, disk: null, egress: null, mac: null },
    next_before: null,
    total: 2,
  });

  it('takes the prices in force from the answer of the rows, never from one that comes late', async () => {
    const t = await credWorld();
    let late!: (value: unknown) => void;
    const first = new Promise((resolve) => (late = resolve));
    let calls = 0;
    t.client.on(`GET /v1/orgs/${t.org}/market-prices`, () => {
      calls += 1;
      return calls === 1 ? first : market(1);
    });
    open(t, 'market-prices');
    await waitFor(() => expect(calls).toBe(1));
    rereadBilling();
    const rows = await screen.findByTestId('billing.list.market-prices.rows');
    expect(calls).toBe(2);
    const shown = rows.textContent;
    expect(shown).toContain('Processing power (previous rate)');
    await act(async () => late(market(2)));
    expect(screen.getByTestId('billing.list.market-prices.rows').textContent).toBe(shown);
  });

  it('shows no price of before once the prices could not be read again', async () => {
    const t = await credWorld();
    let failing = false;
    t.client.on(`GET /v1/orgs/${t.org}/market-prices`, () => {
      if (failing) throw new HubError('not_found', 404);
      return market(1);
    });
    open(t, 'market-prices');
    await screen.findByTestId('billing.list.market-prices.rows');
    failing = true;
    rereadBilling();
    expect(await screen.findByTestId('billing.list.failed')).toHaveAttribute('data-code', 'not_found');
    expect(screen.queryByTestId('billing.list.market-prices.rows')).toBeNull();
    failing = false;
    fireEvent.click(screen.getByTestId('billing.list.reload'));
    expect(await screen.findByTestId('billing.list.market-prices.rows')).toBeVisible();
  });

  it('lists every market price with its source, and says so when none is there or the list does not load', async () => {
    const t = await credWorld();
    const price = (at: number) => ({
      price_id: at + 1,
      resource: 'vcpu',
      unit: 'vcpu_hour',
      price_usd: '0.5',
      source: { provider: 'P', product: 'Q', region: 'R', url: 'https://example.com/p' },
      read_on: '2026-12-02',
      valid_from: T,
      created_at: T,
    });
    const in_force = { vcpu: 1, memory: null, disk: null, egress: null, mac: null };
    let answer: () => unknown = () => ({
      currency: 'USD',
      prices: [price(0), price(1)],
      in_force,
      next_before: null,
      total: 2,
    });
    t.client.on(`GET /v1/orgs/${t.org}/market-prices`, () => answer());
    open(t, 'market-prices');
    const rows = await screen.findByTestId('billing.list.market-prices.rows');
    await waitFor(() => expect(rows).toHaveTextContent('Processing power (previous rate)'));
    expect(within(rows).getAllByRole('link')[0]).toHaveAttribute('href', 'https://example.com/p');
    cleanup();
    answer = () => ({ currency: 'USD', prices: [], in_force, next_before: null, total: 0 });
    open(t, 'market-prices');
    expect(await screen.findByTestId('billing.list.market-prices.empty')).toHaveTextContent('No market prices yet.');
    cleanup();
    answer = () => {
      throw new HubError('not_found', 404);
    };
    open(t, 'market-prices');
    expect(await screen.findByTestId('billing.list.failed')).toHaveAttribute('data-code', 'not_found');
  });
});

describe('credit badge', () => {
  it('shows the balance, the used-up credit, nothing while inactive, and refreshes', async () => {
    const t = await credWorld();
    let answer: () => unknown = () => BILLING;
    t.client.on(`GET /v1/orgs/${t.org}/billing`, () => answer());
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mount(t, [{ path: '/', element: <CreditBadge /> }], '/');
    expect(screen.queryByTestId('credit.badge')).toBeNull();
    act(() => setActiveOrg(t.store, t.org));
    expect(await screen.findByTestId('credit.badge')).toHaveTextContent('Credit $4.55');
    answer = () => ({ ...BILLING, exhausted: true, balance_micro_usd: -10 });
    await act(async () => {
      vi.advanceTimersByTime(REFRESH_MS);
    });
    expect(await screen.findByTestId('credit.badge')).toHaveTextContent('Credit used up');
    expect(screen.getByTestId('credit.badge')).toHaveAttribute('data-exhausted', 'yes');
    answer = () => ({ ...BILLING, billing_active: false });
    await act(async () => {
      vi.advanceTimersByTime(REFRESH_MS);
    });
    await vi.waitFor(() => expect(screen.queryByTestId('credit.badge')).toBeNull());
    answer = () => {
      throw new HubError('not_found', 404);
    };
    await act(async () => {
      vi.advanceTimersByTime(REFRESH_MS);
    });
    expect(screen.queryByTestId('credit.badge')).toBeNull();
    act(() => setActiveOrg(t.store, null));
  });
});

describe('task costs', () => {
  const session = (id: string) => ({ session_id: id, ...totals });

  it('shows the charges per session, nothing to show, failures and reloads', async () => {
    const t = await credWorld();
    let answer: () => unknown = () => ({
      sessions: [session('0190f000-0000-7000-8000-00000000aaaa')],
      total_micro_usd: 448_200,
      next_before: null,
    });
    t.client.on('GET /v1/tasks/task-1/charges', () => answer());
    mount(t, [{ path: '/', element: <ChargesTab orgId={t.org} taskId="task-1" /> }], '/');
    expect(await screen.findByTestId('charges.total')).toHaveTextContent('Total $0.45');
    expect(screen.getByTestId('charges.sessions')).toHaveTextContent(
      'Session 0190f000: model $0.45 (1,100,000 tokens), runtime $0.0030 (30 s)',
    );
    expect(screen.queryByTestId('charges.truncated')).toBeNull();
    answer = () => ({ sessions: [], total_micro_usd: 0, next_before: null });
    fireEvent.click(screen.getByTestId('charges.reload'));
    expect(await screen.findByTestId('charges.empty')).toBeVisible();
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    fireEvent.click(screen.getByTestId('charges.reload'));
    expect(await screen.findByTestId('charges.load-failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('reads and shows the ten newest sessions alone, with one link to the list of all', async () => {
    const t = await credWorld();
    const ten = Array.from({ length: 10 }, (_, n) => session(`s${n}000000`));
    t.client.on('GET /v1/tasks/task-1/charges', () => ({ sessions: ten, total_micro_usd: 900, next_before: 'c1' }));
    mount(t, [{ path: '/', element: <ChargesTab orgId={t.org} taskId="task-1" /> }], '/');
    expect(await screen.findByTestId('charges.total')).toHaveTextContent('Total $0.0009');
    expect(screen.getAllByTestId('charges.sessions.item')).toHaveLength(10);
    // the hub does not name the number of the sessions: the link names none
    const all = screen.getByTestId('charges.sessions.overview.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/task-1/charges`);
    expect(t.client.of('GET /v1/tasks/task-1/charges').map((call) => call.target)).toEqual([
      '/v1/tasks/task-1/charges?people=10&limit=10',
    ]);
  });

  it('keeps the figures of the newest read when an older answer arrives last', async () => {
    const t = await credWorld();
    const page = (id: string, micro: number, total: number) => ({
      sessions: [session(id)],
      total_micro_usd: micro,
      next_before: 'c1',
      total,
    });
    const waiting: ((answer: unknown) => void)[] = [];
    t.client.on('GET /v1/tasks/task-1/charges', () => new Promise((resolve) => waiting.push(resolve)));
    mount(t, [{ path: '/', element: <ChargesTab orgId={t.org} taskId="task-1" /> }], '/');
    fireEvent.click(screen.getByTestId('charges.reload'));
    await waitFor(() => expect(waiting).toHaveLength(2));
    waiting[1]!(page('s2000000', 900, 12));
    expect(await screen.findByTestId('charges.total')).toHaveTextContent('Total $0.0009');
    await act(async () => {
      waiting[0]!(page('s1000000', 448_200, 11));
      await new Promise((resolve) => setTimeout(resolve));
    });
    expect(screen.getByTestId('charges.total')).toHaveTextContent('Total $0.0009');
    expect(screen.getByTestId('charges.sessions.overview.show-all')).toHaveTextContent('Show all 12');
    expect(screen.getByTestId('charges.sessions')).toHaveTextContent('Session s2000000');
  });

  it('links to the list when the newest page holds no session but older ones exist', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/tasks/task-1/charges', () => ({ sessions: [], total_micro_usd: 900, next_before: 'c1' }));
    mount(t, [{ path: '/', element: <ChargesTab orgId={t.org} taskId="task-1" /> }], '/');
    expect(await screen.findByTestId('charges.sessions.overview.show-all')).toBeVisible();
    expect(screen.queryByTestId('charges.empty')).toBeNull();
  });

  it('says when a hub without paging cut the list', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/tasks/task-1/charges', (_body, target) => {
      if (String(target).includes('?')) throw new HubError('request_invalid', 400);
      return { sessions: [session('s1000000')], total_micro_usd: 1, truncated: true };
    });
    mount(t, [{ path: '/', element: <ChargesTab orgId={t.org} taskId="task-1" /> }], '/');
    expect(await screen.findByTestId('charges.truncated')).toHaveTextContent('only part of the sessions');
    expect(screen.getByTestId('charges.sessions')).toHaveTextContent('Session s1000000');
  });
});

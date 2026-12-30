// U-WEB-ui-subscriptions (KOR-68, rule E-30; calm pages ADR-796): the overview `/subscriptions` – the figures first
// (net free and usable now of DFX Workspace, the next release), the totals of every category, the one way to the list
// with the hub's number of subscriptions, then the charts open (ADR-796 section 8; `?charts=1` of older links
// harmless) –, how many wait for the reader with the way to exactly them, and the switch "Fable" in the address. It
// holds no list and reads none (ADR-796 section 13): an address that named something of it leads to `/subscriptions/all`,
// whose rows (every state in a word, the login a subscription asks for, one of the second provider) are the
// second part of this file; its search, orders and filters are the subject of `subscriptions.test.tsx`.
// Every figure comes from the fake `GET /v1/me/subscriptions/summary` and `GET /v1/me/attention/summary`.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Prefs } from '../../src/core/account/prefs';
import { type CollapseLocks, prefsCollapseLocks } from '../../src/core/calm/collapse';
import { HubError } from '../../src/core/net/signedFetch';
import { notificationTarget } from '../../src/core/notifications/text';
import { setLog } from '../../src/core/store/slices/orgs';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/credentials/subscriptions';
import { CollapseLocksProvider } from '../../src/ui/calm/collapse';
import { OrgSubscriptionsScreen } from '../../src/ui/screens/subscriptions/OrgSubscriptionsScreen';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { orgWorld as adminWorld } from '../core/credentials/org-hub';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { actors, T0 } from '../core/log/world';
import {
  account as sub,
  answer,
  asked,
  assertServedOrder,
  assertServedPair,
  factor,
  figure,
  headline,
  part,
  preview,
  ranked,
  requests as named,
  section,
  SUMMARY,
  unchecked,
  variant,
  withoutCounts,
} from '../core/subscriptions/answer';
import { sealedAddress } from './addresses-world';
import { mount } from './chat-world';
import { operatorOf } from './operator-world';

const NOW = T0 + 10 * 60_000;
const H = 3600_000;
const FRESH = NOW - 5 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
const LIST = 'GET /v1/me/subscriptions';
const ACROSS = 'GET /v1/me/attention/summary';
const POOL = { pool: true, orgs: [] };
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-/;
const id = (n: number) => `0190f000-0000-7000-8000-0000000008${String(n).padStart(2, '0')}`;
const SHARED = id(90);

const item = (n: number, overrides: Record<string, unknown> = {}) => ({
  id: id(n),
  owner_id: 'x',
  primary: false,
  version: 1,
  epoch: 1,
  created_at: iso(FRESH),
  // the later the number, the earlier the last change: the list of `n` ascending is the hub's order (`owner_records`:
  // newest change first, then the ID descending)
  updated_at: iso(FRESH - n),
  reading: null,
  ...overrides,
});

/** A reading of the list as a device reports it, at `FRESH` (the `measured_at` of the hub's row), without windows. */
const read = (unreadable = false) => ({ fetched_at: iso(FRESH), device_id: null, unreadable, windows: [] });

const PAGES = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/all', element: <SubscriptionsAllScreen /> },
  { path: '/subscriptions/orgs', element: <OrgSubscriptionsScreen /> },
  { path: '/subscriptions/access', element: <p data-testid="settings">settings</p> },
];

async function world(): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  return t;
}

async function serve(t: CredWorld, n: number, name: string, extra: Record<string, unknown> = {}) {
  const record = await storedRecord(t, KIND, { ...SUBSCRIPTION, name, use: POOL, ...extra }, { id: id(n) });
  t.client.on(`GET /v1/subscriptions/${id(n)}`, () => ({ owner_id: t.me.id, primary: false, record }));
}

/** Twelve own subscriptions – the first used up, the others with 10 %, 20 % … left – and one of another owner; the
 *  hub's order "least free" is the order of the list. With "Fable" the first one is usable and the total differs. */
async function manyWorld(): Promise<CredWorld> {
  const t = await world();
  const numbers = Array.from({ length: 12 }, (_, index) => index + 1);
  // the operator sealed the address of its pool's subscription for the members of the organization, which the hub
  // returns with the row (ADR-1892 section 6c)
  const address = await sealedAddress(t.store, t.org, SHARED, 'pool-seat@example.com');
  t.client.on(LIST, () => ({
    subscriptions: numbers.map((n) => item(n)),
    shared: [{ id: SHARED, via: POOL, reading: null, address }],
  }));
  for (const n of numbers) await serve(t, n, `Seat ${String(n).padStart(2, '0')}`);
  const subs = (fable: boolean) => [
    sub(id(1), { measured_at: iso(FRESH), state: 'exhausted', figure: figure(fable ? 5 : 0, fable, NOW + 1.5 * H) }),
    sub(SHARED, {
      source: 'shared',
      measured_at: iso(FRESH),
      state: 'usable',
      figure: figure(23.5, true, NOW + 2 * H),
    }),
    ...numbers
      .slice(1)
      .map((n) => sub(id(n), { measured_at: iso(FRESH), state: 'usable', figure: figure(n * 5, true, NOW + n * H) })),
  ];
  const workspace = (fable: boolean) =>
    section(
      'workspace',
      subs(fable).map((found) => part(String(found.key), 10)),
      {
        headline: headline(fable ? 12.5 : 48.8, 13, FRESH),
        counted: 13,
        usable: fable ? 13 : 12,
        next_release: fable ? null : iso(NOW + 1.5 * H),
      },
    );
  // kept as it was, no answer the hub sends (`unchecked`): its rows carry no factors, every part is 10 %, the headline
  // is not their mean, the shared one stands among the own ones and both orders are the order of the rows; the tests
  // of this world read the hub's figures as they are, written before the check of `answer`. The order of the own
  // records is the hub's (`assertServedOrder`).
  const orders = (fable: boolean) => {
    const keys = subs(fable).map((found) => found.key);
    return { least_free: ranked(keys), usable_again: ranked(keys) };
  };
  t.client.on(SUMMARY, () =>
    unchecked(
      NOW,
      variant(NOW, subs(false), { sections: [workspace(false)], orders: orders(false) }),
      variant(NOW, subs(true), { sections: [workspace(true)], orders: orders(true) }),
    ),
  );
  await assertServedOrder(t.client);
  return t;
}

const TEAM_GPT = 'team-gpt@example.com';

/** The hub's counters over every organization, with its number of the subscriptions that wait for the reader: the own
 *  ones and, for an admin, those of the organizations (`subscription_requests`, ADR-1892), and the latter alone
 *  (`org_subscription_requests`; undefined: an older hub, which sends no such field). */
const COUNTERS = {
  needs_decision: 0,
  needs_decision_mine: 0,
  blocked: 0,
  working: 0,
  done_since: 0,
  open_working: 0,
  open_waiting: 0,
  open_no_agent: 0,
  closed_since: 0,
  open_answer: 0,
  open_person: 0,
  open_merge: 0,
  open_decision: 0,
  open_stuck: 0,
  open_paused: 0,
  open_pull: 0,
  open_result: 0,
  open_todo: 0,
  open_total: 0,
};
const across = (t: CredWorld, requests: number, orgs: number | undefined = 0) =>
  t.client.on(ACROSS, () => ({
    total: COUNTERS,
    orgs: [{ org_id: t.org, summary: COUNTERS }],
    subscription_requests: requests,
    ...(orgs !== undefined && { org_subscription_requests: orgs }),
  }));

/** `count` own subscriptions wait for the reader: the summary the world serves names them (`owner_requests`), and the
 *  hub's counters hold them. */
const asking = (t: CredWorld, count: number) => {
  across(t, count);
  const served = t.client.routes.get(SUMMARY)!;
  const keys = Array.from({ length: count }, (_, index) => id(index + 1));
  t.client.on(SUMMARY, async (body: unknown, target: string) => ({
    ...((await served(body, target)) as object),
    owner_requests: named(keys),
  }));
};

/** The reads of the list and of its records: none may come from the overview. */
const listReads = (t: CredWorld) => [
  ...t.client.of(LIST),
  ...t.client.calls.filter((call) => call.target.startsWith('/v1/subscriptions/')),
];

/** Waits until the list stands with its records opened: the page stands before (within 100 ms),
 *  the names follow (`subscriptions.opening`). */
async function listed(): Promise<void> {
  await screen.findByTestId('subscriptions.all.rows');
  await waitFor(() => expect(screen.queryByTestId('subscriptions.opening')).toBeNull());
}

const figureOf = (name: string) => screen.getByTestId(`subscriptions.overview.figure.${name}`);
/** The rows of the list `/subscriptions/all`, in their order. */
const rows = () => [
  ...(screen.queryByTestId('subscriptions.all.rows')?.querySelectorAll<HTMLElement>('li[data-key]') ?? []),
];
const keys = () => rows().map((node) => node.dataset.key);
const row = (key: string) => rows().find((node) => node.dataset.key === key)!;
/** Opens the row menu of a row. */
const openMenu = (key: string) => fireEvent.click(within(row(key)).getByTestId('subscriptions.row.actions.more'));
/** Each element follows the one before it in the document. */
const inOrder = (...nodes: HTMLElement[]) =>
  nodes.slice(1).every((node, index) => nodes[index]!.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
const address = (router: ReturnType<typeof mount>['router']) =>
  `${router.state.location.pathname}${router.state.location.search}`;
/** Nothing of the list: no row, no search, no order, no row menu, no way to add one beside the figures. */
const noList = () => {
  for (const testId of [
    'subscriptions.list.card',
    'subscriptions.list',
    'subscriptions.all.rows',
    'subscriptions.account',
    'subscriptions.search',
    'subscriptions.all.sort',
    'subscriptions.row.actions.more',
    'subscriptions.overview.show-all',
    'subscriptions.details',
  ])
    expect(screen.queryByTestId(testId)).toBeNull();
  expect(screen.queryByRole('searchbox')).toBeNull();
  expect(screen.queryByRole('table', { name: 'The subscriptions with the least left' })).toBeNull();
};

beforeEach(() => vi.useFakeTimers({ now: NOW, toFake: ['Date'] }));
afterEach(() => vi.useRealTimers());

describe('My subscriptions: the overview', () => {
  it('keeps the charts a collapsible section: closed by hand and locked, across a reload, the figures in sight', async () => {
    const t = await manyWorld();
    const storage = new Map<string, string>();
    const locksOf = () =>
      prefsCollapseLocks(
        new Prefs({
          getItem: (key) => storage.get(key) ?? null,
          setItem: (key, value) => void storage.set(key, value),
          removeItem: (key) => void storage.delete(key),
        }),
        'user-test',
      );
    const pages = (locks: CollapseLocks) =>
      PAGES.map((page) => ({
        ...page,
        element: <CollapseLocksProvider value={locks}>{page.element}</CollapseLocksProvider>,
      }));
    mount(t, pages(locksOf()), '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    const section = await screen.findByTestId('subscriptions.charts.section');
    // calm figures: open as the owner decided (2026-12-11), under a heading of its own, with its lock
    expect(section).toHaveAttribute('data-open', 'true');
    expect(section).toHaveAttribute('data-attention', 'false');
    expect(screen.getByRole('heading', { level: 3, name: 'Net free over time and token use per hour' })).toBeVisible();
    fireEvent.click(screen.getByTestId('subscriptions.charts.section.toggle'));
    expect(section).toHaveAttribute('data-open', 'false');
    expect(screen.queryByTestId('subscriptions.history')).toBeNull();
    // the figures and the way to the list stay
    expect(figureOf('free')).toBeVisible();
    expect(screen.getByTestId('subscriptions.all.link')).toBeVisible();
    fireEvent.click(screen.getByTestId('subscriptions.charts.section.lock'));
    expect(locksOf().pin('subscriptions.charts')).toBe('closed');
    cleanup();
    // a reload: still closed and locked; the chevron does nothing until it is unlocked
    mount(t, pages(locksOf()), '/subscriptions');
    const again = await screen.findByTestId('subscriptions.charts.section');
    expect(again).toHaveAttribute('data-open', 'false');
    expect(screen.getByTestId('subscriptions.charts.section.toggle')).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(screen.getByTestId('subscriptions.charts.section.toggle'));
    expect(again).toHaveAttribute('data-open', 'false');
    fireEvent.click(screen.getByTestId('subscriptions.charts.section.lock'));
    fireEvent.click(screen.getByTestId('subscriptions.charts.section.toggle'));
    expect(again).toHaveAttribute('data-open', 'true');
    expect(await screen.findByTestId('subscriptions.history')).toBeVisible();
  });

  it('opens with the figures, the one way to the list and the charts, and holds no list', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, '/subscriptions');
    const figures = await screen.findByTestId('subscriptions.overview.figures');
    // the prototype's summary: the hub's free share of the workspace as the head figure
    expect(figureOf('free')).toHaveTextContent(/48\.8% free$/);
    // "Fable only", the time of the figures and "Who used how much" are the tools of the card "Model availability"
    const usage = screen.getByTestId('subscriptions.usage.link');
    const head = within(screen.getByTestId('subscriptions.availability.head'));
    expect(head.getByTestId('subscriptions.fable')).toBeVisible();
    expect(head.getByTestId('subscriptions.availability.at')).toHaveAttribute('data-variant', 'relative');
    expect(within(screen.getByTestId('subscriptions.head')).queryByTestId('subscriptions.fable')).toBeNull();
    expect(screen.getByTestId('subscriptions.availability')).toContainElement(usage);
    expect(screen.getAllByTestId('subscriptions.usage.link')).toHaveLength(1);
    // the card: its summary, one row per category of the hub's summary, the charts
    const availability = screen.getByTestId('subscriptions.availability');
    expect(availability).toContainElement(figures);
    expect(within(availability).getByTestId('subscriptions.sections')).toBeInTheDocument();
    // the charts open at once, without a click and without a parameter (owner, 2026-12-11)
    const charts = screen.getByTestId('subscriptions.charts');
    expect(screen.getByRole('region', { name: 'Net free over time and token use per hour' })).toBe(charts);
    expect(within(charts).getByTestId('subscriptions.history')).toBeVisible();
    expect(within(charts).getByTestId('subscriptions.hours')).toBeVisible();
    // one row above both with the range and the preview (owner, 2026-12-11), then the two charts one below the
    // other at every width (ADR-1189 §11): children of one column, no grid and no breakpoint that sets them apart
    const controls = within(charts).getByTestId('subscriptions.charts.controls');
    expect(within(controls).getByRole('radiogroup', { name: 'Time range' })).toBeVisible();
    expect(within(controls).getByTestId('subscriptions.preview.switch')).toBeVisible();
    expect(
      inOrder(
        controls,
        within(charts).getByTestId('subscriptions.history'),
        within(charts).getByTestId('subscriptions.hours'),
      ),
    ).toBe(true);
    expect([...charts.children].map((child) => (child as HTMLElement).dataset.testid)).toEqual([
      'subscriptions.charts.controls',
      'subscriptions.history',
      'subscriptions.hours',
    ]);
    expect(charts).toHaveClass('flex', 'flex-col');
    expect(charts.className).not.toMatch(/grid|flex-row|\b(sm|md|lg|xl):/);
    expect(within(charts).getAllByRole('radiogroup', { name: 'Time range' })).toHaveLength(1);
    expect(screen.queryByTestId('subscriptions.charts.toggle')).toBeNull();
    // the one way to the list, named by the hub's number of subscriptions, between the totals and the charts; the list
    // itself is a page of its own (ADR-796 section 13)
    const link = screen.getByTestId('subscriptions.all.link');
    expect(link).toHaveTextContent(/^Show all 13 subscriptions$/);
    expect(link).toHaveAttribute('data-total', '13');
    expect(link).toHaveAttribute('href', '/subscriptions/all');
    expect(inOrder(figures, screen.getByTestId('subscriptions.sections'), link, charts)).toBe(true);
    noList();
    expect(screen.queryByTestId('subscriptions.add')).toBeNull();
    // the totals stand open: no category opens to single subscriptions here
    expect(screen.getByTestId('subscriptions.section.total')).toHaveTextContent('13 subscriptions');
    expect(screen.getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 12 of 13');
    expect(screen.queryByTestId('subscriptions.section.toggle')).toBeNull();
    expect(address(router)).toBe('/subscriptions');
    fireEvent.click(link);
    expect(address(router)).toBe('/subscriptions/all');
    await listed();
    expect(keys()).toHaveLength(13);
  });

  it('lives from the figures of the hub alone: neither the list nor a record is read', async () => {
    const t = await manyWorld();
    // the list would fail: the overview does not ask for it, so it stands all the same
    t.client.on(LIST, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    await act(() => new Promise<void>((done) => setTimeout(done, 50)));
    expect(listReads(t)).toEqual([]);
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    // the (i) of a total names no subscription: it says the rule and the counts only
    const why = screen.getByTestId('subscriptions.section.why');
    why.focus();
    fireEvent.click(why);
    const sheet = screen.getByTestId('subscriptions.section.why.sheet');
    expect(sheet.textContent).not.toMatch(UUID);
    expect(listReads(t)).toEqual([]);
  });

  it('names how many wait for the reader and leads straight to exactly them', async () => {
    const t = await manyWorld();
    asking(t, 4);
    // the number of the tile is another read of the hub, so it may differ for a moment: it changes neither the number
    // of the hint nor whether an organization's subscription waits
    across(t, 5);
    const { router } = mount(t, PAGES, '/subscriptions');
    const link = await screen.findByTestId('subscriptions.waiting.link');
    expect(link).toHaveTextContent(/^Action needed: 4$/);
    expect(link).toHaveAttribute('data-total', '4');
    expect(link).toHaveAttribute('href', '/subscriptions/all?waiting=1');
    // directly below the heading, before the card, in red
    expect(link).toHaveClass('text-red-800');
    expect(screen.queryByTestId('subscriptions.waiting.orgs')).toBeNull();
    expect(
      inOrder(screen.getByTestId('subscriptions.head'), link, await screen.findByTestId('subscriptions.availability')),
    ).toBe(true);
    fireEvent.click(link);
    expect(address(router)).toBe('/subscriptions/all?waiting=1');
    expect(await screen.findByTestId('subscriptions.all.title')).toHaveTextContent('Waiting for your login or check');
  });

  it('names nobody waiting while the hub counts none', async () => {
    const t = await manyWorld();
    asking(t, 0);
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    await waitFor(() => expect(t.client.of(ACROSS).length).toBeGreaterThan(0));
    await act(() => new Promise<void>((done) => setTimeout(done, 20)));
    expect(screen.queryByTestId('subscriptions.waiting.link')).toBeNull();
  });

  it('asks the hub for the numbers once when shown, and again when a subscription starts asking', async () => {
    const t = (await adminWorld()).t as CredWorld;
    setPhase(t.store, 'unlocked');
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [sub(id(1))])));
    asking(t, 0);
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    // longer than the throttle of the counters (`SUMMARY_MS`), behind which a second read would follow
    await act(() => new Promise<void>((done) => setTimeout(done, 1200)));
    expect(t.client.of(ACROSS)).toHaveLength(1);
    asking(t, 1);
    across(t, 2, 1);
    act(() =>
      t.store.update('notifications', (notifications) => ({
        ...notifications,
        rows: {
          ...notifications.rows,
          signal: {
            notification_id: 'signal',
            kind: 'subscription.attention',
            created_at: '2099-01-01T00:00:00.000Z',
          } as never,
        },
      })),
    );
    await waitFor(() => expect(screen.getByTestId('subscriptions.waiting.link')).toHaveAttribute('data-total', '1'), {
      timeout: 3000,
    });
    expect(await screen.findByTestId('subscriptions.waiting.orgs', {}, { timeout: 3000 })).toBeVisible();
    expect(t.client.of(ACROSS)).toHaveLength(2);
  });

  /** The summary fails; the counters of the tile say that `requests` wait, `orgs` of them an organization's. */
  const failing = (t: CredWorld, requests: number, orgs?: number) => {
    across(t, requests, orgs);
    const good = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, () => {
      // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
      throw new HubError('unavailable', 200);
    });
    return () => t.client.on(SUMMARY, good);
  };
  /** What stands while the figures failed: the reason, the way to the list without a number, the way to add one. */
  const withoutFigures = async () => {
    const failed = await screen.findByTestId('subscriptions.load-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The subscriptions could not be loaded');
    const link = screen.getByTestId('subscriptions.all.link');
    expect(link).toHaveTextContent(/^Go to the list of subscriptions$/);
    expect(link).toHaveAttribute('href', '/subscriptions/all');
    expect(link).not.toHaveAttribute('data-total');
    expect(screen.getByTestId('subscriptions.add')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.availability')).toBeNull();
    // the own ones are not known: neither a number nor a warning, whatever the tile counts
    expect(screen.queryByTestId('subscriptions.waiting.link')).toBeNull();
  };

  it('keeps the way to the list and to add one while the figures failed, without a number and a warning', async () => {
    const t = await manyWorld();
    const repair = failing(t, 2, 0);
    mount(t, PAGES, '/subscriptions');
    await withoutFigures();
    await waitFor(() => expect(t.client.of(ACROSS).length).toBeGreaterThan(0));
    await act(() => new Promise<void>((done) => setTimeout(done, 20)));
    expect(screen.queryByTestId('subscriptions.waiting')).toBeNull();
    expect(screen.queryByTestId('subscriptions.orgs.link')).toBeNull();
    repair();
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    expect(await screen.findByTestId('subscriptions.availability')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    // each way stands once again, with the hub's number
    expect(screen.getByTestId('subscriptions.all.link')).toHaveAttribute('data-total', '13');
    expect(screen.queryByTestId('subscriptions.add')).toBeNull();
  });

  /** The clock of the minute refresh is the test's; real time passes for the answers. */
  const byMinutes = () => {
    vi.useRealTimers();
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
  };
  const settled = () => act(() => new Promise<void>((done) => setTimeout(done, 50)));
  const minute = async () => {
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await settled();
  };

  it('keeps the figures after a failed refresh, but no number and no warning of them, until the next good one', async () => {
    byMinutes();
    const t = await manyWorld();
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body: unknown, target: string) => {
      const found = (await served(body, target)) as { readonly general: { readonly sections: readonly object[] } };
      const sections = found.general.sections.map((section) => ({ ...section, asking: 4 }));
      return { ...found, general: { ...found.general, sections } };
    });
    asking(t, 4);
    mount(t, PAGES, '/subscriptions');
    const known = () => {
      expect(screen.getByTestId('subscriptions.waiting.link')).toHaveAttribute('data-total', '4');
      expect(screen.getByTestId('subscriptions.section.asking')).toHaveTextContent('action needed: 4');
      expect(screen.getByTestId('subscriptions.all.link')).toHaveAttribute('data-total', '13');
      expect(screen.queryByTestId('subscriptions.add')).toBeNull();
      expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    };
    await screen.findByTestId('subscriptions.overview.figures');
    await settled();
    known();
    const charts = screen.getByTestId('subscriptions.charts.section');
    fireEvent.click(screen.getByTestId('subscriptions.charts.section.toggle'));
    expect(charts).toHaveAttribute('data-open', 'false');
    const old = () => {
      // the figures of the earlier read with their time; nothing of them asks for an action or counts the list
      expect(figureOf('free')).toHaveTextContent('48.8%');
      expect(screen.getByTestId('subscriptions.availability.at')).toBeVisible();
      expect(screen.queryByTestId('subscriptions.waiting')).toBeNull();
      expect(screen.queryByTestId('subscriptions.section.asking')).toBeNull();
      const link = screen.getByTestId('subscriptions.all.link');
      expect(link).toHaveTextContent(/^Go to the list of subscriptions$/);
      expect(link).not.toHaveAttribute('data-total');
      expect(screen.getByTestId('subscriptions.add')).toHaveAttribute('href', '/subscriptions/manage');
      expect(charts).toHaveAttribute('data-open', 'false');
    };
    const repair = failing(t, 4, 0);
    await minute();
    expect(screen.getByTestId('subscriptions.load-failed')).toHaveAttribute('data-code', 'unavailable');
    old();
    // "Reload" takes the reason away at once, but the old numbers do not come back before the answer
    t.client.on(SUMMARY, () => new Promise(() => undefined));
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    await settled();
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    old();
    repair();
    await minute();
    known();
    // the section the reader closed stays closed through the failure and the recovery
    expect(charts).toHaveAttribute('data-open', 'false');
  });

  it('reads the figures alone for a holder of the role `operator` too: no list, no record, no name', async () => {
    const t = await manyWorld();
    asking(t, 4);
    await operatorOf(t);
    // the figures wait for no list: one that cannot be read changes nothing
    t.client.on(LIST, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, PAGES, '/subscriptions');
    expect(await screen.findByTestId('subscriptions.waiting.link')).toHaveAttribute('data-total', '4');
    expect(screen.getByTestId('subscriptions.all.link')).toHaveAttribute('data-total', '13');
    expect(figureOf('free')).toHaveTextContent('48.8%');
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    expect(listReads(t)).toEqual([]);
    const reads = t.client.of(SUMMARY);
    expect(reads.length).toBeGreaterThan(0);
    for (const { target } of reads) expect(new URLSearchParams(target.split('?')[1]).has('names')).toBe(false);
  });

  it('gives a reader without a subscription the ways as well once a refresh failed, and no claim about now', async () => {
    byMinutes();
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [])));
    mount(t, PAGES, '/subscriptions');
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.all.link')).toBeNull();
    const repair = failing(t, 0, 0);
    await minute();
    await withoutFigures();
    expect(screen.queryByTestId('subscriptions.empty')).toBeNull();
    // what has a read of its own stays
    expect(screen.getByTestId('subscriptions.hours')).toBeVisible();
    repair();
    await minute();
    expect(screen.getByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    expect(screen.queryByTestId('subscriptions.all.link')).toBeNull();
    expect(screen.getByTestId('subscriptions.add')).toBeVisible();
  });

  it("takes the warning of an organization's away while its number cannot be read again, never the way there", async () => {
    byMinutes();
    const { t } = await adminWorld();
    setPhase(t.store, 'unlocked');
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [sub(id(1))])));
    across(t as CredWorld, 1, 1);
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    expect(await screen.findByTestId('subscriptions.waiting.orgs')).toBeVisible();
    t.client.on(ACROSS, () => {
      throw new HubError('unavailable', 503);
    });
    // the counters have a round and a throttle of their own (`OTHER_ORGS_MS`, `SUMMARY_MS`)
    await minute();
    const plain = await screen.findByTestId('subscriptions.orgs.link', {}, { timeout: 3000 });
    expect(plain).toHaveAttribute('href', '/subscriptions/orgs');
    expect(screen.queryByTestId('subscriptions.waiting.orgs')).toBeNull();
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    across(t as CredWorld, 1, 1);
    await minute();
    expect(await screen.findByTestId('subscriptions.waiting.orgs', {}, { timeout: 3000 })).toBeVisible();
    expect(screen.queryByTestId('subscriptions.orgs.link')).toBeNull();
  });

  it("warns of no organization's any more once the reader is no admin, whatever was read before", async () => {
    const { t } = await adminWorld();
    setPhase(t.store, 'unlocked');
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [sub(id(1))])));
    across(t as CredWorld, 1, 1);
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    expect(await screen.findByTestId('subscriptions.waiting.orgs')).toBeVisible();
    // the role ends; the hub is not asked for its number again yet
    await t.world.admitUser(t.ada, (await actors('cara'))[0]!, 'admin');
    await t.world.batch(t.ada, [{ type: 'role', subject: t.me.id, role: 'member' }]);
    act(() => setLog(t.store, t.org, t.world.log!));
    expect(screen.queryByTestId('subscriptions.waiting.orgs')).toBeNull();
    expect(screen.queryByTestId('subscriptions.orgs.link')).toBeNull();
    expect(t.client.of(ACROSS)).toHaveLength(1);
  });

  it('keeps a failure while the first part of new figures leaves the complete ones shown', async () => {
    byMinutes();
    const t = await manyWorld();
    asking(t, 4);
    const complete = t.client.routes.get(SUMMARY)!;
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    await settled();
    failing(t, 4, 0);
    await minute();
    const old = () => {
      expect(figureOf('free')).toHaveTextContent('48.8%');
      expect(screen.getByTestId('subscriptions.load-failed')).toHaveAttribute('data-code', 'unavailable');
      expect(screen.queryByTestId('subscriptions.waiting')).toBeNull();
      expect(screen.getByTestId('subscriptions.all.link')).not.toHaveAttribute('data-total');
    };
    old();
    // the next read brings a course in two pages; the second one is still out
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    let pages = 0;
    t.client.on(SUMMARY, async (body: unknown, target: string) => {
      const found = (await complete(body, target)) as object;
      pages += 1;
      if (pages === 1) return { ...found, history_page: { next: 'second', counted: 0, total: 1 } };
      await held;
      return { ...found, history_page: { next: null, counted: 1, total: 1 } };
    });
    await minute();
    expect(pages).toBe(2);
    old();
    release();
    await settled();
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    expect(screen.getByTestId('subscriptions.waiting.link')).toHaveAttribute('data-total', '4');
  });

  it('keeps the newer figures when an earlier read answers later, or fails later', async () => {
    byMinutes();
    const t = await manyWorld();
    asking(t, 1);
    const newer = t.client.routes.get(SUMMARY)!;
    asking(t, 4);
    const older = t.client.routes.get(SUMMARY)!;
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    await settled();
    const waiting = () => screen.getByTestId('subscriptions.waiting.link').dataset.total;
    expect(waiting()).toBe('4');
    for (const fails of [false, true]) {
      // the read of one minute stays open, that of the next one answers first
      let release: () => void = () => undefined;
      const held = new Promise<void>((done) => (release = done));
      t.client.on(SUMMARY, async (body: unknown, target: string) => {
        await held;
        // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
        if (fails) throw new HubError('unavailable', 200);
        return older(body, target);
      });
      await minute();
      t.client.on(SUMMARY, newer);
      await minute();
      expect(waiting()).toBe('1');
      release();
      await settled();
      expect(waiting()).toBe('1');
      expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    }
  });

  it.each([
    ['nothing waits', 0, 0, false],
    ["an organization's waits", 3, 1, true],
    ['an older hub names no number of them', 3, undefined, false],
  ])('keeps the way of an admin to the organizations while the figures failed: %s', async (_, total, orgs, red) => {
    const { t } = await adminWorld();
    setPhase(t.store, 'unlocked');
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [])));
    failing(t as CredWorld, total, orgs);
    mount(t, PAGES, '/subscriptions');
    await withoutFigures();
    const way = await screen.findByTestId(red ? 'subscriptions.waiting.orgs' : 'subscriptions.orgs.link');
    expect(way).toHaveAttribute('href', '/subscriptions/orgs');
    expect(way.classList.contains('text-red-800')).toBe(red);
    await waitFor(() => expect(t.client.of(ACROSS).length).toBeGreaterThan(0));
    await act(() => new Promise<void>((done) => setTimeout(done, 20)));
    expect(screen.queryByTestId(red ? 'subscriptions.orgs.link' : 'subscriptions.waiting.orgs')).toBeNull();
  });

  it('names no number an older hub does not count: plain links, no count of the rows in its place', async () => {
    const t = await manyWorld();
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body: unknown, target: string) =>
      withoutCounts((await served(body, target)) as Record<string, unknown>),
    );
    across(t, 4, undefined);
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    const link = screen.getByTestId('subscriptions.all.link');
    expect(link).toHaveTextContent(/^Go to the list of subscriptions$/);
    expect(link).not.toHaveAttribute('data-total');
    expect(screen.queryByTestId('subscriptions.section.total')).toBeNull();
    expect(screen.queryByTestId('subscriptions.section.asking')).toBeNull();
    // what that hub does count stays
    expect(screen.getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 12 of 13');
    const why = screen.getByTestId('subscriptions.section.why');
    fireEvent.click(why);
    expect(screen.queryByTestId('subscriptions.why.left')).toBeNull();
    await waitFor(() => expect(t.client.of(ACROSS).length).toBeGreaterThan(0));
    await act(() => new Promise<void>((done) => setTimeout(done, 20)));
    expect(screen.queryByTestId('subscriptions.waiting')).toBeNull();
  });

  it.each([
    ['only an own one', 1, ['own'], 0, '1', false],
    ['an own one and one of the organization', 2, ['own'], 1, '1', true],
    ['only one of the organization', 1, [], 1, null, true],
    // the tile is another read of the hub, which may count one more for a moment: no organization's waits
    ['an own one while the tile counts two', 2, ['own'], 0, '1', false],
    ['an own one, from a hub that does not count those of the organizations', 5, ['own'], undefined, '1', false],
    ['one of the organization, from a hub whose summary names no keys', 1, null, 1, null, true],
  ])('leads an admin to everything that waits: %s', async (_, total, own, orgsCount, shown, orgs) => {
    const { t } = await adminWorld();
    setPhase(t.store, 'unlocked');
    across(t as CredWorld, total, orgsCount);
    t.client.on(SUMMARY, () => {
      const found = variant(NOW, [sub(id(1)), sub(id(2))]);
      return own === null ? answer(NOW, found) : asked(NOW, own.length === 0 ? [] : [id(1)], found);
    });
    const { router } = mount(t, PAGES, '/subscriptions');
    const hint = await screen.findByTestId('subscriptions.waiting');
    await screen.findByTestId('subscriptions.overview.figures');
    await waitFor(() => expect(t.client.of(ACROSS).length).toBeGreaterThan(0));
    await waitFor(() => expect(within(hint).queryByTestId('subscriptions.waiting.orgs') !== null).toBe(orgs));
    const link = within(hint).queryByTestId('subscriptions.waiting.link');
    if (shown === null) expect(link).toBeNull();
    else {
      expect(link).toHaveAttribute('data-total', shown);
      expect(link).toHaveAttribute('href', '/subscriptions/all?waiting=1');
    }
    // the way to the organizations' ones stands once: in red while one waits, else plain beside the list
    expect(screen.queryByTestId('subscriptions.orgs.link') === null).toBe(orgs);
    // from the figures the hub gives already: neither list is read here
    expect(listReads(t as CredWorld)).toEqual([]);
    expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`)).toEqual([]);
    const way = within(hint).queryByTestId('subscriptions.waiting.orgs');
    if (way === null) return;
    expect(way).toHaveTextContent(/^Subscriptions of your organizations need action$/);
    expect(way).toHaveClass('text-red-800');
    fireEvent.click(way);
    expect(address(router)).toBe('/subscriptions/orgs');
    expect(await screen.findAllByTestId('orgsubs.row')).toHaveLength(3);
  });

  it.each([
    ['an active admin', {}, true],
    ['a plain member', { member: true }, false],
    ['an admin while the hub has the switch off', { on: false }, false],
  ])('offers both lists to %s without a subscription while nobody waits', async (_, options, offered) => {
    const { t } = await adminWorld(options);
    setPhase(t.store, 'unlocked');
    across(t as CredWorld, 0);
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [])));
    const { router } = mount(t, PAGES, '/subscriptions?fable=1');
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.waiting.link')).toBeNull();
    const link = screen.queryByTestId('subscriptions.all.link');
    if (!offered) {
      expect(link).toBeNull();
      return expect(screen.queryByTestId('subscriptions.orgs.link')).toBeNull();
    }
    expect(link).toHaveTextContent(/^Go to the list of subscriptions$/);
    expect(link).toHaveAttribute('href', '/subscriptions/all?fable=1');
    // the notices of the organization stand on its page, also while none of its subscriptions waits
    const orgs = screen.getByTestId('subscriptions.orgs.link');
    expect(orgs).toHaveTextContent(/^Subscriptions of your organizations$/);
    fireEvent.click(orgs);
    expect(address(router)).toBe('/subscriptions/orgs');
    expect(await screen.findByTestId('orgsubs.rotation')).toBeVisible();
  });

  it('says that it loads until the figures are there', async () => {
    const t = await manyWorld();
    const good = t.client.routes.get(SUMMARY)!;
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    t.client.on(SUMMARY, async (body: unknown, target: string) => {
      await held;
      return good(body, target);
    });
    mount(t, PAGES, '/subscriptions');
    expect(screen.getByTestId('subscriptions.loading')).toHaveTextContent('Loading the subscriptions…');
    expect(screen.queryByTestId('subscriptions.empty')).toBeNull();
    expect(screen.queryByTestId('subscriptions.all.link')).toBeNull();
    await act(async () => release());
    expect(await screen.findByTestId('subscriptions.all.link')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.loading')).toBeNull();
  });

  it.each([
    ['?waiting=1', '?waiting=1'],
    ['?waiting=1&fable=1', '?waiting=1&fable=1'],
    ['?sort=usable-again', '?sort=usable-again'],
    ['?list=1', ''],
    ['?list=1&charts=1&fable=1', '?fable=1'],
  ])('leads an old address of its list (%s) to the list with its parameters', async (old, search) => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, `/subscriptions${old}`);
    await screen.findByTestId('subscriptions.all.title');
    expect(address(router)).toBe(`/subscriptions/all${search}`);
    if (search.includes('sort'))
      expect(await screen.findByTestId('subscriptions.all.sort')).toHaveValue('usable-again');
    if (search.includes('fable')) expect(await screen.findByTestId('subscriptions.fable')).toBeChecked();
    // the charts of the overview were never read on the way
    expect(t.client.of('GET /v1/me/subscriptions/usage/hours')).toHaveLength(0);
  });

  it('opens the login an old address names (?login=<id>) at its new place at once', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, `/subscriptions?login=${id(2)}`);
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(2));
    await waitFor(() => expect(address(router)).toBe('/subscriptions/all'));
  });

  it('opens an old link with "?charts=1" as it is: the overview with its charts, the parameter harmless', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, '/subscriptions?charts=1&fable=1');
    expect(await screen.findByTestId('subscriptions.history')).toBeVisible();
    expect(screen.getByTestId('subscriptions.fable')).toBeChecked();
    noList();
    expect(address(router)).toBe('/subscriptions?charts=1&fable=1');
  });

  it('"Fable" switches every figure to the variant, in the address, and the way to the list keeps it', async () => {
    const t = await manyWorld();
    asking(t, 1);
    const { router } = mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    const fable = screen.getByTestId('subscriptions.fable');
    expect(fable).not.toBeChecked();
    // the other variant is read behind the shown one (SUB-VARIANT): the switch shows it at once once it is there
    await waitFor(() => expect(t.client.of(SUMMARY).some((call) => call.target.includes('variant=fable'))).toBe(true));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    fireEvent.click(fable);
    expect(address(router)).toBe('/subscriptions?fable=1');
    // the variant read behind the shown one (SUB-VARIANT): shown at once, and read again for the switch
    expect(t.client.of(SUMMARY).map((call) => new URLSearchParams(call.target.split('?')[1]).get('variant'))).toContain(
      'fable',
    );
    expect(figureOf('usable')).toHaveTextContent('13 of 13');
    expect(figureOf('free')).toHaveTextContent('12.5%');
    // no release in the variant: no line of it
    expect(screen.queryByTestId('subscriptions.overview.figure.release')).toBeNull();
    expect(await screen.findByTestId('subscriptions.waiting.link')).toHaveAttribute(
      'href',
      '/subscriptions/all?waiting=1&fable=1',
    );
    expect(screen.getByTestId('subscriptions.all.link')).toHaveAttribute('href', '/subscriptions/all?fable=1');
    fireEvent.click(screen.getByTestId('subscriptions.all.link'));
    expect(await screen.findByTestId('subscriptions.fable')).toBeChecked();
    await listed();
    expect(within(row(id(1))).getByTestId('subscriptions.account.state')).toHaveTextContent(/^usable$/);
    expect(within(row(id(1))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 5% free');
    expect(screen.getByTestId('subscriptions.all.back')).toHaveAttribute('href', '/subscriptions?fable=1');
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(address(router)).toBe('/subscriptions/all');
    expect(screen.getByTestId('subscriptions.all.back')).toHaveAttribute('href', '/subscriptions');
  });

  it('has neither usable ones nor a total without a category of DFX Workspace', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1)] }));
    await serve(t, 1, 'Look', { use: { pool: false, orgs: [] } });
    // kept as it was, no answer the hub sends (`unchecked`): without any section and line, which the hub sends for
    // the category of every row; the page must say "–" for the figures of DFX Workspace all the same
    t.client.on(SUMMARY, () =>
      unchecked(NOW, variant(NOW, [sub(id(1), { category: 'view' })], { sections: [], preview: preview(NOW) })),
    );
    await assertServedOrder(t.client);
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    // one subscription: the way to the list in the singular
    expect(screen.getByTestId('subscriptions.all.link')).toHaveTextContent(/^Show 1 subscription$/);
    expect(screen.queryByTestId('subscriptions.overview.figure.usable')).toBeNull();
    expect(figureOf('free')).toHaveTextContent(/–$/);
    expect(screen.queryByTestId('subscriptions.overview.figure.release')).toBeNull();
  });

  it('speaks German, with the percentages of the locale and one name for the page', async () => {
    const t = await manyWorld();
    asking(t, 3);
    mount(t, PAGES, '/subscriptions', 'de');
    await screen.findByTestId('subscriptions.overview.figures');
    expect(screen.getByTestId('subscriptions.charts')).toHaveAttribute(
      'aria-label',
      'Netto frei im Verlauf und Tokenverbrauch pro Stunde',
    );
    expect(screen.getByTestId('subscriptions.history.range.label')).toHaveTextContent('Zeitraum');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Meine Abos');
    expect(figureOf('free')).toHaveTextContent(/48,8\s% frei$/);
    expect(figureOf('usable')).toHaveTextContent('12 von 13 Abos nutzbar');
    expect(await screen.findByTestId('subscriptions.waiting.link')).toHaveTextContent(/^Handlung nötig: 3$/);
    expect(screen.getByTestId('subscriptions.all.link')).toHaveTextContent(/^Alle 13 Abos anzeigen$/);
    expect(screen.getByTestId('subscriptions.usage.link')).toHaveTextContent('Wer hat wie viel genutzt');
    fireEvent.click(screen.getByTestId('subscriptions.all.link'));
    await listed();
    expect(within(row(SHARED)).getByTestId('subscriptions.account.free')).toHaveTextContent(/netto 23,5\s% frei$/);
    expect(within(row(SHARED)).getByTestId('subscriptions.account.shared')).toHaveTextContent('Pool des Betreibers');
    expect(within(row(id(1))).getByTestId('subscriptions.account.state')).toHaveTextContent('nicht nutzbar');
  });

  it('shows the token use per hour of a person without a subscription open, without a list', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [])));
    await assertServedPair(t.client);
    mount(t, PAGES, '/subscriptions');
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.availability')).toBeNull();
    expect(screen.queryByTestId('subscriptions.fable')).toBeNull();
    expect(screen.queryByTestId('subscriptions.all.link')).toBeNull();
    noList();
    expect(screen.queryByTestId('subscriptions.charts.toggle')).toBeNull();
    expect(screen.getByRole('region', { name: 'Token use per hour' })).toBe(screen.getByTestId('subscriptions.charts'));
    const hours = screen.getByTestId('subscriptions.hours');
    expect(within(hours).getByTestId('subscriptions.hours.range.label')).toHaveTextContent('Time range');
    await waitFor(() => expect(t.client.of('GET /v1/me/subscriptions/usage/hours').length).toBeGreaterThan(0));
    expect(screen.getByTestId('subscriptions.add')).toHaveAttribute('href', '/subscriptions/manage');
  });
});

describe('All subscriptions: the rows of the list', () => {
  /** The clock of the minute refresh is the test's; real time passes for the answers. */
  const byMinutes = () => {
    vi.useRealTimers();
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
  };
  const minute = async () => {
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await act(() => new Promise<void>((done) => setTimeout(done, 50)));
  };
  const unavailable = () => {
    // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
    throw new HubError('unavailable', 200);
  };
  const UNKNOWN = 'It is not known right now whether a subscription is waiting for your login or check.';

  it('keeps the rows of the newer list when the read before it answers later, or fails later', async () => {
    byMinutes();
    const t = await manyWorld();
    const full = t.client.routes.get(LIST)!;
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    await waitFor(() => expect(row(id(12))).toHaveTextContent('Seat 12'));
    for (const fails of [false, true]) {
      let release: () => void = () => undefined;
      const held = new Promise<void>((done) => (release = done));
      t.client.on(LIST, async () => {
        await held;
        if (fails) unavailable();
        return { subscriptions: [item(1)] };
      });
      await minute();
      t.client.on(LIST, full);
      await minute();
      expect(keys()).toHaveLength(13);
      release();
      await act(() => new Promise<void>((done) => setTimeout(done, 200)));
      expect(keys()).toHaveLength(13);
      expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    }
  });

  it('says that none waits only while the newest answers say so', async () => {
    byMinutes();
    const t = await manyWorld();
    asking(t, 0);
    const list = t.client.routes.get(LIST)!;
    const figures = t.client.routes.get(SUMMARY)!;
    mount(t, PAGES, '/subscriptions/all?waiting=1');
    const says = () => screen.getByTestId('subscriptions.all.none');
    const none = () => {
      expect(says()).toHaveTextContent('No subscription is waiting for your login or check.');
      expect(screen.getByTestId('subscriptions.all.count')).toHaveTextContent('0 entries');
    };
    const unknown = () => {
      expect(says()).toHaveTextContent(UNKNOWN);
      expect(screen.queryByTestId('subscriptions.all.count')).toBeNull();
    };
    await screen.findByTestId('subscriptions.all.none');
    none();
    for (const route of [SUMMARY, LIST]) {
      t.client.on(route, unavailable);
      await minute();
      expect(screen.getByTestId('subscriptions.load-failed')).toBeVisible();
      unknown();
      t.client.on(SUMMARY, figures);
      t.client.on(LIST, list);
      await minute();
      await waitFor(none);
    }
  });

  it('keeps the waiting rows after a failed refresh and says in the same live region that their number is unknown', async () => {
    byMinutes();
    const t = await manyWorld();
    asking(t, 4);
    const figures = t.client.routes.get(SUMMARY)!;
    mount(t, PAGES, '/subscriptions/all?waiting=1');
    await listed();
    const region = screen.getByTestId('subscriptions.all.count').parentElement!;
    expect(region).toHaveAttribute('role', 'status');
    expect(region).toHaveTextContent(/^4 entries$/);
    t.client.on(SUMMARY, unavailable);
    await minute();
    expect(screen.getByTestId('subscriptions.load-failed')).toBeVisible();
    expect(keys()).toHaveLength(4);
    expect(region).toBeInTheDocument();
    expect(region).toHaveTextContent(UNKNOWN);
    expect(screen.queryByTestId('subscriptions.all.count')).toBeNull();
    t.client.on(SUMMARY, figures);
    await minute();
    await waitFor(() => expect(region).toHaveTextContent(/^4 entries$/));
    expect(region).toBeInTheDocument();
  });

  it.each([
    ['its stored number', 'also beside a row the list does not hold', [1, 2, 77], '3 entries', '3'],
    ['none', 'when an older hub names no set and the rows ask by themselves', null, null, '-1'],
  ] as const)('states of the waiting ones the number of the hub: %s, %s', async (_, __, set, count, size) => {
    const t = await world();
    const need = { cause: 'token_expired', blocker: 'mailbox_missing', since: iso(NOW - 13 * H) };
    t.client.on(LIST, () => ({ subscriptions: [1, 2].map((n) => item(n, { reading: read(true), need })) }));
    for (const n of [1, 2]) await serve(t, n, `Expired ${n}`);
    const subs = [1, 2].map((n) => sub(id(n), { measured_at: iso(FRESH), unreadable: true }));
    t.client.on(SUMMARY, () => ({
      ...answer(NOW, variant(NOW, subs)),
      owner_requests: set === null ? undefined : named(set.map(id)),
    }));
    mount(t, PAGES, '/subscriptions/all?waiting=1');
    await listed();
    expect(keys()).toHaveLength(2);
    expect(screen.queryByTestId('subscriptions.all.count')?.textContent ?? null).toBe(count);
    // the same to a screen reader
    expect(rows()[0]).toHaveAttribute('aria-setsize', size);
  });

  it.each([
    ['en', 'Search subscriptions', 'The list was updated.', 'No entry matches this selection.'],
    ['de', 'Abos suchen', 'Die Liste wurde aktualisiert.', 'Kein Eintrag passt zu dieser Auswahl.'],
  ] as const)('lets a screen reader hear every search, without a number (%s)', async (locale, field, changed, none) => {
    const t = await manyWorld();
    mount(t, PAGES, '/subscriptions/all', locale);
    await listed();
    const region = screen.getByTestId('subscriptions.all.changed');
    expect(region).toHaveAttribute('aria-live', 'polite');
    // the first list is no change
    expect(region).toBeEmptyDOMElement();
    const search = (value: string) => {
      fireEvent.change(screen.getByRole('searchbox', { name: field }), { target: { value } });
      expect(screen.getByTestId('subscriptions.all.changed')).toBe(region);
      return region.firstElementChild!;
    };
    const first = search('Seat 0');
    expect(keys()).toHaveLength(9);
    expect(region.textContent).toBe(changed);
    // the next search has the same words: they stand in a node of their own, so they are heard again
    const second = search('Seat 1');
    expect(keys()).toHaveLength(3);
    expect(region.textContent).toBe(changed);
    expect(second).not.toBe(first);
    // no row is left: the page's sentence, also twice in a row
    const third = search('nobody');
    expect(screen.getByTestId('subscriptions.all.none')).toHaveTextContent(none);
    expect(region.textContent).toBe(none);
    expect(search('nobody else')).not.toBe(third);
    expect(region.textContent).toBe(none);
    // and back to the whole list
    search('');
    expect(region.textContent).toBe(changed);
  });

  it.each([
    ['an older hub names none at all', undefined],
    ['the hub names one the list does not hold', named([id(77)])],
  ])('does not say that none waits while %s', async (_, requests) => {
    const t = await manyWorld();
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body: unknown, target: string) => ({
      ...((await served(body, target)) as object),
      owner_requests: requests,
    }));
    mount(t, PAGES, '/subscriptions/all?waiting=1');
    expect(await screen.findByTestId('subscriptions.all.none')).toHaveTextContent(UNKNOWN);
    expect(screen.queryByTestId('subscriptions.all.count')).toBeNull();
    cleanup();
    mount(t, PAGES, '/subscriptions/all?waiting=1', 'de');
    expect(await screen.findByTestId('subscriptions.all.none')).toHaveTextContent(
      'Ob ein Abo auf deine Anmeldung oder Prüfung wartet, ist gerade nicht bekannt.',
    );
  });

  it.each([
    ['the hub names one the list does not hold', named([id(77)]), false],
    ['an older hub names none at all', undefined, false],
    ['the newest read failed', named([]), true],
  ])('says that it is not known also without any entry while %s', async (_, requests, fails) => {
    byMinutes();
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, () => ({ ...answer(NOW, variant(NOW, [])), owner_requests: requests }));
    mount(t, PAGES, '/subscriptions/all?waiting=1');
    if (fails) {
      // the hub names none: then the general sentence is true
      expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
      t.client.on(SUMMARY, unavailable);
      await minute();
    }
    expect(await screen.findByTestId('subscriptions.all.none')).toHaveTextContent(UNKNOWN);
    expect(screen.queryByTestId('subscriptions.empty')).toBeNull();
    if (fails) return;
    // the whole list asks nothing about the waiting ones
    cleanup();
    mount(t, PAGES, '/subscriptions/all');
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.all.none')).toBeNull();
  });

  it('shows every subscription once, one row each, with its figure, its time and its menu', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, '/subscriptions/all');
    await listed();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('All subscriptions');
    expect(screen.getByTestId('subscriptions.all.count')).toHaveTextContent(/^13 entries$/);
    // the own ones by name, the one of another owner last; without a control for more
    expect(keys()).toEqual([...Array.from({ length: 12 }, (_, index) => id(index + 1)), SHARED]);
    // the hub's order "least free first"
    fireEvent.change(screen.getByTestId('subscriptions.all.sort'), { target: { value: 'least-free' } });
    expect(address(router)).toBe('/subscriptions/all?sort=least-free');
    // another owner's stays behind the own ones in every order, as the agent tool lists it (ADR-703)
    expect(keys().slice(0, 3)).toEqual([id(1), id(2), id(3)]);
    expect(keys().at(-1)).toBe(SHARED);
    const used = within(row(id(1)));
    expect(row(id(1))).toHaveTextContent('Seat 01');
    expect(row(id(1))).toHaveAttribute('data-state', 'unusable');
    expect(used.getByTestId('subscriptions.account.state')).toHaveTextContent(/^not usable$/);
    expect(used.getByTestId('subscriptions.account.free')).toHaveTextContent(/^net 0% free$/);
    expect(used.getByTestId('subscriptions.account.when')).toHaveTextContent(/^usable again .*\(in 1 hr 30 min\)$/);
    // nothing to do and nothing to copy: no menu
    expect(used.queryByTestId('subscriptions.row.actions.more')).toBeNull();
    const free = within(row(id(9)));
    expect(free.getByTestId('subscriptions.account.state')).toHaveTextContent(/^usable$/);
    expect(free.getByTestId('subscriptions.account.free')).toHaveTextContent('net 45% free');
    expect(free.getByTestId('subscriptions.account.when')).toHaveTextContent(/\(in 9 hr\)$/);
    // another owner's subscription (the operator's pool): by the address the operator sealed for the members, with
    // where it comes from, its ID copied in the row's menu only
    const shared = within(row(SHARED));
    expect(shared.getByTestId('subscriptions.account.title')).toHaveTextContent(/^pool-seat@example\.com$/);
    expect(shared.getByTestId('subscriptions.account.shared')).toHaveAttribute('data-org', 'pool');
    expect(shared.getByTestId('subscriptions.account.free')).toHaveTextContent('net 23.5% free');
    const copy = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: copy }, configurable: true });
    openMenu(SHARED);
    expect(shared.queryByTestId('subscriptions.row.login')).toBeNull();
    expect(shared.getByTestId('subscriptions.row.copy-id')).toHaveTextContent('Copy ID');
    fireEvent.click(shared.getByTestId('subscriptions.row.copy-id'));
    expect(copy).toHaveBeenCalledWith(SHARED);
    expect(screen.getByTestId('subscriptions.all').textContent).not.toMatch(UUID);
    // adding one is a link beside "Fable only"; the totals stand on the overview alone
    expect(screen.getByTestId('subscriptions.add')).toHaveAttribute('href', '/subscriptions/manage');
    expect(screen.queryByTestId('subscriptions.sections')).toBeNull();
    // no chart here
    expect(screen.queryByTestId('subscriptions.charts')).toBeNull();
  });

  it('says every state of a row in a word and offers the login a subscription asks for', async () => {
    const t = await world();
    const since = iso(NOW - 13 * H);
    // the readings the hub's rows name (`measured_at`): Look's, the two unreadable ones and the one without data
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, { reading: read() }),
        item(2),
        item(3, { reading: read(true), need: { cause: 'token_expired', blocker: 'mailbox_missing', since } }),
        item(4, { reading: read(true), need: { cause: 'token_refused', blocker: null, since } }),
        item(5, { reading: read() }),
        item(6),
        item(7),
        item(8),
      ],
    }));
    await serve(t, 1, 'Look', { use: { pool: false, orgs: [] } });
    await serve(t, 2, 'Stuck');
    await serve(t, 3, 'Night');
    await serve(t, 4, 'Auto');
    await serve(t, 5, 'Windows');
    await serve(t, 6, 'New');
    // no token: a further subscription that is not logged in
    const out = await storedRecord(
      t,
      KIND,
      { kind: 'setup_token', email: null, name: 'Out', use: POOL },
      { id: id(7) },
    );
    t.client.on(`GET /v1/subscriptions/${id(7)}`, () => ({ owner_id: t.me.id, primary: false, record: out }));
    // a record that is not the one asked for does not verify
    const other = await storedRecord(t, KIND, { ...SUBSCRIPTION, name: 'Team' }, { id: id(1) });
    t.client.on(`GET /v1/subscriptions/${id(8)}`, () => ({ owner_id: t.me.id, primary: false, record: other }));
    const subs = [
      sub(id(1), {
        category: 'view',
        measured_at: iso(FRESH),
        state: 'usable',
        figure: figure(100, true, NOW + 4 * H),
        // the newest measurement after its reading failed
        failure: { cause: 'unreachable', at: iso(NOW - 60_000) },
      }),
      // used up before any reading: exhausted at 0 % without a release, its part "failed" (`account_free`, `_part`)
      sub(id(2), { state: 'exhausted', figure: figure(0, false) }),
      sub(id(3), { measured_at: iso(FRESH), unreadable: true }),
      sub(id(4), { measured_at: iso(FRESH), unreadable: true }),
      // read, but without the hub's state: no figure, its part "no-figure"
      sub(id(5), {
        measured_at: iso(FRESH),
        factors: [factor('five_hour', 10, NOW + H, 90)],
        failure: { cause: 'rate_limited', at: iso(NOW - 60_000) },
      }),
      sub(id(6)),
      sub(id(7), { failure: { cause: 'later', at: null } }),
      sub(id(8), { verdict: 'unverifiable' }),
    ];
    // the hub names Night as asking its owner (a verified record whose need names a blocker); not Auto, which the
    // platform renews, nor the record it does not verify; the sections and lines as the hub gives them for these rows
    // (`variant`): "DFX Workspace" with six counted and no figure, "View only" with Look's 100 %
    t.client.on(SUMMARY, () => asked(NOW, [id(3)], variant(NOW, subs)));
    await assertServedPair(t.client);
    // the overview: no usable one of six; no head figure without the hub's headline
    mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    expect(figureOf('usable')).toHaveTextContent('0 of 6 subscriptions usable');
    expect(figureOf('free')).toHaveTextContent(/^Net free \(DFX Workspace\): –$/);
    expect(screen.getByTestId('subscriptions.all.link')).toHaveAttribute('data-total', '8');
    expect(screen.getByTestId('subscriptions.waiting.link')).toHaveAttribute('data-total', '1');
    cleanup();
    mount(t, PAGES, '/subscriptions/all');
    // every subscription is a row, each once
    await listed();
    expect(keys()).toHaveLength(8);
    const cell = (n: number, name: string) => within(row(id(n))).getByTestId(`subscriptions.${name}`);
    const missing = (n: number, name: string) =>
      expect(within(row(id(n))).queryByTestId(`subscriptions.${name}`)).toBeNull();
    expect(rows().map((node) => [node.dataset.key, node.dataset.state])).toEqual(
      expect.arrayContaining([
        [id(1), 'view'],
        [id(2), 'unusable'],
        [id(3), 'needs'],
        [id(4), 'needs'],
        [id(5), 'no-data'],
        [id(6), 'failed'],
        [id(7), 'failed'],
        [id(8), 'unverifiable'],
      ]),
    );
    // only to look at: what is left and when it resets, never "usable"
    expect(cell(1, 'account.view')).toHaveTextContent(/^view only$/);
    expect(cell(1, 'account.when')).toHaveTextContent(/\(in 4 hr\)$/);
    missing(1, 'account.state');
    expect(cell(2, 'account.state')).toHaveTextContent(/^not usable$/);
    expect(cell(2, 'account.when')).toHaveTextContent('not known when usable again');
    // what it needs, and why: the cause of the hub's `need`
    expect(cell(3, 'need.status')).toHaveTextContent(/^Login needed$/);
    expect(cell(3, 'need.why')).toHaveTextContent(/^the login has ended · /);
    missing(3, 'account.bar');
    // the platform logs this one in again by itself: no button
    expect(cell(4, 'need.status')).toHaveTextContent(/^Login being renewed$/);
    expect(cell(4, 'need.why')).toHaveTextContent(/^the provider refuses the login · /);
    missing(4, 'need.action');
    expect(cell(5, 'account.none')).toHaveTextContent(/^no data$/);
    // each names its cause, a cause this page does not know with the general sentence; also beside a reading, whose
    // state stays; one with a reading alone and one that does not verify say nothing of it
    expect(cell(6, 'account.none')).toHaveTextContent(/^measurement failed$/);
    expect(cell(6, 'account.failure')).toHaveTextContent(/^Measurement failed: no device reported a reading\. · /);
    expect(cell(7, 'account.none')).toHaveTextContent(/^measurement failed$/);
    expect(cell(7, 'account.failure')).toHaveTextContent(/^Measurement failed\.$/);
    expect(cell(1, 'account.failure')).toHaveTextContent(/^Measurement failed: the provider did not answer; /);
    expect(cell(5, 'account.failure')).toHaveTextContent(/^Measurement failed: the provider refuses further requests /);
    missing(3, 'account.failure');
    missing(8, 'account.failure');
    expect(cell(8, 'account.none')).toHaveTextContent(/^not verifiable/);
    expect(row(id(8))).toHaveTextContent(id(8));
    // the one action of a row in its menu: the login it asks for, opened on this page
    expect(within(row(id(4))).queryByTestId('subscriptions.row.actions.more')).toBeNull();
    openMenu(id(7));
    expect(within(row(id(7))).getByTestId('subscriptions.row.login')).toHaveTextContent('Log in now');
    openMenu(id(3));
    fireEvent.click(within(row(id(3))).getByTestId('subscriptions.row.login'));
    const flow = await screen.findByTestId('subscriptions.login');
    expect(flow).toHaveAttribute('data-key', id(3));
    expect(within(flow).getByRole('heading', { level: 2 })).toHaveTextContent('Night');
  });

  it('says in place of the figure that one is not logged in, where an older hub names no failure', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1), item(2)] }));
    const login = { kind: 'setup_token', email: null, name: 'Out', use: POOL };
    const record = await storedRecord(t, KIND, login, { id: id(1) });
    t.client.on(`GET /v1/subscriptions/${id(1)}`, () => ({ owner_id: t.me.id, primary: false, record }));
    await serve(t, 2, 'New');
    // no answer the hub sends today (`unchecked`): one before the causes named no failure of a measurement
    const subs = [1, 2].map((n) => sub(id(n), { failure: undefined }));
    t.client.on(SUMMARY, () => unchecked(NOW, variant(NOW, subs)));
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    const none = (n: number) => within(row(id(n))).getByTestId('subscriptions.account.none');
    await waitFor(() => expect(none(1)).toHaveTextContent(/^not logged in$/));
    expect(none(2)).toHaveTextContent(/^measurement failed$/);
  });

  it('shows exactly the ones that need an action behind "Action needed", each with its login', async () => {
    const t = await world();
    const numbers = [1, 2, 3, 4, 5];
    // five subscriptions whose login expired without a mailbox: each asks its owner, "Log in now"
    const need = { cause: 'token_expired', blocker: 'mailbox_missing', since: iso(NOW - 13 * H) };
    // each read and not readable, as the hub's rows name it
    t.client.on(LIST, () => ({ subscriptions: numbers.map((n) => item(n, { reading: read(true), need })) }));
    for (const n of numbers) await serve(t, n, `Expired ${n}`);
    const subs = numbers.map((n) => sub(id(n), { measured_at: iso(FRESH), unreadable: true }));
    t.client.on(SUMMARY, () =>
      // the hub names all five (`owner_requests`)
      asked(
        NOW,
        numbers.map(id),
        variant(NOW, subs, {
          sections: [
            section(
              'workspace',
              numbers.map((n) => part(id(n), null, 'unreadable')),
              { counted: 5, usable: 0, unreadable: 5 },
            ),
          ],
        }),
      ),
    );
    await assertServedPair(t.client);
    mount(t, PAGES, '/subscriptions');
    fireEvent.click(await screen.findByTestId('subscriptions.waiting.link'));
    await listed();
    expect(new Set(keys())).toEqual(new Set(numbers.map(id)));
    for (const key of numbers.map(id)) {
      expect(within(row(key)).getByTestId('subscriptions.need.status')).toHaveTextContent(/^Login needed$/);
      expect(within(row(key)).getByTestId('subscriptions.need.action')).toHaveTextContent('log in now');
      openMenu(key);
      expect(within(row(key)).getByTestId('subscriptions.row.login')).toHaveTextContent('Log in now');
    }
  });
});

// The user's own subscription of the second provider (PR-3381): a record of the one list like every other one, with the
// address its record names, its provider, its figure of the summary and, when it needs a login, the way to it.
describe('My subscriptions: a subscription of the second provider', () => {
  const PROGRAM = id(60);
  const GPT = 'my-gpt@example.com';
  const refused = { cause: 'provider_refused', blocker: 'manual', since: iso(NOW - 13 * H) };
  const program = (overrides: Record<string, unknown> = {}) =>
    sub(PROGRAM, {
      provider: 'openai',
      measured_at: iso(FRESH),
      state: 'usable',
      figure: figure(48, true, NOW + 2 * H),
      factors: [factor('five_hour', 40, NOW + 2 * H, 60), factor('seven_day', 20, NOW + 72 * H, 80)],
      ...overrides,
    });

  /** One own subscription of the first provider and, with `second`, one of the second: its row of the list (`listed`)
   *  and of the summary. */
  async function programWorld(
    second: Record<string, unknown> | null,
    listedAs: Record<string, unknown> = {},
    asking: readonly string[] = [],
  ) {
    const t = await world();
    const own = item(60, { provider: 'openai', primary: true, reading: read(), ...listedAs });
    t.client.on(LIST, () => ({ subscriptions: [item(1, { reading: read() }), ...(second === null ? [] : [own])] }));
    await serve(t, 1, 'Seat');
    const body = { token: 'second-token-not-real', kind: 'oauth_login', email: GPT };
    const record = await storedRecord(t, 'openai_subscription', body, { id: PROGRAM });
    t.client.on(`GET /v1/subscriptions/${PROGRAM}`, () => ({ owner_id: t.me.id, primary: true, record }));
    const first = sub(id(1), { measured_at: iso(FRESH), state: 'usable', figure: figure(63, true, NOW + 2 * H) });
    const subs = second === null ? [first] : [first, program(second)];
    t.client.on(SUMMARY, () => asked(NOW, asking, variant(NOW, subs)));
    await assertServedPair(t.client);
    return t;
  }

  it('shows it as a row of its own with its address and figure, beside the first one', async () => {
    const t = await programWorld({});
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    expect(keys()).toEqual(expect.arrayContaining([id(1), PROGRAM]));
    const own = row(PROGRAM);
    expect(within(own).getByTestId('subscriptions.account.title')).toHaveTextContent(GPT);
    expect(own).toHaveTextContent('own sessions');
    expect(within(own).getByTestId('subscriptions.account.provider')).toHaveTextContent(/^· ChatGPT$/);
    expect(within(own).getByTestId('subscriptions.account.state')).toHaveTextContent(/^usable$/);
    expect(within(own).getByTestId('subscriptions.account.free')).toHaveTextContent('net 48% free');
    expect(within(own).getByTestId('subscriptions.account.when')).toHaveTextContent(/\(in 2 hr\)$/);
    cleanup();
    mount(t, PAGES, '/subscriptions');
    expect(await screen.findByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 2 of 2');
  });

  it('asks for its login like the own subscription and leads to "Model access"', async () => {
    const t = await programWorld({ state: 'exhausted', figure: figure(0, false) }, { need: refused }, [PROGRAM]);
    const { router } = mount(t, PAGES, '/subscriptions/all');
    await listed();
    const own = row(PROGRAM);
    expect(own).toHaveTextContent(GPT);
    expect(within(own).getByTestId('subscriptions.need.status')).toHaveTextContent(/^Login needed$/);
    expect(within(own).getByTestId('subscriptions.need.why')).toHaveTextContent(
      /^the provider refused the subscription · /,
    );
    openMenu(PROGRAM);
    fireEvent.click(within(own).getByTestId('subscriptions.row.login'));
    expect(await screen.findByTestId('settings')).toBeInTheDocument();
    // the mark that opens this login there at once (`credentials.test.tsx`)
    expect(address(router)).toBe('/subscriptions/access?renew=openai');
  });

  it.each([
    { provider: 'claude', key: id(1), renew: '1' },
    { provider: 'openai', key: PROGRAM, renew: 'openai' },
  ])(
    'opens the login of the own subscription of $provider on "Model access" from its notification',
    async ({ key, renew }) => {
      const t = await world();
      t.client.on(LIST, () => ({
        subscriptions: [
          item(1, { primary: true, need: refused }),
          item(60, { provider: 'openai', primary: true, need: refused, reading: read() }),
        ],
      }));
      const login = { token: 'second-token-not-real', kind: 'oauth_login', email: GPT };
      const second = await storedRecord(t, 'openai_subscription', login, { id: PROGRAM });
      t.client.on(`GET /v1/subscriptions/${PROGRAM}`, () => ({ owner_id: t.me.id, primary: true, record: second }));
      const record = await storedRecord(t, KIND, SUBSCRIPTION, { id: id(1) });
      t.client.on(`GET /v1/subscriptions/${id(1)}`, () => ({ owner_id: t.me.id, primary: true, record }));
      const figures = program({ state: 'exhausted', figure: figure(0, false) });
      t.client.on(SUMMARY, () => asked(NOW, [id(1), PROGRAM], variant(NOW, [sub(id(1)), figures])));
      await assertServedPair(t.client);
      const { router } = mount(
        t,
        PAGES,
        notificationTarget({
          kind: 'subscription.attention',
          org_id: null,
          target: { kind: 'subscriptions', subscription: key },
        } as never),
      );
      expect(await screen.findByTestId('settings')).toBeInTheDocument();
      // the mark that opens this login there at once (`credentials.test.tsx`)
      expect(address(router)).toBe(`/subscriptions/access?renew=${renew}`);
      expect(router.state.location.hash).toBe('#settings-credentials');
    },
  );

  it.each([
    { provider: 'claude', kind: KIND },
    { provider: 'openai', kind: 'openai_subscription' as const },
  ])(
    'logs a further subscription of $provider in on the list, from its row and from its notification',
    async ({ provider, kind }) => {
      const t = await world();
      t.client.on(LIST, () => ({ subscriptions: [item(2, { provider, need: refused, reading: read() })] }));
      const login = { token: 'second-token-not-real', kind: 'oauth_login', email: GPT };
      const record = await storedRecord(t, kind, login, { id: id(2) });
      t.client.on(`GET /v1/subscriptions/${id(2)}`, () => ({ owner_id: t.me.id, primary: false, record }));
      const figures = sub(id(2), {
        provider,
        measured_at: iso(FRESH),
        state: 'exhausted',
        figure: figure(0, false),
      });
      t.client.on(SUMMARY, () => asked(NOW, [id(2)], variant(NOW, [figures])));
      await assertServedPair(t.client);
      const { router } = mount(t, PAGES, '/subscriptions/all');
      await listed();
      fireEvent.click(await within(row(id(2))).findByTestId('subscriptions.need.action'));
      const running = async () => within(await screen.findByTestId('subscriptions.login')).getByTestId('sublogin.flow');
      expect(await running()).toBeVisible();
      // never "Model access", whose login fills the primary record
      expect(address(router)).toBe('/subscriptions/all');
      cleanup();
      const target = { kind: 'subscriptions', subscription: id(2) };
      mount(t, PAGES, notificationTarget({ kind: 'subscription.attention', org_id: null, target } as never));
      expect(await running()).toBeVisible();
    },
  );

  it('names it in German', async () => {
    const t = await programWorld({});
    mount(t, PAGES, '/subscriptions/all', 'de');
    await listed();
    expect(row(PROGRAM)).toHaveTextContent('eigene Sessions');
    expect(within(row(PROGRAM)).getByTestId('subscriptions.account.free')).toHaveTextContent('netto 48 % frei');
  });

  // ADR-1882 as amended on 2026-12-23: once the login is the organization's (moved there, or logged in for it), the hub
  // names it as a subscription of the organization (`shared.usable_by`, `summary.shared_rows`: source `shared`), so the
  // page shows it as it shows the organization's subscriptions of the first provider - never as the person's own
  /** An own subscription of the first provider and the organization's one of the second, which the hub lists
   *  under `shared` of `GET /v1/me/subscriptions` and names with source `shared` in the summary. */
  async function orgWorld() {
    const t = await world();
    // an admin of the organization sealed the login's address for the members, which the hub returns with the row
    // (ADR-1892 section 6c)
    const address = await sealedAddress(t.store, t.org, PROGRAM, TEAM_GPT);
    t.client.on(LIST, () => ({
      subscriptions: [item(1, { reading: read() })],
      shared: [
        {
          id: PROGRAM,
          provider: 'openai',
          owner_id: t.org,
          via: { pool: false, orgs: [t.org] },
          reading: null,
          address,
        },
      ],
    }));
    await serve(t, 1, 'Seat');
    const first = sub(id(1), { measured_at: iso(FRESH), state: 'usable', figure: figure(63, true, NOW + 2 * H) });
    t.client.on(SUMMARY, () => asked(NOW, [], variant(NOW, [first, program({ source: 'shared' })])));
    await assertServedPair(t.client);
    return t;
  }

  it("shows the organization's login as a subscription of the organization, not as the person's own", async () => {
    const t = await orgWorld();
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    expect(keys()).toEqual(expect.arrayContaining([id(1), PROGRAM]));
    const shared = row(PROGRAM);
    expect(within(shared).getByTestId('subscriptions.account.title')).toHaveTextContent(TEAM_GPT);
    expect(shared).not.toHaveTextContent('own sessions');
    expect(within(shared).getByTestId('subscriptions.account.free')).toHaveTextContent('net 48% free');
  });

  it('names the provider of every entry of the list, own and shared', async () => {
    const t = await orgWorld();
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    const provider = (key: string) => within(row(key)).getByTestId('subscriptions.account.provider');
    expect(provider(id(1))).toHaveTextContent(/^· Claude$/);
    expect(provider(PROGRAM)).toHaveTextContent(/^· ChatGPT$/);
  });

  it("names the organization's login in German as a shared one, never as the person's own", async () => {
    const t = await orgWorld();
    mount(t, PAGES, '/subscriptions/all', 'de');
    await listed();
    expect(within(row(PROGRAM)).getByTestId('subscriptions.account.title')).toHaveTextContent(TEAM_GPT);
    expect(row(PROGRAM)).not.toHaveTextContent('eigene Sessions');
  });

  it('shows no such row while the hub names none (the switch off)', async () => {
    const t = await programWorld(null);
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    expect(keys()).toEqual([id(1)]);
  });
});

describe('no e-mail address of a subscription leaves the browser (review of pull request 2260)', () => {
  /** Whether any request the page sent names `text`, in its address or its body. */
  const sent = (t: CredWorld, text: string) =>
    t.client.calls.filter(
      (call) =>
        decodeURIComponent(call.target).includes(text) || (JSON.stringify(call.body ?? null) ?? '').includes(text),
    );
  /** Lets the work a load started in the background end (the writes ran right after the records were opened). */
  const settle = () => act(() => new Promise<void>((done) => setTimeout(done, 50)));

  it('keeps an address typed into a search out of the whole URL, the history, the storage and every request', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, '/subscriptions/all');
    await listed();
    const typed = 'searched-seat@example.com';
    /** Nothing of the typed address in the address, the history entry or the storage, and no new history entry. */
    const untouched = (key: string, pathname: string) => {
      const { location } = router.state;
      expect(location.pathname).toBe(pathname);
      expect(location.search).toBe('');
      expect(location.hash).toBe('');
      expect(location.key).toBe(key);
      expect(JSON.stringify(location.state ?? null)).not.toContain('searched-seat');
      expect(JSON.stringify(window.history.state ?? null)).not.toContain('searched-seat');
      for (const storage of [window.localStorage, window.sessionStorage]) {
        const held = Object.keys(storage).map((item) => `${item}=${storage.getItem(item)}`);
        expect(held.join('\n')).not.toContain('searched-seat');
      }
    };
    // the search of the list, the one search over the names: in the page's state only
    const entry = router.state.location.key;
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: typed } });
    expect(screen.getByTestId('calm.filter.search')).toHaveValue(typed);
    expect(keys()).toEqual([]);
    untouched(entry, '/subscriptions/all');
    await settle();
    expect(sent(t, typed)).toEqual([]);
  });
});

// U-WEB-ui-subscriptions (KOR-68, rule E-30; calm pages ADR-796): the landing page `/subscriptions` – the figures
// first (subscriptions, usable now, net free of DFX Workspace, action needed, next release, view only), then the
// charts open (owner, 2026-12-11; `?charts=1` of older links harmless), with a visible label on their range switch,
// then only the subscriptions that offer a login or a check, and the list closed behind one line (`?list=1`): opened,
// at most ten subscriptions, the least free first, one line each (name, usable or not, the share left as a bar with
// the percentage of the locale, the time to the reset); "Show all {n}" or the link to the categories and details in
// sight, and the switch "Fable" in the address.
// Every figure comes from the fake `GET /v1/me/subscriptions/summary`; the full list with its three levels is the
// subject of `subscriptions.test.tsx`.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Prefs } from '../../src/core/account/prefs';
import { type CollapseLocks, prefsCollapseLocks } from '../../src/core/calm/collapse';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/subscriptions/subscriptions';
import { CollapseLocksProvider } from '../../src/ui/calm/collapse';
import { SubscriptionsAllScreen, SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { T0 } from '../core/log/world';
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
  section,
  SUMMARY,
  unchecked,
  variant,
} from '../core/subscriptions/answer';
import { mount } from './chat-world';

const NOW = T0 + 10 * 60_000;
const H = 3600_000;
const FRESH = NOW - 5 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
const LIST = 'GET /v1/me/subscriptions';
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
  t.client.on(LIST, () => ({
    subscriptions: numbers.map((n) => item(n)),
    shared: [{ id: SHARED, via: POOL, reading: null }],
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

/** Waits until the records of the list are opened: the page stands before (owner rule 2026-12-12: within 100 ms), the
 *  names follow (`subscriptions.opening`). */
async function opened(): Promise<void> {
  await waitFor(() => expect(screen.queryByTestId('subscriptions.opening')).toBeNull());
}

const figureOf = (name: string) => screen.getByTestId(`subscriptions.overview.figure.${name}`);
const keys = (list = 'subscriptions.list') =>
  [...screen.getByTestId(list).children].map((node) => (node as HTMLElement).dataset.key);
/** A row of the page: in the list of the ones that need an action or in the opened list of the others. */
const row = (key: string) =>
  screen.getByTestId('subscriptions.page').querySelector<HTMLElement>(`[data-calm-item][data-key="${key}"]`)!;
/** Each element follows the one before it in the document. */
const inOrder = (...nodes: HTMLElement[]) =>
  nodes.slice(1).every((node, index) => nodes[index]!.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING);
const address = (router: ReturnType<typeof mount>['router']) =>
  `${router.state.location.pathname}${router.state.location.search}`;

beforeEach(() => vi.useFakeTimers({ now: NOW, toFake: ['Date'] }));
afterEach(() => vi.useRealTimers());

describe('My subscriptions: the landing page', () => {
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
    // the figures, the warnings and the way to the list stay
    expect(figureOf('all')).toBeVisible();
    expect(screen.getByTestId('subscriptions.rows')).toBeVisible();
    fireEvent.click(screen.getByTestId('subscriptions.charts.section.lock'));
    expect(locksOf().pin('subscriptions.charts')).toBe('closed');
    // the list's own line has a lock of its own
    expect(within(screen.getByTestId('subscriptions.more')).getByTestId('subscriptions.rows.lock')).toHaveAttribute(
      'aria-pressed',
      'false',
    );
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

  it('opens with the figures and the open charts, the list closed behind one line', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, '/subscriptions');
    const figures = await screen.findByTestId('subscriptions.overview.figures');
    expect(figures.children).toHaveLength(6);
    // "Fable" stands in the head of the page; "Who used how much" is the tool of the card "Model availability"
    const usage = screen.getByTestId('subscriptions.usage.link');
    expect(screen.getByTestId('subscriptions.head')).toContainElement(screen.getByTestId('subscriptions.fable'));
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
    // one row above both with the range and the preview (owner, 2026-12-11), then the charts one below the other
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
    expect(charts.className).not.toContain('grid');
    expect(screen.queryByTestId('subscriptions.charts.toggle')).toBeNull();
    // the list closed below them, the way to the full list in sight; nothing needs an action here
    const closed = screen.getByTestId('subscriptions.rows');
    expect(inOrder(figures, charts, closed)).toBe(true);
    expect(closed).toHaveAttribute('data-open', 'false');
    expect(screen.getByTestId('subscriptions.rows.toggle')).toHaveTextContent('Show subscriptions (13)');
    expect(screen.getByTestId('subscriptions.rows.toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('subscriptions.list')).toBeNull();
    expect(screen.queryByTestId('subscriptions.acting')).toBeNull();
    expect(screen.getByTestId('subscriptions.overview.show-all')).toHaveAttribute('href', '/subscriptions/all');
    // "Add subscription" stands on the row of the closed list, beside "Show all" (owner, 2026-12-11: the page keeps
    // the calm height with three open rows that need an action), not on a line of its own
    const more = screen.getByTestId('subscriptions.more');
    expect(more).toContainElement(screen.getByTestId('subscriptions.add'));
    expect(more).toContainElement(screen.getByTestId('subscriptions.overview.show-all'));
    expect(screen.getByTestId('subscriptions.add').parentElement).toBe(more);
    expect(screen.getAllByTestId('subscriptions.add')).toHaveLength(1);
    expect(address(router)).toBe('/subscriptions');
    // one click opens it, in the address
    fireEvent.click(screen.getByTestId('subscriptions.rows.toggle'));
    expect(address(router)).toBe('/subscriptions?list=1');
    expect(screen.getByTestId('subscriptions.list')).toBeVisible();
    fireEvent.click(screen.getByTestId('subscriptions.rows.toggle'));
    expect(address(router)).toBe('/subscriptions');
    expect(screen.queryByTestId('subscriptions.list')).toBeNull();
  });

  it('opened, shows the ten subscriptions with the least left, one line each', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, '/subscriptions?list=1');
    await screen.findByTestId('subscriptions.list');
    await opened();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('My subscriptions');
    // the summary first
    expect(screen.getByTestId('subscriptions.overview.figures').children).toHaveLength(6);
    expect(figureOf('all')).toHaveTextContent('Subscriptions13');
    expect(figureOf('usable')).toHaveTextContent('Usable now12 of 13');
    expect(within(figureOf('usable')).getByText('12 of 13')).toHaveAttribute('data-tone', 'good');
    expect(figureOf('free')).toHaveTextContent('Net free (DFX Workspace)48.8%');
    expect(figureOf('asking')).toHaveTextContent('Action needed0');
    expect(figureOf('release')).toHaveTextContent('Next releasein 1 hr 30 min');
    expect(figureOf('view')).toHaveTextContent('View only0');
    // ten rows in the hub's order, the least free first
    expect(screen.getByRole('list', { name: 'The subscriptions with the least left' })).toBe(
      screen.getByTestId('subscriptions.list'),
    );
    expect(keys()).toEqual([id(1), SHARED, ...[2, 3, 4, 5, 6, 7, 8, 9].map(id)]);
    const used = within(row(id(1)));
    expect(row(id(1))).toHaveTextContent('Seat 01');
    expect(row(id(1))).toHaveAttribute('data-state', 'unusable');
    expect(used.getByTestId('subscriptions.row.state')).toHaveTextContent(/^not usable$/);
    expect(used.getByTestId('subscriptions.row.state')).toHaveAttribute('data-tone', 'bad');
    // the bar is the one of the three levels (`Bar` of `ProviderList.tsx`): the share left in words, coloured by it,
    // beside its number in the row
    const bar = used.getByRole('meter', { name: 'Net free of Seat 01' });
    expect(bar).toBe(used.getByTestId('subscriptions.row.bar'));
    expect(bar).toHaveAttribute('aria-valuetext', '0% free');
    expect(bar).toHaveAttribute('data-level', 'low');
    expect(bar.className).toContain('h-2.5');
    expect(bar.className).toContain('flex-1');
    expect(bar.className).not.toContain('col-span-2');
    expect(used.getByTestId('subscriptions.row.free')).toHaveTextContent(/^net 0% free$/);
    expect(used.getByTestId('subscriptions.row.when')).toHaveTextContent('usable again in 1 hr 30 min');
    expect(used.queryByTestId('subscriptions.row.login')).toBeNull();
    const free = within(row(id(9)));
    expect(free.getByTestId('subscriptions.row.state')).toHaveTextContent(/^usable$/);
    expect(free.getByTestId('subscriptions.row.state')).toHaveAttribute('data-tone', 'good');
    expect(free.getByTestId('subscriptions.row.bar')).toHaveAttribute('data-level', 'ok');
    expect(free.getByTestId('subscriptions.row.free')).toHaveTextContent('net 45% free');
    expect(free.getByTestId('subscriptions.row.when')).toHaveTextContent('Reset in 9 hr');
    expect(within(row(id(2))).getByTestId('subscriptions.row.bar')).toHaveAttribute('data-level', 'low');
    expect(within(row(id(4))).getByTestId('subscriptions.row.bar')).toHaveAttribute('data-level', 'warn');
    // another owner's subscription: a sentence, its ID behind the copy control
    const shared = within(row(SHARED));
    expect(row(SHARED)).toHaveTextContent('Shared subscription');
    expect(shared.getByRole('button', { name: 'Copy the ID of Shared subscription' })).toBeInTheDocument();
    expect(shared.getByTestId('subscriptions.row.free')).toHaveTextContent('net 23.5% free');
    expect(screen.getByTestId('subscriptions.page').textContent).not.toMatch(UUID);
    // the categories stand in the card "Model availability" (one row each, closed); the orders are the full list's
    expect(
      within(screen.getByTestId('subscriptions.availability')).getByTestId('subscriptions.sections'),
    ).toBeVisible();
    expect(screen.queryByTestId('subscriptions.all.sort')).toBeNull();
    expect(screen.queryByTestId('subscriptions.details')).toBeNull();
    const all = screen.getByTestId('subscriptions.overview.show-all');
    expect(all).toHaveTextContent('Show all 13');
    expect(all).toHaveAttribute('href', '/subscriptions/all');
    // the charts stand open above the list
    expect(inOrder(screen.getByTestId('subscriptions.charts'), screen.getByTestId('subscriptions.list'))).toBe(true);
    // the range switch says what it switches
    expect(screen.getByTestId('subscriptions.history.range.label')).toHaveTextContent('Time range');
    expect(screen.getByRole('radiogroup', { name: 'Time range' })).toBeInTheDocument();
    // the links stay
    expect(screen.getByTestId('subscriptions.usage.link')).toHaveAttribute('href', '/subscriptions/usage');
    expect(screen.getByTestId('subscriptions.add')).toHaveAttribute('href', '/subscriptions/manage');
    fireEvent.click(all);
    expect(address(router)).toBe('/subscriptions/all');
    expect(await screen.findAllByTestId('subscriptions.section')).toHaveLength(1);
  });

  it('opens an old link with "?charts=1" as it is: charts open, list closed, the parameter harmless', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, '/subscriptions?charts=1&fable=1');
    expect(await screen.findByTestId('subscriptions.history')).toBeVisible();
    expect(screen.getByTestId('subscriptions.fable')).toBeChecked();
    expect(screen.getByTestId('subscriptions.rows')).toHaveAttribute('data-open', 'false');
    expect(address(router)).toBe('/subscriptions?charts=1&fable=1');
  });

  it('"Fable" switches every figure to the variant, in the address, and the way to the full list keeps it', async () => {
    const t = await manyWorld();
    const { router } = mount(t, PAGES, '/subscriptions?list=1');
    await screen.findByTestId('subscriptions.list');
    await opened();
    const fable = screen.getByTestId('subscriptions.fable');
    expect(fable).not.toBeChecked();
    // the other variant is read behind the shown one (SUB-VARIANT): the switch shows it at once once it is there
    await waitFor(() => expect(t.client.of(SUMMARY).some((call) => call.target.includes('variant=fable'))).toBe(true));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    fireEvent.click(fable);
    expect(address(router)).toBe('/subscriptions?list=1&fable=1');
    // the variant read behind the shown one (SUB-VARIANT): shown at once, and read again for the switch
    expect(t.client.of(SUMMARY).map((call) => new URLSearchParams(call.target.split('?')[1]).get('variant'))).toContain(
      'fable',
    );
    expect(figureOf('usable')).toHaveTextContent('13 of 13');
    expect(figureOf('free')).toHaveTextContent('12.5%');
    expect(figureOf('release')).toHaveTextContent(/^Next release–$/);
    expect(within(row(id(1))).getByTestId('subscriptions.row.state')).toHaveTextContent(/^usable$/);
    expect(within(row(id(1))).getByTestId('subscriptions.row.free')).toHaveTextContent('net 5% free');
    expect(screen.getByTestId('subscriptions.overview.show-all')).toHaveAttribute('href', '/subscriptions/all?fable=1');
    fireEvent.click(screen.getByTestId('subscriptions.overview.show-all'));
    expect(await screen.findByTestId('subscriptions.fable')).toBeChecked();
    expect(screen.getByTestId('subscriptions.all.back')).toHaveAttribute('href', '/subscriptions?fable=1');
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(address(router)).toBe('/subscriptions/all');
    expect(screen.getByTestId('subscriptions.all.back')).toHaveAttribute('href', '/subscriptions');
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
      }),
      // used up before any reading: exhausted at 0 % without a release, its part "unmeasured" (`account_free`, `_part`)
      sub(id(2), { state: 'exhausted', figure: figure(0, false) }),
      sub(id(3), { measured_at: iso(FRESH), unreadable: true }),
      sub(id(4), { measured_at: iso(FRESH), unreadable: true }),
      // read, but without the hub's state: no figure, its part "no-figure"
      sub(id(5), { measured_at: iso(FRESH), factors: [factor('five_hour', 10, NOW + H, 90)] }),
      sub(id(6)),
      sub(id(7)),
      sub(id(8), { verdict: 'unverifiable' }),
    ];
    // the hub names Night as asking its owner (a verified record whose need names a blocker); not Auto, which the
    // platform renews, nor the record it does not verify; the sections and lines as the hub gives them for these rows
    // (`variant`): "DFX Workspace" with six counted and no figure, "View only" with Look's 100 %
    t.client.on(SUMMARY, () => asked(NOW, [id(3)], variant(NOW, subs)));
    await assertServedPair(t.client);
    const { router } = mount(t, PAGES, '/subscriptions');
    // the ones that ask their owner for a login or a check (the figure "Action needed") stand in the open, below the
    // charts, each once; the others closed
    const acting = await screen.findByTestId('subscriptions.acting');
    await opened();
    expect(within(acting).getByRole('heading', { level: 2 })).toHaveTextContent('Waiting for your login or check');
    expect(within(acting).getByRole('list', { name: 'Waiting for your login or check' })).toBe(
      screen.getByTestId('subscriptions.acting.list'),
    );
    // only the one the figure "Action needed" counts; the further one without a token keeps its button in the list
    expect(keys('subscriptions.acting.list')).toEqual([id(3)]);
    expect(inOrder(screen.getByTestId('subscriptions.charts'), acting, screen.getByTestId('subscriptions.rows'))).toBe(
      true,
    );
    expect(screen.getByTestId('subscriptions.rows.toggle')).toHaveTextContent('Show the other subscriptions (7)');
    expect(screen.queryByTestId('subscriptions.list')).toBeNull();
    fireEvent.click(screen.getByTestId('subscriptions.rows.toggle'));
    expect(address(router)).toBe('/subscriptions?list=1');
    expect(keys()).toHaveLength(7);
    expect(keys()).not.toContain(id(3));
    expect(keys()).toContain(id(7));
    const state = (n: number) => within(row(id(n))).getByTestId('subscriptions.row.state');
    expect(state(1)).toHaveTextContent(/^view only$/);
    expect(state(1)).toHaveAttribute('data-tone', 'neutral');
    expect(within(row(id(1))).getByTestId('subscriptions.row.when')).toHaveTextContent('Reset in 4 hr');
    expect(state(2)).toHaveTextContent(/^not usable$/);
    expect(within(row(id(2))).getByTestId('subscriptions.row.when')).toHaveTextContent('not known when usable again');
    expect(state(3)).toHaveTextContent(/^Login needed$/);
    expect(state(3)).toHaveAttribute('data-tone', 'bad');
    expect(within(row(id(3))).queryByTestId('subscriptions.row.bar')).toBeNull();
    // why, in place of the time: the cause of the hub's `need`
    expect(within(row(id(3))).getByTestId('subscriptions.row.when')).toHaveTextContent(/^the login has ended$/);
    expect(state(4)).toHaveTextContent(/^Login being renewed$/);
    expect(state(4)).toHaveAttribute('data-tone', 'busy');
    expect(within(row(id(4))).getByTestId('subscriptions.row.when')).toHaveTextContent(
      /^the provider refuses the login$/,
    );
    expect(state(5)).toHaveTextContent(/^no data$/);
    expect(state(6)).toHaveTextContent(/^not measured yet$/);
    expect(state(7)).toHaveTextContent(/^not measured yet$/);
    expect(state(8)).toHaveTextContent(/^not verifiable$/);
    expect(state(8)).toHaveAttribute('data-tone', 'bad');
    expect(row(id(8))).toHaveTextContent('Subscription (not verifiable)');
    // no usable one of six: the figure says so in red; no total without a headline
    expect(within(figureOf('usable')).getByText('0 of 6')).toHaveAttribute('data-tone', 'bad');
    expect(figureOf('free')).toHaveTextContent(/^Net free \(DFX Workspace\)–$/);
    expect(figureOf('asking')).toHaveTextContent('Action needed1');
    expect(within(figureOf('asking')).getByText('1')).toHaveAttribute('data-tone', 'bad');
    expect(figureOf('view')).toHaveTextContent('View only1');
    // eight subscriptions: all are rows, the full list is reached by its own link
    expect(screen.queryByTestId('subscriptions.overview.show-all')).toBeNull();
    expect(screen.getByTestId('subscriptions.details')).toHaveAttribute('href', '/subscriptions/all');
    // the one action of a row: the login it asks for, opened on this page
    expect(within(row(id(4))).queryByTestId('subscriptions.row.login')).toBeNull();
    expect(within(row(id(7))).getByTestId('subscriptions.row.login')).toHaveTextContent('Log in now');
    fireEvent.click(within(row(id(3))).getByTestId('subscriptions.row.login'));
    const flow = await screen.findByTestId('subscriptions.login');
    expect(flow).toHaveAttribute('data-key', id(3));
    expect(within(flow).getByRole('heading', { level: 2 })).toHaveTextContent('Night');
  });

  it('shows at most three that need an action in the open, the further ones behind the closed line of the same list', async () => {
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
    const { router } = mount(t, PAGES, '/subscriptions');
    await screen.findByTestId('subscriptions.acting');
    const open = keys('subscriptions.acting.list');
    expect(open).toHaveLength(3);
    // the figure counts every one; no other subscription is listed, so there is no closed list of the others
    expect(figureOf('asking')).toHaveTextContent('Action needed5');
    expect(screen.queryByTestId('subscriptions.rows')).toBeNull();
    expect(screen.getByTestId('subscriptions.acting.more.toggle')).toHaveTextContent('Show the other waiting ones (2)');
    fireEvent.click(screen.getByTestId('subscriptions.acting.more.toggle'));
    expect(address(router)).toBe('/subscriptions?waiting=1');
    const closed = keys('subscriptions.acting.rest');
    expect(closed).toHaveLength(2);
    // two behind the line, fewer than its ten: no way to a list of all of them
    expect(screen.queryByTestId('subscriptions.acting.show-all')).toBeNull();
    expect(new Set([...open, ...closed])).toEqual(new Set(numbers.map(id)));
    for (const key of closed) expect(within(row(key!)).getByTestId('subscriptions.row.login')).toBeInTheDocument();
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
    mount(t, PAGES, '/subscriptions?list=1');
    await screen.findByTestId('subscriptions.list');
    await opened();
    expect(figureOf('usable')).toHaveTextContent(/^Usable now–$/);
    expect(within(figureOf('usable')).getByText('–')).toHaveAttribute('data-tone', 'neutral');
    expect(figureOf('free')).toHaveTextContent(/–$/);
    expect(figureOf('release')).toHaveTextContent(/–$/);
    expect(figureOf('view')).toHaveTextContent('View only0');
  });

  it('speaks German, with the percentages of the locale and one name for the page', async () => {
    const t = await manyWorld();
    mount(t, PAGES, '/subscriptions', 'de');
    await screen.findByTestId('subscriptions.overview.figures');
    expect(screen.getByTestId('subscriptions.charts')).toHaveAttribute(
      'aria-label',
      'Netto frei im Verlauf und Tokenverbrauch pro Stunde',
    );
    expect(screen.getByTestId('subscriptions.history.range.label')).toHaveTextContent('Zeitraum');
    expect(screen.getByTestId('subscriptions.rows.toggle')).toHaveTextContent('Abos anzeigen (13)');
    fireEvent.click(screen.getByTestId('subscriptions.rows.toggle'));
    await screen.findByTestId('subscriptions.list');
    await opened();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Meine Abos');
    expect(figureOf('free')).toHaveTextContent('Netto frei (DFX Workspace)48,8 %');
    expect(figureOf('usable')).toHaveTextContent('Jetzt nutzbar12 von 13');
    expect(within(row(SHARED)).getByTestId('subscriptions.row.free')).toHaveTextContent('netto 23,5 % frei');
    expect(within(row(SHARED)).getByRole('meter')).toHaveAttribute(
      'aria-valuetext',
      expect.stringMatching(/^23,5\s% frei$/),
    );
    expect(within(row(id(1))).getByTestId('subscriptions.row.state')).toHaveTextContent('nicht nutzbar');
    expect(screen.getByTestId('subscriptions.overview.show-all')).toHaveTextContent('Alle 13 anzeigen');
    expect(screen.getByTestId('subscriptions.usage.link')).toHaveTextContent('Wer hat wie viel genutzt');
  });

  it('shows the token use per hour of a person without a subscription open, without a list', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [])));
    await assertServedPair(t.client);
    mount(t, PAGES, '/subscriptions');
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.overview')).toBeNull();
    expect(screen.queryByTestId('subscriptions.fable')).toBeNull();
    expect(screen.queryByTestId('subscriptions.rows')).toBeNull();
    expect(screen.queryByTestId('subscriptions.charts.toggle')).toBeNull();
    expect(screen.getByRole('region', { name: 'Token use per hour' })).toBe(screen.getByTestId('subscriptions.charts'));
    const hours = screen.getByTestId('subscriptions.hours');
    expect(within(hours).getByTestId('subscriptions.hours.range.label')).toHaveTextContent('Time range');
    await waitFor(() => expect(t.client.of('GET /v1/me/subscriptions/usage/hours').length).toBeGreaterThan(0));
    expect(screen.getByTestId('subscriptions.add')).toHaveAttribute('href', '/subscriptions/manage');
  });
});

// The user's own subscription login of the second agent program: the hub names it in the summary only while its
// switch `multi_agent` is on (source `program`, `agent_hub.subscriptions.summary.program_rows`), so the page shows
// its row only then - with the components of every other row, its name by its provider.
describe("My subscriptions: the second agent program's own subscription", () => {
  const PROGRAM = id(60);
  const refused = { cause: 'provider_refused', blocker: 'manual', since: iso(NOW - 13 * H) };
  const program = (overrides: Record<string, unknown> = {}) =>
    sub(PROGRAM, {
      source: 'program',
      provider: 'openai',
      measured_at: iso(FRESH),
      state: 'usable',
      figure: figure(48, true, NOW + 2 * H),
      factors: [factor('five_hour', 40, NOW + 2 * H, 60), factor('seven_day', 20, NOW + 72 * H, 80)],
      program: { need: null },
      ...overrides,
    });

  /** One own subscription of the first program and, with `second`, the second program's login. */
  async function programWorld(second: Record<string, unknown> | null, asking: readonly string[] = []) {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1, { reading: read() })] }));
    await serve(t, 1, 'Seat');
    const first = sub(id(1), { measured_at: iso(FRESH), state: 'usable', figure: figure(63, true, NOW + 2 * H) });
    const subs = second === null ? [first] : [first, program(second)];
    t.client.on(SUMMARY, () => asked(NOW, asking, variant(NOW, subs)));
    await assertServedPair(t.client);
    return t;
  }

  it('shows it as a row of its own with its figure, beside the first one', async () => {
    const t = await programWorld({});
    mount(t, PAGES, '/subscriptions?list=1');
    await screen.findByTestId('subscriptions.list');
    await opened();
    expect(keys()).toEqual(expect.arrayContaining([id(1), PROGRAM]));
    const own = row(PROGRAM);
    expect(own).toHaveTextContent('Your ChatGPT subscription');
    expect(within(own).getByTestId('subscriptions.row.state')).toHaveTextContent(/^usable$/);
    expect(within(own).getByTestId('subscriptions.row.state')).toHaveAttribute('data-tone', 'good');
    expect(within(own).getByTestId('subscriptions.row.free')).toHaveTextContent('net 48% free');
    expect(within(own).getByTestId('subscriptions.row.when')).toHaveTextContent('Reset in 2 hr');
    // nothing to do: no login
    expect(within(own).queryByTestId('subscriptions.row.login')).toBeNull();
    expect(figureOf('usable')).toHaveTextContent('2 of 2');
  });

  it('asks for its login like the own subscription and leads to "Model access"', async () => {
    const t = await programWorld({ state: 'exhausted', figure: figure(0, false), program: { need: refused } }, [
      PROGRAM,
    ]);
    const { router } = mount(t, PAGES, '/subscriptions');
    const acting = await screen.findByTestId('subscriptions.acting');
    expect(keys('subscriptions.acting.list')).toEqual([PROGRAM]);
    const own = within(acting).getByText('Your ChatGPT subscription').closest<HTMLElement>('[data-key]')!;
    expect(within(own).getByTestId('subscriptions.row.state')).toHaveTextContent(/^Login needed$/);
    expect(within(own).getByTestId('subscriptions.row.when')).toHaveTextContent(
      /^the provider refused the subscription$/,
    );
    expect(figureOf('asking')).toHaveTextContent('Action needed1');
    fireEvent.click(within(own).getByTestId('subscriptions.row.login'));
    expect(await screen.findByTestId('settings')).toBeInTheDocument();
    expect(address(router)).toBe('/subscriptions/access');
  });

  it('names it in German', async () => {
    const t = await programWorld({});
    mount(t, PAGES, '/subscriptions?list=1', 'de');
    await screen.findByTestId('subscriptions.list');
    await opened();
    expect(row(PROGRAM)).toHaveTextContent('Dein ChatGPT-Abo');
    expect(within(row(PROGRAM)).getByTestId('subscriptions.row.free')).toHaveTextContent('netto 48 % frei');
  });

  it('shows a login the hub does not verify as "not verifiable" on the full list, without a code or an error', async () => {
    // the hub's verdict (the rule of the first program's records) gives no code: no empty bracket, no catalog reason
    const t = await programWorld({
      verdict: 'unverifiable',
      state: null,
      figure: null,
      measured_at: null,
      factors: [],
    });
    mount(t, PAGES, '/subscriptions/all');
    await opened();
    const workspace = () =>
      screen.getAllByTestId('subscriptions.section').find((found) => found.dataset.category === 'workspace')!;
    const programRow = () =>
      screen.queryAllByTestId('subscriptions.account').find((found) => found.dataset.key === PROGRAM);
    // the category, then each provider's group in it (a category with a line per provider), once the page is loaded
    await waitFor(() => {
      for (const button of workspace().querySelectorAll<HTMLButtonElement>('[aria-expanded="false"]'))
        fireEvent.click(button);
      expect(programRow()).toBeDefined();
    });
    const shown = programRow()!;
    const details = shown.querySelector<HTMLButtonElement>('[aria-expanded]')!;
    if (details.getAttribute('aria-expanded') !== 'true') fireEvent.click(details);
    expect(shown).toHaveTextContent('Subscription (not verifiable)');
    expect(within(shown).getByTestId('subscriptions.account.none')).toHaveTextContent(/^not verifiable$/);
    expect(within(shown).getByTestId('subscriptions.unverifiable')).not.toHaveAttribute('data-code');
    expect(within(shown).getByTestId('subscriptions.unverifiable.why')).toHaveTextContent(
      /^Not verifiable – not counted as usable, no session uses it$/,
    );
    // the (i) of the category names it among the ones left out, with the same word
    fireEvent.click(within(workspace()).getByTestId('subscriptions.section.why'));
    for (const text of [shown.textContent!, document.body.textContent!]) {
      expect(text).not.toContain('()');
      expect(text).not.toMatch(/error code/i);
    }
    expect(document.body).toHaveTextContent('Subscription (not verifiable) – not verifiable: never usable');
  });

  it('shows no such row while the hub names none (the switch off)', async () => {
    const t = await programWorld(null);
    mount(t, PAGES, '/subscriptions?list=1');
    await screen.findByTestId('subscriptions.list');
    await opened();
    expect(keys()).toEqual([id(1)]);
    expect(screen.queryByText('Your ChatGPT subscription')).toBeNull();
  });
});

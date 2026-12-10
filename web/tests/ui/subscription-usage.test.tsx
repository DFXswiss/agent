// U-WEB-ui-subscriptions (KOR-75, ADR-103; calm pages ADR-796): "Who used how much" – the landing page
// `/subscriptions/usage` with its figures (subscriptions, in use, unused: rule E-58), the ten
// fullest subscriptions in use as rows (name, used share, time to the reset, the people who used most), the unused
// ones as one line and "Show all {n}"; its full list `/subscriptions/usage/all` with search, order and filters; the
// page of one subscription `/subscriptions/usage/:subscription` with its span, its measured use, its total and its
// people (tokens, share of the tokens, the estimated share of the quota – always marked as estimated –, the tokens by
// kind on request); the period (the 5-hour window, the week, a chosen span – an invalid span is refused before any
// request) in the address, kept by the links between the pages; loading, failure and reload, the empty state; the
// explanations closed until asked for; the usage through DFX access with the link to "Credit and usage". The pages
// themselves: reached through their lazy routes also directly, linked from "My subscriptions" and back, read only
// while open, the same guard and the subscriptions' own loading and failure. No ID is ever visible. The data come from
// the fake hub routes.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase, setActiveOrg } from '../../src/core/store/slices/session';
import { KIND, type SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { dayOf } from '../../src/core/subscriptions/usage';
import { routes } from '../../src/ui/screens/subscriptions/routes';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import {
  SubscriptionUsageAllScreen,
  SubscriptionUsageDetailScreen,
  SubscriptionUsageScreen,
} from '../../src/ui/screens/subscriptions/SubscriptionUsageScreen';
import { REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { nameOrgs } from '../../src/ui/subscriptions/useUsage';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { mount } from './chat-world';
import { names } from './org-world';

const NOW = T0 + 10 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
const USAGE = 'GET /v1/me/subscriptions/usage';
const SUB = '0190f000-0000-7000-8000-000000000501';
const OTHER = '0190f000-0000-7000-8000-000000000502';
const POOL = '0190f000-0000-7000-8000-000000000503';
const ADA = '0190f000-0000-7000-8000-0000000000a2';
const OWNER = '0190f000-0000-7000-8000-0000000000a3';
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-/;
const sub = (index: number) => `0190f000-0000-7000-8000-0000000006${String(index).padStart(2, '0')}`;

const person = (user: string, tokens: number, share: number, estimated: number | null) => ({
  user_id: user,
  requests: 3,
  input_tokens: tokens,
  output_tokens: 1,
  cache_read_tokens: 2,
  cache_write_tokens: 3,
  tokens,
  sessions: 2,
  token_share: share,
  estimated_percent: estimated,
});

const measured = (used: number) => ({
  used_percent: used,
  resets_at: iso(NOW + 2 * 3600_000),
  fetched_at: iso(NOW - 5 * 60_000),
});

function entry(t: CredWorld, overrides: Record<string, unknown> = {}) {
  return {
    subscription_id: SUB,
    owner_id: t.me.id,
    primary: false,
    own: true,
    since: iso(NOW - 3 * 3600_000),
    until: iso(NOW),
    measured: measured(40),
    total: { requests: 6, input_tokens: 16_000, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0,
      tokens: 16_000, sessions: 3 }, // prettier-ignore
    people: [person(t.me.id, 12_000, 0.75, 30), person(ADA, 4_000, 0.25, 10)],
    ...overrides,
  };
}

/** Another person's own subscription the user used: the own row only, no total, no reading. */
const foreign = (t: CredWorld) =>
  entry(t, {
    subscription_id: OTHER,
    owner_id: OWNER,
    own: false,
    primary: true,
    measured: null,
    total: null,
    people: [person(t.me.id, 950, 1, null)],
  });

async function world(): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: [
      {
        id: SUB,
        owner_id: t.me.id,
        primary: false,
        version: 1,
        epoch: 1,
        created_at: iso(NOW),
        updated_at: iso(NOW),
        reading: null,
      },
    ],
  }));
  const record = await storedRecord(t, KIND, { ...SUBSCRIPTION, name: 'Team' }, { id: SUB });
  t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
  return t;
}

const PAGES = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/usage', element: <SubscriptionUsageScreen /> },
  { path: '/subscriptions/usage/all', element: <SubscriptionUsageAllScreen /> },
  { path: '/subscriptions/usage/:subscription', element: <SubscriptionUsageDetailScreen /> },
];

/** A page of "Who used how much" opened directly (a deep link). */
const open = (t: CredWorld, path = '/subscriptions/usage', locale: 'en' | 'de' = 'en') => mount(t, PAGES, path, locale);

const rows = () => screen.getAllByTestId('subusage.row');
const keys = (testId: string) =>
  [...screen.getByTestId(testId).children].map((node) => (node as HTMLElement).dataset.key);
const figure = (id: string) => screen.getByTestId(`subusage.overview.figure.${id}`);
const address = (router: ReturnType<typeof mount>['router']) =>
  `${router.state.location.pathname}${router.state.location.search}${router.state.location.hash}`;

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('who used how much: the landing page', () => {
  it('opens with the figures and the used subscriptions, the fullest first, each as one row', async () => {
    const t = await world();
    const full = entry(t, { subscription_id: sub(1), measured: measured(100), people: [person(ADA, 5, 1, 100)] });
    const near = entry(t, { subscription_id: sub(2), measured: measured(95), people: [], total: null });
    const pool = entry(t, { subscription_id: POOL, owner_id: OWNER, own: false, total: null, measured: measured(60) });
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [entry(t), foreign(t), near, pool, full] }));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(4));
    expect(t.client.of(USAGE)[0]!.target).toBe('/v1/me/subscriptions/usage?period=five_hour');
    // the summary first: the hub's rows, the ones it lists people for and the ones it lists none for – no
    // "full" or "nearly full", a level the hub does not deliver (rule E-58), and no figure that repeats the period of
    // the switch above
    expect([...screen.getByTestId('subusage.overview.figures').children].map((node) => node.textContent)).toEqual([
      'Subscriptions5',
      'In use4',
      'Unused1',
    ]);
    expect(figure('all')).toHaveTextContent('Subscriptions5');
    expect(figure('used')).toHaveTextContent('In use4');
    expect(figure('unused')).toHaveTextContent('Unused1');
    expect(screen.getByTestId('subusage.period.five_hour')).toBeChecked();
    // the fullest first, a subscription without a reading last; the unused one is no row
    expect(keys('subusage.list')).toEqual([sub(1), POOL, SUB, OTHER]);
    expect(screen.getByRole('list', { name: 'The fullest subscriptions in use' })).toBe(
      screen.getByTestId('subusage.list'),
    );
    const own = rows()[2]!;
    const link = within(own).getByTestId('subusage.row.link');
    expect(link).toHaveTextContent(/^Team$/);
    expect(link).toHaveAttribute('href', `/subscriptions/usage/${SUB}`);
    const meter = within(own).getByRole('meter', { name: 'Used share of the window of Team' });
    expect(meter).toHaveAttribute('aria-valuetext', '40%');
    expect(within(own).getByTestId('subusage.row.used')).toHaveAttribute('data-tone', 'neutral');
    expect(within(own).getByTestId('subusage.row.reset')).toHaveTextContent('Reset in 2 hr');
    expect(within(own).getByTestId('subusage.row.people')).toHaveTextContent(/^you 75%, .+ 25%$/);
    expect(within(own).queryByTestId('subusage.row.foreign')).toBeNull();
    expect(own.closest('li')).toHaveAttribute('data-own', 'yes');
    expect(own.closest('li')).toHaveAttribute('data-used', 'yes');
    expect(within(rows()[0]!).getByTestId('subusage.row.used')).toHaveAttribute('data-tone', 'bad');
    // another person's own subscription: named by its owner, the own use only, no reading and so no reset
    const theirs = rows()[3]!;
    expect(within(theirs).getByTestId('subusage.row.link')).toHaveTextContent('Subscription of');
    expect(within(theirs).getByTestId('subusage.row.foreign')).toHaveTextContent('your use only');
    expect(within(theirs).getByTestId('subusage.row.unmeasured')).toHaveTextContent('No measurement of this window');
    expect(within(theirs).getByTestId('subusage.row.reset')).toBeEmptyDOMElement();
    expect(within(theirs).queryByRole('meter')).toBeNull();
    expect(theirs.closest('li')).toHaveAttribute('data-own', 'no');
    // a further subscription of another owner: a sentence, never its owner, its ID only behind the copy control
    const shared = rows()[1]!;
    expect(within(shared).getByTestId('subusage.row.link')).toHaveTextContent(/^Shared subscription$/);
    expect(shared).not.toHaveTextContent('Subscription of');
    expect(within(shared).getByRole('button', { name: 'Copy the ID of Shared subscription' })).toBeInTheDocument();
    expect(within(shared).getByTestId('subusage.row.used')).toHaveAttribute('data-tone', 'neutral');
    // the unused subscription is one line that leads to the full list filtered by them
    const unused = screen.getByTestId('subusage.overview.remainder');
    expect(unused).toHaveTextContent('Show 1 unused subscription');
    expect(unused).toHaveAttribute('href', '/subscriptions/usage/all?use=unused');
    // five subscriptions: no "show all"
    expect(screen.queryByTestId('subusage.overview.show-all')).toBeNull();
    // no ID anywhere on the page
    expect(screen.getByTestId('subscriptions.usage.page').textContent).not.toMatch(UUID);
  });

  it('shows ten rows of more and leads to the full list, keeping the period of its address', async () => {
    const t = await world();
    const many = Array.from({ length: 12 }, (_, index) =>
      entry(t, {
        subscription_id: sub(index),
        measured: measured(index === 11 ? 96 : index),
        people:
          index >= 10
            ? []
            : [person(t.me.id, 5, 0.4, 1), person(ADA, 4, 0.3, 1), person(OWNER, 3, 0.2, 1), person(OTHER, 1, 0.1, 1)],
      }),
    );
    t.client.on(USAGE, () => ({ period: 'week', subscriptions: many }));
    const { router } = open(t, '/subscriptions/usage?period=week');
    await waitFor(() => expect(rows()).toHaveLength(10));
    expect(t.client.of(USAGE)[0]!.target).toBe('/v1/me/subscriptions/usage?period=week');
    expect(screen.getByTestId('subusage.period.week')).toBeChecked();
    expect(figure('used')).toHaveTextContent('In use10');
    expect(figure('unused')).toHaveTextContent('Unused2');
    expect(keys('subusage.list')[0]).toBe(sub(9));
    const all = screen.getByTestId('subusage.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', '/subscriptions/usage/all?period=week');
    expect(screen.getByTestId('subusage.overview.remainder')).toHaveTextContent('Show 2 unused subscriptions');
    expect(screen.getByTestId('subusage.overview.remainder')).toHaveAttribute(
      'href',
      '/subscriptions/usage/all?period=week&use=unused',
    );
    // the three people who used most, the rest as a count
    const people = within(rows()[0]!).getByTestId('subusage.row.people');
    expect(people).toHaveTextContent(/^you 40%, .+ 30%, .+ 20%, \+1$/);
    // on the landing page they take at most two lines, so ten rows with long names stay a calm page (ADR-796 C2);
    // the whole text is the title
    const first = screen.getByTestId('subusage.list').firstElementChild!;
    expect(first).toHaveAttribute('data-lines', 'two');
    expect(first).toHaveClass('group');
    expect(people).toHaveClass('group-data-[lines=two]:line-clamp-2');
    expect(people).toHaveAttribute('title', people.textContent);
    expect(within(rows()[0]!).getByTestId('subusage.row.link')).toHaveAttribute(
      'href',
      `/subscriptions/usage/${sub(9)}?period=week`,
    );
    fireEvent.click(all);
    expect(address(router)).toBe('/subscriptions/usage/all?period=week');
    expect(await screen.findByTestId('subusage.all.rows')).toHaveAttribute('data-total', '12');
    // the full list shows the people of a row in full: no row there asks for two lines
    await waitFor(() => expect(rows().length).toBeGreaterThan(0));
    expect(screen.getByTestId('subusage.all.rows').querySelector('[data-lines]')).toBeNull();
    expect(rows()[0]!.closest('.group')).toBeNull();
  });

  it('switches to the week and to a chosen span in its address, and refuses an invalid span', async () => {
    const t = await world();
    t.client.on(USAGE, (_body, target) => {
      const period = new URL(String(target), 'https://hub.example').searchParams.get('period');
      return { period, subscriptions: [entry(t, { people: [], measured: null, total: null })] };
    });
    const { router } = open(t);
    // only unused subscriptions: the figures, no row, the line of the unused ones
    expect(await screen.findByTestId('subusage.none')).toHaveTextContent('No use in this period.');
    expect(screen.queryByTestId('subusage.list')).toBeNull();
    expect(figure('unused')).toHaveTextContent('Unused1');
    fireEvent.click(screen.getByTestId('subusage.period.week'));
    await waitFor(() => expect(t.client.of(USAGE).at(-1)!.target).toContain('period=week'));
    expect(address(router)).toBe('/subscriptions/usage?period=week');
    // the explanation is closed until asked for
    expect(screen.queryByTestId('subusage.estimate-note')).toBeNull();
    fireEvent.click(screen.getByTestId('subusage.explain.toggle'));
    expect(address(router)).toBe('/subscriptions/usage?period=week&explain=1');
    expect(screen.getByTestId('subusage.estimate-note')).toHaveTextContent('an estimate');
    expect(screen.getByTestId('subusage.explain.total')).toHaveTextContent('Most of it usually is "cache read"');
    expect(screen.getByTestId('subusage.explain.unmeasured')).toHaveTextContent('cannot be estimated');
    expect(screen.getByTestId('subusage.explain.tool')).toHaveTextContent('agent-platform subscriptions usage');
    fireEvent.click(screen.getByTestId('subusage.period.range'));
    await waitFor(() => expect(t.client.of(USAGE).at(-1)!.target).toContain('period=range&since='));
    expect(router.state.location.search).toBe(
      `?period=range&explain=1&from=${dayOf(NOW - 6 * 86_400_000)}&to=${dayOf(NOW)}`,
    );
    expect(screen.getByTestId('subusage.estimate-note')).toHaveTextContent('measures no quota for a chosen period');
    expect(screen.getByTestId('subusage.period.range')).toBeChecked();
    const calls = t.client.of(USAGE).length;
    fireEvent.change(screen.getByTestId('subusage.from'), { target: { value: '2025-01-01' } });
    expect(await screen.findByTestId('subusage.range-invalid')).toHaveTextContent('at most 92 days');
    expect(screen.queryByTestId('subusage.overview')).toBeNull();
    expect(screen.queryByTestId('subusage.loading')).toBeNull();
    expect(t.client.of(USAGE)).toHaveLength(calls);
    fireEvent.change(screen.getByTestId('subusage.from'), { target: { value: '2026-11-20' } });
    fireEvent.change(screen.getByTestId('subusage.to'), { target: { value: '2026-11-21' } });
    await waitFor(() => expect(screen.queryByTestId('subusage.range-invalid')).toBeNull());
    await waitFor(() => expect(t.client.of(USAGE).length).toBeGreaterThan(calls));
    expect(router.state.location.search).toContain('from=2026-11-20&to=2026-11-21');
    // back to the default period: the address names neither a period nor a span
    fireEvent.click(screen.getByTestId('subusage.period.five_hour'));
    expect(address(router)).toBe('/subscriptions/usage?explain=1');
  });

  it('says when nobody used anything, reports a failure, reloads and refreshes', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    let answer: () => unknown = () => {
      throw new HubError('not_found', 404);
    };
    t.client.on(USAGE, () => answer());
    open(t);
    expect(await screen.findByTestId('subusage.load-failed')).toHaveAttribute('data-code', 'not_found');
    answer = () => ({ period: 'five_hour', subscriptions: [] });
    fireEvent.click(screen.getByTestId('subusage.reload'));
    expect(await screen.findByTestId('subusage.empty')).toHaveTextContent('Nobody used a subscription');
    expect(screen.queryByTestId('subusage.overview')).toBeNull();
    const calls = t.client.of(USAGE).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS);
    });
    expect(t.client.of(USAGE).length).toBeGreaterThan(calls);
    answer = () => ({ broken: true });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS);
    });
    expect(await screen.findByTestId('subusage.load-failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('shows the loading state and an unnamed own subscription', async () => {
    const t = await world();
    let release: (value: unknown) => void = () => undefined;
    t.client.on(USAGE, () => new Promise((resolve) => (release = resolve)));
    open(t);
    expect(await screen.findByTestId('subusage.loading')).toHaveTextContent('Loading usage');
    const alone = entry(t, { subscription_id: OTHER, people: [person(t.me.id, 10, 1, 40)] });
    await act(async () => release({ period: 'five_hour', subscriptions: [alone] }));
    expect(within(rows()[0]!).getByTestId('subusage.row.link')).toHaveTextContent(/^subscription$/);
    expect(screen.queryByTestId('subusage.overview.remainder')).toBeNull();
  });

  it('links the usage through DFX access to the page "Credit and usage", its one place (ADR-642)', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [] }));
    const { router } = open(t);
    expect(await screen.findByTestId('subusage.dfx')).toHaveTextContent('No organization chosen.');
    expect(screen.queryByTestId('subusage.dfx.link')).toBeNull();
    act(() => setActiveOrg(t.store, t.org));
    // the table per person is on the page of the organization only: not read, not shown here
    expect(screen.queryByTestId('subusage.dfx.people')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/billing`)).toHaveLength(0);
    fireEvent.click(screen.getByTestId('subusage.dfx.link'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/billing`);
  });

  it('drops answers that arrive after the page was left', async () => {
    const t = await world();
    setActiveOrg(t.store, t.org);
    let usage: (value: unknown) => void = () => undefined;
    let refuse: (error: unknown) => void = () => undefined;
    t.client.on(USAGE, () => new Promise((resolve) => (usage = resolve)));
    open(t);
    expect(await screen.findByTestId('subusage.loading')).toBeVisible();
    fireEvent.click(screen.getByTestId('subusage.period.week'));
    await waitFor(() => expect(t.client.of(USAGE)).toHaveLength(2));
    const first = usage;
    t.client.on(USAGE, () => new Promise((_resolve, reject) => (refuse = reject)));
    fireEvent.click(screen.getByTestId('subusage.period.five_hour'));
    await waitFor(() => expect(t.client.of(USAGE)).toHaveLength(3));
    cleanup();
    await act(async () => {
      first({ period: 'week', subscriptions: [] });
      refuse(new HubError('not_found', 404));
    });
    expect(screen.queryByTestId('subusage.section')).toBeNull();
  });

  it('speaks German, with one name for the page and percentages of the locale', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [entry(t, { measured: measured(23.5) })] }));
    open(t, '/subscriptions/usage', 'de');
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Wer hat wie viel genutzt');
    expect(screen.getByText(/Tokens und Sessions je Person/)).toBeVisible();
    expect(within(rows()[0]!).getByRole('meter')).toHaveAttribute('aria-valuetext', '23,5\u00a0%');
    expect(within(rows()[0]!).getByTestId('subusage.row.people')).toHaveTextContent(/^du 75 %, /);
    expect(figure('all')).toHaveTextContent('Abos1');
  });
});

describe('who used how much: the full list', () => {
  const list = (t: CredWorld) => [
    entry(t),
    foreign(t),
    entry(t, { subscription_id: sub(1), measured: measured(100), people: [], total: null }),
    entry(t, { subscription_id: sub(2), measured: measured(95), total: { ...entry(t).total, tokens: 90_000 } }),
  ];
  const allKeys = () => keys('subusage.all.rows');

  it('lists every subscription, the fullest first, with search, order and filters in its address', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: list(t) }));
    const { router } = open(t, '/subscriptions/usage/all');
    await waitFor(() => expect(screen.getByTestId('subusage.all.rows')).toHaveAttribute('data-total', '4'));
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Usage of all subscriptions');
    const back = screen.getByTestId('subusage.all.back');
    expect(back).toHaveTextContent('Who used how much');
    expect(back).toHaveAttribute('href', '/subscriptions/usage');
    expect(screen.getByTestId('subusage.all.rows').closest('[data-list]')).toHaveAttribute(
      'data-list',
      'subscriptions.usage',
    );
    expect(allKeys()).toEqual([sub(1), sub(2), SUB, OTHER]);
    expect(screen.getByTestId('subusage.all.count')).toHaveTextContent(/^4 entries$/);
    // an unused subscription says so in its row
    expect(within(rows()[0]!).getByTestId('subusage.row.people')).toHaveTextContent('not used');
    expect(rows()[0]!.closest('li')).toHaveAttribute('data-used', 'no');
    // the order
    fireEvent.change(screen.getByTestId('subusage.all.sort'), { target: { value: 'tokens' } });
    expect(address(router)).toBe('/subscriptions/usage/all?sort=tokens');
    expect(allKeys()).toEqual([sub(2), SUB, OTHER, sub(1)]);
    fireEvent.change(screen.getByTestId('subusage.all.sort'), { target: { value: 'name' } });
    // by the name the row shows: "Team" after the subscriptions the list does not name
    expect(allKeys().at(-1)).toBe(SUB);
    expect(new Set(allKeys().slice(0, 3))).toEqual(new Set([OTHER, sub(1), sub(2)]));
    fireEvent.change(screen.getByTestId('subusage.all.sort'), { target: { value: 'fullest' } });
    expect(address(router)).toBe('/subscriptions/usage/all');
    // the search matches names of subscriptions and of people
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search subscriptions and people' }), {
      target: { value: 'subscription of' },
    });
    expect(address(router)).toBe('/subscriptions/usage/all#q=subscription+of');
    expect(allKeys()).toEqual([OTHER]);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    // the two filters stand beside the search: by what the hub lists (people or none) and by its flag `own` – no
    // filter by a fill level of the page's own (rule E-58)
    expect(screen.queryByTestId('calm.filter.more')).toBeNull();
    expect(screen.queryByLabelText('Fill level')).toBeNull();
    fireEvent.change(screen.getByLabelText('Use'), { target: { value: 'unused' } });
    expect(address(router)).toBe('/subscriptions/usage/all?use=unused');
    expect(allKeys()).toEqual([sub(1)]);
    fireEvent.change(screen.getByLabelText('Use'), { target: { value: 'used' } });
    expect(allKeys()).toEqual([sub(2), SUB, OTHER]);
    fireEvent.change(screen.getByLabelText('Owner'), { target: { value: 'own' } });
    expect(allKeys()).toEqual([sub(2), SUB]);
    fireEvent.change(screen.getByLabelText('Owner'), { target: { value: 'foreign' } });
    expect(allKeys()).toEqual([OTHER]);
    expect(address(router)).toBe('/subscriptions/usage/all?use=used&owner=foreign');
    expect(screen.getByTestId('subusage.all.count')).toHaveTextContent(/^1 of 4 entries$/);
  });

  it('opens filtered by a link, switches the period and keeps it on the way back', async () => {
    const t = await world();
    t.client.on(USAGE, (_body, target) => ({
      period: new URL(String(target), 'https://hub.example').searchParams.get('period'),
      subscriptions: list(t),
    }));
    const { router } = open(t, '/subscriptions/usage/all?use=unused');
    await waitFor(() => expect(allKeys()).toEqual([sub(1)]));
    fireEvent.click(screen.getByTestId('subusage.period.week'));
    await waitFor(() => expect(t.client.of(USAGE).at(-1)!.target).toContain('period=week'));
    expect(address(router)).toBe('/subscriptions/usage/all?use=unused&period=week');
    await waitFor(() => expect(allKeys()).toEqual([sub(1)]));
    expect(screen.getByTestId('subusage.all.back')).toHaveAttribute('href', '/subscriptions/usage?period=week');
    // the explanations are here as well, closed
    expect(screen.getByTestId('subusage.explain')).toHaveAttribute('data-open', 'false');
    fireEvent.click(screen.getByTestId('subusage.period.range'));
    fireEvent.change(screen.getByTestId('subusage.from'), { target: { value: '2025-01-01' } });
    expect(await screen.findByTestId('subusage.range-invalid')).toBeVisible();
    // an invalid span: neither a list nor a count of one
    expect(screen.queryByTestId('subusage.all.count')).toBeNull();
    expect(screen.queryByTestId('subusage.loading')).toBeNull();
  });

  it('shows loading, a failure with reload and the empty state instead of a count', async () => {
    const t = await world();
    let answer: () => unknown = () => new Promise(() => undefined);
    t.client.on(USAGE, () => answer());
    open(t, '/subscriptions/usage/all');
    expect(await screen.findByTestId('subusage.loading')).toBeVisible();
    expect(screen.queryByTestId('subusage.all.count')).toBeNull();
    expect(screen.getByRole('searchbox')).toBeInTheDocument();
    cleanup();
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    open(t, '/subscriptions/usage/all');
    expect(await screen.findByTestId('subusage.load-failed')).toHaveAttribute('data-code', 'unavailable');
    answer = () => ({ period: 'five_hour', subscriptions: [] });
    fireEvent.click(screen.getByTestId('subusage.reload'));
    expect(await screen.findByTestId('subusage.empty')).toHaveTextContent('Nobody used a subscription');
    expect(screen.getByTestId('subusage.all.count')).toHaveTextContent(/^0 entries$/);
  });

  it('waits for the subscriptions, reports their failure and sends a locked user to the sign-in', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [] }));
    let subscriptions: () => unknown = () => new Promise(() => undefined);
    t.client.on('GET /v1/me/subscriptions', () => subscriptions());
    open(t, '/subscriptions/usage/all');
    expect(await screen.findByTestId('subscriptions.loading')).toBeVisible();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Usage of all subscriptions');
    expect(screen.getByTestId('subscriptions.usage.up')).toHaveAttribute('href', '/subscriptions/usage');
    expect(t.client.of(USAGE)).toHaveLength(0);
    cleanup();
    subscriptions = () => {
      throw new HubError('unavailable', 503);
    };
    open(t, '/subscriptions/usage/all');
    expect(await screen.findByTestId('subscriptions.load-failed')).toHaveAttribute('data-code', 'unavailable');
    subscriptions = () => ({ subscriptions: [] });
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    expect(await screen.findByTestId('subusage.empty')).toBeVisible();
    cleanup();
    setPhase(t.store, 'locked');
    const { router } = open(t, '/subscriptions/usage/all?period=week');
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fsubscriptions%2Fusage%2Fall%3Fperiod%3Dweek');
  });
});

describe('who used how much: one subscription', () => {
  const people = () => screen.getAllByTestId('subusage.person');

  it('shows the span, the measured use, the total and every person with the estimated share', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [entry(t), foreign(t)] }));
    const { router } = open(t, `/subscriptions/usage/${SUB}`);
    await waitFor(() => expect(people()).toHaveLength(2));
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Team$/);
    expect(screen.getByTestId('subusage.detail.back')).toHaveAttribute('href', '/subscriptions/usage');
    expect(screen.getByTestId('subusage.detail.rows').closest('[data-list]')).toHaveAttribute(
      'data-list',
      'subscriptions.usage.people',
    );
    const facts = screen.getByTestId('subusage.subscription');
    expect(facts).toHaveAttribute('data-own', 'yes');
    expect(facts).toHaveAttribute('data-key', SUB);
    expect(within(facts).getByTestId('subusage.span')).toHaveTextContent(/ to /);
    expect(within(facts).getByRole('meter', { name: 'Used share of the window of Team' })).toHaveAttribute(
      'aria-valuetext',
      '40%',
    );
    expect(within(facts).getByTestId('subusage.measured')).toHaveTextContent('Measured 5 min. ago');
    expect(within(facts).getByTestId('subusage.measured')).toHaveTextContent('Reset in 2 hr');
    expect(within(facts).queryByTestId('subusage.foreign')).toBeNull();
    expect(within(facts).queryByTestId('subusage.subscription.id')).toBeNull();
    // the total: tokens and the measured use as its share of the quota, the kinds on request
    const total = within(facts).getByTestId('subusage.total');
    expect(total).toHaveTextContent('Total16K tokens');
    expect(within(total).getByTestId('subusage.total.estimated')).toHaveTextContent('≈ 40%');
    expect(within(total).queryByTestId('subusage.tokens.parts')).toBeNull();
    fireEvent.click(within(total).getByTestId('subusage.total.detail.toggle'));
    expect(within(total).getByTestId('subusage.tokens.parts')).toHaveTextContent(
      'Input16KOutput0Cache read0Cache write0Tokens in total16KSessions3',
    );
    // the people, the largest share first
    expect(people().map((row) => row.dataset.user)).toEqual([t.me.id, ADA]);
    const me = people()[0]!;
    expect(within(me).getByTestId('subusage.person.name')).toHaveTextContent(/^you$/);
    expect(within(me).getByTestId('subusage.tokens')).toHaveTextContent('12K tokens');
    expect(within(me).getByRole('meter', { name: 'Share of you of the tokens' })).toHaveAttribute(
      'aria-valuetext',
      '75%',
    );
    expect(me).toHaveTextContent('Share of the quota (estimated): ≈ 30%');
    fireEvent.click(within(me).getByTestId('subusage.person.detail.toggle'));
    expect(within(me).getByTestId('subusage.tokens.parts')).toHaveTextContent(
      'Input12KOutput1Cache read2Cache write3Tokens in total12KSessions2',
    );
    // an answer without sessions per person (an older hub): no list of sessions
    expect(within(me).queryByTestId('subusage.person.sessions')).toBeNull();
    // order and search
    fireEvent.change(screen.getByTestId('subusage.detail.sort'), { target: { value: 'name' } });
    expect(address(router)).toBe(`/subscriptions/usage/${SUB}?sort=name`);
    expect(new Set(people().map((row) => row.dataset.user))).toEqual(new Set([t.me.id, ADA]));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search people' }), { target: { value: 'YOU' } });
    expect(people().map((row) => row.dataset.user)).toEqual([t.me.id]);
    expect(screen.getByRole('main').textContent).not.toMatch(UUID);
  });

  it('orders people of the same name by their share, and shows an invalid span instead of the people', async () => {
    const t = await world();
    // two people the user's client cannot name carry the same words
    t.client.on(USAGE, () => ({
      period: 'five_hour',
      subscriptions: [entry(t, { people: [person(ADA, 1_000, 0.2, 5), person(OWNER, 4_000, 0.8, 20)] })],
    }));
    open(t, `/subscriptions/usage/${SUB}?sort=name`);
    await waitFor(() => expect(people()).toHaveLength(2));
    expect(people().map((row) => row.dataset.user)).toEqual([OWNER, ADA]);
    cleanup();
    open(t, `/subscriptions/usage/${SUB}?period=range&from=2025-01-01&to=2026-12-01`);
    expect(await screen.findByTestId('subusage.range-invalid')).toHaveTextContent('at most 92 days');
    expect(screen.queryByTestId('subusage.detail.rows')).toBeNull();
    expect(screen.queryByTestId('subusage.person')).toBeNull();
  });

  it('shows another person’s subscription with the own use only, and a further one of another owner by a sentence', async () => {
    const t = await world();
    const pool = entry(t, {
      subscription_id: POOL,
      owner_id: OWNER,
      own: false,
      total: null,
      measured: measured(100),
      people: [],
    });
    t.client.on(USAGE, () => ({
      period: 'week',
      subscriptions: [foreign(t), pool, entry(t, { subscription_id: sub(3), measured: measured(75) })],
    }));
    open(t, `/subscriptions/usage/${OTHER}?period=week`);
    await waitFor(() => expect(people()).toHaveLength(1));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Subscription of');
    expect(screen.getByTestId('subusage.detail.back')).toHaveAttribute('href', '/subscriptions/usage?period=week');
    const facts = screen.getByTestId('subusage.subscription');
    expect(facts).toHaveAttribute('data-own', 'no');
    expect(within(facts).getByTestId('subusage.foreign')).toHaveTextContent('you see your own use only');
    expect(within(facts).getByTestId('subusage.measured')).toHaveTextContent(/^No measurement of this window$/);
    expect(within(facts).queryByTestId('subusage.total')).toBeNull();
    expect(within(people()[0]!).getByTestId('subusage.estimated')).toHaveTextContent(/^–$/);
    cleanup();
    open(t, `/subscriptions/usage/${POOL}?period=week`);
    const shared = await screen.findByTestId('subusage.subscription');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Shared subscription$/);
    expect(within(shared).getByRole('button', { name: 'Copy the ID of Shared subscription' })).toBeInTheDocument();
    expect(within(shared).getByTestId('subusage.measured.used')).toHaveAttribute('data-tone', 'bad');
    expect(within(shared).getByTestId('subusage.none')).toHaveTextContent('No use in this period.');
    expect(screen.queryByTestId('subusage.person')).toBeNull();
    expect(screen.getByRole('main').textContent).not.toMatch(UUID);
    cleanup();
    open(t, `/subscriptions/usage/${sub(3)}?period=week`);
    // the colour of the bar is the one "My subscriptions" gives the share that is left (a quarter: amber)
    const amber = await screen.findByTestId('subusage.subscription');
    expect(within(amber).getByTestId('subusage.measured.used')).toHaveAttribute('data-tone', 'warn');
    // the list does not hold this own subscription: it has no name of its own
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^subscription$/);
  });

  it('shows a subscription of the workspace with its total and every person by the name of its organization', async () => {
    // ADR-896: another owner's subscription the user's sessions may use through an organization of the user
    const t = await world();
    const team = '0190f000-0000-7000-8000-0000000000b1';
    t.client.on('GET /v1/me/subscriptions', () => ({
      subscriptions: [
        {
          id: SUB,
          owner_id: t.me.id,
          primary: false,
          version: 1,
          epoch: 1,
          created_at: iso(NOW),
          updated_at: iso(NOW),
          reading: null,
        },
      ],
      shared: [{ id: POOL, via: { pool: false, orgs: [team] }, owner_id: OWNER, reading: null }],
    }));
    // the organization the subscription is shared through names Ada; the active one does not
    names({ ...t, org: team } as never, { [ADA]: 'Ada' });
    const workspace = entry(t, {
      subscription_id: POOL,
      owner_id: OWNER,
      own: false,
      workspace: true,
      measured: null,
      total: { requests: 4, input_tokens: 5_000, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0,
        tokens: 5_000, sessions: 2 }, // prettier-ignore
      people: [person(ADA, 4_000, 0.4, null), person(t.me.id, 1_000, 0.1, null)],
    });
    t.client.on(USAGE, () => ({ period: 'week', subscriptions: [workspace, foreign(t)] }));
    open(t, '/subscriptions/usage?period=week');
    await waitFor(() => expect(rows()).toHaveLength(2));
    // the row names who used it and says nothing of "your use only"
    const row = rows().find((item) => item.closest('li')!.dataset.key === POOL)!;
    expect(within(row).getByTestId('subusage.row.people')).toHaveTextContent(/^Ada 40%, you 10%$/);
    expect(within(row).queryByTestId('subusage.row.foreign')).toBeNull();
    cleanup();
    open(t, `/subscriptions/usage/${POOL}?period=week`);
    await waitFor(() => expect(people()).toHaveLength(2));
    const facts = screen.getByTestId('subusage.subscription');
    expect(within(facts).queryByTestId('subusage.foreign')).toBeNull();
    expect(within(facts).getByTestId('subusage.workspace')).toHaveTextContent(
      'A subscription of your workspace: you see the use of every member of your organizations who used it.',
    );
    expect(within(facts).getByTestId('subusage.total')).toHaveTextContent('Total5K tokens');
    expect(people().map((item) => within(item).getByTestId('subusage.person.name').textContent)).toEqual([
      'Ada',
      'you',
    ]);
    // a subscription outside the workspace says so and has no note of the workspace
    cleanup();
    open(t, `/subscriptions/usage/${OTHER}?period=week`);
    const other = await screen.findByTestId('subusage.subscription');
    expect(within(other).getByTestId('subusage.foreign')).toBeVisible();
    expect(within(other).queryByTestId('subusage.workspace')).toBeNull();
  });

  it('names people by every organization of the user and every one a shared subscription is usable through', () => {
    const row = (key: string, use: SubscriptionRow['use'], source: SubscriptionRow['source'] = 'shared') =>
      ({ key, source, use }) as SubscriptionRow;
    // the known organizations, a share of two organizations, the operator's pool (no organization) and an own record
    expect(
      nameOrgs(
        ['org-b', 'org-a'],
        [
          row('1', { pool: false, orgs: ['org-c', 'org-a'] }),
          row('2', { pool: true, orgs: [] }),
          row('3', 'own', 'record'),
          row('4', null),
          row('5', { pool: false, orgs: ['org-d'] }, 'record'),
        ],
      ),
    ).toEqual(['org-a', 'org-b', 'org-c']);
  });

  it('marks the total of a chosen span without an estimate', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'range', subscriptions: [entry(t, { measured: null })] }));
    open(t, `/subscriptions/usage/${SUB}?period=range&from=2026-11-20&to=2026-11-21`);
    const total = await screen.findByTestId('subusage.total');
    expect(total).toHaveTextContent('Total16K tokens');
    expect(within(total).getByTestId('subusage.total.estimated')).toHaveTextContent(/^–$/);
    expect(t.client.of(USAGE).at(-1)!.target).toContain('period=range&since=2026-11-');
    expect(screen.getByTestId('subusage.from')).toHaveValue('2026-11-20');
    expect(screen.getByTestId('subusage.to')).toHaveValue('2026-11-21');
    // only the end of the span changes: a valid span is read
    const calls = t.client.of(USAGE).length;
    fireEvent.change(screen.getByTestId('subusage.to'), { target: { value: '2026-11-22' } });
    await waitFor(() => expect(t.client.of(USAGE).length).toBeGreaterThan(calls));
    fireEvent.click(screen.getByTestId('subusage.explain.toggle'));
    expect(screen.getByTestId('subusage.estimate-note')).toHaveTextContent('measures no quota');
  });

  it('says when the period holds nothing of the subscription, loads, fails and waits for the subscriptions', async () => {
    const t = await world();
    let answer: () => unknown = () => ({ period: 'five_hour', subscriptions: [foreign(t)] });
    t.client.on(USAGE, () => answer());
    open(t, `/subscriptions/usage/${SUB}`);
    expect(await screen.findByTestId('subusage.detail.gone')).toHaveTextContent('no use of this subscription');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Usage of a subscription');
    expect(screen.queryByTestId('subusage.subscription')).toBeNull();
    cleanup();
    answer = () => new Promise(() => undefined);
    open(t, `/subscriptions/usage/${SUB}`);
    expect(await screen.findByTestId('subusage.loading')).toBeVisible();
    expect(screen.queryByTestId('subusage.detail.count')).toBeNull();
    cleanup();
    answer = () => {
      throw new HubError('not_found', 404);
    };
    open(t, `/subscriptions/usage/${SUB}`);
    expect(await screen.findByTestId('subusage.load-failed')).toHaveAttribute('data-code', 'not_found');
    cleanup();
    t.client.on('GET /v1/me/subscriptions', () => new Promise(() => undefined));
    open(t, `/subscriptions/usage/${SUB}`);
    expect(await screen.findByTestId('subscriptions.loading')).toBeVisible();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Usage of a subscription');
    cleanup();
    setPhase(t.store, 'locked');
    const { router } = open(t, `/subscriptions/usage/${SUB}`);
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
  });
});

describe('the pages of "Who used how much"', () => {
  it('open directly through their lazy routes, with their own headings', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [entry(t)] }));
    mount(t, routes as never, '/subscriptions/usage');
    const page = await screen.findByTestId('subscriptions.usage.page');
    expect(within(page).getByRole('heading', { level: 1 })).toHaveTextContent('Who used how much');
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(t.client.of(USAGE)).toHaveLength(1);
    cleanup();
    mount(t, routes as never, '/subscriptions/usage/all');
    expect(await screen.findByTestId('subusage.all')).toBeVisible();
    cleanup();
    mount(t, routes as never, `/subscriptions/usage/${SUB}`);
    expect(await screen.findByTestId('subusage.detail')).toBeVisible();
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Team');
  });

  it('is linked from "My subscriptions", which reads no usage overview, and links back', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [entry(t)] }));
    const { router } = mount(t, PAGES, '/subscriptions');
    // the subscriptions are read and shown: the page has everything it shows, and still no request of the overview
    expect(await screen.findByTestId('subscriptions.add')).toBeVisible();
    expect(screen.queryByTestId('subusage.section')).toBeNull();
    expect(t.client.of(USAGE)).toHaveLength(0);
    const link = screen.getByTestId('subscriptions.usage.link');
    expect(link).toHaveTextContent('Who used how much');
    expect(link).toHaveAttribute('href', '/subscriptions/usage');
    fireEvent.click(link);
    expect(router.state.location.pathname).toBe('/subscriptions/usage');
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(t.client.of(USAGE)).toHaveLength(1);
    const back = screen.getByTestId('subscriptions.usage.back');
    expect(back).toHaveTextContent('Back to My subscriptions');
    expect(back).toHaveAttribute('href', '/subscriptions');
    fireEvent.click(back);
    expect(router.state.location.pathname).toBe('/subscriptions');
    expect(await screen.findByTestId('subscriptions.page')).toBeVisible();
    expect(screen.queryByTestId('subusage.section')).toBeNull();
    expect(t.client.of(USAGE)).toHaveLength(1);
  });

  it('names both links in German, with the one name of the page', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [] }));
    mount(t, PAGES, '/subscriptions', 'de');
    expect(await screen.findByTestId('subscriptions.usage.link')).toHaveTextContent('Wer hat wie viel genutzt');
    fireEvent.click(screen.getByTestId('subscriptions.usage.link'));
    expect(await screen.findByTestId('subscriptions.usage.back')).toHaveTextContent('Zurück zu Meine Abos');
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Wer hat wie viel genutzt');
  });

  it('sends a locked user to the sign-in and back, without reading the usage', async () => {
    const t = await world();
    setPhase(t.store, 'locked');
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [] }));
    const { router } = open(t);
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fsubscriptions%2Fusage');
    expect(screen.queryByTestId('subscriptions.usage.page')).toBeNull();
    expect(t.client.of(USAGE)).toHaveLength(0);
  });

  it('shows the overview only once the subscriptions are read: loading, failure and reload', async () => {
    const t = await world();
    t.client.on(USAGE, () => ({ period: 'five_hour', subscriptions: [] }));
    let list: () => unknown = () => new Promise(() => undefined);
    t.client.on('GET /v1/me/subscriptions', () => list());
    open(t);
    expect(await screen.findByTestId('subscriptions.loading')).toHaveTextContent('Loading the subscriptions…');
    // the heading and the explanation stand at once
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Who used how much');
    expect(screen.getByText(/Tokens and sessions per person/)).toBeVisible();
    expect(screen.queryByTestId('subusage.section')).toBeNull();
    cleanup();
    list = () => {
      throw new HubError('unavailable', 503);
    };
    open(t);
    const failed = await screen.findByTestId('subscriptions.load-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('subscriptions.loading')).toBeNull();
    expect(screen.queryByTestId('subusage.section')).toBeNull();
    expect(t.client.of(USAGE)).toHaveLength(0);
    list = () => ({ subscriptions: [] });
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    expect(await screen.findByTestId('subusage.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
  });
});

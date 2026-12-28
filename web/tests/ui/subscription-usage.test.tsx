// U-WEB-ui-subscriptions (KOR-75, ADR-103; calm pages ADR-796; the owner's decision of 2026-12-11): "Who used how
// much" – the landing page `/subscriptions/usage` with one row per person, the most consumed first (the hub's order):
// the figures of the people (people with use, consumed in total, who consumed most), the one sentence that explains
// the unit (percent of one subscription's quota; tokens for a chosen span), per person the name, the share of
// everybody's consumption as a bar with its value as text, the consumption, tokens and sessions, and the subscriptions
// the person used only on request; the view per subscription and the unused subscriptions as secondary links; "Show
// all {n}" to the full list of the people `/subscriptions/usage/people` with search and order; the view per
// subscription `/subscriptions/usage/all` with search, order and filters; the page of one subscription
// `/subscriptions/usage/:subscription` with its span, its measured use, its total and its people (tokens, share of the
// tokens, the estimated share of the quota – always marked as estimated –, the tokens by kind on request); the period
// (the 5-hour window, the week, a chosen span – an invalid span is refused before any request) in the address, kept by
// the links between the pages; loading, failure and reload, the empty state; the explanations closed until asked for;
// the usage through DFX access with the link to "Credit and usage". The pages themselves: reached through their lazy
// routes also directly, linked from "My subscriptions" and back, read only while open, the same guard and the
// subscriptions' own loading and failure. No ID is ever visible. The data come from the fake hub routes.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase, setActiveOrg } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/credentials/subscriptions';
import type { SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { dayOf } from '../../src/core/subscriptions/usage';
import { routes } from '../../src/ui/screens/subscriptions/routes';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import {
  SubscriptionUsageAllScreen,
  SubscriptionUsageDetailScreen,
  SubscriptionUsagePeopleScreen,
  SubscriptionUsageScreen,
} from '../../src/ui/screens/subscriptions/SubscriptionUsageScreen';
import { PEOPLE_SHOWN } from '../../src/ui/subscriptions/UsageOverview';
import { REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { nameOrgs } from '../../src/ui/subscriptions/useUsage';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { account, answer as summaryAnswer, SUMMARY, variant } from '../core/subscriptions/answer';
import { addresses, strangeAddress } from './addresses-world';
import { mount } from './chat-world';
import { infoTexts } from './explained';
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
const user = (index: number) => `0190f000-0000-7000-8000-0000000007${String(index).padStart(2, '0')}`;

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

/** One subscription of a person's detail: its ID, the person's tokens, share of its tokens and estimated share. */
type Use = readonly [id: string, tokens: number, share: number, estimated: number | null, provider?: string];

/** One person across subscriptions as the hub sends it. */
const overall = (
  id: string,
  quota: number | null,
  quotaShare: number | null,
  tokens: number,
  uses: readonly Use[],
  { sessions = 2, tokenShare = 0.5 }: { readonly sessions?: number; readonly tokenShare?: number } = {},
) => ({
  user_id: id,
  requests: 3,
  input_tokens: tokens,
  output_tokens: 0,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  tokens,
  sessions,
  quota_percent: quota,
  quota_share: quotaShare,
  token_share: tokenShare,
  subscriptions: uses.map(([subscription, used, share, estimated, provider]) => ({
    subscription_id: subscription,
    ...(provider === undefined ? {} : { provider }),
    tokens: used,
    token_share: share,
    estimated_percent: estimated,
  })),
});

type Overall = ReturnType<typeof overall>;

/** The total of `people` as the hub sends it (the fixture's own sums). */
const totalOf = (people: readonly Overall[]) => {
  const quotas = people.flatMap((item) => (item.quota_percent === null ? [] : [item.quota_percent]));
  const sum = (name: 'requests' | 'input_tokens' | 'tokens' | 'sessions') =>
    people.reduce((value, item) => value + item[name], 0);
  return {
    people: people.length,
    requests: sum('requests'),
    input_tokens: sum('input_tokens'),
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    tokens: sum('tokens'),
    sessions: sum('sessions'),
    quota_percent: quotas.length === 0 ? null : quotas.reduce((value, item) => value + item, 0),
  };
};

/** An answer of the hub: the period, the subscriptions and the people with their total. */
const answer = (period: string | null, subscriptions: readonly unknown[], people: readonly Overall[] = []) => ({
  period,
  subscriptions,
  people,
  people_total: totalOf(people),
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

/** The people of `entry(t)` alone. */
const peopleOf = (t: CredWorld) => [
  overall(t.me.id, 30, 0.75, 12_000, [[SUB, 12_000, 0.75, 30]]),
  overall(ADA, 10, 0.25, 4_000, [[SUB, 4_000, 0.25, 10]]),
];

type Handler = Parameters<CredWorld['client']['on']>[1];

/** What the hub answers to `people`: the first people of the whole answer `value` without the entries (LISTS-ADMIN). */
function firstPeople(value: unknown, target: string): unknown {
  const first = new URL(target, 'https://hub.example').searchParams.get('people');
  const whole = value as {
    subscriptions?: readonly { subscription_id: string; people: readonly unknown[]; address?: unknown }[];
    people?: readonly Overall[];
  };
  if (first === null || whole.subscriptions === undefined || whole.people === undefined) return value;
  // the entries are not there, so a person's subscription carries the address of its entry
  const carried = new Map(whole.subscriptions.map((item) => [item.subscription_id, item.address]));
  const addressed = (use: Overall['subscriptions'][number]) => {
    const address = carried.get(use.subscription_id) ?? null;
    return address === null ? use : { ...use, address };
  };
  return {
    ...whole,
    subscriptions: [],
    subscriptions_total: whole.subscriptions.length,
    subscriptions_unused: whole.subscriptions.filter((item) => item.people.length === 0).length,
    people: whole.people.slice(0, Number(first)).map((item) => ({
      ...item,
      subscriptions: item.subscriptions.slice(0, 10).map(addressed),
      subscriptions_total: item.subscriptions.length,
    })),
  };
}

/** The fake hub's answer of the usage; one without people (most tests of the subscriptions' pages) gets none. */
function onUsage(t: CredWorld, handler: Handler) {
  const fill = (value: unknown) => {
    if (typeof value !== 'object' || value === null || !('subscriptions' in value) || 'people' in value) return value;
    return { ...value, people: [], people_total: totalOf([]) };
  };
  t.client.on(USAGE, (...args: Parameters<Handler>) => {
    const value: unknown = handler(...args);
    const target = String(args[1]);
    return value instanceof Promise
      ? value.then((found) => firstPeople(fill(found), target))
      : firstPeople(fill(value), target);
  });
}

async function world(): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  // the owner of the shared subscription sealed its address for the organization's members; the owner's own
  // subscription serves sessions of the organization, its owner sealed its address there too: the list returns each
  // with its row
  const sealed = await addresses(t.store, t.org, {
    [POOL]: 'pool-team@example.com',
    [OTHER]: 'owners-own@example.com',
  });
  const shared = (id: string) => ({
    id,
    via: { pool: false, orgs: [t.org] },
    owner_id: OWNER,
    reading: null,
    address: sealed[id],
  });
  const own = (id: string) => ({
    id,
    owner_id: t.me.id,
    primary: false,
    version: 1,
    epoch: 1,
    created_at: iso(NOW),
    updated_at: iso(NOW),
    reading: null,
  });
  // the further own ones an answer of these tests names (`seat-1@example.com` …)
  const seats = [1, 2, 3].map((n) => [sub(n), { ...SUBSCRIPTION, email: `seat-${n}@example.com` }] as const);
  const bodies = [[SUB, { ...SUBSCRIPTION, name: 'Team' }] as const, ...seats];
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: bodies.map(([id]) => own(id)),
    shared: [shared(POOL), shared(OTHER)],
  }));
  for (const [id, body] of bodies) {
    const record = await storedRecord(t, KIND, body, { id });
    t.client.on(`GET /v1/subscriptions/${id}`, () => ({ owner_id: t.me.id, primary: false, record }));
  }
  return t;
}

const PAGES = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/usage', element: <SubscriptionUsageScreen /> },
  { path: '/subscriptions/usage/people', element: <SubscriptionUsagePeopleScreen /> },
  { path: '/subscriptions/usage/all', element: <SubscriptionUsageAllScreen /> },
  { path: '/subscriptions/usage/:subscription', element: <SubscriptionUsageDetailScreen /> },
];

/** A page of "Who used how much" opened directly (a deep link). */
const open = (t: CredWorld, path = '/subscriptions/usage', locale: 'en' | 'de' = 'en') => mount(t, PAGES, path, locale);

const rows = () => screen.getAllByTestId('subusage.row');
const persons = () => screen.getAllByTestId('subusage.people.person');
const users = (testId: string) =>
  [...screen.getByTestId(testId).children].map((node) => (node as HTMLElement).dataset.user);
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
  it('opens with the people, the most consumed first, each as one row with the subscriptions closed', async () => {
    const t = await world();
    const near = entry(t, { subscription_id: sub(2), measured: measured(95), people: [], total: null });
    const pool = entry(t, { subscription_id: POOL, owner_id: OWNER, own: false, total: null, measured: measured(60) });
    const people = [
      overall(
        t.me.id,
        75,
        0.6,
        12_950,
        [
          [SUB, 12_000, 0.75, 30, 'claude'],
          [POOL, 12_000, 0.75, 45, 'openai'],
          [OTHER, 950, 1, null],
        ],
        { sessions: 3, tokenShare: 0.7 },
      ),
      overall(ADA, 50, 0.4, 4_000, [[POOL, 4_000, 0.25, 15]], { sessions: 1 }),
    ];
    onUsage(t, () => answer('five_hour', [entry(t), foreign(t), near, pool], people));
    open(t);
    await waitFor(() => expect(persons()).toHaveLength(2));
    // the names of the own subscriptions follow once their records are opened (owner rule 2026-12-12)
    await waitFor(() => expect(screen.queryByTestId('subscriptions.opening')).toBeNull());
    expect(t.client.of(USAGE)[0]!.target).toBe('/v1/me/subscriptions/usage?period=five_hour&people=8');
    // the figures of the people, as the hub counts them
    expect([...screen.getByTestId('subusage.overview.figures').children].map((node) => node.textContent)).toEqual([
      'People with use2',
      'Consumed in total125%',
      'Consumed mostyou',
    ]);
    expect(screen.getByTestId('subusage.period.five_hour')).toBeChecked();
    // what the page shows and what the figures mean stand behind the one (i) of the heading, not on the page
    expect(screen.queryByText(/100% is one subscription's full window/)).toBeNull();
    expect(screen.getByTestId('subusage.figures.info')).toHaveAccessibleName('About “Who used how much”');
    expect(infoTexts('subusage.figures.info')).toEqual([
      expect.stringMatching(/^How much of the quota each person consumed/),
      expect.stringContaining("Consumption in % of one subscription's quota: 100% is one subscription's full window"),
      expect.stringContaining('Most of it usually is "cache read"'),
      expect.stringContaining('cannot be estimated'),
      expect.stringContaining('agent-platform subscriptions usage'),
    ]);
    // the hub's order: who consumed most first
    expect(users('subusage.list')).toEqual([t.me.id, ADA]);
    expect(screen.getByRole('list', { name: 'The people who consumed most' })).toBe(
      screen.getByTestId('subusage.list'),
    );
    const me = persons()[0]!;
    expect(within(me).getByTestId('subusage.people.name')).toHaveTextContent(/^you$/);
    // the bar has its value as text
    const meter = within(me).getByRole('meter', { name: 'Share of you of everything consumed' });
    expect(meter).toHaveAttribute('aria-valuetext', '60%');
    expect(within(me).getByTestId('subusage.people.share.value')).toHaveTextContent('60%');
    expect(within(me).getByTestId('subusage.people.consumed')).toHaveTextContent(/^≈ 75% of one subscription$/);
    expect(within(me).getByTestId('subusage.people.secondary')).toHaveTextContent(/^13K tokens · 3 sessions$/);
    expect(within(persons()[1]!).getByTestId('subusage.people.secondary')).toHaveTextContent(/ · 1 session$/);
    // one line per row from `lg` (calm pages C2): the figures hold their texts on one line, the name keeps one line
    // with the whole name as its title, and the toggle's target takes a line of 28 px
    expect(within(me).getByTestId('subusage.people.consumed')).toHaveClass('lg:w-64', 'lg:whitespace-nowrap');
    expect(within(me).getByTestId('subusage.people.secondary')).toHaveClass('lg:w-52', 'lg:whitespace-nowrap');
    expect(within(me).getByTestId('subusage.people.name')).toHaveClass('truncate');
    expect(within(me).getByTestId('subusage.people.name')).toHaveAttribute('title', 'you');
    expect(me).toHaveClass('[&>div>button]:-my-2');
    // which subscriptions: a detail, closed until asked for
    const toggle = within(me).getByTestId('subusage.people.detail.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveTextContent('Subscriptions3');
    expect(screen.queryByTestId('subusage.people.subs')).toBeNull();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    const subs = within(me).getAllByTestId('subusage.people.sub');
    expect(subs.map((item) => within(item).getByTestId('subusage.people.sub.link').textContent)).toEqual([
      // every subscription by its address, another person's own one too (decision of 2026-12-23)
      'claude@example.com',
      'pool-team@example.com',
      'owners-own@example.com',
    ]);
    // each names its provider; one an older hub names none for says so
    expect(subs.map((item) => within(item).getByTestId('subusage.people.sub.provider').textContent)).toEqual([
      'Claude',
      'ChatGPT',
      'Provider not reported',
    ]);
    expect(within(subs[0]!).getByTestId('subusage.people.sub.link')).toHaveAttribute(
      'href',
      `/subscriptions/usage/${SUB}`,
    );
    expect(within(subs[0]!).getByTestId('subusage.people.sub.figures')).toHaveTextContent(
      /^≈ 30% of its quota · 75% of its tokens$/,
    );
    expect(within(subs[2]!).getByTestId('subusage.people.sub.figures')).toHaveTextContent(
      /^no measured window · 100% of its tokens$/,
    );
    // the other person's detail stays closed
    expect(within(persons()[1]!).queryByTestId('subusage.people.subs')).toBeNull();
    // the view per subscription and the unused subscriptions are secondary links
    expect(screen.getByTestId('subusage.by-subscription')).toHaveAttribute('href', '/subscriptions/usage/all');
    expect(screen.getByTestId('subusage.by-subscription')).toHaveTextContent('Show by subscription');
    const unused = screen.getByTestId('subusage.overview.remainder');
    expect(unused).toHaveTextContent('Show 1 unused subscription');
    expect(unused).toHaveAttribute('href', '/subscriptions/usage/all?use=unused');
    // two people: no "show all"; no row of a subscription
    expect(screen.queryByTestId('subusage.overview.show-all')).toBeNull();
    expect(screen.queryByTestId('subusage.row')).toBeNull();
    // no ID anywhere on the page
    expect(screen.getByTestId('subscriptions.usage.page').textContent).not.toMatch(UUID);
  });

  it('shows the first people of more and leads to the full list of the people, keeping the period', async () => {
    const t = await world();
    const many = Array.from({ length: 12 }, (_, index) =>
      overall(user(index), index === 11 ? null : 50 - index, index === 11 ? null : 0.05, 100 - index, [
        [SUB, 100 - index, 0.05, index === 11 ? null : 50 - index],
      ]),
    );
    onUsage(t, () => answer('week', [entry(t)], many));
    const { router } = open(t, '/subscriptions/usage?period=week');
    expect(PEOPLE_SHOWN).toBe(8);
    await waitFor(() => expect(persons()).toHaveLength(PEOPLE_SHOWN));
    // the page reads the people it shows and nobody else
    expect(t.client.of(USAGE)[0]!.target).toBe('/v1/me/subscriptions/usage?period=week&people=8');
    expect(t.client.of(USAGE)).toHaveLength(1);
    expect(screen.getByTestId('subusage.period.week')).toBeChecked();
    expect(figure('people')).toHaveTextContent('People with use12');
    expect(users('subusage.list')).toEqual(many.slice(0, PEOPLE_SHOWN).map((item) => item.user_id));
    const all = screen.getByTestId('subusage.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', '/subscriptions/usage/people?period=week');
    expect(screen.getByTestId('subusage.by-subscription')).toHaveAttribute(
      'href',
      '/subscriptions/usage/all?period=week',
    );
    // no unused subscription: no line of them
    expect(screen.queryByTestId('subusage.overview.remainder')).toBeNull();
    fireEvent.click(all);
    expect(address(router)).toBe('/subscriptions/usage/people?period=week');
    expect(await screen.findByTestId('subusage.people.rows')).toHaveAttribute('data-total', '12');
    expect(t.client.of(USAGE).at(-1)!.target).toBe('/v1/me/subscriptions/usage?period=week');
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Usage of all people');
    expect(screen.getByTestId('subusage.people.rows').closest('[data-list]')).toHaveAttribute(
      'data-list',
      'subscriptions.usage.persons',
    );
    const back = screen.getByTestId('subusage.people.back');
    expect(back).toHaveAttribute('href', '/subscriptions/usage?period=week');
    // a person without a measured window: no bar, a dash
    await waitFor(() => expect(persons().length).toBeGreaterThan(10));
    const last = persons().at(-1)!;
    expect(within(last).getByTestId('subusage.people.unmeasured')).toHaveTextContent('no measured window');
    expect(within(last).getByTestId('subusage.people.consumed')).toHaveTextContent(/^–$/);
    expect(within(last).queryByRole('meter')).toBeNull();
    // the order: the hub's, the most tokens, the name; and the search
    const order = () => users('subusage.people.rows');
    expect(order()[0]).toBe(user(0));
    fireEvent.change(screen.getByTestId('subusage.people.sort'), { target: { value: 'tokens' } });
    expect(address(router)).toBe('/subscriptions/usage/people?period=week&sort=tokens');
    expect(order()[0]).toBe(user(0));
    fireEvent.change(screen.getByTestId('subusage.people.sort'), { target: { value: 'name' } });
    expect(order()).toHaveLength(12);
    fireEvent.change(screen.getByTestId('subusage.people.sort'), { target: { value: 'consumed' } });
    expect(order().at(-1)).toBe(user(11));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search people' }), { target: { value: 'nobody' } });
    expect(screen.queryAllByTestId('subusage.people.person')).toHaveLength(0);
    expect(screen.getByRole('main').textContent).not.toMatch(UUID);
  });

  it('names the first ten subscriptions of a person and leads to all of them per subscription', async () => {
    const t = await world();
    // of another owner, each with the address its entry carries: one without is not listed (ADR-1892 section 6e)
    const sealed = await addresses(
      t.store,
      t.org,
      Object.fromEntries(Array.from({ length: 12 }, (_, index) => [sub(index), `used-${index}@example.com`])),
    );
    const used = Array.from({ length: 12 }, (_, index) => ({
      ...foreign(t),
      subscription_id: sub(index),
      primary: false,
      address: sealed[sub(index)],
      people: [person(ADA, 100 - index, 1, null)],
    }));
    const mine = entry(t, { people: [person(t.me.id, 5, 1, null)], measured: null });
    const people = [
      overall(
        ADA,
        null,
        null,
        1_134,
        used.map((_, index): Use => [sub(index), 100 - index, 1, null]),
      ),
      overall(t.me.id, null, null, 5, [[SUB, 5, 1, null]]),
    ];
    onUsage(t, () => answer('week', [...used, mine], people));
    const { router } = open(t, '/subscriptions/usage?period=week');
    await waitFor(() => expect(persons()).toHaveLength(2));
    const toggle = within(persons()[0]!).getByTestId('subusage.people.detail.toggle');
    expect(toggle).toHaveTextContent('Subscriptions12');
    fireEvent.click(toggle);
    expect(screen.getAllByTestId('subusage.people.sub')).toHaveLength(10);
    const all = screen.getByTestId('subusage.people.all.show-all');
    expect(all).toHaveTextContent('Show all 12');
    fireEvent.click(all);
    expect(address(router)).toBe(`/subscriptions/usage/all?period=week&person=${ADA}`);
    // the subscriptions of this person alone; without the filter also the one the user used
    await waitFor(() => expect(screen.getByTestId('subusage.all.rows')).toHaveAttribute('data-total', '12'));
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(screen.getByTestId('subusage.all.rows')).toHaveAttribute('data-total', '13');
  });

  it('orders a chosen span by tokens: the bar is the share of the tokens, the figure the tokens', async () => {
    const t = await world();
    const people = [
      overall(t.me.id, null, null, 12_000, [[SUB, 12_000, 0.75, null]], { tokenShare: 0.75 }),
      overall(ADA, null, null, 4_000, [[SUB, 4_000, 0.25, null]], { tokenShare: 0.25 }),
    ];
    onUsage(t, () => answer('range', [entry(t, { measured: null })], people));
    open(t, '/subscriptions/usage?period=range&from=2026-11-20&to=2026-11-21');
    await waitFor(() => expect(persons()).toHaveLength(2));
    expect(figure('consumed')).toHaveTextContent('Tokens in total16K');
    expect(infoTexts('subusage.figures.info')[1]).toContain('People are ordered by tokens');
    const me = persons()[0]!;
    expect(within(me).getByRole('meter', { name: 'Share of you of all tokens' })).toHaveAttribute(
      'aria-valuetext',
      '75%',
    );
    expect(within(me).getByTestId('subusage.people.consumed')).toHaveTextContent(/^12K tokens$/);
    expect(within(me).getByTestId('subusage.people.secondary')).toHaveTextContent(/^2 sessions$/);
    // the full list of the people keeps the span and says the same
    cleanup();
    open(t, '/subscriptions/usage/people?period=range&from=2026-11-20&to=2026-11-21');
    await waitFor(() => expect(persons()).toHaveLength(2));
    expect(infoTexts('subusage.figures.info')[0]).toContain('People are ordered by tokens');
  });

  it('asks again for the figures of a chosen span while the hub still makes them', async () => {
    const t = await world();
    const id = 'made'.repeat(6);
    onUsage(t, (_body, target) =>
      new URL(String(target), 'https://hub.example').searchParams.get('order') === id
        ? answer('range', [entry(t, { measured: null })], [overall(ADA, null, null, 4_000, [], { tokenShare: 1 })])
        : { order: { id, state: 'waiting' } },
    );
    open(t, '/subscriptions/usage?period=range&from=2026-11-20&to=2026-11-21');
    await waitFor(() => expect(persons()).toHaveLength(1));
    const orders = t.client
      .of(USAGE)
      .map((call) => new URL(call.target, 'https://hub.example').searchParams.get('order'));
    expect(orders).toEqual(['new', id]);
  });

  it('switches to the week and to a chosen span in its address, and refuses an invalid span', async () => {
    const t = await world();
    onUsage(t, (_body, target) => {
      const period = new URL(String(target), 'https://hub.example').searchParams.get('period');
      return answer(period, [entry(t, { people: [], measured: null, total: null })]);
    });
    const { router } = open(t);
    // only unused subscriptions: nobody used anything, the views per subscription stay reachable
    expect(await screen.findByTestId('subusage.empty')).toHaveTextContent('Nobody used a subscription in this period.');
    expect(screen.queryByTestId('subusage.list')).toBeNull();
    expect(screen.getByTestId('subusage.overview.remainder')).toHaveTextContent('Show 1 unused subscription');
    expect(screen.getByTestId('subusage.by-subscription')).toBeVisible();
    fireEvent.click(screen.getByTestId('subusage.period.week'));
    await waitFor(() => expect(t.client.of(USAGE).at(-1)!.target).toContain('period=week'));
    expect(address(router)).toBe('/subscriptions/usage?period=week');
    fireEvent.click(screen.getByTestId('subusage.period.range'));
    await waitFor(() => expect(t.client.of(USAGE).at(-1)!.target).toContain('period=range&people=8&since='));
    expect(router.state.location.search).toBe(`?period=range&from=${dayOf(NOW - 6 * 86_400_000)}&to=${dayOf(NOW)}`);
    expect(screen.getByTestId('subusage.period.range')).toBeChecked();
    const calls = t.client.of(USAGE).length;
    fireEvent.change(screen.getByTestId('subusage.from'), { target: { value: '2025-01-01' } });
    expect(await screen.findByTestId('subusage.range-invalid')).toHaveTextContent('at most 92 days');
    expect(screen.queryByTestId('subusage.overview')).toBeNull();
    expect(screen.queryByTestId('subusage.secondary')).toBeNull();
    expect(screen.queryByTestId('subusage.loading')).toBeNull();
    expect(t.client.of(USAGE)).toHaveLength(calls);
    fireEvent.change(screen.getByTestId('subusage.from'), { target: { value: '2026-11-20' } });
    fireEvent.change(screen.getByTestId('subusage.to'), { target: { value: '2026-11-21' } });
    await waitFor(() => expect(screen.queryByTestId('subusage.range-invalid')).toBeNull());
    await waitFor(() => expect(t.client.of(USAGE).length).toBeGreaterThan(calls));
    expect(router.state.location.search).toContain('from=2026-11-20&to=2026-11-21');
    // back to the default period: the address names neither a period nor a span
    fireEvent.click(screen.getByTestId('subusage.period.five_hour'));
    expect(address(router)).toBe('/subscriptions/usage');
  });

  it.each([
    ['the overview', '/subscriptions/usage'],
    ['the people', '/subscriptions/usage/people'],
    ['the subscriptions', '/subscriptions/usage/all'],
    ['one subscription', `/subscriptions/usage/${SUB}`],
  ])('keeps the explanation of %s in the address', async (_, path) => {
    const t = await world();
    const people = [overall(t.me.id, null, null, 12_000, [[SUB, 12_000, 0.75, null]], { tokenShare: 0.75 })];
    onUsage(t, () => answer('week', [entry(t, { measured: null })], people));
    const { router } = open(t, `${path}?period=week&explain=1`);
    expect(await screen.findByTestId('subusage.figures.info.text')).toHaveTextContent('Most of it usually is');
    fireEvent.click(screen.getByTestId('subusage.figures.info.close'));
    expect(screen.queryByTestId('subusage.figures.info.text')).toBeNull();
    expect(address(router)).toBe(`${path}?period=week`);
    fireEvent.click(screen.getByTestId('subusage.figures.info'));
    expect(screen.getByTestId('subusage.figures.info.text')).toBeVisible();
    expect(address(router)).toBe(`${path}?period=week&explain=1`);
  });

  const refused = () => {
    throw new HubError('unavailable', 503);
  };
  it.each([
    ['the overview nobody used', '/subscriptions/usage', 'subusage.empty', 'usage', () => answer('week', [])],
    ['the overview after a failed read', '/subscriptions/usage', 'subusage.load-failed', 'usage', refused],
    ['the overview without the subscriptions', '/subscriptions/usage', 'subscriptions.load-failed', 'subs', refused],
    ['the people after a failed read', '/subscriptions/usage/people', 'subusage.load-failed', 'usage', refused],
    [
      'the people without the subscriptions',
      '/subscriptions/usage/people',
      'subscriptions.load-failed',
      'subs',
      refused,
    ],
    ['the subscriptions after a failed read', '/subscriptions/usage/all', 'subusage.load-failed', 'usage', refused],
    [
      'one subscription that is gone',
      `/subscriptions/usage/${SUB}`,
      'subusage.detail.gone',
      'usage',
      () => answer('week', []),
    ],
  ] as const)('opens and closes the explanation of %s by the address', async (_, path, state, failing, reply) => {
    const t = await world();
    if (failing === 'subs') t.client.on('GET /v1/me/subscriptions', reply);
    onUsage(t, reply);
    const { router } = open(t, `${path}?period=week&explain=1`);
    expect(await screen.findByTestId(state)).toBeInTheDocument();
    expect(screen.getByTestId('subusage.figures.info.text')).toHaveTextContent('Most of it usually is');
    fireEvent.click(screen.getByTestId('subusage.figures.info.close'));
    expect(screen.queryByTestId('subusage.figures.info.text')).toBeNull();
    expect(address(router)).toBe(`${path}?period=week`);
    fireEvent.click(screen.getByTestId('subusage.figures.info'));
    expect(screen.getByTestId('subusage.figures.info.text')).toBeVisible();
    expect(address(router)).toBe(`${path}?period=week&explain=1`);
  });

  it('says when nobody used anything, reports a failure, reloads and refreshes', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    let reply: () => unknown = () => {
      throw new HubError('not_found', 404);
    };
    onUsage(t, () => reply());
    open(t);
    expect(await screen.findByTestId('subusage.load-failed')).toHaveAttribute('data-code', 'not_found');
    reply = () => answer('five_hour', []);
    fireEvent.click(screen.getByTestId('subusage.reload'));
    expect(await screen.findByTestId('subusage.empty')).toHaveTextContent('Nobody used a subscription');
    expect(screen.queryByTestId('subusage.overview')).toBeNull();
    // no subscription at all: no link to the view per subscription either
    expect(screen.queryByTestId('subusage.secondary')).toBeNull();
    const calls = t.client.of(USAGE).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS);
    });
    expect(t.client.of(USAGE).length).toBeGreaterThan(calls);
    // an answer without the people (an older hub) is no answer of this page
    reply = () => ({ period: 'five_hour', subscriptions: [], people: [] });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS);
    });
    expect(await screen.findByTestId('subusage.load-failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('shows the loading state and the own login of the second provider in the detail of a person', async () => {
    const t = await world();
    // it is in the one list like every other own one and named by its address
    const login = { token: 'not-real', kind: 'oauth_login', email: 'program@example.com' };
    const record = await storedRecord(t, 'openai_subscription', login, { id: sub(8) });
    const list = (await t.client.request('GET', '/v1/me/subscriptions')) as { subscriptions: object[] };
    const own = { ...list.subscriptions[0]!, id: sub(8), provider: 'openai', primary: true };
    t.client.on('GET /v1/me/subscriptions', () => ({ ...list, subscriptions: [own, ...list.subscriptions] }));
    t.client.on(`GET /v1/subscriptions/${sub(8)}`, () => ({ owner_id: t.me.id, primary: true, record }));
    let release: (value: unknown) => void = () => undefined;
    onUsage(t, () => new Promise((resolve) => (release = resolve)));
    open(t);
    expect(await screen.findByTestId('subusage.loading')).toHaveTextContent('Loading usage');
    const alone = entry(t, { subscription_id: sub(8), people: [person(t.me.id, 10, 1, 40)] });
    const me = overall(t.me.id, 40, 1, 10, [[sub(8), 10, 1, 40]]);
    await act(async () => release(answer('five_hour', [alone], [me])));
    fireEvent.click(within(persons()[0]!).getByTestId('subusage.people.detail.toggle'));
    await waitFor(() =>
      expect(screen.getByTestId('subusage.people.sub.link')).toHaveTextContent(/^program@example\.com$/),
    );
    expect(screen.queryByTestId('subusage.overview.remainder')).toBeNull();
  });

  it('links the usage through DFX access to the page "Credit and usage", its one place (ADR-642)', async () => {
    const t = await world();
    onUsage(t, () => answer('five_hour', []));
    const { router } = open(t);
    expect(await screen.findByTestId('subusage.dfx')).toHaveTextContent('No organization chosen.');
    expect(infoTexts('subusage.dfx.info')).toHaveLength(1);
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
    onUsage(t, () => new Promise((resolve) => (usage = resolve)));
    open(t);
    expect(await screen.findByTestId('subusage.loading')).toBeVisible();
    fireEvent.click(screen.getByTestId('subusage.period.week'));
    await waitFor(() => expect(t.client.of(USAGE)).toHaveLength(2));
    const first = usage;
    onUsage(t, () => new Promise((_resolve, reject) => (refuse = reject)));
    fireEvent.click(screen.getByTestId('subusage.period.five_hour'));
    await waitFor(() => expect(t.client.of(USAGE)).toHaveLength(3));
    cleanup();
    await act(async () => {
      first(answer('week', []));
      refuse(new HubError('not_found', 404));
    });
    expect(screen.queryByTestId('subusage.section')).toBeNull();
  });

  it('speaks German, with one name for the page and percentages of the locale', async () => {
    const t = await world();
    const people = [overall(t.me.id, 23.5, 0.235, 12_000, [[SUB, 12_000, 0.75, 23.5]])];
    onUsage(t, () => answer('five_hour', [entry(t, { measured: measured(23.5) })], people));
    open(t, '/subscriptions/usage', 'de');
    await waitFor(() => expect(persons()).toHaveLength(1));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Wer hat wie viel genutzt');
    expect(infoTexts('subusage.figures.info')[1]).toContain('Verbrauch in % eines Abo-Kontingents');
    expect(within(persons()[0]!).getByRole('meter')).toHaveAttribute('aria-valuetext', '23,5\u00a0%');
    expect(within(persons()[0]!).getByTestId('subusage.people.name')).toHaveTextContent(/^du$/);
    // the text is compared with its spaces normalized: the no-break space of the locale is a space here
    expect(within(persons()[0]!).getByTestId('subusage.people.consumed')).toHaveTextContent(/^≈ 23,5 % eines Abos$/);
    expect(within(persons()[0]!).getByTestId('subusage.people.consumed').textContent).toMatch(
      /^≈ 23,5\u00a0% eines Abos$/,
    );
    expect(figure('people')).toHaveTextContent('Personen mit Nutzung1');
    expect(figure('top')).toHaveTextContent('Grösster Verbrauchdu');
    expect(screen.getByTestId('subusage.by-subscription')).toHaveTextContent('Nach Abo anzeigen');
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

  it('orders subscriptions with one address by the fuller one', async () => {
    const t = await world();
    const before = t.client.routes.get('GET /v1/me/subscriptions')!;
    // both shared subscriptions carry the same address
    const same = await addresses(t.store, t.org, { [POOL]: 'pool-team@example.com', [OTHER]: 'pool-team@example.com' });
    t.client.on('GET /v1/me/subscriptions', async (...sent) => {
      const list = (await before(...sent)) as { shared: { id: string }[] };
      return { ...list, shared: list.shared.map((row) => ({ ...row, address: same[row.id] })) };
    });
    const other = (id: string, used: number) => ({
      ...foreign(t),
      subscription_id: id,
      primary: false,
      measured: measured(used),
    });
    onUsage(t, () => ({ period: 'five_hour', subscriptions: [other(POOL, 20), other(OTHER, 80)] }));
    open(t, '/subscriptions/usage/all?sort=name');
    await waitFor(() => expect(screen.getAllByText('pool-team@example.com').length).toBeGreaterThan(1));
    expect(allKeys()).toEqual([OTHER, POOL]);
  });

  it('lists every subscription, the fullest first, with search, order and filters in its address', async () => {
    const t = await world();
    onUsage(t, () => ({ period: 'five_hour', subscriptions: list(t) }));
    const { router } = open(t, '/subscriptions/usage/all');
    await waitFor(() => expect(screen.getByTestId('subusage.all.rows')).toHaveAttribute('data-total', '4'));
    // the addresses of the own subscriptions follow once their records are opened (owner rule 2026-12-12)
    await screen.findByText('claude@example.com');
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
    // by the title the row shows: "claude@…" before "owners-own@…"
    expect(allKeys().indexOf(SUB)).toBeLessThan(allKeys().indexOf(OTHER));
    expect(new Set(allKeys())).toEqual(new Set([OTHER, SUB, sub(1), sub(2)]));
    fireEvent.change(screen.getByTestId('subusage.all.sort'), { target: { value: 'fullest' } });
    expect(address(router)).toBe('/subscriptions/usage/all');
    // the search matches the titles of subscriptions and the names of people
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search subscriptions and people' }), {
      target: { value: 'owners-own' },
    });
    // in the state of the page only, never in the address (review of pull request 2260)
    expect(address(router)).toBe('/subscriptions/usage/all');
    expect(allKeys()).toEqual([OTHER]);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    // one filter stands beside the search: by what the hub lists (people or none); the ones by its flag `own` and by a
    // person are behind "More filters" – no filter by a fill level of the page's own (rule E-58)
    for (const label of ['Owner', 'Person', 'Fill level']) expect(screen.queryByLabelText(label)).toBeNull();
    fireEvent.change(screen.getByLabelText('Use'), { target: { value: 'unused' } });
    expect(address(router)).toBe('/subscriptions/usage/all?use=unused');
    expect(allKeys()).toEqual([sub(1)]);
    fireEvent.change(screen.getByLabelText('Use'), { target: { value: 'used' } });
    expect(allKeys()).toEqual([sub(2), SUB, OTHER]);
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    expect(screen.getByLabelText('Person')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Owner'), { target: { value: 'own' } });
    expect(allKeys()).toEqual([sub(2), SUB]);
    fireEvent.change(screen.getByLabelText('Owner'), { target: { value: 'foreign' } });
    expect(allKeys()).toEqual([OTHER]);
    expect(address(router)).toBe('/subscriptions/usage/all?use=used&owner=foreign');
    expect(screen.getByTestId('subusage.all.count')).toHaveTextContent(/^1 of 4 entries$/);
  });

  it('neither shows nor counts a subscription without an address (ADR-1892 section 6e)', async () => {
    const t = await world();
    const unused = { people: [], total: null, measured: null };
    onUsage(t, () => ({
      period: 'five_hour',
      subscriptions: [
        entry(t),
        // an own one no list holds, and another owner's the hub names none for
        entry(t, { subscription_id: sub(8), ...unused }),
        entry(t, { subscription_id: sub(9), owner_id: OWNER, own: false, address: null, ...unused }),
      ],
    }));
    open(t, '/subscriptions/usage/all');
    await waitFor(() => expect(screen.getByTestId('subusage.all.rows')).toHaveAttribute('data-total', '1'));
    expect(allKeys()).toEqual([SUB]);
    expect(screen.getByTestId('subusage.all.count')).toHaveTextContent(/^1 entry$/);
    expect(screen.getByRole('main')).not.toHaveTextContent(sub(8));
    expect(screen.getByRole('main')).not.toHaveTextContent(sub(9));
  });

  it('opens filtered by a link, switches the period and keeps it on the way back', async () => {
    const t = await world();
    onUsage(t, (_body, target) => ({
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
    // the explanations are here as well, behind the (i) of the heading: per subscription the share is an estimate, and
    // for a chosen span no quota is measured
    expect(screen.getByTestId('subusage.figures.info')).toHaveAccessibleName('About “Usage of all subscriptions”');
    expect(infoTexts('subusage.figures.info')[0]).toContain('an estimate');
    fireEvent.click(screen.getByTestId('subusage.period.range'));
    expect(screen.getByTestId('subusage.range.unmeasured')).toHaveTextContent('measures no quota for a chosen period');
    expect(infoTexts('subusage.figures.info')).toHaveLength(3);
    fireEvent.change(screen.getByTestId('subusage.from'), { target: { value: '2025-01-01' } });
    expect(await screen.findByTestId('subusage.range-invalid')).toBeVisible();
    // an invalid span: neither a list nor a count of one
    expect(screen.queryByTestId('subusage.all.count')).toBeNull();
    expect(screen.queryByTestId('subusage.loading')).toBeNull();
  });

  it('shows loading, a failure with reload and the empty state instead of a count', async () => {
    const t = await world();
    let answer: () => unknown = () => new Promise(() => undefined);
    onUsage(t, () => answer());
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
    onUsage(t, () => ({ period: 'five_hour', subscriptions: [] }));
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

describe('who used how much: the rest of the people and the subscriptions', () => {
  it('names the people of a subscription row beyond three as a count, and a further one by its address', async () => {
    const t = await world();
    const crowded = entry(t, {
      people: [person(t.me.id, 4, 0.4, 1), person(ADA, 3, 0.3, 1), person(OWNER, 2, 0.2, 1), person(OTHER, 1, 0.1, 1)],
    });
    const pool = entry(t, {
      subscription_id: POOL,
      owner_id: OWNER,
      own: false,
      workspace: true,
      provider: 'openai',
    });
    onUsage(t, () => answer('five_hour', [crowded, pool]));
    open(t, '/subscriptions/usage/all');
    await waitFor(() => expect(rows()).toHaveLength(2));
    const own = rows().find((row) => row.closest('li')!.dataset.key === SUB)!;
    // every row names its provider (SUB-PROVIDER); an older hub names none, and the page guesses none
    expect(within(own).getByTestId('subusage.row.provider')).toHaveTextContent(/^Provider not reported$/);
    expect(within(own).getByTestId('subusage.row.people')).toHaveTextContent(/^you 40%, .+ 30%, .+ 20%, \+1$/);
    const shared = rows().find((row) => row.closest('li')!.dataset.key === POOL)!;
    expect(within(shared).getByTestId('subusage.row.provider')).toHaveTextContent(/^ChatGPT$/);
    await waitFor(() =>
      expect(within(shared).getByTestId('subusage.row.link')).toHaveTextContent(/^pool-team@example\.com$/),
    );
    expect(within(shared).getByRole('button', { name: 'Copy the ID of pool-team@example.com' })).toBeInTheDocument();
  });

  it('counts several unused subscriptions and leaves out one of a person without an address', async () => {
    const t = await world();
    const unused = (index: number) =>
      entry(t, { subscription_id: sub(index), people: [], total: null, measured: null });
    // a subscription the user's list does not hold and the hub names no address for (ADR-1892 section 6e)
    const me = overall(t.me.id, 30, 1, 12_000, [
      [SUB, 12_000, 0.75, 30],
      [sub(9), 5, 1, null],
    ]);
    onUsage(t, () => answer('five_hour', [entry(t), unused(1), unused(2)], [me]));
    open(t);
    await waitFor(() => expect(persons()).toHaveLength(1));
    expect(screen.getByTestId('subusage.overview.remainder')).toHaveTextContent('Show 2 unused subscriptions');
    fireEvent.click(screen.getByTestId('subusage.people.detail.toggle'));
    const links = screen.getAllByTestId('subusage.people.sub.link');
    expect(links).toHaveLength(1);
    // the address follows once the record is opened (owner rule 2026-12-12)
    await waitFor(() => expect(links[0]).toHaveTextContent(/^claude@example\.com$/));
    expect(screen.getByRole('main')).not.toHaveTextContent(sub(9));
  });

  it("titles another person's subscription the list does not hold by the address the hub sends with it", async () => {
    const t = await world();
    const sealed = await addresses(t.store, t.org, { [sub(9)]: 'colleague@example.com' });
    const theirs = entry(t, {
      subscription_id: sub(9),
      owner_id: OWNER,
      own: false,
      workspace: true,
      address: sealed[sub(9)],
      people: [person(ADA, 950, 1, 20)],
    });
    onUsage(t, () => answer('five_hour', [theirs], [overall(ADA, 20, 1, 950, [[sub(9), 950, 1, 20]])]));
    open(t);
    await waitFor(() => expect(persons()).toHaveLength(1));
    fireEvent.click(screen.getByTestId('subusage.people.detail.toggle'));
    const link = () => screen.getByTestId('subusage.people.sub.link');
    await waitFor(() => expect(link()).toHaveTextContent(/^colleague@example\.com$/));
    expect(link()).toHaveAttribute('href', `/subscriptions/usage/${sub(9)}`);
    expect(screen.getByRole('main').textContent).not.toMatch(UUID);
  });

  it('orders people of equal tokens on the full list by the hub, refuses an invalid span and waits for the subscriptions', async () => {
    const t = await world();
    const people = [
      overall(user(1), 20, 0.5, 100, [[SUB, 100, 0.5, 20]]),
      overall(user(2), 10, 0.25, 100, [[SUB, 100, 0.25, 10]]),
      overall(user(3), 10, 0.25, 500, [[SUB, 500, 0.25, 10]]),
    ];
    onUsage(t, () => answer('five_hour', [entry(t)], people));
    open(t, '/subscriptions/usage/people?sort=tokens');
    await waitFor(() => expect(persons()).toHaveLength(3));
    // the most tokens first; of equal tokens the hub's order
    expect(users('subusage.people.rows')).toEqual([user(3), user(1), user(2)]);
    cleanup();
    open(t, '/subscriptions/usage/people?period=range&from=2025-01-01&to=2026-12-01');
    expect(await screen.findByTestId('subusage.range-invalid')).toHaveTextContent('at most 92 days');
    expect(screen.queryByTestId('subusage.people.person')).toBeNull();
    expect(screen.queryByTestId('subusage.people.count')).toBeNull();
    cleanup();
    t.client.on('GET /v1/me/subscriptions', () => new Promise(() => undefined));
    open(t, '/subscriptions/usage/people');
    expect(await screen.findByTestId('subscriptions.loading')).toBeVisible();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Usage of all people');
    expect(screen.getByTestId('subscriptions.usage.up')).toHaveAttribute('href', '/subscriptions/usage');
    cleanup();
    setPhase(t.store, 'locked');
    const { router } = open(t, '/subscriptions/usage/people');
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
  });
});

describe('who used how much: one subscription', () => {
  const people = () => screen.getAllByTestId('subusage.person');

  it('shows the span, the measured use, the total and every person with the estimated share', async () => {
    const t = await world();
    onUsage(t, () => ({ period: 'five_hour', subscriptions: [entry(t), foreign(t)] }));
    const { router } = open(t, `/subscriptions/usage/${SUB}`);
    await waitFor(() => expect(people()).toHaveLength(2));
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    // the address follows once the record is opened (owner rule 2026-12-12)
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^claude@example\.com$/));
    expect(screen.getByTestId('subusage.detail.back')).toHaveAttribute('href', '/subscriptions/usage');
    expect(screen.getByTestId('subusage.detail.rows').closest('[data-list]')).toHaveAttribute(
      'data-list',
      'subscriptions.usage.people',
    );
    const facts = screen.getByTestId('subusage.subscription');
    expect(facts).toHaveAttribute('data-own', 'yes');
    expect(facts).toHaveAttribute('data-key', SUB);
    expect(within(facts).getByTestId('subusage.span')).toHaveTextContent(/ to /);
    expect(
      within(facts).getByRole('meter', { name: 'Used share of the window of claude@example.com' }),
    ).toHaveAttribute('aria-valuetext', '40%');
    expect(within(facts).getByTestId('subusage.measured')).toHaveTextContent('Measured 5 min ago');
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
    onUsage(t, () => ({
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

  it('shows another person’s subscription with the own use only, and a further one of another owner by its address', async () => {
    const t = await world();
    const pool = entry(t, {
      subscription_id: POOL,
      owner_id: OWNER,
      own: false,
      total: null,
      measured: measured(100),
      people: [],
    });
    onUsage(t, () => ({
      period: 'week',
      subscriptions: [foreign(t), pool, entry(t, { subscription_id: sub(3), measured: measured(75) })],
    }));
    open(t, `/subscriptions/usage/${OTHER}?period=week`);
    await waitFor(() => expect(people()).toHaveLength(1));
    // another person's own subscription by the address its owner sealed (decision of 2026-12-23)
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^owners-own@example\.com$/),
    );
    expect(screen.getByTestId('subusage.detail.back')).toHaveAttribute('href', '/subscriptions/usage?period=week');
    const facts = screen.getByTestId('subusage.subscription');
    expect(facts).toHaveAttribute('data-own', 'no');
    expect(within(facts).getByTestId('subusage.foreign')).toHaveTextContent(/your own use only\.$/);
    expect(within(facts).getByTestId('subusage.measured')).toHaveTextContent(/^No measurement of this window$/);
    expect(within(facts).queryByTestId('subusage.total')).toBeNull();
    expect(within(people()[0]!).getByTestId('subusage.estimated')).toHaveTextContent(/^–$/);
    cleanup();
    open(t, `/subscriptions/usage/${POOL}?period=week`);
    const shared = await screen.findByTestId('subusage.subscription');
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^pool-team@example\.com$/),
    );
    expect(within(shared).getByRole('button', { name: 'Copy the ID of pool-team@example.com' })).toBeInTheDocument();
    expect(within(shared).getByTestId('subusage.measured.used')).toHaveAttribute('data-tone', 'bad');
    expect(within(shared).getByTestId('subusage.none')).toHaveTextContent('No use in this period.');
    expect(screen.queryByTestId('subusage.person')).toBeNull();
    expect(screen.getByRole('main').textContent).not.toMatch(UUID);
    cleanup();
    open(t, `/subscriptions/usage/${sub(3)}?period=week`);
    // the colour of the bar is the one "My subscriptions" gives the share that is left (a quarter: amber)
    const amber = await screen.findByTestId('subusage.subscription');
    expect(within(amber).getByTestId('subusage.measured.used')).toHaveAttribute('data-tone', 'warn');
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^seat-3@example\.com$/));
  });

  it("titles another owner's subscription by the address its entry carries, never by a label (ADR-1892 section 6e)", async () => {
    const t = await world();
    const gone = sub(4);
    const sealed = await addresses(t.store, t.org, { [gone]: 'left-list@example.com', [POOL]: 'new-pool@example.com' });
    const shared = (id: string, overrides: Record<string, unknown> = {}) =>
      entry(t, {
        subscription_id: id,
        owner_id: OWNER,
        own: false,
        workspace: true,
        address: sealed[id],
        ...overrides,
      });
    // the entry's address opens for nobody: the ID alone
    const strange = shared(sub(5), { address: await strangeAddress(t.store, t.org) });
    onUsage(t, () => ({ period: 'week', subscriptions: [shared(gone), shared(POOL), strange] }));
    const heading = () => screen.getByRole('heading', { level: 1 });
    // one the reader's list does not hold
    open(t, `/subscriptions/usage/${gone}?period=week`);
    await waitFor(() => expect(heading()).toHaveTextContent(/^left-list@example\.com$/));
    cleanup();
    // the answer is newer than the list: its address counts
    open(t, `/subscriptions/usage/${POOL}?period=week`);
    await waitFor(() => expect(heading()).toHaveTextContent(/^new-pool@example\.com$/));
    cleanup();
    open(t, `/subscriptions/usage/${sub(5)}?period=week`);
    await waitFor(() => expect(heading()).toHaveTextContent(new RegExp(`^${sub(5)}$`)));
  });

  it('shows a subscription of the workspace with its total and every person by the name of its organization', async () => {
    // ADR-896: another owner's subscription the user's sessions may use through an organization of the user
    const t = await world();
    const team = '0190f000-0000-7000-8000-0000000000b1';
    // the addresses sealed for the members of the organization each subscription is or was shared through
    const sealed = await addresses(t.store, team, {
      [POOL]: 'pool-team@example.com',
      [OTHER]: 'owners-own@example.com',
    });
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
      shared: [
        {
          id: POOL,
          via: { pool: false, orgs: [team] },
          owner_id: OWNER,
          reading: null,
          address: sealed[POOL],
        },
      ],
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
    const across = [
      overall(ADA, null, null, 4_000, [[POOL, 4_000, 0.4, null]], { tokenShare: 0.8 }),
      overall(t.me.id, null, null, 1_950, [
        [POOL, 1_000, 0.1, null],
        [OTHER, 950, 1, null],
      ]),
    ];
    // one the list does not hold is shown by the address its entry carries (ADR-1892 section 6e)
    const outside = { ...foreign(t), address: sealed[OTHER] };
    onUsage(t, () => answer('week', [workspace, outside], across));
    open(t, '/subscriptions/usage?period=week');
    await waitFor(() => expect(persons()).toHaveLength(2));
    // every person of the organizations by the name of the organization the subscription is shared through
    expect(persons().map((item) => within(item).getByTestId('subusage.people.name').textContent)).toEqual([
      'Ada',
      'you',
    ]);
    fireEvent.click(within(persons()[0]!).getByTestId('subusage.people.detail.toggle'));
    await waitFor(() =>
      expect(within(persons()[0]!).getByTestId('subusage.people.sub.link')).toHaveTextContent(
        /^pool-team@example\.com$/,
      ),
    );
    cleanup();
    open(t, `/subscriptions/usage/${POOL}?period=week`);
    await waitFor(() => expect(people()).toHaveLength(2));
    const facts = screen.getByTestId('subusage.subscription');
    expect(within(facts).queryByTestId('subusage.foreign')).toBeNull();
    expect(within(facts).getByTestId('subusage.workspace')).toHaveTextContent(
      'A subscription of your workspace: the use of every member.',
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
    onUsage(t, () => ({ period: 'range', subscriptions: [entry(t, { measured: null })] }));
    open(t, `/subscriptions/usage/${SUB}?period=range&from=2026-11-20&to=2026-11-21`);
    const total = await screen.findByTestId('subusage.total');
    expect(total).toHaveTextContent('Total16K tokens');
    expect(within(total).getByTestId('subusage.total.estimated')).toHaveTextContent(/^–$/);
    const { target } = t.client.of(USAGE).at(-1)!;
    expect(target).toContain(`period=range&subscription=${SUB}&`);
    expect(target).toContain('&since=2026-11-');
    expect(screen.getByTestId('subusage.from')).toHaveValue('2026-11-20');
    expect(screen.getByTestId('subusage.to')).toHaveValue('2026-11-21');
    // only the end of the span changes: a valid span is read
    const calls = t.client.of(USAGE).length;
    fireEvent.change(screen.getByTestId('subusage.to'), { target: { value: '2026-11-22' } });
    await waitFor(() => expect(t.client.of(USAGE).length).toBeGreaterThan(calls));
    expect(screen.getByTestId('subusage.range.unmeasured')).toHaveTextContent('measures no quota');
  });

  it('says when the period holds nothing of the subscription, loads, fails and waits for the subscriptions', async () => {
    const t = await world();
    let answer: () => unknown = () => ({ period: 'five_hour', subscriptions: [foreign(t)] });
    onUsage(t, () => answer());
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
    onUsage(t, () => answer('five_hour', [entry(t)], peopleOf(t)));
    mount(t, routes as never, '/subscriptions/usage');
    const page = await screen.findByTestId('subscriptions.usage.page');
    expect(within(page).getByRole('heading', { level: 1 })).toHaveTextContent('Who used how much');
    await waitFor(() => expect(persons()).toHaveLength(2));
    expect(t.client.of(USAGE)).toHaveLength(1);
    cleanup();
    mount(t, routes as never, '/subscriptions/usage/people');
    expect(await screen.findByTestId('subusage.people')).toBeVisible();
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Usage of all people');
    cleanup();
    mount(t, routes as never, '/subscriptions/usage/all');
    expect(await screen.findByTestId('subusage.all')).toBeVisible();
    cleanup();
    mount(t, routes as never, `/subscriptions/usage/${SUB}`);
    expect(await screen.findByTestId('subusage.detail')).toBeVisible();
    // the address follows once the record is opened (owner rule 2026-12-12)
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('claude@example.com'));
  });

  it('is linked from "My subscriptions", which reads no usage overview, and links back', async () => {
    const t = await world();
    onUsage(t, () => answer('five_hour', [entry(t)], peopleOf(t)));
    // the overview reads the summary alone, no list: the reader's own subscription and the two shared ones
    const three = [account(SUB), account(POOL, { source: 'shared' }), account(OTHER, { source: 'shared' })];
    t.client.on(SUMMARY, () => summaryAnswer(NOW, variant(NOW, three)));
    const { router } = mount(t, PAGES, '/subscriptions');
    // the totals are read and shown: the page has everything it shows, and still no request of the overview
    expect(await screen.findByTestId('subscriptions.all.link')).toBeVisible();
    expect(screen.queryByTestId('subusage.section')).toBeNull();
    expect(t.client.of(USAGE)).toHaveLength(0);
    const link = screen.getByTestId('subscriptions.usage.link');
    expect(link).toHaveTextContent('Who used how much');
    expect(link).toHaveAttribute('href', '/subscriptions/usage');
    fireEvent.click(link);
    expect(router.state.location.pathname).toBe('/subscriptions/usage');
    await waitFor(() => expect(persons()).toHaveLength(2));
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
    onUsage(t, () => ({ period: 'five_hour', subscriptions: [] }));
    mount(t, PAGES, '/subscriptions', 'de');
    expect(await screen.findByTestId('subscriptions.usage.link')).toHaveTextContent('Wer hat wie viel genutzt');
    fireEvent.click(screen.getByTestId('subscriptions.usage.link'));
    expect(await screen.findByTestId('subscriptions.usage.back')).toHaveTextContent('Zurück zu Meine Abos');
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Wer hat wie viel genutzt');
  });

  it('sends a locked user to the sign-in and back, without reading the usage', async () => {
    const t = await world();
    setPhase(t.store, 'locked');
    onUsage(t, () => ({ period: 'five_hour', subscriptions: [] }));
    const { router } = open(t);
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fsubscriptions%2Fusage');
    expect(screen.queryByTestId('subscriptions.usage.page')).toBeNull();
    expect(t.client.of(USAGE)).toHaveLength(0);
  });

  it('shows the overview only once the subscriptions are read: loading, failure and reload', async () => {
    const t = await world();
    onUsage(t, () => ({ period: 'five_hour', subscriptions: [] }));
    let list: () => unknown = () => new Promise(() => undefined);
    t.client.on('GET /v1/me/subscriptions', () => list());
    open(t);
    expect(await screen.findByTestId('subscriptions.loading')).toHaveTextContent('Loading the subscriptions…');
    // the heading stands at once, no sentence below it (the DFX Work design)
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Who used how much');
    expect(screen.queryByText(/How much of the quota each person consumed/)).toBeNull();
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

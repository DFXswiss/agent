// U-WEB-ui-subscriptions (KOR-68, rule E-30): the card "My subscriptions" of the home page (hidden while loading, the
// way to add one, the three levels: total, subscriptions, windows), the page `/subscriptions` (loading, failure and
// reload, empty with "Add subscription" and "Add several", "Fable" and "least free first", the three levels with the
// one figure of every subscription – usable or not, when, net free – and its counted windows, every subscription once
// in its category (2026-12-02) with the facts the former table showed and "Log in now", the (i) of every figure, the
// redirect when locked), its refresh, the settings link and the guard. The data come from the fake hub routes of
// KOR-69 and are opened like in the browser (`loadSubscriptions`).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ed25519KeyPair } from '../../src/core/crypto/keys';
import { buildPlatformEntries } from '../../src/core/log/entries';
import { appendPlatform } from '../../src/core/log/platform';
import { formatClock, localTimeZone } from '../../src/core/i18n/format';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { KIND, OPERATOR_ROLE, sections, type SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { SectionList } from '../../src/ui/subscriptions/ProviderList';
import { routes } from '../../src/ui/screens/subscriptions/routes';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { section, SubscriptionsLink } from '../../src/ui/settings/sections/subscriptions';
import { needsUnlock } from '../../src/ui/shell/guard';
import { SubscriptionsCard } from '../../src/ui/subscriptions/SubscriptionsCard';
import { SubscriptionRequests } from '../../src/ui/subscriptions/SubscriptionRequests';
import { REFRESH_MS, useSubscriptions } from '../../src/ui/subscriptions/useSubscriptions';
import { receive } from '../../src/core/store/slices/notifications';
import { notificationTarget } from '../../src/core/notifications/text';
import { device, features, PARALLEL } from './device-requests';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { actor, seed, T0 } from '../core/log/world';
import { mount } from './chat-world';

const IMAGE = { width: 960, height: 600, data: '/9j/4AAQSkZJRgABAQ==' };

const NOW = T0 + 10 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
/** A time as the page writes it (time of day, with the date when it is not today). */
const clockAt = (at: number, locale: 'en' | 'de' = 'en') =>
  formatClock(at, { locale, timeZone: localTimeZone(), now: NOW });
const FRESH = iso(NOW - 5 * 60_000);
const OLD = iso(NOW - 2 * 3600_000);
const DEVICE = '0190f000-0000-7000-8000-0000000000d1';
const LIST = 'GET /v1/me/subscriptions';
/** A use that counts in the provider's total (the pool); without a use a further subscription is "measure only". */
const POOL = { pool: true, orgs: [] };

const id = (n: number) => `0190f000-0000-7000-8000-0000000005${String(n).padStart(2, '0')}`;

const win = (name: string, used: number, resets: number | null) => ({
  window: name,
  used_percent: used,
  resets_at: resets === null ? null : iso(resets),
  severity: null,
});

const measured = (windows: unknown[], overrides: Record<string, unknown> = {}) => ({
  fetched_at: FRESH,
  device_id: DEVICE,
  unreadable: false,
  windows,
  ...overrides,
});

const item = (n: number, overrides: Record<string, unknown> = {}) => ({
  id: id(n),
  owner_id: 'x',
  primary: false,
  version: 1,
  epoch: 1,
  created_at: FRESH,
  updated_at: FRESH,
  reading: null,
  ...overrides,
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function world(): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  return t;
}

/** A sealed record served at `GET /v1/subscriptions/{id}`. */
async function serveRecord(t: CredWorld, n: number, body: unknown, options: Parameters<typeof storedRecord>[3] = {}) {
  const record = await storedRecord(t, KIND, body, { id: id(n), ...options });
  t.client.on(`GET /v1/subscriptions/${id(n)}`, () => ({ owner_id: t.me.id, primary: false, record }));
}

/** The platform role `operator` with the operator subscriptions of the world's org granted. */
async function operator(t: CredWorld, subscriptions: unknown[]) {
  const root = await ed25519KeyPair(await seed('platform root'));
  const fresh = await appendPlatform(null, t.platform.entries, t.platform.root);
  const entries = await buildPlatformEntries(t.platform.state.headValue(), root.privateKey, [
    { type: 'role_grant', subject: t.me.id, role: OPERATOR_ROLE },
    { type: 'org_operator_subscriptions', org: t.org, granted: true },
  ]);
  setPlatform(t.store, await appendPlatform(fresh, entries, t.platform.root));
  t.client.on(`GET /v1/orgs/${t.org}/quotas`, () => ({
    own: { windows: [], unreadable: null, limited: null },
    operator: { granted: true, subscriptions },
    platform: { available: true },
  }));
}

const operatorSub = (label: string, used: number | null, fetched: string | null, state = 'usable') => ({
  label,
  state,
  readable: true,
  used_percent: used,
  resets_at: used === null ? null : iso(NOW + 3 * 3600_000),
  limited_at: null,
  until: null,
  fetched_at: fetched,
});

/** The hub's `state` of a subscription (ADR-081 section 6, `agent_hub.models.quotas`). */
const state = (usable: boolean, binding: string | null, release: number | null = null) => ({
  usable,
  binding,
  release: release === null ? null : iso(release),
});

/** Every kind of row: own, further, not logged in, not readable, not measured, unverifiable, operator. The states are
 *  those the hub derives from the readings. */
async function fullWorld(): Promise<CredWorld> {
  const t = await world();
  t.client.on(LIST, () => ({
    subscriptions: [
      item(1, {
        reading: measured([win('seven_day', 95, NOW + 30_000)], { fetched_at: OLD }),
        state: state(true, 'seven_day'),
      }),
      item(2, {
        primary: true,
        reading: measured([
          win('five_hour', 20, NOW + 125 * 60_000),
          win('seven_day', 50, NOW + 27 * 3600_000),
          win('weekly:opus', 75, null),
        ]),
        state: state(true, 'seven_day'),
      }),
      item(3),
      // not readable: the hub counts it as usable, as the summary of ADR-081 section 6 does
      item(4, { reading: measured([], { unreadable: true, device_id: null }), state: state(true, null) }),
      // the 5 hours have reset since the reading: free again, the week binds
      item(5, {
        reading: measured([win('five_hour', 72, NOW - 1000), win('seven_day', 10, NOW + 5 * 60_000)]),
        state: state(true, 'seven_day'),
      }),
      item(6),
      item(7, { updated_at: 'never' }),
    ],
  }));
  await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', note: 'night shifts', use: { pool: true, orgs: [t.org] } });
  t.client.on(`GET /v1/subscriptions/${id(2)}`, async () => ({
    owner_id: t.me.id,
    primary: true,
    record: await storedRecord(t, KIND, SUBSCRIPTION, { id: id(2), author: t.device }),
  }));
  await serveRecord(t, 3, { kind: 'setup_token', email: null, name: 'Spare', use: { pool: false, orgs: [] } });
  await serveRecord(t, 4, { ...SUBSCRIPTION, email: null, name: 'Beta', use: { pool: true, orgs: [] } });
  await serveRecord(t, 5, { ...SUBSCRIPTION, name: 'Gamma', use: { pool: false, orgs: [t.org] } });
  await serveRecord(t, 6, { ...SUBSCRIPTION, name: 'Delta' });
  // a record that does not verify (an author that is no writer, ADR-082 section 9.14) - not one the hub merely refused
  await serveRecord(t, 7, { ...SUBSCRIPTION, name: 'Ghost' }, { author: await actor('no writer') });
  await operator(t, [operatorSub('team-a', 40, FRESH), operatorSub('team-b', null, null, 'later')]);
  return t;
}

const account = (key: string) =>
  screen.getAllByTestId('subscriptions.account').find((found) => found.dataset.key === key)!;

/** Opens or closes a line (a total or a subscription) with its button; its first `aria-expanded` is its own. */
const toggle = (line: HTMLElement, open: boolean) => {
  const button = line.querySelector<HTMLButtonElement>('[aria-expanded]')!;
  if ((button.getAttribute('aria-expanded') === 'true') !== open) fireEvent.click(button);
};

/** A category of the page ("DFX Workspace" or "View only"). */
const category = (name: 'workspace' | 'view') =>
  screen.getAllByTestId('subscriptions.section').find((found) => found.dataset.category === name)!;

/** One fact of a subscription on the third level of the page. */
const fact = (key: string, name: string) =>
  within(account(key)).getByTestId(`subscriptions.account.fact.${name}`).textContent;

/** Opens the (i) of `button` (focused first, as a click or a tap does in the browser) and returns its sheet. */
const explain = (button: HTMLElement) => {
  button.focus();
  fireEvent.click(button);
  return screen.getByTestId(`${button.dataset.testid}.sheet`);
};

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the card of the home page', () => {
  it('is hidden while loading, then shows the way to add a subscription', async () => {
    const t = await world();
    const answer = deferred<unknown>();
    t.client.on(LIST, () => answer.promise);
    const { router } = mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    expect(screen.queryByTestId('subscriptions.card')).toBeNull();
    answer.resolve({ subscriptions: [] });
    expect(await screen.findByTestId('subscriptions.card.empty')).toHaveTextContent(
      'No subscription yet. Add one and the platform logs it in and measures it for you.Add subscription',
    );
    expect(screen.getByTestId('subscriptions.card')).toHaveTextContent('My subscriptions');
    expect(screen.getByTestId('subscriptions.card.add')).toHaveAttribute('href', '/subscriptions');
    fireEvent.click(screen.getByTestId('subscriptions.card.all'));
    expect(router.state.location.pathname).toBe('/subscriptions');
  });

  it('stays hidden when the hub cannot answer', async () => {
    const t = await world();
    t.client.on(LIST, () => {
      throw new HubError('not_found', 404);
    });
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(1));
    await act(async () => undefined);
    expect(screen.queryByTestId('subscriptions.card')).toBeNull();
  });

  it('shows the three levels: the total, a click the subscriptions, a click on one its windows', async () => {
    const t = await fullWorld();
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    const provider = await screen.findByTestId('subscriptions.provider');
    expect(provider).toHaveAttribute('data-provider', 'claude');
    expect(within(provider).getByTestId('subscriptions.provider.summary')).toHaveTextContent('Claude');
    // level 1: seven records and two token files – the line stands for all of them
    expect(within(provider).getByTestId('subscriptions.provider.total')).toHaveTextContent('9 subscriptions');
    // the hub's states: Team, own sessions, Beta (not readable), Gamma and team-a are usable; the others have no state;
    // Spare and Delta are only to look at ("measure only"), the record that does not open is not verifiable (ADR-082
    // section 9.14): neither usable nor one of N, counted apart
    expect(within(provider).getByTestId('subscriptions.provider.usable')).toHaveTextContent('usable now: 5 of 6');
    expect(within(provider).getByTestId('subscriptions.provider.view-only')).toHaveTextContent('2 view only');
    expect(within(provider).getByTestId('subscriptions.provider.unverifiable')).toHaveTextContent('1 not verifiable');
    // no account waits for a release
    expect(within(provider).queryByTestId('subscriptions.provider.release')).toBeNull();
    // the mean of the products 5 hours × week of the measured subscriptions: Team 5 (week only), own 80 × 50 = 40,
    // Gamma 100 (its 5 hours reset since) × 90 = 90, team-a 60 – 195 / 4; Beta is not readable and counted apart
    expect(within(provider).getByTestId('subscriptions.provider.free')).toHaveTextContent('net 48.8% free');
    // never "not readable" (2026-12-01): Beta asks for a login
    expect(within(provider).getByTestId('subscriptions.provider.asking')).toHaveTextContent('action needed: 1');
    // one value, "usable now" and the next release – no further time, no window
    expect(within(provider).queryByTestId('subscriptions.provider.reset')).toBeNull();
    expect(within(provider).getByTestId('subscriptions.provider.bar')).toHaveAttribute('data-level', 'ok');
    expect(within(provider).getByTestId('subscriptions.provider.bar')).toHaveAttribute('aria-valuenow', '49');
    expect(within(provider).getByTestId('subscriptions.provider.bar')).toHaveAttribute('aria-valuetext', '48.8% free');
    expect(within(provider).getByTestId('subscriptions.provider.bar')).toHaveAttribute(
      'aria-label',
      'Claude – 9 subscriptions',
    );
    expect(screen.queryByTestId('subscriptions.provider.details')).toBeNull();
    expect(screen.queryByTestId('subscriptions.account')).toBeNull();
    // level 2: a click lists the subscriptions, each with one line – no window one by one
    toggle(provider, true);
    const details = await screen.findByTestId('subscriptions.provider.details');
    expect(within(details).getAllByTestId('subscriptions.account')).toHaveLength(9);
    expect(within(details).queryAllByTestId('subscriptions.account.window')).toHaveLength(0);
    const own = within(account(id(2)));
    expect(own.getByTestId('subscriptions.account.summary')).toHaveTextContent('own sessions');
    expect(own.getByTestId('subscriptions.account.state')).toHaveTextContent('usable');
    expect(own.getByTestId('subscriptions.account.when')).toHaveTextContent(
      `resets ${clockAt(NOW + 27 * 3600_000)} (in 1 d 3 h)`,
    );
    expect(own.getByTestId('subscriptions.account.free')).toHaveTextContent('net 40% free');
    expect(own.getByTestId('subscriptions.account.bar')).toHaveAttribute('aria-label', 'own sessions');
    // level 3: a click on a subscription shows its 5 hours and its week with their resets (no week per model) and its
    // measurement
    toggle(own.getByTestId('subscriptions.account.details'), true);
    const windows = await own.findAllByTestId('subscriptions.account.window');
    expect(windows.map((line) => [line.dataset.window, line.textContent])).toEqual([
      ['five_hour', `5hresets ${clockAt(NOW + 125 * 60_000)} (in 2 h 5 min)80% free`],
      ['seven_day', `Weekresets ${clockAt(NOW + 27 * 3600_000)} (in 1 d 3 h)50% free`],
    ]);
    expect(own.getByTestId('subscriptions.account.age')).toHaveTextContent('measured 5 min ago · platform device');
    // the other subscriptions stay closed
    expect(within(account(id(1))).queryByTestId('subscriptions.account.windows')).toBeNull();
    toggle(provider, false);
    await waitFor(() => expect(screen.queryByTestId('subscriptions.provider.details')).toBeNull());
  });

  it('shows no Fable information, also with a week of Fable in the reading (ADR-091 section 3a)', async () => {
    const t = await world();
    const reset = NOW + 27 * 3600_000;
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([
            win('five_hour', 20, reset),
            win('seven_day', 40, reset),
            win('weekly:Fable', 100, reset),
          ]),
          state: state(true, 'seven_day'),
          fable_state: state(false, 'weekly:Fable', reset),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Alpha', use: POOL });
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    const provider = await screen.findByTestId('subscriptions.provider');
    // counted without Fable: 5 hours 80 % × week 60 % = 48 %, usable
    expect(within(provider).getByTestId('subscriptions.provider.free')).toHaveTextContent('net 48% free');
    expect(within(provider).getByTestId('subscriptions.provider.usable')).toHaveTextContent('usable now: 1 of 1');
    toggle(provider, true);
    await screen.findByTestId('subscriptions.provider.details');
    toggle(within(account(id(1))).getByTestId('subscriptions.account.details'), true);
    const windows = await within(account(id(1))).findAllByTestId('subscriptions.account.window');
    expect(windows.map((line) => line.dataset.window)).toEqual(['five_hour', 'seven_day']);
    expect(screen.getByTestId('subscriptions.card')).not.toHaveTextContent('Fable');
    expect(screen.queryByTestId('subscriptions.fable')).toBeNull();
  });

  it('says "not measured yet" while no account was read and "no data" when a read has no window', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1)] }));
    await serveRecord(t, 1, SUBSCRIPTION);
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    expect(await screen.findByTestId('subscriptions.provider.none')).toHaveTextContent('not measured yet');
    cleanup();
    t.client.on(LIST, () => ({ subscriptions: [item(1, { reading: measured([], { unreadable: true }) })] }));
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    expect(await screen.findByTestId('subscriptions.provider.none')).toHaveTextContent('no data');
    toggle(screen.getByTestId('subscriptions.provider'), true);
    // never "not readable": what is to be done, with the link to it and since when (an older hub names no need)
    expect(await screen.findByTestId('subscriptions.account.none')).toHaveTextContent('no data');
    expect(screen.getByTestId('subscriptions.need')).toHaveTextContent(
      'Login needed – log in now · for 5 min' +
        'the provider does not show the quota · this subscription is logged in your own way',
    );
    expect(screen.getByTestId('subscriptions.need.action')).toHaveAttribute('href', `/subscriptions?login=${id(1)}`);
    expect(document.body).not.toHaveTextContent('not readable');
    cleanup();
    // a reading with windows but no state of the hub yet: the account has no figure, its line says "no data"
    t.client.on(LIST, () => ({
      subscriptions: [item(1, { reading: measured([win('five_hour', 10, NOW + 60_000)]) })],
    }));
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    toggle(await screen.findByTestId('subscriptions.provider'), true);
    expect(await screen.findByTestId('subscriptions.account.none')).toHaveTextContent('no data');
  });
});

describe('the review of KOR-68', () => {
  it('marks an old headline on the closed line, names the source of every reading and caps the meter value', async () => {
    const t = await world();
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([win('seven_day', 130, NOW + 3600_000)], { fetched_at: OLD }),
          state: state(false, 'seven_day', NOW + 3600_000),
        }),
        item(2, {
          reading: measured([win('seven_day', 90, null)], { device_id: null }),
          state: state(true, 'seven_day'),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'One', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Two', use: POOL });
    await operator(t, [operatorSub('file', 10, FRESH)]);
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    const provider = await screen.findByTestId('subscriptions.provider');
    // the total counts an old reading: the line is marked old; 130 % used counts as 0 % left: (0 + 10 + 90) / 3
    expect(within(provider).getByTestId('subscriptions.provider.old')).toHaveTextContent('old (2 h ago)');
    expect(within(provider).getByTestId('subscriptions.provider.free')).toHaveTextContent('33.3% free');
    expect(within(provider).getByTestId('subscriptions.provider.bar')).toHaveAttribute('aria-valuenow', '33');
    expect(within(provider).getByTestId('subscriptions.provider.bar')).toHaveAttribute('data-level', 'ok');
    toggle(provider, true);
    expect(within(account(id(1))).getByTestId('subscriptions.account.free')).toHaveTextContent('0% free');
    expect(within(account(id(1))).getByTestId('subscriptions.account.bar')).toHaveAttribute('aria-valuenow', '0');
    // the old reading is marked on its line (level 2); source and age – once – in its details (level 3)
    expect(within(account(id(1))).getByTestId('subscriptions.account.old')).toHaveTextContent(/^· old$/);
    expect(within(account(id(2))).queryByTestId('subscriptions.account.old')).toBeNull();
    for (const found of screen.getAllByTestId('subscriptions.account.details')) toggle(found, true);
    const ages = (await screen.findAllByTestId('subscriptions.account.age')).map((found) => found.textContent);
    expect(ages).toEqual([
      'measured 2 h ago · platform device',
      'measured 5 min ago · platform device',
      'measured 5 min ago · token file',
    ]);
    cleanup();
    // fresh readings: no mark
    t.client.on(LIST, () => ({
      subscriptions: [item(2, { reading: measured([win('seven_day', 20, null)]), state: state(true, 'seven_day') })],
    }));
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    await screen.findByTestId('subscriptions.provider.free');
    expect(screen.queryByTestId('subscriptions.provider.old')).toBeNull();
  });
});

describe('what is left of each subscription and the window that binds it', () => {
  const FIVE_DONE = NOW + 90 * 60_000;
  const WEEK_DONE = NOW + 2 * 86400_000;
  const clock = (at: number, locale: 'en' | 'de') => formatClock(at, { locale, timeZone: localTimeZone(), now: NOW });

  async function threeWorld(): Promise<CredWorld> {
    const t = await world();
    t.client.on(LIST, () => ({
      subscriptions: [
        // 5 hours used up, the week nearly free
        item(1, {
          reading: measured([
            win('five_hour', 100, FIVE_DONE),
            win('seven_day', 13, NOW + 4 * 86400_000),
            win('weekly:opus', 40, null),
          ]),
          state: state(false, 'five_hour', FIVE_DONE),
        }),
        // the week used up
        item(2, {
          reading: measured([win('five_hour', 30, NOW + 60 * 60_000), win('seven_day', 100, WEEK_DONE)]),
          state: state(false, 'seven_day', WEEK_DONE),
        }),
        // free; its earlier reset is no release
        item(3, {
          reading: measured([win('five_hour', 10, NOW + 30 * 60_000), win('seven_day', 20, NOW + 3 * 86400_000)]),
          state: state(true, 'seven_day'),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Nora', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Otto', use: POOL });
    await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Pia', use: POOL });
    return t;
  }

  /** The one figure of an account (rule of 2026-11-30): usable or not, when, what is left and its bar. */
  const figure = (key: string) => {
    const found = within(account(key));
    const bar = found.getByTestId('subscriptions.account.bar');
    return [
      account(key).dataset.usable,
      found.getByTestId('subscriptions.account.state').textContent,
      found.getByTestId('subscriptions.account.when').textContent,
      found.getByTestId('subscriptions.account.free').textContent,
      bar.getAttribute('aria-valuenow'),
      bar.dataset.level,
    ];
  };

  it('shows one figure per account: usable or not, when, and 0 % whichever window ran out', async () => {
    const t = await threeWorld();
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    const provider = await screen.findByTestId('subscriptions.provider');
    // only Pia can be used now; the next release is Nora's 5 hours (Otto's week comes later)
    expect(within(provider).getByTestId('subscriptions.provider.usable')).toHaveTextContent('usable now: 1 of 3');
    expect(within(provider).getByTestId('subscriptions.provider.usable')).toHaveAttribute('data-usable', '1');
    expect(within(provider).getByTestId('subscriptions.provider.release')).toHaveTextContent(
      `next release ${clock(FIVE_DONE, 'en')} (in 1 h 30 min)`,
    );
    // the mean of the one figure of each: Nora 0 (5 hours used up), Otto 0 (week), Pia 90 × 80 = 72 – 72 / 3
    expect(within(provider).getByTestId('subscriptions.provider.free')).toHaveTextContent('24% free');
    expect(within(provider).queryByTestId('subscriptions.provider.asking')).toBeNull();
    toggle(provider, true);
    await screen.findByTestId('subscriptions.provider.details');
    // the 5 hours used up, the week nearly free: 0 %, not usable, usable again when the 5 hours reset
    expect(figure(id(1))).toEqual([
      'no',
      'not usable',
      `usable again ${clock(FIVE_DONE, 'en')} (in 1 h 30 min)`,
      'net 0% free',
      '0',
      'low',
    ]);
    // the week used up, the 5 hours nearly free: the same
    expect(figure(id(2))).toEqual([
      'no',
      'not usable',
      `usable again ${clock(WEEK_DONE, 'en')} (in 2 d 0 h)`,
      'net 0% free',
      '0',
      'low',
    ]);
    // usable: the product of its windows (5 hours 90 % × week 80 %) and when its tightest window resets
    expect(figure(id(3))).toEqual([
      'yes',
      'usable',
      `resets ${clock(NOW + 3 * 86400_000, 'en')} (in 3 d 0 h)`,
      'net 72% free',
      '72',
      'ok',
    ]);
    // the windows one by one only on the third level: a click on Nora shows her 5 hours and week (no week per model)
    expect(screen.queryAllByTestId('subscriptions.account.window')).toHaveLength(0);
    toggle(within(account(id(1))).getByTestId('subscriptions.account.details'), true);
    const nora = within(account(id(1)));
    expect((await nora.findAllByTestId('subscriptions.account.window')).map((line) => line.dataset.window)).toEqual([
      'five_hour',
      'seven_day',
    ]);
    expect(nora.getAllByTestId('subscriptions.account.window.free').map((found) => found.textContent)).toEqual([
      '0% free',
      '87% free',
    ]);
    expect(nora.getAllByTestId('subscriptions.account.reset')[0]).toHaveTextContent(
      `resets ${clock(FIVE_DONE, 'en')} (in 1 h 30 min)`,
    );
    expect(nora.getByTestId('subscriptions.account.age')).toHaveTextContent('measured 5 min ago · platform device');
    // exhausted without a known release (an observed limit without one): not usable, 0 %, no time
    cleanup();
    t.client.on(LIST, () => ({
      subscriptions: [item(1, { reading: measured([win('seven_day', 60, null)]), state: state(false, 'seven_day') })],
    }));
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    toggle(await screen.findByTestId('subscriptions.provider'), true);
    await screen.findByTestId('subscriptions.account.summary');
    expect(figure(id(1))).toEqual(['no', 'not usable', 'not known when usable again', 'net 0% free', '0', 'low']);
    expect(screen.queryByTestId('subscriptions.provider.release')).toBeNull();
    expect(screen.getByTestId('subscriptions.provider.usable')).toHaveTextContent('usable now: 0 of 1');
    expect(screen.getByTestId('subscriptions.provider.free')).toHaveTextContent('0% free');
  });

  it('the example of 2026-11-30: 5 hours 100 % free, week 0 % free – 0 %, not usable, usable again at 22:00', async () => {
    const ten = (() => {
      const at = new Date(NOW);
      at.setHours(22, 0, 0, 0);
      return at.getTime() <= NOW ? at.getTime() + 86_400_000 : at.getTime();
    })();
    const t = await world();
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([
            win('five_hour', 0, NOW + 3600_000),
            win('seven_day', 100, ten),
            win('weekly:opus', 25, NOW + 4 * 86400_000),
          ]),
          state: state(false, 'seven_day', ten),
        }),
        // the other way round: the 5 hours used up, the week free
        item(2, {
          reading: measured([win('five_hour', 100, ten), win('seven_day', 0, NOW + 4 * 86400_000)]),
          state: state(false, 'five_hour', ten),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Tessa', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Uwe', use: POOL });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions', 'de');
    const workspace = await screen.findByTestId('subscriptions.section');
    expect(workspace).toHaveAttribute('data-category', 'workspace');
    expect(within(workspace).getByTestId('subscriptions.section.toggle')).toHaveTextContent('DFX Workspace · Claude');
    expect(within(workspace).getByTestId('subscriptions.section.free')).toHaveTextContent('0% frei');
    expect(within(workspace).getByTestId('subscriptions.section.usable')).toHaveTextContent('jetzt nutzbar: 0 von 2');
    expect(within(workspace).getByTestId('subscriptions.section.release')).toHaveTextContent(
      `nächste Freigabe ${clockAt(ten, 'de')}`,
    );
    expect(clockAt(ten, 'de')).toContain('22:00');
    toggle(workspace, true);
    await screen.findByTestId('subscriptions.section.details');
    for (const key of [id(1), id(2)]) {
      const [usable, state_, when, free, now_, level] = figure(key);
      expect([usable, state_, free, now_, level]).toEqual(['no', 'nicht nutzbar', 'netto 0% frei', '0', 'low']);
      expect(when).toMatch(new RegExp(`^wieder nutzbar ${clockAt(ten, 'de')} \\(in .+\\)$`));
    }
    // no green full bar anywhere, no window one by one on the first two levels
    expect(screen.getAllByTestId('subscriptions.account.bar').every((bar) => bar.dataset.level === 'low')).toBe(true);
    expect(screen.queryAllByTestId('subscriptions.account.window')).toHaveLength(0);
    // the (i) of a used-up subscription: the hub's state, its release and its measured windows (no week per model
    // among them: it is named as not counted)
    const why = explain(within(account(id(1))).getByTestId('subscriptions.account.why'));
    expect(why).toHaveAttribute('role', 'dialog');
    expect(within(why).getByTestId('subscriptions.why.exhausted')).toHaveTextContent('aufgebraucht');
    expect(within(why).getByTestId('subscriptions.why.release')).toHaveTextContent(
      `wieder nutzbar ${clockAt(ten, 'de')}`,
    );
    expect(
      within(why)
        .getAllByTestId('subscriptions.why.factor')
        .map((line) => line.textContent),
    ).toEqual(['5 h: 0% verbraucht → 100% frei', 'Woche: 100% verbraucht → 0% frei']);
    expect(within(why).getByTestId('subscriptions.why.uncounted')).toHaveTextContent('Nicht gezählt: Woche opus');
    expect(within(why).queryByTestId('subscriptions.why.formula')).toBeNull();
    fireEvent.click(within(why).getByTestId('subscriptions.account.why.close'));
    expect(screen.queryByTestId('subscriptions.account.why.sheet')).toBeNull();
    // the third level: 5 hours 100 %, week 0 % with its reset at 22:00 – no week per model
    toggle(within(account(id(1))).getByTestId('subscriptions.account.details'), true);
    const windows = await within(account(id(1))).findAllByTestId('subscriptions.account.window');
    expect(windows.map((line) => line.dataset.window)).toEqual(['five_hour', 'seven_day']);
    expect(within(windows[0]!).getByTestId('subscriptions.account.window.free')).toHaveTextContent('100% frei');
    expect(within(windows[1]!).getByTestId('subscriptions.account.window.free')).toHaveTextContent('0% frei');
    expect(within(windows[1]!).getByTestId('subscriptions.account.reset')).toHaveTextContent(
      `Reset ${clockAt(ten, 'de')}`,
    );
    expect(screen.queryByTestId('subscriptions.detailed')).toBeNull();
  });

  it('says it in German', async () => {
    const t = await threeWorld();
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/', 'de');
    const provider = await screen.findByTestId('subscriptions.provider');
    expect(within(provider).getByTestId('subscriptions.provider.usable')).toHaveTextContent('jetzt nutzbar: 1 von 3');
    expect(within(provider).getByTestId('subscriptions.provider.release')).toHaveTextContent(
      `nächste Freigabe ${clock(FIVE_DONE, 'de')} (in 1 h 30 min)`,
    );
    expect(within(provider).getByTestId('subscriptions.provider.free')).toHaveTextContent('24% frei');
    toggle(provider, true);
    await screen.findByTestId('subscriptions.provider.details');
    expect(figure(id(1))).toEqual([
      'no',
      'nicht nutzbar',
      `wieder nutzbar ${clock(FIVE_DONE, 'de')} (in 1 h 30 min)`,
      'netto 0% frei',
      '0',
      'low',
    ]);
    expect(figure(id(3)).slice(1, 4)).toEqual([
      'nutzbar',
      `Reset ${clock(NOW + 3 * 86400_000, 'de')} (in 3 T 0 h)`,
      'netto 72% frei',
    ]);
    expect(within(provider).getByTestId('subscriptions.provider.total')).toHaveTextContent('3 Abos');
    expect(within(provider).getByTestId('subscriptions.provider.free')).toHaveTextContent('netto 24% frei');
  });

  it('multiplies the windows (50 % × 50 % = 25 %, 100 % × 30 % = 30 %) and leaves one only to look at out', async () => {
    const t = await world();
    const later = NOW + 4 * 86400_000;
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([win('five_hour', 50, NOW + 3600_000), win('seven_day', 50, later)]),
          state: state(true, 'seven_day'),
        }),
        item(2, {
          reading: measured([win('five_hour', 0, NOW + 3600_000), win('seven_day', 70, later)]),
          state: state(true, 'seven_day'),
        }),
        // "measure only": shown with its figure, not counted in the total
        item(3, {
          reading: measured([win('five_hour', 0, NOW + 3600_000), win('seven_day', 0, later)]),
          state: state(true, 'seven_day'),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Half', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Week', use: { pool: false, orgs: [t.org] } });
    await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Look', use: { pool: false, orgs: [] } });
    // the card: one line for the provider, the one only to look at counted apart and marked
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    const provider = await screen.findByTestId('subscriptions.provider');
    // (25 + 30) / 2: the third only looks
    expect(within(provider).getByTestId('subscriptions.provider.free')).toHaveTextContent('27.5% free');
    // the one only to look at is neither usable nor one of N; it is counted apart
    expect(within(provider).getByTestId('subscriptions.provider.usable')).toHaveTextContent('usable now: 2 of 2');
    expect(within(provider).getByTestId('subscriptions.provider.view-only')).toHaveTextContent('1 view only');
    // its (i): the mean of the two it counts, the one only to look at left out
    const mean = explain(within(provider).getByTestId('subscriptions.provider.why'));
    expect(
      within(mean)
        .getAllByTestId('subscriptions.why.item')
        .map((line) => line.textContent),
    ).toEqual(['Half: 25%', 'Week: 30%']);
    expect(within(mean).getByTestId('subscriptions.why.sum')).toHaveTextContent('(25% + 30%) ÷ 2 = 27.5%');
    expect(
      within(mean)
        .getAllByTestId('subscriptions.why.left')
        .map((line) => line.textContent),
    ).toEqual(['Look – view only']);
    expect(within(mean).getByTestId('subscriptions.why.scope')).toHaveTextContent('never count here');
    fireEvent.click(within(mean).getByTestId('subscriptions.provider.why.close'));
    toggle(provider, true);
    await screen.findByTestId('subscriptions.provider.details');
    expect(figure(id(1)).slice(0, 4)).toEqual(['yes', 'usable', expect.stringMatching(/^resets /), 'net 25% free']);
    expect(figure(id(2))[3]).toBe('net 30% free');
    expect(within(account(id(2))).queryByTestId('subscriptions.account.view-only')).toBeNull();
    // marked "view only" in place of "usable", with what is left and when it resets
    const look = within(account(id(3)));
    expect(account(id(3)).dataset.usable).toBe('view-only');
    expect(account(id(3)).dataset.viewOnly).toBe('yes');
    expect(look.getByTestId('subscriptions.account.view-only')).toHaveTextContent('view only');
    expect(look.queryByTestId('subscriptions.account.state')).toBeNull();
    // both windows 100 % free: the later reset of the two (`tightestReset`)
    expect(look.getByTestId('subscriptions.account.when')).toHaveTextContent(`resets ${clockAt(later)} (in 4 d 0 h)`);
    expect(look.getByTestId('subscriptions.account.free')).toHaveTextContent('net 100% free');
    toggle(look.getByTestId('subscriptions.account.details'), true);
    const windows = await look.findAllByTestId('subscriptions.account.window.free');
    expect(windows.map((found) => found.textContent)).toEqual(['100% free', '100% free']);
    // the card has no facts of the page
    expect(look.queryByTestId('subscriptions.account.facts')).toBeNull();
    cleanup();
    // the page: two categories by the use, each with its own total – the one only to look at counts only in its own
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    await screen.findAllByTestId('subscriptions.section');
    const work = within(category('workspace'));
    expect(work.getByTestId('subscriptions.section.total')).toHaveTextContent('2 subscriptions');
    expect(work.getByTestId('subscriptions.section.free')).toHaveTextContent('net 27.5% free');
    expect(work.getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 2 of 2');
    expect(work.queryByTestId('subscriptions.section.view-only')).toBeNull();
    const view = within(category('view'));
    expect(view.getByTestId('subscriptions.section.toggle')).toHaveTextContent('View only · Claude');
    expect(view.getByTestId('subscriptions.section.total')).toHaveTextContent('1 subscription');
    expect(view.getByTestId('subscriptions.section.free')).toHaveTextContent('net 100% free');
    expect(view.queryByTestId('subscriptions.section.usable')).toBeNull();
    expect(view.queryByTestId('subscriptions.section.view-only')).toBeNull();
    expect(screen.getAllByTestId('subscriptions.section.hint').map((hint) => hint.textContent)).toEqual([
      expect.stringContaining('sessions may use'),
      expect.stringContaining('measure only'),
    ]);
    // the (i) of "View only": the mean of its own, nothing left out
    const own = explain(view.getByTestId('subscriptions.section.why'));
    expect(within(own).getByTestId('subscriptions.why.sum')).toHaveTextContent('(100%) ÷ 1 = 100%');
    expect(within(own).queryByTestId('subscriptions.why.left')).toBeNull();
    expect(within(own).getByTestId('subscriptions.why.scope')).toHaveTextContent('No session uses these');
    fireEvent.keyDown(own, { key: 'Escape' });
    expect(screen.queryByTestId('subscriptions.section.why.sheet')).toBeNull();
    toggle(category('view'), true);
    const looking = within(account(id(3)));
    // the category names it: no mark on the page
    expect(looking.queryByTestId('subscriptions.account.view-only')).toBeNull();
    expect(account(id(3)).closest('[data-category]')).toHaveAttribute('data-category', 'view');
    // its (i) says it counts only in its category
    const alone = explain(looking.getByTestId('subscriptions.account.why'));
    expect(within(alone).getByTestId('subscriptions.why.view')).toHaveTextContent('counts only in “View only”');
    expect(within(alone).getByTestId('subscriptions.why.formula')).toHaveTextContent('100% × 100% = 100%');
    fireEvent.click(within(alone).getByTestId('subscriptions.account.why.close'));
    toggle(looking.getByTestId('subscriptions.account.details'), true);
    expect(fact(id(3), 'use')).toBe('measure only');
    toggle(category('workspace'), true);
    toggle(within(account(id(2))).getByTestId('subscriptions.account.details'), true);
    expect(fact(id(2), 'use')).toBe('1 org(s)');
  });

  it('marks the ones only to look at in German, also one used up, and never as usable or red', async () => {
    const t = await world();
    const later = NOW + 2 * 86400_000;
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([win('five_hour', 100, NOW + 3600_000), win('seven_day', 40, later)]),
          state: state(false, 'five_hour', NOW + 3600_000),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Ansicht' });
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/', 'de');
    const provider = await screen.findByTestId('subscriptions.provider');
    expect(within(provider).queryByTestId('subscriptions.provider.usable')).toBeNull();
    expect(within(provider).queryByTestId('subscriptions.provider.release')).toBeNull();
    expect(within(provider).getByTestId('subscriptions.provider.view-only')).toHaveTextContent('1 nur Ansicht');
    // the card counts no one only to look at: no total
    expect(within(provider).getByTestId('subscriptions.provider.none')).toHaveTextContent('keine Daten');
    toggle(provider, true);
    await screen.findByTestId('subscriptions.provider.details');
    const found = within(account(id(1)));
    expect(found.getByTestId('subscriptions.account.view-only')).toHaveTextContent('nur Ansicht');
    expect(found.getByTestId('subscriptions.account.view-only')).toHaveAttribute(
      'title',
      'Nur gemessen: keine Sitzung nutzt dieses Abo, es zählt in keiner Summe.',
    );
    expect(found.getByTestId('subscriptions.account.summary').className).not.toContain('bg-red-50');
    expect(found.getByTestId('subscriptions.account.when').textContent).toMatch(/^Reset /);
    expect(found.getByTestId('subscriptions.account.free')).toHaveTextContent('netto 0% frei');
    cleanup();
    // the page: only the category "Nur Ansicht", with its own total and without "jetzt nutzbar"
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions', 'de');
    const view = await screen.findByTestId('subscriptions.section');
    expect(view).toHaveAttribute('data-category', 'view');
    expect(screen.getByTestId('subscriptions.category')).toHaveAttribute('aria-label', 'Nur Ansicht');
    expect(within(view).getByTestId('subscriptions.section.toggle')).toHaveTextContent('Nur Ansicht · Claude');
    expect(within(view).getByTestId('subscriptions.section.total')).toHaveTextContent('1 Abo');
    expect(within(view).getByTestId('subscriptions.section.free')).toHaveTextContent('netto 0% frei');
    expect(within(view).queryByTestId('subscriptions.section.usable')).toBeNull();
    expect(within(view).queryByTestId('subscriptions.section.release')).toBeNull();
    toggle(view, true);
    expect(within(account(id(1))).getByTestId('subscriptions.account.when').textContent).toMatch(/^Reset /);
  });

  it('totals several accounts as the mean of their products: 5 h 100 % × week 0 % and 5 h 0 % × week 100 % is 0 %', async () => {
    const t = await world();
    const soon = NOW + 2 * 3600_000;
    const later = NOW + 3 * 86400_000;
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([win('five_hour', 0, soon), win('seven_day', 100, later)]),
          state: state(false, 'seven_day', later),
        }),
        item(2, {
          reading: measured([win('five_hour', 100, soon), win('seven_day', 0, later)]),
          state: state(false, 'five_hour', soon),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'A', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'B', use: POOL });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    const workspace = await screen.findByTestId('subscriptions.section');
    const summary = within(workspace).getByTestId('subscriptions.section.summary');
    // one value, "usable now" and the next release – not 25 % (50 % × 50 % of the window totals)
    expect(within(summary).getByTestId('subscriptions.section.free')).toHaveTextContent('0% free');
    expect(within(summary).getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 0 of 2');
    expect(within(summary).getByTestId('subscriptions.section.release')).toHaveTextContent(
      `next release ${clockAt(soon)} (in 2 h 0 min)`,
    );
    expect(within(summary).queryByTestId('subscriptions.section.reset')).toBeNull();
    // its (i): each figure, the sum and the count
    const why = explain(within(summary).getByTestId('subscriptions.section.why'));
    expect(
      within(why)
        .getAllByTestId('subscriptions.why.item')
        .map((line) => line.textContent),
    ).toEqual(['A: 0%', 'B: 0%']);
    expect(within(why).getByTestId('subscriptions.why.sum')).toHaveTextContent('(0% + 0%) ÷ 2 = 0%');
    fireEvent.click(within(why).getByTestId('subscriptions.section.why.close'));
    toggle(workspace, true);
    await screen.findByTestId('subscriptions.section.details');
    // no totals per window anywhere; each subscription has its own product, its windows on the third level
    expect(screen.queryByTestId('subscriptions.window.five_hour')).toBeNull();
    expect(figure(id(1))[3]).toBe('net 0% free');
    expect(figure(id(2))[3]).toBe('net 0% free');
    toggle(within(account(id(2))).getByTestId('subscriptions.account.details'), true);
    const windows = await within(account(id(2))).findAllByTestId('subscriptions.account.window.free');
    expect(windows.map((found) => found.textContent)).toEqual(['0% free', '100% free']);
  });
});

describe('the refresh', () => {
  it('reads again every minute and stops when the card is gone', async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    expect(await screen.findByTestId('subscriptions.card')).toBeVisible();
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(2));
    cleanup();
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    expect(t.client.of(LIST)).toHaveLength(2);
  });

  it('drops an answer or a failure that arrives after the card is gone', async () => {
    const t = await world();
    const answers = [deferred<unknown>(), deferred<unknown>()];
    let next = 0;
    t.client.on(LIST, () => answers[next++]!.promise);
    const errors = vi.spyOn(console, 'error');
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(1));
    cleanup();
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(2));
    cleanup();
    await act(async () => {
      answers[0]!.resolve({ subscriptions: [] });
      answers[1]!.reject(new HubError('unavailable', 503));
      await Promise.resolve();
    });
    expect(screen.queryByTestId('subscriptions.card')).toBeNull();
    expect(errors).not.toHaveBeenCalled();
  });
});

describe('a subscription that does not verify (ADR-082 section 9.14, the incident of 2026-12-02)', () => {
  it('is "not verifiable" with the step that re-signs it, never a nameless usable one, and in no count', async () => {
    const t = await world();
    const windows = [win('five_hour', 10, NOW + 3600_000), win('seven_day', 10, NOW + 86_400_000)];
    // the hub counts both usable from its plaintext; the first was written last by an agent that was replaced since
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, { reading: measured(windows), state: state(true, 'seven_day') }),
        item(2, { reading: measured(windows), state: state(true, 'seven_day') }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', use: POOL }, { author: await actor('replaced agent') });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Spare', use: POOL });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions', 'de');
    // it has no use, so it stands in "DFX Workspace" - counted in none of its figures, named apart
    await screen.findByTestId('subscriptions.section');
    const workspace = category('workspace');
    expect(within(workspace).getByTestId('subscriptions.section.usable')).toHaveTextContent('jetzt nutzbar: 1 von 1');
    expect(within(workspace).getByTestId('subscriptions.section.unverifiable')).toHaveTextContent('1 nicht prüfbar');
    toggle(workspace, true);
    const broken = account(id(1));
    expect(broken).toHaveAttribute('data-usable', 'unverifiable');
    expect(broken).toHaveTextContent('Abo (nicht prüfbar)');
    expect(broken).not.toHaveTextContent('Team');
    expect(within(broken).queryByTestId('subscriptions.account.state')).toBeNull();
    expect(within(broken).getByTestId('subscriptions.unverifiable')).toHaveAttribute('data-code', 'author_not_writer');
    expect(within(broken).getByTestId('subscriptions.unverifiable.why')).toHaveTextContent(
      'zählt nicht als nutzbar, keine Sitzung nutzt es. Der Eintrag stammt von jemandem ohne (oder nicht ' +
        'mehr mit) Schreibrecht und wird weder angezeigt noch verwendet. Hat ihn ein früherer, inzwischen ersetzter ' +
        'Agent von dir geschrieben, signiert agent-platform credentials rotate --force ihn neu.',
    );
    expect(account(id(2))).toHaveAttribute('data-usable', 'yes');
    // in place of a figure it says so, and only there: one presentation per row
    expect(within(broken).getByTestId('subscriptions.account.none')).toHaveTextContent(
      'nicht prüfbar (author_not_writer)',
    );
    expect(broken.textContent?.split('nicht prüfbar (author_not_writer)')).toHaveLength(2);
    // the (i) of the category's figure names it among the ones left out
    fireEvent.click(within(workspace).getByTestId('subscriptions.section.why'));
    expect(document.body).toHaveTextContent('Abo (nicht prüfbar) – nicht prüfbar: nie nutzbar');
  });
});

describe('the page', () => {
  it('is reached through its route', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    mount(t, routes as never, '/subscriptions');
    expect(await screen.findByTestId('subscriptions.page')).toHaveTextContent('My subscriptions');
  });

  it('shows the loading state, then the empty state with the hint to add one', async () => {
    const t = await world();
    const answer = deferred<unknown>();
    t.client.on(LIST, () => answer.promise);
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    expect(screen.getByTestId('subscriptions.loading')).toHaveTextContent('Loading the subscriptions…');
    expect(screen.queryByTestId('subscriptions.add')).toBeNull();
    answer.resolve({ subscriptions: [] });
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.loading')).toBeNull();
    expect(screen.queryByTestId('subscriptions.table')).toBeNull();
    // "Add subscription" opens the login dialog of KOR-69 and closes again
    fireEvent.click(screen.getByTestId('subscriptions.add'));
    expect(screen.getByTestId('subadd')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.add')).toBeNull();
    fireEvent.click(screen.getByTestId('subadd.close'));
    expect(screen.getByTestId('subscriptions.add')).toBeVisible();
  });

  it('opens "Add several" on the page and closes it again', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    features(t, PARALLEL);
    device(t);
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    fireEvent.click(await screen.findByTestId('subscriptions.add-several'));
    expect(await screen.findByTestId('subbatch.start')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.add')).toBeNull();
    fireEvent.click(screen.getByTestId('subbatch.close'));
    expect(screen.getByTestId('subscriptions.add-several')).toBeVisible();
    expect(screen.queryByTestId('subbatch.start')).toBeNull();
  });

  it('reports a failed load and loads again on "Reload"', async () => {
    const t = await world();
    t.client.on(LIST, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    const failed = await screen.findByTestId('subscriptions.load-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The subscriptions could not be loaded');
    expect(screen.queryByTestId('subscriptions.loading')).toBeNull();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    expect(t.client.of(LIST)).toHaveLength(2);
  });

  it('sends a locked user to the sign-in and back', async () => {
    const t = await world();
    setPhase(t.store, 'locked');
    t.client.on(LIST, () => ({ subscriptions: [] }));
    const { router } = mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fsubscriptions');
    expect(screen.queryByTestId('subscriptions.page')).toBeNull();
  });

  it('shows every subscription once, in two categories on three levels, and "least free first"', async () => {
    const t = await fullWorld();
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    await screen.findAllByTestId('subscriptions.section');
    expect(screen.queryByTestId('subscriptions.detailed')).toBeNull();
    // one presentation: no table, no provider line of its own (one provider is named in its category's line)
    expect(screen.queryByTestId('subscriptions.table')).toBeNull();
    expect(screen.queryByTestId('subscriptions.provider')).toBeNull();
    expect(screen.queryByTestId('subscriptions.section.details')).toBeNull();
    expect(screen.getAllByTestId('subscriptions.section').map((found) => found.dataset.category)).toEqual([
      'workspace',
      'view',
    ]);
    // DFX Workspace: everything sessions may use – the measure-only Spare and Delta are not in it
    const work = within(category('workspace'));
    expect(work.getByTestId('subscriptions.section.total')).toHaveTextContent('7 subscriptions');
    // the one that does not verify is listed but counted nowhere (ADR-082 section 9.14), named apart
    expect(work.getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 5 of 6');
    expect(work.getByTestId('subscriptions.section.unverifiable')).toHaveTextContent('1 not verifiable');
    // Team 5, own 40, Gamma 90, team-a 60 – 195 / 4; Beta asks for a login, no reading for the others
    expect(work.getByTestId('subscriptions.section.free')).toHaveTextContent('net 48.8% free');
    expect(work.getByTestId('subscriptions.section.asking')).toHaveTextContent('action needed: 1');
    expect(work.getByTestId('subscriptions.section.old')).toHaveTextContent('old (2 h ago)');
    // View only: neither measured yet, no "usable now"
    const view = within(category('view'));
    expect(view.getByTestId('subscriptions.section.total')).toHaveTextContent('2 subscriptions');
    expect(view.getByTestId('subscriptions.section.none')).toHaveTextContent('not measured yet');
    expect(view.queryByTestId('subscriptions.section.usable')).toBeNull();
    // the (i) of the workspace total: each figure, the sum, the count and who is left out and why
    const why = explain(work.getByTestId('subscriptions.section.why'));
    expect(within(why).getByRole('heading')).toHaveTextContent('“net 48.8% free” – DFX Workspace');
    expect(
      within(why)
        .getAllByTestId('subscriptions.why.item')
        .map((line) => line.textContent),
    ).toEqual(['own sessions: 40%', 'Gamma: 90%', 'Team: 5%', 'team-a: 60%']);
    expect(within(why).getByTestId('subscriptions.why.sum')).toHaveTextContent('(40% + 90% + 5% + 60%) ÷ 4 = 48.8%');
    expect(
      within(why)
        .getAllByTestId('subscriptions.why.left')
        .map((line) => line.textContent),
    ).toEqual([
      // the one that does not verify, by its code (ADR-082 section 9.14)
      'Subscription (not verifiable) – not verifiable: never usable',
      'team-b – not measured yet',
      // never "not readable": what it needs
      'Beta – Login needed, no measurement to count yet',
    ]);
    fireEvent.click(within(why).getByTestId('subscriptions.section.why.close'));
    // the focus is back on the (i)
    expect(work.getByTestId('subscriptions.section.why')).toHaveFocus();
    toggle(category('workspace'), true);
    expect(await screen.findByTestId('subscriptions.section.details')).toBeVisible();
    expect(screen.getAllByTestId('subscriptions.account').map((found) => found.dataset.key)).toEqual([
      id(2),
      id(7),
      id(4),
      id(5),
      id(1),
      'operator:team-a',
      'operator:team-b',
    ]);
    toggle(category('view'), true);
    expect(
      within(category('view'))
        .getAllByTestId('subscriptions.account')
        .map((found) => found.dataset.key),
    ).toEqual([id(6), id(3)]);
    const own = account(id(2));
    expect(own).toHaveAttribute('data-status', 'logged_in');
    expect(own).toHaveTextContent('own sessions claude@example.com');
    expect(own).toHaveAttribute('data-usable', 'yes');
    expect(own).toHaveAttribute('data-exhausted', 'no');
    // the one figure: 5 hours 80 % × week 50 % (a week per model does not count)
    expect(within(own).getByTestId('subscriptions.account.free')).toHaveTextContent('net 40% free');
    // the third level of every subscription: its counted windows with what is left, a bar and the reset
    for (const found of screen.getAllByTestId('subscriptions.account.details')) toggle(found, true);
    const lines = (key: string) =>
      within(account(key))
        .getAllByTestId('subscriptions.account.window')
        .map((line) => [
          line.dataset.window,
          within(line).getByTestId('subscriptions.account.window.free').textContent,
          within(line).getByTestId('subscriptions.account.reset').textContent,
        ]);
    await within(own).findAllByTestId('subscriptions.account.window');
    expect(lines(id(2))).toEqual([
      ['five_hour', '80% free', `resets ${clockAt(NOW + 125 * 60_000)} (in 2 h 5 min)`],
      ['seven_day', '50% free', `resets ${clockAt(NOW + 27 * 3600_000)} (in 1 d 3 h)`],
    ]);
    expect(
      within(own)
        .getAllByTestId('subscriptions.account.window.bar')
        .map((bar) => [bar.getAttribute('aria-label'), bar.dataset.level]),
    ).toEqual([
      ['own sessions – 5h', 'ok'],
      ['own sessions – Week', 'ok'],
    ]);
    // Gamma: its 5 hours (72 % used) have reset since the reading – free again
    expect(lines(id(5))).toEqual([
      ['five_hour', '100% free', 'due'],
      ['seven_day', '90% free', `resets ${clockAt(NOW + 5 * 60_000)} (in 5 min)`],
    ]);
    // Team: 5 % left of the week, red but usable
    expect(lines(id(1))).toEqual([['seven_day', '5% free', `resets ${clockAt(NOW + 30_000)} (in <1 min)`]]);
    expect(within(account(id(1))).getByTestId('subscriptions.account.bar')).toHaveAttribute('data-level', 'low');
    expect(lines('operator:team-a')).toEqual([
      ['fullest', '60% free', `resets ${clockAt(NOW + 3 * 3600_000)} (in 3 h 0 min)`],
    ]);
    expect(within(own).getByTestId('subscriptions.account.age')).toHaveAttribute('data-old', 'no');
    expect(within(own).getByTestId('subscriptions.account.age')).toHaveTextContent('measured 5 min ago');
    expect(within(account(id(1))).getByTestId('subscriptions.account.age')).toHaveAttribute('data-old', 'yes');
    expect(within(account(id(1))).getByTestId('subscriptions.account.age')).toHaveTextContent('measured 2 h ago');
    expect(within(account(id(3))).getByTestId('subscriptions.account.none')).toHaveTextContent('not logged in');
    expect(within(account(id(3))).queryByTestId('subscriptions.account.age')).toBeNull();
    expect(account(id(3))).not.toHaveTextContent('@');
    expect(within(account(id(6))).getByTestId('subscriptions.account.none')).toHaveTextContent('not measured yet');
    // not verifiable: so named, with its code and why, never usable (ADR-082 section 9.14)
    expect(within(account(id(7))).getByTestId('subscriptions.account.none')).toHaveTextContent(
      'not verifiable (author_not_writer)',
    );
    expect(account(id(7))).toHaveTextContent('Subscription (not verifiable)');
    expect(account(id(7))).not.toHaveTextContent('Ghost');
    expect(account(id(7))).toHaveAttribute('data-usable', 'unverifiable');
    expect(within(account(id(7))).getByTestId('subscriptions.unverifiable')).toHaveAttribute(
      'data-code',
      'author_not_writer',
    );
    expect(within(account(id(7))).getByTestId('subscriptions.unverifiable.why')).toHaveTextContent(
      // the reason is the error catalog's text of the code
      'Not verifiable – not counted as usable, no session uses it. The entry was written by someone ' +
        'without write access (or no longer with it) and is neither shown nor used.',
    );
    expect(within(account('operator:team-a')).getByTestId('subscriptions.account.free')).toHaveTextContent(
      'net 60% free',
    );
    expect(within(account('operator:team-b')).getByTestId('subscriptions.account.none')).toHaveTextContent(
      'not measured yet',
    );
    // the (i) of a subscription: the product of its counted windows with the numbers, the week per model not counted
    const product = explain(within(own).getByTestId('subscriptions.account.why'));
    expect(within(product).getByRole('heading')).toHaveTextContent('“net 40% free” – own sessions');
    expect(
      within(product)
        .getAllByTestId('subscriptions.why.factor')
        .map((line) => line.textContent),
    ).toEqual(['5h: 20% used → 80% free', 'Week: 50% used → 50% free']);
    expect(within(product).getByTestId('subscriptions.why.formula')).toHaveTextContent('80% × 50% = 40%');
    expect(within(product).getByTestId('subscriptions.why.uncounted')).toHaveTextContent(
      'Not counted: Week opus – a week per model limits only its model.',
    );
    expect(within(product).getByTestId('subscriptions.why.measured')).toHaveTextContent(
      'Measured 5 min ago · platform device.',
    );
    expect(within(product).queryByTestId('subscriptions.why.file')).toBeNull();
    expect(within(product).queryByTestId('subscriptions.why.view')).toBeNull();
    expect(within(product).queryByTestId('subscriptions.why.fable')).toBeNull();
    fireEvent.click(within(product).getByTestId('subscriptions.account.why.close'));
    // the (i) of a window: 100 % less the used share …
    const [five] = within(own).getAllByTestId('subscriptions.account.window.why');
    const used = explain(five!);
    expect(within(used).getByRole('heading')).toHaveTextContent('“80% free” – 5h of own sessions');
    expect(within(used).getByTestId('subscriptions.why.window')).toHaveTextContent(
      'Free is 100 % less the used share, at least 0 %: 100% − 20% = 80%.',
    );
    fireEvent.click(within(used).getByTestId('subscriptions.account.window.why.close'));
    // … or free again once its reset passed (Gamma's 5 hours), also in the (i) of the subscription
    const [gammaFive] = within(account(id(5))).getAllByTestId('subscriptions.account.window.why');
    const reset = explain(gammaFive!);
    expect(within(reset).getByTestId('subscriptions.why.window')).toHaveTextContent(
      `72% was used at the measurement; its reset ${clockAt(NOW - 1000)} has passed since, so the window is free again: 100%.`,
    );
    fireEvent.click(within(reset).getByTestId('subscriptions.account.window.why.close'));
    const gamma = explain(within(account(id(5))).getByTestId('subscriptions.account.why'));
    expect(within(gamma).getAllByTestId('subscriptions.why.factor')[0]).toHaveTextContent(
      `5h: 72% used, but its reset ${clockAt(NOW - 1000)} has passed → 100% free`,
    );
    expect(within(gamma).queryByTestId('subscriptions.why.uncounted')).toBeNull();
    fireEvent.click(within(gamma).getByTestId('subscriptions.account.why.close'));
    // a token file: its one window is the one factor
    const file = explain(within(account('operator:team-a')).getByTestId('subscriptions.account.why'));
    expect(within(file).getByTestId('subscriptions.why.file')).toBeVisible();
    expect(within(file).getByTestId('subscriptions.why.measured')).toHaveTextContent('token file');
    fireEvent.click(within(file).getByTestId('subscriptions.account.why.close'));
    // "least free first": the subscriptions of the category by their figure, the ones without one last
    fireEvent.click(screen.getByTestId('subscriptions.sort'));
    expect(screen.getByTestId('subscriptions.sort')).toBeChecked();
    expect(
      within(category('workspace'))
        .getAllByTestId('subscriptions.account')
        .map((found) => found.dataset.key),
    ).toEqual([id(1), id(2), 'operator:team-a', id(5), id(7), id(4), 'operator:team-b']);
    // closing a subscription hides its windows, closing the category its subscriptions
    toggle(within(account(id(2))).getByTestId('subscriptions.account.details'), false);
    await waitFor(() => expect(within(account(id(2))).queryByTestId('subscriptions.account.windows')).toBeNull());
    toggle(category('workspace'), false);
    toggle(category('view'), false);
    await waitFor(() => expect(screen.queryByTestId('subscriptions.section.details')).toBeNull());
  });

  it('"Fable": on all three levels only what is left for Fable, off no Fable information (ADR-091 section 3a)', async () => {
    const t = await world();
    const reset = NOW + 27 * 3600_000;
    t.client.on(LIST, () => ({
      subscriptions: [
        // the week of Fable used up: usable without Fable, exhausted for Fable
        item(1, {
          reading: measured([
            win('five_hour', 20, reset),
            win('seven_day', 40, reset),
            win('weekly:Fable', 100, reset),
          ]),
          state: state(true, 'seven_day'),
          fable_state: state(false, 'weekly:Fable', reset),
        }),
        item(2, {
          reading: measured([win('five_hour', 10, reset), win('seven_day', 30, reset), win('weekly:Fable', 50, reset)]),
          state: state(true, 'seven_day'),
          fable_state: state(true, 'weekly:Fable'),
        }),
        // the week of all models used up: it blocks Fable too, however much the week of Fable has left
        item(3, {
          reading: measured([
            win('five_hour', 10, reset),
            win('seven_day', 100, reset),
            win('weekly:Fable', 20, reset),
          ]),
          state: state(false, 'seven_day', reset),
          fable_state: state(false, 'seven_day', reset),
        }),
        // the general week fuller than the week of Fable (80 % against 30 % used): it limits Fable as much
        item(4, {
          reading: measured([win('five_hour', 0, reset), win('seven_day', 80, reset), win('weekly:Fable', 30, reset)]),
          state: state(true, 'seven_day'),
          fable_state: state(true, 'seven_day'),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Alpha', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Beta', use: POOL });
    await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Gamma', use: POOL });
    await serveRecord(t, 4, { ...SUBSCRIPTION, name: 'Delta', use: POOL });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    const provider = await screen.findByTestId('subscriptions.section');
    const fable = screen.getByTestId('subscriptions.fable');
    expect(fable).not.toBeChecked();
    const providers = () => screen.getByTestId('subscriptions.sections');
    const windows = (key: string) =>
      within(account(key))
        .getAllByTestId('subscriptions.account.window')
        .map((line) => [
          line.dataset.window,
          within(line).getByTestId('subscriptions.account.window.free').textContent,
        ]);
    const openAll = () => {
      for (const found of screen.getAllByTestId('subscriptions.account.details')) toggle(found, true);
    };
    // the switch says what it combines
    expect(fable.closest('label')).toHaveTextContent('Fable only (5h, week and week of Fable)');
    // off, level 1: 5 hours × week – Alpha 80 × 60 = 48, Beta 90 × 70 = 63, Gamma 0 (week used up), Delta 100 × 20 =
    // 20: 32.75 %
    expect(screen.getByTestId('subscriptions.section.free')).toHaveTextContent('net 32.8% free');
    expect(screen.getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 3 of 4');
    const offTotal = explain(screen.getByTestId('subscriptions.section.why'));
    expect(within(offTotal).getByTestId('subscriptions.why.mode')).toHaveTextContent(
      'Each figure from a reading: 5 hours × week.',
    );
    // no token file counted: the rule of a token file is not named
    expect(within(offTotal).queryByTestId('subscriptions.why.mode.file')).toBeNull();
    expect(offTotal).not.toHaveTextContent('Fable');
    fireEvent.click(within(offTotal).getByTestId('subscriptions.section.why.close'));
    // levels 2 and 3: no Fable information anywhere
    toggle(provider, true);
    await screen.findByTestId('subscriptions.section.details');
    openAll();
    await within(account(id(1))).findAllByTestId('subscriptions.account.window');
    expect(within(account(id(1))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 48% free');
    expect(windows(id(1))).toEqual([
      ['five_hour', '80% free'],
      ['seven_day', '60% free'],
    ]);
    expect(providers()).not.toHaveTextContent('Fable');
    // the (i) off: the week of Fable is no factor and not named; it says what it combines
    const off = explain(within(account(id(1))).getByTestId('subscriptions.account.why'));
    expect(off).not.toHaveTextContent('Fable');
    expect(within(off).getByTestId('subscriptions.why.general')).toHaveTextContent('Counted: 5 hours × week.');
    fireEvent.click(within(off).getByTestId('subscriptions.account.why.close'));
    // on, level 1: 5 hours × the fuller of the week and the week of Fable – Alpha 0 (its week of Fable used up), Beta
    // 90 × min(70, 50) = 45, Gamma 0 (blocked by the week of all models), Delta 100 × min(20, 70) = 20: 16.25 % (before
    // the fix the week was dropped: Delta showed 100 × 70 = 70 %, above its general 20 %, and the total 28.75 %)
    fireEvent.click(fable);
    expect(fable).toBeChecked();
    expect(screen.getByTestId('subscriptions.section.free')).toHaveTextContent('net 16.3% free');
    expect(screen.getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 2 of 4');
    expect(screen.getByTestId('subscriptions.section.release')).toHaveTextContent('next release');
    const onTotal = explain(screen.getByTestId('subscriptions.section.why'));
    expect(within(onTotal).getByTestId('subscriptions.why.mode')).toHaveTextContent(
      'Each figure from a reading with “Fable only”: 5 hours × the fuller of the week and the week of Fable.',
    );
    expect(within(onTotal).queryByTestId('subscriptions.why.mode.file')).toBeNull();
    fireEvent.click(within(onTotal).getByTestId('subscriptions.section.why.close'));
    // the (i) on: Beta's week of Fable is the fuller week, its general week is listed but not multiplied
    const on = explain(within(account(id(2))).getByTestId('subscriptions.account.why'));
    expect(within(on).getByTestId('subscriptions.why.formula')).toHaveTextContent('90% × 50% = 45%');
    expect(
      within(on)
        .getAllByTestId('subscriptions.why.factor')
        .map((line) => line.textContent),
    ).toEqual([
      '5h: 10% used → 90% free',
      'Week: 30% used → 70% free – not multiplied: the same 7 days, the fuller week counts',
      'Week Fable: 50% used → 50% free',
    ]);
    expect(within(on).getByTestId('subscriptions.why.fable')).toHaveTextContent('5 hours × the fuller week');
    fireEvent.click(within(on).getByTestId('subscriptions.account.why.close'));
    // Delta: the general week is fuller – it binds Fable, the week of Fable is not multiplied
    const delta = explain(within(account(id(4))).getByTestId('subscriptions.account.why'));
    expect(within(delta).getByTestId('subscriptions.why.formula')).toHaveTextContent('100% × 20% = 20%');
    fireEvent.click(within(delta).getByTestId('subscriptions.account.why.close'));
    expect(within(account(id(4))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 20% free');
    const [, , deltaFable] = within(account(id(4))).getAllByTestId('subscriptions.account.window.why');
    const within_ = explain(deltaFable!);
    expect(within(within_).getByTestId('subscriptions.why.window.role')).toHaveTextContent(
      'only the fuller of the two',
    );
    fireEvent.click(within(within_).getByTestId('subscriptions.account.window.why.close'));
    const [, deltaWeek] = within(account(id(4))).getAllByTestId('subscriptions.account.window.why');
    const factor = explain(deltaWeek!);
    expect(within(factor).getByTestId('subscriptions.why.window.role')).toHaveTextContent('one factor');
    fireEvent.click(within(factor).getByTestId('subscriptions.account.window.why.close'));
    // level 2: the one line of each follows the switch
    const alpha = account(id(1));
    expect(alpha).toHaveAttribute('data-usable', 'no');
    expect(within(alpha).getByTestId('subscriptions.account.free')).toHaveTextContent('net 0% free');
    expect(within(alpha).getByTestId('subscriptions.account.when')).toHaveTextContent('usable again');
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 45% free');
    expect(account(id(3))).toHaveAttribute('data-usable', 'no');
    expect(within(account(id(3))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 0% free');
    // level 3: every window Fable use counts in – the 5 hours, the week and the week of Fable
    expect(windows(id(1))).toEqual([
      ['five_hour', '80% free'],
      ['seven_day', '60% free'],
      ['weekly:Fable', '0% free'],
    ]);
    expect(windows(id(2))).toEqual([
      ['five_hour', '90% free'],
      ['seven_day', '70% free'],
      ['weekly:Fable', '50% free'],
    ]);
    expect(windows(id(3))).toEqual([
      ['five_hour', '90% free'],
      ['seven_day', '0% free'],
      ['weekly:Fable', '80% free'],
    ]);
    // off again: everything as before
    fireEvent.click(fable);
    expect(providers()).not.toHaveTextContent('Fable');
    expect(screen.getByTestId('subscriptions.section.free')).toHaveTextContent('net 32.8% free');
  });

  it('shows no reset for a usable subscription whose windows name none', async () => {
    const t = await world();
    t.client.on(LIST, () => ({
      subscriptions: [item(1, { reading: measured([win('seven_day', 10, null)]), state: state(true, 'seven_day') })],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', use: POOL });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    toggle(await screen.findByTestId('subscriptions.section'), true);
    expect(within(account(id(1))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 90% free');
    expect(within(account(id(1))).getByTestId('subscriptions.account.when')).toHaveTextContent(/^$/);
    toggle(within(account(id(1))).getByTestId('subscriptions.account.details'), true);
    expect(within(account(id(1))).getByTestId('subscriptions.account.reset')).toHaveTextContent(/^$/);
  });

  it('shows on its levels everything the removed table showed, and "Log in now"', async () => {
    const t = await fullWorld();
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    await screen.findAllByTestId('subscriptions.section');
    toggle(category('workspace'), true);
    toggle(category('view'), true);
    for (const found of screen.getAllByTestId('subscriptions.account.details')) toggle(found, true);
    /** Every former column of a subscription: provider (its category's line), account and name (its line), the
     *  status (its line or its facts), the figure and the reset (its line), device and checked (its measurement),
     *  note, use, listed, plan and changed (its facts). */
    const facts = (key: string) =>
      within(account(key))
        .queryAllByTestId(/^subscriptions\.account\.fact\./)
        .map((found) => [found.dataset.testid!.slice('subscriptions.account.fact.'.length), found.textContent]);
    expect(within(category('workspace')).getByTestId('subscriptions.section.toggle')).toHaveTextContent(
      'DFX Workspace · Claude',
    );
    const own = within(account(id(2)));
    expect(own.getByTestId('subscriptions.account.toggle')).toHaveTextContent('own sessions claude@example.com');
    expect(own.getByTestId('subscriptions.account.state')).toHaveTextContent('usable');
    expect(own.getByTestId('subscriptions.account.free')).toHaveTextContent('net 40% free');
    expect(own.getByTestId('subscriptions.account.when')).toHaveTextContent(
      `resets ${clockAt(NOW + 27 * 3600_000)} (in 1 d 3 h)`,
    );
    expect(own.getByTestId('subscriptions.account.age')).toHaveTextContent('measured 5 min ago · platform device');
    expect(facts(id(2))).toEqual([
      ['status', 'logged in'],
      ['note', '—'],
      ['use', 'own sessions'],
      ['listed', 'listed'],
      ['plan', '—'],
      ['changed', '5 min ago'],
    ]);
    expect(
      within(account(id(2)))
        .getAllByRole('term')
        .map((term) => term.textContent),
    ).toEqual(['Status', 'Note', 'Use', 'Listed', 'Plan', 'Changed']);
    // the own subscription is changed in the credentials section, a further one in "Claude subscriptions"
    expect(own.getByTestId('subscriptions.account.manage')).toHaveAttribute('href', '/settings#credentials');
    expect(own.getByTestId('subscriptions.account.manage')).toHaveTextContent('Your own subscription: in the settings');
    expect(facts(id(1))).toEqual([
      ['status', 'logged in'],
      ['note', 'night shifts'],
      ['use', 'pool, 1 org(s)'],
      ['listed', 'listed'],
      ['plan', '—'],
      ['changed', '5 min ago'],
    ]);
    expect(within(account(id(1))).getByTestId('subscriptions.account.manage')).toHaveAttribute(
      'href',
      '/settings#subscription-logins',
    );
    expect(within(account(id(1))).getByTestId('subscriptions.account.manage')).toHaveTextContent(
      'Name, note, use, log out and remove: in the settings',
    );
    // Beta's line says its status (what is to be done): not again in its facts
    expect(within(account(id(4))).getByTestId('subscriptions.need')).toHaveTextContent(
      'Login needed – log in now · for 5 minthe provider does not show the quota · this subscription is logged in your own way',
    );
    expect(facts(id(4))).toEqual([
      ['note', '—'],
      ['use', 'pool'],
      ['listed', 'listed'],
      ['plan', '—'],
      ['changed', '5 min ago'],
    ]);
    expect(facts(id(5))[2]).toEqual(['use', '1 org(s)']);
    // one that does not verify says so in place of a figure, with why (ADR-082 section 9.14): not again in its facts
    expect(within(account(id(7))).getByTestId('subscriptions.account.none')).toHaveTextContent(
      'not verifiable (author_not_writer)',
    );
    expect(within(account(id(7))).getByTestId('subscriptions.unverifiable.why')).toHaveTextContent(
      'Not verifiable – not counted as usable, no session uses it. The entry was written by someone ' +
        'without write access (or no longer with it) and is neither shown nor used.',
    );
    expect(facts(id(7))).toEqual([
      ['note', '—'],
      ['use', '—'],
      ['listed', 'listed'],
      ['plan', '—'],
      ['changed', '—'],
    ]);
    // a token file: listed as such, its plan, no record to change
    expect(facts('operator:team-a')).toEqual([
      ['status', 'measured'],
      ['note', '—'],
      ['use', 'pool'],
      ['listed', 'token file'],
      ['plan', 'usable'],
      ['changed', '—'],
    ]);
    expect(within(account('operator:team-a')).getByTestId('subscriptions.account.age')).toHaveTextContent(
      'measured 5 min ago · token file',
    );
    expect(within(account('operator:team-a')).queryByTestId('subscriptions.account.manage')).toBeNull();
    expect(facts('operator:team-b')[0]).toEqual(['status', 'measured']);
    expect(facts('operator:team-b')[4]).toEqual(['plan', 'later']);
    // Delta: logged in, not measured yet – its status in its facts
    expect(facts(id(6))[0]).toEqual(['status', 'logged in']);
    expect(facts(id(6))[2]).toEqual(['use', 'measure only']);
    // "Log in now" for a further subscription without token, "log in now" of the need for one whose token is no longer
    // taken; never for the own one, an unverifiable one or a token file
    expect(screen.getAllByTestId('subscriptions.account.login')).toHaveLength(1);
    expect(screen.getAllByTestId('subscriptions.need.action')).toHaveLength(1);
    expect(within(account(id(4))).getByTestId('subscriptions.need.action')).toBeVisible();
    const spare = within(account(id(3)));
    expect(fact(id(3), 'use')).toBe('measure only');
    // measure only without a reading: in "View only", its status in place of a figure, no mark of its own
    expect(account(id(3)).closest('[data-category]')).toHaveAttribute('data-category', 'view');
    expect(spare.queryByTestId('subscriptions.account.view-only')).toBeNull();
    expect(spare.getByTestId('subscriptions.account.none')).toHaveTextContent(/^not logged in$/);
    expect(spare.getByTestId('subscriptions.account.login')).toHaveTextContent('Log in now');
    // "Log in now" opens the login of KOR-69 for this record on the page; without a capable device it ends with a
    // message
    fireEvent.click(spare.getByTestId('subscriptions.account.login'));
    const flow = await screen.findByTestId('subscriptions.login');
    expect(flow).toHaveAttribute('data-key', id(3));
    expect(within(flow).getByTestId('sublogin.flow')).toBeVisible();
    // the click neither opened nor closed the line
    expect(spare.getByTestId('subscriptions.account.toggle')).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(within(flow).getByTestId('sublogin.close'));
    expect(screen.queryByTestId('subscriptions.login')).toBeNull();
    // the need's button opens the login of Beta the same way
    fireEvent.click(within(account(id(4))).getByTestId('subscriptions.need.action'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(4));
  });

  it('lists the subscriptions of other owners apart, counts them in the total and shows the own use (ADR-703)', async () => {
    const t = await world();
    const mineOf = (tokens: number, estimated: number | null) => ({
      since: FRESH,
      until: iso(NOW),
      measured: null,
      requests: tokens > 0 ? 3 : 0,
      tokens,
      sessions: tokens > 0 ? 2 : 0,
      token_share: tokens > 0 ? 0.25 : 0,
      estimated_percent: estimated,
    });
    const task = id(80);
    const shared = (n: number, tasks: unknown[]) => ({
      id: id(n),
      via: n === 70 ? POOL : { pool: false, orgs: [t.org] },
      reading: { fetched_at: FRESH, unreadable: false, windows: [win('five_hour', 50, NOW + 3600_000)] },
      state: state(true, 'five_hour'),
      fable_state: state(true, 'five_hour'),
      mine: { five_hour: mineOf(4000, 12.5), week: mineOf(0, null) },
      tasks,
    });
    const both = {
      subscriptions: [item(1, { reading: measured([win('five_hour', 0, NOW + 3600_000)]), state: state(true, null) })],
      shared: [
        {
          ...shared(70, [{ task_id: task, org_id: t.org, sessions: [id(81), id(82)], last_used_at: FRESH }]),
          tasks_truncated: true,
        },
        shared(71, []),
      ],
    };
    t.client.on(LIST, () => both);
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', use: POOL });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    await screen.findAllByTestId('subscriptions.section');
    const workspace = category('workspace');
    // the total counts the own and the shared ones: (100 + 50 + 50) / 3
    expect(within(workspace).getByTestId('subscriptions.section.total')).toHaveTextContent('3 subscriptions');
    expect(within(workspace).getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 3 of 3');
    expect(within(workspace).getByTestId('subscriptions.section.free')).toHaveTextContent('net 66.7% free');
    toggle(workspace, true);
    // the own one first, then apart the shared ones, named by their ID only
    const apart = screen.getByTestId('subscriptions.shared');
    expect(within(apart).getByTestId('subscriptions.shared.title')).toHaveTextContent(
      'Used by your tasks, owned by others',
    );
    expect(within(apart).getByRole('list')).toHaveAccessibleName('Used by your tasks, owned by others');
    expect(within(apart).queryByText(/Team/)).toBeNull();
    expect(
      within(apart)
        .getAllByTestId('subscriptions.account')
        .map((found) => found.dataset.key),
    ).toEqual([id(70), id(71)]);
    expect(within(account(id(1))).getByTestId('subscriptions.account.toggle')).toHaveTextContent('Team');
    const pooled = within(account(id(70)));
    // a sentence, its ID beside it to tell the shared ones apart (ADR-073), never its owner
    expect(pooled.getByTestId('subscriptions.account.toggle')).toHaveTextContent(`Shared subscriptionID: ${id(70)}`);
    // the bar (and the (i) of the total) name it with its whole ID, so several shared ones stay apart
    expect(pooled.getByTestId('subscriptions.account.bar')).toHaveAccessibleName(`Shared subscription (ID: ${id(70)})`);
    expect(pooled.getByTestId('subscriptions.account.free')).toHaveTextContent('net 50% free');
    toggle(account(id(70)), true);
    expect(fact(id(70), 'use')).toBe('pool');
    expect(fact(id(70), 'listed')).toBe('shared with you');
    expect(pooled.queryByTestId('subscriptions.account.manage')).toBeNull();
    expect(pooled.getAllByTestId('subscriptions.account.mine.window').map((found) => found.textContent)).toEqual([
      '5h: 4000 tokens · sessions: 2 · 25% of the tokens · ≈ 12.5% of the quota (estimated)',
      'Week: 0 tokens · sessions: 0 · 0% of the tokens',
    ]);
    const line = pooled.getByTestId('subscriptions.account.mine.task');
    // the task link of the pull requests: its title once the task is read
    expect(line).toHaveTextContent('Task: Loading the task… · sessions: 2');
    expect(within(line).getByRole('link')).toHaveAttribute('href', `/o/${t.org}/t/${task}`);
    // the hub's bound of sessions cut its tasks: said below them
    expect(pooled.getByTestId('subscriptions.account.mine.truncated')).toHaveTextContent(
      'Only your newest 100 sessions on it are listed.',
    );
    toggle(account(id(71)), true);
    expect(fact(id(71), 'use')).toBe('1 org(s)');
    expect(within(account(id(71))).getByTestId('subscriptions.account.mine.none')).toHaveTextContent(
      'Not used by any of your tasks you can open in the running week.',
    );
    expect(within(account(id(71))).queryByTestId('subscriptions.account.mine.truncated')).toBeNull();
    expect(screen.queryByTestId('subscriptions.shared.truncated')).toBeNull();
    cleanup();
    // only shared ones: no own list above them; the hub's bound left some out, and the page says so
    t.client.on(LIST, () => ({ subscriptions: [], shared: both.shared, shared_truncated: true }));
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    await screen.findAllByTestId('subscriptions.section');
    toggle(category('workspace'), true);
    const details = screen.getByTestId('subscriptions.section.details');
    expect(within(details).getAllByRole('list')).toHaveLength(1);
    expect(screen.getByTestId('subscriptions.shared.truncated')).toHaveTextContent(
      'Only the 100 most recently changed are listed and counted',
    );
    expect(within(details).getAllByTestId('subscriptions.account')).toHaveLength(2);
  });

  it('shows the page in German', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions', 'de');
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.getByTestId('subscriptions.page')).not.toHaveTextContent('subscriptions.');
  });
});

describe('a subscription that needs its owner (2026-12-01: never "not readable")', () => {
  const BOX = {
    imap_host: 'imap.example.test',
    imap_port: 993,
    imap_user: 'u',
    imap_password: 'p',
    email: 'box@example.test',
  };

  /** Night: its own mailbox, the provider's check for humans stopped the platform's login 13 hours ago; Spare: no
   *  mailbox, its login ends soon; Own: the primary record, its owner logs it in; Auto: the platform is at work. */
  async function needWorld(): Promise<CredWorld> {
    const t = await world();
    const since = iso(NOW - 13 * 3600_000);
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([], { unreadable: true }),
          need: { cause: 'token_expired', blocker: 'human_check', since },
        }),
        item(2, {
          reading: measured([win('seven_day', 10, NOW + 3600_000)]),
          state: state(true, 'seven_day'),
          need: { cause: 'token_expiring', blocker: 'mailbox_missing', since: iso(NOW - 20 * 60_000) },
        }),
        item(3, {
          primary: true,
          need: { cause: 'token_refused', blocker: 'manual', since: iso(NOW - 2 * 86400_000) },
        }),
        item(4, {
          reading: measured([], { unreadable: true }),
          need: { cause: 'token_refused', blocker: null, since },
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Night', mailbox: BOX, use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Spare', use: POOL });
    t.client.on(`GET /v1/subscriptions/${id(3)}`, async () => ({
      owner_id: t.me.id,
      primary: true,
      record: await storedRecord(t, KIND, SUBSCRIPTION, { id: id(3) }),
    }));
    await serveRecord(t, 4, { ...SUBSCRIPTION, name: 'Auto', mailbox: BOX, use: POOL });
    return t;
  }

  it('shows on the card what is to be done, with the link to it and since when', async () => {
    const t = await needWorld();
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    const provider = await screen.findByTestId('subscriptions.provider');
    expect(within(provider).getByTestId('subscriptions.provider.asking')).toHaveTextContent('action needed: 3');
    toggle(provider, true);
    await screen.findByTestId('subscriptions.provider.details');
    const line = (n: number) => within(account(id(n))).getByTestId('subscriptions.need');
    expect(line(1)).toHaveTextContent(
      'Check needed – pass the check now · for 13 h' + 'the login has ended · the provider asks for a check for humans',
    );
    expect(within(line(1)).getByTestId('subscriptions.need.action')).toHaveAttribute(
      'href',
      `/subscriptions?login=${id(1)}`,
    );
    expect(line(2)).toHaveTextContent('Login needed – log in now · for 20 min');
    expect(line(2)).toHaveTextContent('the login ends soon · no mailbox stored for an automatic login');
    // still measured: its figure stays
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 90% free');
    expect(within(line(3)).getByTestId('subscriptions.need.action')).toHaveAttribute('href', '/settings#credentials');
    expect(line(3)).toHaveTextContent('for 2 d');
    // the platform at work: no button
    expect(line(4)).toHaveTextContent('Login being renewed · for 13 h');
    expect(within(line(4)).queryByTestId('subscriptions.need.action')).toBeNull();
    // never "old" and never "not readable"
    expect(screen.getByTestId('subscriptions.card')).not.toHaveTextContent('not readable');
    expect(within(account(id(1))).queryByTestId('subscriptions.account.old')).toBeNull();
  });

  it('opens the login at once from a link: automatic with the own mailbox, so the check is shown here', async () => {
    const t = await needWorld();
    const { router } = mount(
      t,
      [
        { path: '/subscriptions', element: <SubscriptionsScreen /> },
        { path: '/settings', element: <p data-testid="settings">settings</p> },
      ],
      `/subscriptions?login=${id(1)}`,
    );
    const flow = await screen.findByTestId('subscriptions.login');
    expect(flow).toHaveAttribute('data-key', id(1));
    expect(flow).toHaveAttribute('data-mode', 'automatic');
    expect(within(flow).getByTestId('sublogin.flow')).toBeVisible();
    await waitFor(() => expect(router.state.location.search).toBe(''));
    // the list names it too; its button opens the login of a subscription without mailbox by link and code
    toggle(screen.getByTestId('subscriptions.section'), true);
    fireEvent.click(within(account(id(2))).getByTestId('subscriptions.need.action'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-mode', 'manual');
    // the own subscription is logged in in the settings
    fireEvent.click(within(account(id(3))).getByTestId('subscriptions.need.action'));
    expect(await screen.findByTestId('settings')).toBeVisible();
    expect(router.state.location.hash).toBe('#credentials');
  });

  it('a click after a check for humans ran out starts a new login with a new check', async () => {
    const t = await needWorld();
    features(t, PARALLEL);
    const d = device(t);
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    const action = async () => within(account(id(1))).getByTestId('subscriptions.need.action');
    toggle(await screen.findByTestId('subscriptions.section'), true);
    // the need line of the subscription whose platform login stopped at the check: one click, an automatic login
    fireEvent.click(await action());
    await waitFor(() => expect(d.sent).toHaveLength(1));
    const first = { mode: 'automatic', subscription_id: id(1), extended: true };
    expect(await d.opened(0)).toEqual(first);
    await d.respond(0, { step: 'verify', frame: 1, image: IMAGE });
    expect(await screen.findByTestId('claude.verify.picture')).toBeVisible();
    // nobody passed the check in time: the provider's check and the request ran out
    await d.respond(0, { step: 'failed', code: 'timeout' }, true);
    expect(await screen.findByTestId('claude.failed')).toHaveAttribute('data-code', 'timeout');
    // the next click starts a new `claude.login` - and with it a new check, shown here again
    fireEvent.click(await action());
    await waitFor(() => expect(d.sent).toHaveLength(2));
    expect(await d.opened(1)).toEqual(first);
    expect(screen.queryByTestId('claude.failed')).toBeNull();
    await d.respond(1, { step: 'verify', frame: 1, image: IMAGE });
    expect(await screen.findByTestId('claude.verify.picture')).toBeVisible();
    expect(screen.getAllByTestId('sublogin.flow')).toHaveLength(1);
  });

  it('a link to the own subscription (its notification) opens its login in the settings', async () => {
    const t = await needWorld();
    const { router } = mount(
      t,
      [
        { path: '/subscriptions', element: <SubscriptionsScreen /> },
        { path: '/settings', element: <p data-testid="settings">settings</p> },
      ],
      notificationTarget({
        kind: 'subscription.attention',
        org_id: null,
        target: { kind: 'subscriptions', subscription: id(3) },
      } as never),
    );
    expect(await screen.findByTestId('settings')).toBeVisible();
    expect(router.state.location.pathname).toBe('/settings');
    expect(router.state.location.hash).toBe('#credentials');
  });

  it('a link to a subscription that is not there opens nothing', async () => {
    const t = await needWorld();
    const { router } = mount(
      t,
      [{ path: '/subscriptions', element: <SubscriptionsScreen /> }],
      `/subscriptions?login=${id(9)}`,
    );
    await screen.findByTestId('subscriptions.section');
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(screen.queryByTestId('subscriptions.login')).toBeNull();
    expect(router.state.location.pathname).toBe('/subscriptions');
  });

  it('lists the subscriptions that ask their owner for "Needs your decision"', async () => {
    const t = await needWorld();
    function Requests() {
      const { rows } = useSubscriptions();
      return <SubscriptionRequests rows={rows} now={NOW} />;
    }
    mount(t, [{ path: '/', element: <Requests /> }], '/');
    const entries = await screen.findAllByTestId('attention.subscription');
    // the longest waiting first; the platform at work asks nobody
    expect(entries.map((entry) => entry.dataset.key)).toEqual([id(3), id(1), id(2)]);
    expect(entries[1]).toHaveTextContent('Subscription “Night”Check needed – pass the check now · for 13 h');
    cleanup();
    render(<SubscriptionRequests rows={null} now={NOW} />);
    expect(screen.queryByTestId('attention.subscriptions')).toBeNull();
  });

  it('loads again at once when a notification says a subscription needs its owner', async () => {
    const t = await needWorld();
    mount(t, [{ path: '/', element: <SubscriptionsCard /> }], '/');
    await screen.findByTestId('subscriptions.provider');
    expect(t.client.of(LIST)).toHaveLength(1);
    act(() =>
      receive(t.store, {
        notification_id: 'n1',
        kind: 'subscription.attention',
        org_id: null,
        wg_id: null,
        task_id: null,
        ref: `human_check:${id(1)}:token_expired`,
        detail: { blocker: 'human_check', subscription: id(1), cause: 'token_expired' },
        target: { kind: 'subscriptions', subscription: id(1) },
        unread: 0,
        created_at: iso(NOW),
        read_at: null,
      }),
    );
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(2));
  });
});

describe('the (i) of every figure and the categories (2026-12-02)', () => {
  it('explains a token file the hub counts as neither, a used-up one without a reading and leaves out one without a figure', async () => {
    const t = await world();
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([win('five_hour', 20, NOW + 3600_000), win('seven_day', 50, NOW + 86400_000)]),
          state: state(true, 'seven_day'),
        }),
        // a reading without a state of the hub: no figure
        item(2, { reading: measured([win('seven_day', 10, NOW + 86400_000)]) }),
        // used up by the hub's state, without a reading yet
        item(3, { state: state(false, 'seven_day', NOW + 3600_000) }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Ada', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Bo', use: POOL });
    await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Cy', use: POOL });
    // a token file the hub counts as neither usable nor used up
    await operator(t, [operatorSub('team-c', 30, FRESH, 'blocked')]);
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    const workspace = await screen.findByTestId('subscriptions.section');
    // Ada 80 × 50 = 40, team-c 0 (neither): 40 / 2 – Cy has no reading, Bo no figure
    expect(within(workspace).getByTestId('subscriptions.section.free')).toHaveTextContent('net 20% free');
    expect(within(workspace).getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 1 of 4');
    const total = explain(within(workspace).getByTestId('subscriptions.section.why'));
    expect(
      within(total)
        .getAllByTestId('subscriptions.why.item')
        .map((line) => line.textContent),
    ).toEqual(['Ada: 40%', 'team-c: 0%']);
    expect(
      within(total)
        .getAllByTestId('subscriptions.why.left')
        .map((line) => line.textContent),
    ).toEqual(['Cy – not measured yet', 'Bo – no counted window or no state of the hub']);
    fireEvent.click(within(total).getByTestId('subscriptions.section.why.close'));
    toggle(workspace, true);
    const other = explain(within(account('operator:team-c')).getByTestId('subscriptions.account.why'));
    expect(within(other).getByTestId('subscriptions.why.other')).toHaveTextContent(
      'The hub counts this token file as neither usable nor used up (“blocked”): it counts 0 %.',
    );
    expect(other).toHaveTextContent('Measured windows:');
    expect(
      within(other)
        .getAllByTestId('subscriptions.why.factor')
        .map((line) => line.textContent),
    ).toEqual(['fullest window: 30% used → 70% free']);
    fireEvent.click(within(other).getByTestId('subscriptions.account.why.close'));
    // used up without a reading: its release, no window and no measurement to show
    const used = explain(within(account(id(3))).getByTestId('subscriptions.account.why'));
    expect(within(used).getByTestId('subscriptions.why.release')).toHaveTextContent(
      `usable again ${clockAt(NOW + 3600_000)} (in 1 h 0 min)`,
    );
    expect(within(used).queryAllByTestId('subscriptions.why.factor')).toHaveLength(0);
    expect(used).not.toHaveTextContent('Measured windows:');
    expect(within(used).queryByTestId('subscriptions.why.measured')).toBeNull();
    fireEvent.click(within(used).getByTestId('subscriptions.account.why.close'));
    // Bo has no figure: no (i)
    expect(within(account(id(2))).queryByTestId('subscriptions.account.why')).toBeNull();
  });

  it('names an unnamed subscription by its address once and offers "Log in now" also with a last measurement', async () => {
    const t = await world();
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([win('seven_day', 30, NOW + 86400_000)]),
          state: state(true, 'seven_day'),
        }),
      ],
    }));
    // logged out in the settings: no token, its last reading and the hub's state stay
    await serveRecord(t, 1, { kind: 'setup_token', email: 'seat-9@example.com', use: POOL });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    toggle(await screen.findByTestId('subscriptions.section'), true);
    const found = within(account(id(1)));
    expect(found.getByTestId('subscriptions.account.toggle')).toHaveTextContent(/^▶seat-9@example\.com$/);
    expect(found.getByTestId('subscriptions.account.free')).toHaveTextContent('net 70% free');
    fireEvent.click(found.getByTestId('subscriptions.account.login'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(1));
    toggle(found.getByTestId('subscriptions.account.details'), true);
    expect(fact(id(1), 'status')).toBe('not logged in');
  });

  it('explains a record measured by a token file of its name that the hub counts as neither', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1)] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Ada', use: POOL });
    await operator(t, [operatorSub('ada', 30, FRESH, 'blocked')]);
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    toggle(await screen.findByTestId('subscriptions.section'), true);
    // the record takes the file's reading and state: 0 %, and its (i) names the file, never a state of "null"
    expect(within(account(id(1))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 0% free');
    const why = explain(within(account(id(1))).getByTestId('subscriptions.account.why'));
    expect(within(why).getByTestId('subscriptions.why.other')).toHaveTextContent(
      'This subscription is measured by the token file of its name',
    );
    expect(why).not.toHaveTextContent('null');
    // its one window is the file's fullest: the (i) says so, never "5 hours × week"
    expect(within(why).getByTestId('subscriptions.why.file')).toHaveTextContent('fullest window');
    expect(within(why).queryByTestId('subscriptions.why.general')).toBeNull();
  });

  it('names with "Fable only" the windows of a token file and of a reading without a week of Fable', async () => {
    const t = await world();
    const later = NOW + 86400_000;
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured([win('five_hour', 10, later), win('seven_day', 20, later)]),
          state: state(true, 'seven_day'),
          fable_state: state(true, 'seven_day'),
        }),
      ],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Ada', use: POOL });
    await operator(t, [
      { ...operatorSub('team-x', 40, FRESH), fable: { used_percent: 60, resets_at: iso(later), release: null } },
    ]);
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    toggle(await screen.findByTestId('subscriptions.section'), true);
    const text = (key: string) => {
      const why = explain(within(account(key)).getByTestId('subscriptions.account.why'));
      const found = why.textContent;
      fireEvent.click(within(why).getByTestId('subscriptions.account.why.close'));
      return found;
    };
    // the (i) of the total names both rules, each for the figures it made, with the switch off and on
    const modes = () => {
      const why = explain(screen.getByTestId('subscriptions.section.why'));
      const found = [
        within(why).getByTestId('subscriptions.why.mode').textContent,
        within(why).getByTestId('subscriptions.why.mode.file').textContent,
      ];
      fireEvent.click(within(why).getByTestId('subscriptions.section.why.close'));
      return found;
    };
    expect(modes()).toEqual([
      'Each figure from a reading: 5 hours × week.',
      'Each figure from a token file: the one fullest window it names.',
    ]);
    // off: the file's fullest window, the record's 5 hours × week
    expect(text('operator:team-x')).toContain('A token file names only its fullest window');
    expect(text(id(1))).toContain('Counted: 5 hours × week.');
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(modes()).toEqual([
      'Each figure from a reading with “Fable only”: 5 hours × the fuller of the week and the week of Fable.',
      'Each figure from a token file with “Fable only”: the fullest of its 5 hours, week and week of Fable.',
    ]);
    // on: the file's fullest of the three windows (60 % used: 40 % free), the record without a week of Fable
    expect(within(account('operator:team-x')).getByTestId('subscriptions.account.free')).toHaveTextContent(
      'net 40% free',
    );
    expect(text('operator:team-x')).toContain('the fullest of its 5 hours, week and week of Fable');
    expect(text(id(1))).toContain('this reading has no week of Fable: 5 hours × week');
  });

  it('names the fullest window of a used-up token file that has no window, with the switch off and on', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    await operator(t, [
      {
        ...operatorSub('team-z', null, FRESH, 'exhausted'),
        fable: { used_percent: null, resets_at: null, release: iso(NOW + 3600_000) },
      },
    ]);
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    toggle(await screen.findByTestId('subscriptions.section'), true);
    const text = () => {
      const why = explain(within(account('operator:team-z')).getByTestId('subscriptions.account.why'));
      const found = within(why).getByTestId('subscriptions.why.file').textContent;
      expect(within(why).queryByTestId('subscriptions.why.general')).toBeNull();
      expect(within(why).queryByTestId('subscriptions.why.fable')).toBeNull();
      fireEvent.click(within(why).getByTestId('subscriptions.account.why.close'));
      return found;
    };
    expect(within(account('operator:team-z')).getByTestId('subscriptions.account.free')).toHaveTextContent(
      'net 0% free',
    );
    expect(text()).toContain('A token file names only its fullest window');
    // only a token file counted: the (i) of the total names only its rule, never "5 hours × week"
    const total = () => {
      const why = explain(screen.getByTestId('subscriptions.section.why'));
      expect(within(why).queryByTestId('subscriptions.why.mode')).toBeNull();
      const found = within(why).getByTestId('subscriptions.why.mode.file').textContent;
      fireEvent.click(within(why).getByTestId('subscriptions.section.why.close'));
      return found;
    };
    expect(total()).toBe('Each figure from a token file: the one fullest window it names.');
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(text()).toContain('the fullest of its 5 hours, week and week of Fable');
    expect(total()).toBe(
      'Each figure from a token file with “Fable only”: the fullest of its 5 hours, week and week of Fable.',
    );
  });

  it('explains a used-up subscription whose release is unknown', async () => {
    const t = await world();
    t.client.on(LIST, () => ({
      subscriptions: [item(1, { reading: measured([win('seven_day', 60, null)]), state: state(false, 'seven_day') })],
    }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Dee', use: POOL });
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    toggle(await screen.findByTestId('subscriptions.section'), true);
    const why = explain(within(account(id(1))).getByTestId('subscriptions.account.why'));
    expect(within(why).getByTestId('subscriptions.why.release')).toHaveTextContent('not known when usable again');
    expect(
      within(why)
        .getAllByTestId('subscriptions.why.factor')
        .map((line) => line.textContent),
    ).toEqual(['Week: 60% used → 40% free']);
  });

  it('gives a category with several providers a line per provider, each with its own total', async () => {
    const t = await world();
    const row = (key: string, provider: string, used: number): SubscriptionRow => ({
      key,
      provider,
      source: 'record',
      primary: false,
      name: key,
      note: null,
      email: null,
      status: 'logged_in',
      code: null,
      use: { pool: true, orgs: [] },
      state: null,
      reading: {
        fetchedAt: NOW - 60_000,
        deviceId: null,
        unreadable: false,
        windows: [{ window: 'seven_day', usedPercent: used, resetsAt: null }],
      },
      usage: { state: 'usable', binding: 'seven_day', release: null },
      fableUsage: null,
      fableWindows: null,
      changedAt: null,
      need: null,
      mailbox: false,
    });
    const shown = sections([row('c1', 'claude', 20), row('o1', 'openai', 60)], NOW);
    mount(
      t,
      [{ path: '/', element: <SectionList sections={shown} now={NOW} fable={false} onLogin={() => undefined} /> }],
      '/',
    );
    const workspace = screen.getByTestId('subscriptions.section');
    // no provider in the line of the category: it lists them
    expect(within(workspace).getByTestId('subscriptions.section.toggle')).toHaveTextContent(/^▶DFX Workspace$/);
    expect(within(workspace).getByTestId('subscriptions.section.free')).toHaveTextContent('net 60% free');
    toggle(workspace, true);
    const providers = screen.getAllByTestId('subscriptions.provider');
    expect(providers.map((found) => [found.dataset.provider, found.textContent])).toEqual([
      ['claude', expect.stringContaining('net 80% free')],
      ['openai', expect.stringContaining('net 40% free')],
    ]);
    // each provider line has its (i) and no mark of its own for the page
    expect(within(providers[0]!).getByTestId('subscriptions.provider.why')).toBeVisible();
    toggle(providers[1]!, true);
    expect(
      within(providers[1]!)
        .getAllByTestId('subscriptions.account')
        .map((found) => found.dataset.key),
    ).toEqual(['o1']);
  });
});

describe('the settings link and the guard', () => {
  it('registers the section and leads to the page', async () => {
    expect(section).toMatchObject({ id: 'subscriptions', titleKey: 'subscriptions.title' });
    const t = await world();
    const { router } = mount(t, [{ path: '/settings', element: <SubscriptionsLink /> }], '/settings');
    const link = screen.getByTestId('settings.subscriptions.link');
    expect(link).toHaveTextContent('Open “My subscriptions”');
    fireEvent.click(link);
    expect(router.state.location.pathname).toBe('/subscriptions');
  });

  it('needs an unlocked identity for the page', () => {
    expect(needsUnlock('/subscriptions')).toBe(true);
    expect(needsUnlock('/subscriptions/x')).toBe(true);
    expect(needsUnlock('/subscriptionsx')).toBe(false);
  });
});

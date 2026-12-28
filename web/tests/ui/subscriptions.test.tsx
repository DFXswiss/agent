// U-WEB-ui-subscriptions (KOR-68, rule E-30; ADR-091 sections 3b-3d as of 2026-12-04): the list `/subscriptions/all`,
// the one place of every single subscription (rule E-61, ADR-642; a page of its own, ADR-796 section 13) – loading, failure and reload of the list and of the figures, empty with "Add subscription", "Fable",
// "Sort by", the search and the filters, one row per subscription with its one figure – usable or not, when, net free –, opened to its counted windows and its facts, "Log in now", the (i)
// of every figure, the redirect when locked –, its refresh and the guard. The rows come from the fake hub routes of
// KOR-69 and are opened like in the browser (`loadSubscriptions`); every figure comes from the fake `GET
// /v1/me/subscriptions/summary` and the page must show exactly that value – it computes none of its own (2026-12-04).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { formatClock, localTimeZone } from '../../src/core/i18n/format';
import { HubError } from '../../src/core/net/signedFetch';
import { notificationTarget } from '../../src/core/notifications/text';
import { setPhase } from '../../src/core/store/slices/session';
import { ed25519KeyPair } from '../../src/core/crypto/keys';
import { Secret } from '../../src/core/crypto/secret';
import { buildPlatformEntries } from '../../src/core/log/entries';
import { appendPlatform } from '../../src/core/log/platform';
import { addKeys, setPlatform } from '../../src/core/store/slices/orgs';
import { KIND } from '../../src/core/credentials/subscriptions';
import { OPERATOR_ROLE, type SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { routes } from '../../src/ui/screens/subscriptions/routes';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { needsUnlock } from '../../src/ui/shell/guard';
import { SubscriptionRequests } from '../../src/ui/subscriptions/SubscriptionRequests';
import { REFRESH_MS, useSubscriptions, useSummary } from '../../src/ui/subscriptions/useSubscriptions';
import { withFiles } from '../../src/core/subscriptions/summary';
import { receive } from '../../src/core/store/slices/notifications';
import { device, features, PARALLEL } from './device-requests';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import {
  account as sub,
  answer,
  asked,
  assertListPair,
  assertRecordOrder,
  assertServedPair,
  isUnchecked,
  listedReading,
  type PairOptions,
  entry,
  factor,
  figure,
  headline,
  part,
  preview,
  ranked,
  section,
  SUMMARY,
  totals,
  unchecked,
  variant,
  window as uncounted,
} from '../core/subscriptions/answer';
import { actor, seed, T0 } from '../core/log/world';
import { mount } from './chat-world';
import { infoTexts } from './explained';
import { names } from './org-world';
import { addresses, memberKey, missingAddress, sealedAddress } from './addresses-world';
import { epochKey, ORG as LOG_ORG } from '../../src/core/log/state';
import { readOn } from './reach';

/** `fail`: the page's address writes end before one is planned; every other call is the real one. */
const ownWrites = vi.hoisted(() => ({ fail: false }));
vi.mock('../../src/core/subscriptions/subscriptions', async (original) => {
  const real = await original<typeof import('../../src/core/subscriptions/subscriptions')>();
  const syncOwnAddresses: typeof real.syncOwnAddresses = (...args) =>
    ownWrites.fail ? Promise.reject(new Error('the writes cannot be planned')) : real.syncOwnAddresses(...args);
  return { ...real, syncOwnAddresses };
});

const IMAGE = { width: 960, height: 600, data: '/9j/4AAQSkZJRgABAQ==' };

/** The list (`/subscriptions/all`, ADR-796) and the overview `/subscriptions`, whose figures, charts and ways to the list
 *  are the subject of `subscriptions-overview.test.tsx`. */
const ALL = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/all', element: <SubscriptionsAllScreen /> },
];

const NOW = T0 + 10 * 60_000;
const H = 3600_000;
const DAY = 86_400_000;
const iso = (at: number) => new Date(at).toISOString();
/** A time as the page writes it (time of day, with the date when it is not today). */
const clockAt = (at: number, locale: 'en' | 'de' = 'en') =>
  formatClock(at, { locale, timeZone: localTimeZone(), now: NOW });
const FRESH = NOW - 5 * 60_000;
const OLD = NOW - 2 * H;
const LIST = 'GET /v1/me/subscriptions';
/** A use that counts in the provider's total (the pool); without a use a further subscription is "measure only". */
const POOL = { pool: true, orgs: [] };

const id = (n: number) => `0190f000-0000-7000-8000-0000000005${String(n).padStart(2, '0')}`;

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

const measured = (overrides: Record<string, unknown> = {}) => ({
  fetched_at: iso(FRESH),
  device_id: null,
  unreadable: false,
  windows: [],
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

/** A sealed record served at `GET /v1/subscriptions/{id}`; the record it serves. */
async function serveRecord(t: CredWorld, n: number, body: unknown, options: Parameters<typeof storedRecord>[3] = {}) {
  const record = await storedRecord(t, KIND, body, { id: id(n), ...options });
  t.client.on(`GET /v1/subscriptions/${id(n)}`, () => ({ owner_id: t.me.id, primary: false, record }));
  return record;
}

/** The platform role `operator` with the operator subscriptions of the world's org granted. */
async function operator(t: CredWorld) {
  const root = await ed25519KeyPair(await seed('platform root'));
  const fresh = await appendPlatform(null, t.platform.entries, t.platform.root);
  const entries = await buildPlatformEntries(t.platform.state.headValue(), root.privateKey, [
    { type: 'role_grant', subject: t.me.id, role: OPERATOR_ROLE },
    { type: 'org_operator_subscriptions', org: t.org, granted: true },
  ]);
  setPlatform(t.store, await appendPlatform(fresh, entries, t.platform.root));
}

/** Serves `body` as the summary. Where the world serves its list already, the pair is one the hub sends
 *  (`assertListPair`, with `options`); for an answer built `unchecked` only its own records stand in the hub's order
 *  (`assertRecordOrder`). A malformed answer, a failed list or a list without records is not checked. */
const summary = (t: CredWorld, body: unknown, options: PairOptions = {}) => {
  let list: unknown;
  try {
    list = t.client.routes.get(LIST)?.(undefined, LIST);
  } catch {
    list = undefined; // a list the test lets fail
  }
  if (isObject(list) && Array.isArray(list.subscriptions) && isAnswer(body)) {
    if (isUnchecked(body)) assertRecordOrder(list, body);
    else assertListPair(list, body, options);
  }
  return t.client.on(SUMMARY, () => body);
};
const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null;

/** Serves the list of the records `ns` with the reading each row of the summary `found` comes from (`listedReading`);
 *  `extra` adds fields of an item (its need, primary). */
const listWith = (
  t: CredWorld,
  found: Record<string, unknown>,
  ns: readonly number[],
  extra: Record<number, Record<string, unknown>> = {},
) =>
  t.client.on(LIST, () => ({
    subscriptions: ns.map((n) => item(n, { reading: listedReading(found, id(n)), ...extra[n] })),
  }));
/** An answer of the summary's form: a time and a variant with its rows. */
const isAnswer = (value: unknown): value is Record<string, unknown> =>
  isObject(value) &&
  typeof value.at === 'string' &&
  [value.general, value.fable].some((found) => isObject(found) && Array.isArray(found.subscriptions));

/** The reads of the summary of the variant the page shows (SUB-VARIANT): the other variant is read once behind the
 *  first answer, so the switch shows it at once. */
const shownReads = (t: CredWorld, shown = 'general') =>
  t.client.of(SUMMARY).filter((call) => new URLSearchParams(call.target.split('?')[1]).get('variant') === shown);

/** The query of the newest read of the summary. */
const lastQuery = (t: CredWorld) => new URLSearchParams(t.client.of(SUMMARY).at(-1)!.target.split('?')[1] ?? '');

/** Opens the row menu of a row of the list. */
const openRowMenu = (node: HTMLElement) => fireEvent.click(within(node).getByTestId('subscriptions.row.actions.more'));

const FILE_A = entry('team-a', { used_percent: 40, resets_at: iso(NOW + 3 * H), fetched_at: iso(FRESH) });
const FILE_B = entry('team-b', { state: 'later' });

/** The subscriptions of `fullWorld` with the switch "Fable" off, in the hub's order. */
const GENERAL_SUBS = [
  sub(id(1), {
    measured_at: iso(OLD),
    state: 'usable',
    figure: figure(5, true, NOW + 30_000),
    factors: [factor('seven_day', 95, NOW + 30_000, 5)],
  }),
  sub(id(2), {
    measured_at: iso(FRESH),
    state: 'usable',
    figure: figure(40, true, NOW + 27 * H),
    factors: [factor('five_hour', 20, NOW + 125 * 60_000, 80), factor('seven_day', 50, NOW + 27 * H, 50)],
    uncounted: [uncounted('weekly:opus', 75)],
  }),
  sub(id(3), { category: 'view' }),
  sub(id(4), { measured_at: iso(FRESH), unreadable: true, state: 'usable' }),
  sub(id(5), {
    measured_at: iso(FRESH),
    state: 'usable',
    figure: figure(90, true, NOW + 5 * 60_000),
    factors: [factor('five_hour', 72, NOW - 1000, 100, { reset: true }), factor('seven_day', 10, NOW + 5 * 60_000, 90)],
  }),
  sub(id(6), { category: 'view' }),
  sub(id(7), { verdict: 'unverifiable', measured_at: iso(FRESH) }),
  sub('operator:team-a', {
    source: 'operator',
    measured_at: iso(FRESH),
    state: 'usable',
    figure: figure(60, true, NOW + 3 * H),
    factors: [factor('fullest', 40, NOW + 3 * H, 60)],
    entry: FILE_A,
  }),
  sub('operator:team-b', { source: 'operator', state: 'other', entry: FILE_B }),
];

const WORKSPACE_PARTS = [
  part(id(1), 5),
  part(id(2), 40),
  part(id(4), null, 'unreadable'),
  part(id(5), 90),
  part(id(7), null, 'unverifiable'),
  part('operator:team-a', 60),
  part('operator:team-b', null, 'unmeasured'),
];
const VIEW_PARTS = [part(id(3), null, 'unmeasured'), part(id(6), null, 'unmeasured')];

const WORKSPACE_TOTALS = { headline: headline(48.75, 4, OLD), unreadable: 1, counted: 6, unverifiable: 1, usable: 5 };

const GENERAL = variant(NOW, GENERAL_SUBS, {
  orders: {
    least_free: ranked([id(1), id(2), 'operator:team-a', id(5), [id(3), id(4), id(6), id(7), 'operator:team-b']]),
    // usable now share rank 0: the page orders them by name
    usable_again: ranked([
      [id(5), id(1), 'operator:team-a', id(2)],
      [id(4), id(3), id(6), id(7), 'operator:team-b'],
    ]),
  },
  sections: [section('workspace', WORKSPACE_PARTS, WORKSPACE_TOTALS), section('view', VIEW_PARTS, { view_only: 2 })],
});

/** With "Fable": the own subscription counts the week of Fable, so every figure of it and its total changes. */
const FABLE = variant(
  NOW,
  GENERAL_SUBS.map((found) =>
    found.key === id(2)
      ? {
          ...found,
          figure: figure(24, true, NOW + 27 * H),
          factors: [
            factor('five_hour', 20, NOW + 125 * 60_000, 80),
            factor('seven_day', 50, NOW + 27 * H, 50, { binds: false }),
            factor('weekly:Fable', 70, NOW + 27 * H, 30),
          ],
        }
      : found,
  ),
  {
    sections: [
      section('workspace', [part(id(1), 5), part(id(2), 24), ...WORKSPACE_PARTS.slice(2)], {
        ...WORKSPACE_TOTALS,
        headline: headline(44.75, 4, OLD),
      }),
      section('view', VIEW_PARTS, { view_only: 2 }),
    ],
  },
);

/** Every kind of row: own, further, not logged in, not readable, not measured, unverifiable, two token files. */
async function fullWorld(): Promise<CredWorld> {
  const t = await world();
  t.client.on(LIST, () => ({
    subscriptions: [
      item(1, { reading: measured({ fetched_at: iso(OLD) }) }),
      item(2, { primary: true, reading: measured() }),
      item(3),
      // an unreadable reading: the hub names the login it needs (`need_of`, owner rule 2026-12-10)
      item(4, {
        reading: measured({ unreadable: true }),
        need: { cause: 'unreadable', blocker: 'manual', since: measured({ unreadable: true }).fetched_at },
      }),
      item(5, { reading: measured() }),
      item(6),
      // its reading, which the hub's row of it names (`measured_at`); a time of the last change that is no time - never
      // the hub's, for the page's robustness: left out of the check of the order (`assertRecordOrder`)
      item(7, { updated_at: 'never', reading: measured() }),
    ],
  }));
  await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', note: 'night shifts', use: { pool: true, orgs: [t.org] } });
  t.client.on(`GET /v1/subscriptions/${id(2)}`, async () => ({
    owner_id: t.me.id,
    primary: true,
    record: await storedRecord(t, KIND, SUBSCRIPTION, { id: id(2), author: t.device }),
  }));
  await serveRecord(t, 3, { kind: 'setup_token', email: null, name: 'Spare', use: { pool: false, orgs: [] } });
  await serveRecord(t, 4, { ...SUBSCRIPTION, email: null, name: 'Beta', use: POOL });
  await serveRecord(t, 5, { ...SUBSCRIPTION, name: 'Gamma', use: { pool: false, orgs: [t.org] } });
  await serveRecord(t, 6, { ...SUBSCRIPTION, name: 'Delta' });
  // a record that does not verify (an author that is no writer, ADR-082 section 9.14)
  await serveRecord(t, 7, { ...SUBSCRIPTION, name: 'Ghost' }, { author: await actor('no writer') });
  // the hub names Beta as asking its owner (`owner_keys`: a verified record whose need names a blocker); not Ghost,
  // which it does not verify, nor the token files, which can be read
  // The summary lists two token files although this world does not hold the role `operator`: the hub sends token files
  // only to its holder with a granted organization (`operator`). The page shows the rows the hub sends without checking
  // the role, and the role changes only how the figures are read - with the keys of the names, waiting for the opened
  // records (`summaryTarget`, `useSubscriptions`) -, which the tests of this world check without it; the test of the
  // query grants it where it matters ("never tells the hub what the browser could open ...").
  summary(t, asked(NOW, [id(4)], GENERAL, FABLE));
  await assertServedPair(t.client);
  return t;
}

/** Waits until the list and its figures are there and the records of the list are opened: the page stands before
 *  (owner rule 2026-12-12: within 100 ms), the names follow (`subscriptions.opening`). */
async function opened(): Promise<void> {
  await waitFor(() => {
    expect(screen.queryByTestId('subscriptions.loading')).toBeNull();
    expect(screen.queryByTestId('subscriptions.opening')).toBeNull();
  });
}

/** The rows of the one list once its records are opened (`opened`). */
async function openedRows(): Promise<HTMLElement> {
  const rows = await screen.findByTestId('subscriptions.all.rows');
  await opened();
  return rows;
}

/** The totals of the categories, which stand on the overview alone: opened in place of the page shown before. */
async function openedTotals(t: CredWorld, language: 'en' | 'de' = 'en', query = ''): Promise<HTMLElement[]> {
  cleanup();
  mount(t, ALL, `/subscriptions${query}`, language);
  const found = await screen.findAllByTestId('subscriptions.section');
  await opened();
  return found;
}

const account = (key: string) =>
  screen.getAllByTestId('subscriptions.account').find((found) => found.dataset.key === key)!;

/** The keys of the subscriptions shown, in their order. */
const shownKeys = () => screen.queryAllByTestId('subscriptions.account').map((found) => found.dataset.key);

/** A filter of the list by its label. */
const filter = (name: string) => screen.getByRole('combobox', { name });

/** Opens or closes a subscription with the button of its line; its first `aria-expanded` is its own. */
const toggle = (line: HTMLElement, open: boolean) => {
  const button = line.querySelector<HTMLButtonElement>('[aria-expanded]')!;
  if ((button.getAttribute('aria-expanded') === 'true') !== open) fireEvent.click(button);
};

/** A category of the page ("DFX Workspace" or "View only"). */
const category = (name: 'workspace' | 'view') =>
  screen.getAllByTestId('subscriptions.section').find((found) => found.dataset.category === name)!;

/** One fact of an opened subscription. */
const fact = (key: string, name: string) =>
  within(account(key)).getByTestId(`subscriptions.account.fact.${name}`).textContent;

/** Opens the (i) of `button` (focused first, as a click or a tap does in the browser) and returns its sheet. */
const explain = (button: HTMLElement) => {
  button.focus();
  fireEvent.click(button);
  return screen.getByTestId(`${button.dataset.testid}.sheet`);
};

/** The text of every line of `testId` in `root`. */
const texts = (root: HTMLElement, testId: string) =>
  within(root)
    .getAllByTestId(testId)
    .map((found) => found.textContent);

/** A page with one record (`body`, sealed) and its figures (the hub's account) in "DFX Workspace". */
async function oneWorld(body: Record<string, unknown>, figures: Record<string, unknown>) {
  const t = await world();
  t.client.on(LIST, () => ({ subscriptions: [item(1, { reading: measured() })] }));
  await serveRecord(t, 1, body);
  const of = variant(NOW, [sub(id(1), figures)], { sections: [section('workspace', [part(id(1), 70)])] });
  // kept as it was, no answer the hub sends (`unchecked`): the section has the part 70 % but no headline and counts
  // nothing; its test reads only the row, written before the check of `answer`
  summary(t, unchecked(NOW, of));
  return t;
}

const FIVE_DONE = NOW + 90 * 60_000;
const WEEK_DONE = NOW + 2 * DAY;

/** Three subscriptions of "DFX Workspace" and of one provider: used up for the 5 hours, for the week, and usable. */
async function threeWorld(): Promise<CredWorld> {
  const t = await world();
  await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Nora', use: POOL });
  await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Otto', use: POOL });
  await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Pia', use: POOL });
  const subs = [
    sub(id(1), {
      measured_at: iso(FRESH),
      state: 'exhausted',
      release: iso(FIVE_DONE),
      figure: figure(0, false, FIVE_DONE),
      factors: [factor('five_hour', 100, FIVE_DONE, 0), factor('seven_day', 13, NOW + 4 * DAY, 87)],
    }),
    sub(id(2), {
      measured_at: iso(FRESH),
      state: 'exhausted',
      release: iso(WEEK_DONE),
      figure: figure(0, false, WEEK_DONE),
    }),
    sub(id(3), { measured_at: iso(FRESH), state: 'usable', figure: figure(72, true, NOW + 3 * DAY) }),
  ];
  const parts = [part(id(1), 0), part(id(2), 0), part(id(3), 72)];
  const counts = { headline: headline(24, 3, FRESH), counted: 3, usable: 1, next_release: iso(FIVE_DONE) };
  const found = answer(NOW, variant(NOW, subs, { sections: [section('workspace', parts, counts)] }));
  // the list with the readings the hub's rows come from
  listWith(t, found, [1, 2, 3]);
  summary(t, found);
  return t;
}

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('one figure per subscription, as the hub gives it', () => {
  /** The one figure of an account: usable or not, when, what is left and its bar. */
  const shown = (key: string) => {
    const found = within(account(key));
    const bar = found.getByTestId('subscriptions.account.bar');
    return [
      account(key).dataset.usable,
      account(key).dataset.exhausted,
      found.getByTestId('subscriptions.account.state').textContent,
      found.getByTestId('subscriptions.account.when').textContent,
      found.getByTestId('subscriptions.account.free').textContent,
      bar.getAttribute('aria-valuenow'),
      bar.dataset.level,
    ];
  };

  it('shows usable or not, when, and net free', async () => {
    const t = await threeWorld();
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    expect(shown(id(1))).toEqual([
      'no',
      'yes',
      'not usable',
      // the time to it as the overview's time label writes it (`untilLabel`): one wording of one instant
      `usable again ${clockAt(FIVE_DONE)} (in 1 hr 30 min)`,
      'net 0% free',
      '0',
      'low',
    ]);
    expect(shown(id(2))[3]).toBe(`usable again ${clockAt(WEEK_DONE)} (in 2 days)`);
    expect(shown(id(3))).toEqual([
      'yes',
      'no',
      'usable',
      `resets ${clockAt(NOW + 3 * DAY)} (in 3 days)`,
      'net 72% free',
      '72',
      'ok',
    ]);
    const [total] = await openedTotals(t);
    expect(within(total!).getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 1 of 3');
    expect(within(total!).getByTestId('subscriptions.section.release')).toHaveTextContent(
      `next release ${clockAt(FIVE_DONE)} (in 1 hr 30 min)`,
    );
    expect(within(total!).getByTestId('subscriptions.section.free')).toHaveTextContent('net 24% free');
    expect(within(total!).queryByTestId('subscriptions.section.asking')).toBeNull();
  });

  it('says it in German', async () => {
    const t = await threeWorld();
    mount(t, ALL, '/subscriptions/all', 'de');
    await openedRows();
    expect(shown(id(1)).slice(2, 5)).toEqual([
      'nicht nutzbar',
      `wieder nutzbar ${clockAt(FIVE_DONE, 'de')} (in 1 Std. 30 Min.)`,
      'netto 0 % frei',
    ]);
    const [total] = await openedTotals(t, 'de');
    expect(within(total!).getByTestId('subscriptions.section.usable')).toHaveTextContent('jetzt nutzbar: 1 von 3');
    expect(within(total!).getByTestId('subscriptions.section.release')).toHaveTextContent(
      `nächste Freigabe ${clockAt(FIVE_DONE, 'de')} (in 1 Std. 30 Min.)`,
    );
    expect(within(total!).getByTestId('subscriptions.section.total')).toHaveTextContent('3 Abos');
    // percentages as the locale writes them (ADR-796): a no-break space before the sign
    expect(within(total!).getByTestId('subscriptions.section.free')).toHaveTextContent('netto 24 % frei');
  });

  it('shows one not usable without a known release, and one only to look at with when it resets', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1), item(2), item(3)] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Dee', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Eve', use: { pool: false, orgs: [] } });
    await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Fay', use: { pool: false, orgs: [] } });
    // kept as it was, no answer the hub sends (`unchecked`): "DFX Workspace" names a next release of no row of it
    // (`totals` takes it from its counted rows), which the test shows in red; written before the check of `answer`
    summary(
      t,
      unchecked(
        NOW,
        variant(
          NOW,
          [
            sub(id(1), {
              measured_at: iso(FRESH),
              state: 'exhausted',
              figure: figure(0, false, null),
              factors: [factor('seven_day', 100, null, 0)],
            }),
            sub(id(2), {
              category: 'view',
              measured_at: iso(FRESH),
              state: 'exhausted',
              figure: figure(0, false, NOW + H),
            }),
            sub(id(3), { category: 'view', measured_at: iso(FRESH), state: 'usable', figure: figure(50, true, null) }),
          ],
          {
            sections: [
              section('workspace', [part(id(1), 0)], {
                headline: headline(0, 1, FRESH),
                counted: 1,
                // the release of another subscription the hub knows: nobody usable now, so it is red
                next_release: iso(NOW + 2 * H),
              }),
              section('view', [part(id(2), 0), part(id(3), 50)], { headline: headline(25, 2, FRESH), view_only: 2 }),
            ],
          },
        ),
      ),
    );
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    expect(within(account(id(1))).getByTestId('subscriptions.account.when')).toHaveTextContent(
      'not known when usable again',
    );
    // a window without a known reset names none
    toggle(within(account(id(1))).getByTestId('subscriptions.account.details'), true);
    expect(within(account(id(1))).getByTestId('subscriptions.account.reset')).toHaveTextContent(/^$/);
    // only to look at, in the category "View only": never "usable", never red – when its quota resets, and nothing
    // when that is unknown
    expect(within(account(id(2))).queryByTestId('subscriptions.account.state')).toBeNull();
    expect(within(account(id(2))).getByTestId('subscriptions.account.when')).toHaveTextContent(
      `resets ${clockAt(NOW + H)} (in 1 hr)`,
    );
    expect(within(account(id(2))).getByTestId('subscriptions.account.summary')).toHaveClass('bg-gray-100');
    expect(within(account(id(3))).getByTestId('subscriptions.account.when')).toHaveTextContent(/^$/);
    // the category "DFX Workspace" first, then "View only"
    const [total] = await openedTotals(t);
    expect(within(total!).getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 0 of 1');
    expect(within(total!).getByTestId('subscriptions.section.usable')).toHaveClass('text-red-800');
    expect(within(total!).getByTestId('subscriptions.section.release')).toHaveClass('text-red-800');
  });
});

describe('the refresh', () => {
  it('reads the list and the figures again every minute and stops when the page is gone', async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    summary(t, answer(NOW, variant(NOW, [])));
    mount(t, ALL, '/subscriptions/all');
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(2));
    // a new list reads the figures again
    await waitFor(() => expect(shownReads(t)).toHaveLength(2));
    cleanup();
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    expect(t.client.of(LIST)).toHaveLength(2);
    expect(shownReads(t)).toHaveLength(2);
  });

  it('drops an answer or a failure that arrives after the page is gone', async () => {
    const t = await world();
    const answers = [deferred<unknown>(), deferred<unknown>()];
    let next = 0;
    t.client.on(LIST, () => answers[next++]!.promise);
    const errors = vi.spyOn(console, 'error');
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(1));
    cleanup();
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(2));
    cleanup();
    await act(async () => {
      answers[0]!.resolve({ subscriptions: [] });
      answers[1]!.reject(new HubError('unavailable', 503));
      await Promise.resolve();
    });
    expect(screen.queryByTestId('subscriptions.page')).toBeNull();
    // the same for the figures (read side by side with the list: the mounts above asked for them as well)
    t.client.on(LIST, () => ({ subscriptions: [] }));
    const figures = [deferred<unknown>(), deferred<unknown>()];
    let read = 0;
    t.client.on(SUMMARY, () => figures[read++]!.promise);
    const before = t.client.of(SUMMARY).length;
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(t.client.of(SUMMARY)).toHaveLength(before + 1));
    cleanup();
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(t.client.of(SUMMARY)).toHaveLength(before + 2));
    cleanup();
    await act(async () => {
      figures[0]!.resolve(answer(NOW, variant(NOW, [])));
      figures[1]!.reject(new HubError('unavailable', 503));
      await Promise.resolve();
    });
    expect(screen.queryByTestId('subscriptions.page')).toBeNull();
    expect(errors).not.toHaveBeenCalled();
  });
});

describe('a subscription that does not verify (ADR-082 section 9.14, the incident of 2026-12-02)', () => {
  it('is "not verifiable" with the step that re-signs it, never a nameless usable one, and in no count', async () => {
    const t = await world();
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', use: POOL }, { author: await actor('replaced agent') });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Spare', use: POOL });
    const parts = [part(id(1), null, 'unverifiable'), part(id(2), 90)];
    const found = answer(
      NOW,
      variant(
        NOW,
        [
          sub(id(1), { verdict: 'unverifiable', measured_at: iso(FRESH) }),
          sub(id(2), { measured_at: iso(FRESH), state: 'usable', figure: figure(90, true) }),
        ],
        {
          sections: [
            section('workspace', parts, { headline: headline(90, 1, FRESH), counted: 1, usable: 1, unverifiable: 1 }),
          ],
        },
      ),
    );
    listWith(t, found, [1, 2]);
    summary(t, found);
    mount(t, ALL, '/subscriptions/all', 'de');
    await openedRows();
    // the hub decides itself that it does not verify: the browser tells it nothing (owner rule 2026-12-10)
    expect(lastQuery(t).has('skip')).toBe(false);
    const broken = account(id(1));
    expect(broken).toHaveAttribute('data-usable', 'unverifiable');
    // never named by what it claims: its title says that its address cannot be read, with its ID and the repair
    expect(within(broken).getByTestId('subscriptions.account.title')).toHaveTextContent(
      `Adresse nicht lesbar: das Abo lässt sich nicht prüfen (Abo ${id(1)}) – melde es neu an.`,
    );
    expect(broken).not.toHaveTextContent('Team');
    expect(within(broken).queryByTestId('subscriptions.account.state')).toBeNull();
    expect(within(broken).getByTestId('subscriptions.unverifiable')).toHaveAttribute('data-code', 'author_not_writer');
    expect(within(broken).getByTestId('subscriptions.unverifiable.why')).toHaveTextContent(
      'zählt nicht als nutzbar, keine Session nutzt es. Der Eintrag stammt von jemandem ohne (oder nicht ' +
        'mehr mit) Schreibrecht und wird weder angezeigt noch verwendet. Hat ihn ein früherer, inzwischen ersetzter ' +
        'Agent von dir geschrieben, signiert agent-platform credentials rotate --force ihn neu.',
    );
    expect(account(id(2))).toHaveAttribute('data-usable', 'yes');
    // in place of a figure it says so, and only there: one presentation per row
    expect(within(broken).getByTestId('subscriptions.account.none')).toHaveTextContent(
      'nicht prüfbar (author_not_writer)',
    );
    expect(broken.textContent?.split('nicht prüfbar (author_not_writer)')).toHaveLength(2);
    // no total counts it as usable, and the (i) of the category's figure says that one is left out
    await openedTotals(t, 'de');
    const workspace = category('workspace');
    expect(within(workspace).getByTestId('subscriptions.section.usable')).toHaveTextContent('jetzt nutzbar: 1 von 1');
    expect(within(workspace).getByTestId('subscriptions.section.unverifiable')).toHaveTextContent('1 nicht prüfbar');
    const why = explain(within(workspace).getByTestId('subscriptions.section.why'));
    expect(texts(why, 'subscriptions.why.left')).toEqual(['nicht prüfbar, nie nutzbar: 1']);
  });
});

describe('the page', () => {
  it('says "not measured yet", "no data", and shows what is left of one only to look at (ADR-642: from the card)', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1), item(2), item(3)] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'A', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'B', use: POOL });
    await serveRecord(t, 3, { kind: 'setup_token', email: null, name: 'C', use: POOL });
    const page = () => mount(t, ALL, '/subscriptions/all');
    const unmeasured = [
      part(id(1), null, 'unmeasured'),
      part(id(2), null, 'unmeasured'),
      part(id(3), null, 'unmeasured'),
    ];
    // kept as it was, no answer the hub sends (`unchecked`): the section counts the three verified records not
    // (`counted` 0); written before the check of `answer`
    summary(
      t,
      unchecked(
        NOW,
        variant(NOW, [sub(id(1)), sub(id(2)), sub(id(3))], { sections: [section('workspace', unmeasured)] }),
      ),
    );
    page();
    await openedRows();
    // logged in, not measured yet; not logged in: its status
    expect(within(account(id(1))).getByTestId('subscriptions.account.none')).toHaveTextContent('not measured yet');
    expect(within(account(id(3))).getByTestId('subscriptions.account.none')).toHaveTextContent(/^not logged in$/);
    await openedTotals(t);
    expect(screen.getByTestId('subscriptions.section.none')).toHaveTextContent('not measured yet');
    cleanup();
    // measured, but no figure: "no data" on the line and on the subscription with windows (kept as it was, `unchecked`
    // as above: nothing counted)
    summary(
      t,
      unchecked(
        NOW,
        variant(
          NOW,
          [sub(id(1), { measured_at: iso(FRESH), factors: [factor('five_hour', 10, NOW + 60_000, 90)] }), sub(id(2))],
          { sections: [section('workspace', [part(id(1), null, 'no-figure'), part(id(2), null, 'unmeasured')])] },
        ),
      ),
    );
    page();
    await openedRows();
    expect(within(account(id(1))).getByTestId('subscriptions.account.none')).toHaveTextContent('no data');
    await openedTotals(t);
    expect(screen.getByTestId('subscriptions.section.none')).toHaveTextContent('no data');
    cleanup();
    // one only to look at, measured: what is left and when it resets in place of "usable", never red
    const later = NOW + 4 * DAY;
    await serveRecord(t, 4, { ...SUBSCRIPTION, name: 'Look', use: { pool: false, orgs: [] } });
    const viewOnly = answer(
      NOW,
      variant(
        NOW,
        [
          sub(id(4), {
            category: 'view',
            measured_at: iso(FRESH),
            state: 'usable',
            figure: figure(100, true, later),
          }),
        ],
        { sections: [section('view', [part(id(4), 100)], { headline: headline(100, 1, FRESH), view_only: 1 })] },
      ),
    );
    listWith(t, viewOnly, [4]);
    summary(t, viewOnly);
    page();
    await openedRows();
    const look = within(account(id(4)));
    expect(account(id(4)).dataset.usable).toBe('view-only');
    expect(look.queryByTestId('subscriptions.account.state')).toBeNull();
    expect(look.getByTestId('subscriptions.account.when')).toHaveTextContent(`resets ${clockAt(later)} (in 4 days)`);
    expect(look.getByTestId('subscriptions.account.free')).toHaveTextContent('net 100% free');
  });

  it('is reached through its route', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    summary(t, answer(NOW, variant(NOW, [])));
    mount(t, routes as never, '/subscriptions');
    expect(await screen.findByTestId('subscriptions.page')).toHaveTextContent('My subscriptions');
    cleanup();
    // its full list is a route below it, with the way back
    mount(t, routes as never, '/subscriptions/all');
    const all = await screen.findByTestId('subscriptions.all');
    expect(within(all).getByRole('heading', { level: 1 })).toHaveTextContent('All subscriptions');
    expect(within(all).getByTestId('subscriptions.all.back')).toHaveTextContent('My subscriptions');
    expect(within(all).getByTestId('subscriptions.all.back')).toHaveAttribute('href', '/subscriptions');
  });

  it('shows the loading state until the list and its figures are there, then the empty state', async () => {
    const t = await world();
    const list = deferred<unknown>();
    const figures = deferred<unknown>();
    t.client.on(LIST, () => list.promise);
    t.client.on(SUMMARY, () => figures.promise);
    mount(t, ALL, '/subscriptions/all');
    expect(screen.getByTestId('subscriptions.loading')).toHaveTextContent('Loading the subscriptions…');
    expect(screen.queryByTestId('subscriptions.add')).toBeNull();
    // the figures are read side by side with the list, not after it (owner rule 2026-12-12: within 100 ms)
    await waitFor(() => expect(t.client.of(SUMMARY)).toHaveLength(1));
    expect(t.client.of(LIST)).toHaveLength(1);
    list.resolve({ subscriptions: [] });
    await waitFor(() => expect(screen.queryByTestId('subscriptions.add')).not.toBeNull());
    expect(screen.getByTestId('subscriptions.loading')).toBeVisible();
    figures.resolve(answer(NOW, variant(NOW, [])));
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.loading')).toBeNull();
    expect(screen.queryByTestId('subscriptions.history')).toBeNull();
    expect(screen.queryByTestId('subscriptions.all.sort')).toBeNull();
    // "Add subscription" leads to the page "Manage subscriptions", the one place of its form (ADR-642)
    expect(screen.getByTestId('subscriptions.add')).toHaveAttribute('href', '/subscriptions/manage');
    expect(screen.getByTestId('subscriptions.add')).toHaveTextContent('Add subscription');
    expect(screen.queryByTestId('subadd')).toBeNull();
    expect(screen.queryByTestId('subscriptions.add-several')).toBeNull();
  });

  it('stands with the figures and the listed rows while the records are opened, the names and a login after', async () => {
    const t = await fullWorld();
    // the record of "Team" and the logs come late: the page does not wait for them (owner rule 2026-12-12)
    const record = deferred<unknown>();
    const logs = deferred<boolean>();
    const team = await storedRecord(t, KIND, { ...SUBSCRIPTION, name: 'Team', use: POOL }, { id: id(1) });
    t.client.on(`GET /v1/subscriptions/${id(1)}`, () => record.promise);
    t.context.refreshLog.mockImplementation(() => logs.promise);
    mount(t, ALL, `/subscriptions/all?login=${id(1)}`);
    expect(await screen.findByTestId('subscriptions.all.rows')).toBeInTheDocument();
    expect(screen.getByTestId('subscriptions.opening')).not.toBeVisible();
    // every subscription the hub counts is there, by the hub's figures; no name is known yet and no login started
    expect(shownKeys()).toContain(id(1));
    expect(screen.queryByText('Team')).toBeNull();
    expect(screen.queryByTestId('subscriptions.login')).toBeNull();
    // every record was asked for already, side by side with the logs
    expect(t.client.of(`GET /v1/subscriptions/${id(7)}`)).toHaveLength(1);
    expect(shownReads(t)).toHaveLength(1);
    await act(async () => {
      logs.resolve(true);
      record.resolve({ owner_id: t.me.id, primary: false, record: team });
      await Promise.resolve();
    });
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(1));
    expect((await screen.findAllByText('Team')).length).toBeGreaterThan(0);
    // the figures were not read again for the names: only the operator sends them
    expect(shownReads(t)).toHaveLength(1);
  });

  it('reports a failed opening of the records with its code and opens them again on "Reload"', async () => {
    const t = await fullWorld();
    // the logs cannot be read at all (a refresh that throws at once): the records are not opened
    t.context.refreshLog.mockImplementation(() => {
      throw new HubError('unavailable', 503);
    });
    mount(t, ALL, '/subscriptions/all');
    const failed = await screen.findByTestId('subscriptions.load-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The subscriptions could not be loaded');
    t.context.refreshLog.mockImplementation(async () => true);
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    await waitFor(() => expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull());
    await opened();
    expect(t.client.of(LIST)).toHaveLength(2);
    expect(screen.getAllByText('Team').length).toBeGreaterThan(0);
  });

  it('opens the records once the figures are there, so the hub answers the figures first', async () => {
    const t = await fullWorld();
    const figures = deferred<unknown>();
    t.client.on(SUMMARY, () => figures.promise);
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(t.client.of(LIST)).toHaveLength(1));
    await act(async () => {
      await Promise.resolve();
    });
    expect(t.client.of(SUMMARY)).toHaveLength(1);
    expect(t.client.of(`GET /v1/subscriptions/${id(1)}`)).toHaveLength(0);
    await act(async () => {
      figures.resolve(answer(NOW, GENERAL, FABLE));
      await Promise.resolve();
    });
    await waitFor(() => expect(t.client.of(`GET /v1/subscriptions/${id(1)}`)).toHaveLength(1));
    await opened();
    expect(shownReads(t)).toHaveLength(1);
  });

  it('reports a failed load of the list and loads again on "Reload"', async () => {
    const t = await world();
    t.client.on(LIST, () => {
      throw new HubError('unavailable', 503);
    });
    summary(t, answer(NOW, variant(NOW, [])));
    mount(t, ALL, '/subscriptions/all');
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

  it('reports failed figures with the same text and reads only them again on "Reload"', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, () => ({ at: iso(NOW) }));
    mount(t, ALL, '/subscriptions/all');
    // a malformed answer is "unavailable"
    const failed = await screen.findByTestId('subscriptions.load-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The subscriptions could not be loaded');
    expect(screen.queryByTestId('subscriptions.empty')).toBeNull();
    summary(t, answer(NOW, variant(NOW, [])));
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    expect(t.client.of(LIST)).toHaveLength(1);
    expect(shownReads(t)).toHaveLength(2);
  });

  it('sends a locked user to the sign-in and back', async () => {
    const t = await world();
    setPhase(t.store, 'locked');
    t.client.on(LIST, () => ({ subscriptions: [] }));
    const { router } = mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fsubscriptions%2Fall');
    expect(screen.queryByTestId('subscriptions.all')).toBeNull();
    cleanup();
    const landing = mount(t, ALL, '/subscriptions');
    await waitFor(() => expect(landing.router.state.location.pathname).toBe('/login'));
    expect(landing.router.state.location.search).toBe('?next=%2Fsubscriptions');
    expect(screen.queryByTestId('subscriptions.page')).toBeNull();
    cleanup();
    // the order of the full list goes through the sign-in in `next`; a fragment never enters `next`
    const searched = mount(t, ALL, '/subscriptions/all?sort=least-free#q=gamma');
    await waitFor(() => expect(searched.router.state.location.pathname).toBe('/login'));
    expect(searched.router.state.location.search).toBe('?next=%2Fsubscriptions%2Fall%3Fsort%3Dleast-free');
    cleanup();
    // an old address of the list goes through the sign-in at its new place
    const moved = mount(t, ALL, '/subscriptions?waiting=1');
    await waitFor(() => expect(moved.router.state.location.pathname).toBe('/login'));
    expect(moved.router.state.location.search).toBe('?next=%2Fsubscriptions%2Fall%3Fwaiting%3D1');
  });

  it('never tells the hub what the browser could open and reads the course of the chart with the figures', async () => {
    const t = await fullWorld();
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    let query = lastQuery(t);
    // the full list shows no chart: its figures are read without a course
    expect(query.get('since')).toBeNull();
    expect(query.get('ahead')).toBeNull();
    // the figures depend only on the database (owner rule 2026-12-10): no verdict of the browser goes to the hub
    expect(query.get('skip')).toBeNull();
    expect(query.get('unloaded')).toBeNull();
    // without the platform role `operator` the hub shows no token file: no keys of names
    expect(query.get('names')).toBeNull();
    cleanup();
    // the holder of the role with a granted organization: every opened record with a name, by the key of its name –
    // never the name
    await operator(t);
    // the overview, whose chart reads the course; only for this holder it opens the list for the names
    mount(t, ALL, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    query = lastQuery(t);
    const names = query.get('names')!.split(',');
    expect(names.map((found) => found.split(':')[0])).toEqual([id(4), id(6), id(5), id(3), id(1)]);
    expect(names.every((found) => /^[0-9a-f-]{36}:[0-9a-f]{16}$/.test(found))).toBe(true);
    expect(query.toString()).not.toContain('Team');
    // the window of the default range (24 hours in 5-minute steps) with its lead step, and the chart's preview as long
    // as the range
    expect(query.get('step')).toBe('300');
    expect(Date.parse(query.get('until')!) - Date.parse(query.get('since')!)).toBe(DAY + 300_000);
    expect(query.get('ahead')).toBe('86400');
  });

  it('shows the totals of both categories on the overview and every subscription once on the list', async () => {
    const t = await fullWorld();
    const found = await openedTotals(t);
    expect(found.map((line) => line.dataset.category)).toEqual(['workspace', 'view']);
    const workspace = category('workspace');
    expect(within(workspace).getByRole('heading', { level: 2 })).toHaveTextContent('DFX Workspace · Claude');
    expect(within(workspace).getByTestId('subscriptions.section.total')).toHaveTextContent('7 subscriptions');
    expect(within(workspace).getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 5 of 6');
    expect(within(workspace).getByTestId('subscriptions.section.free')).toHaveTextContent('net 48.8% free');
    // the page names the ones only to look at by their category, never by a count on the line
    expect(within(workspace).queryByTestId('subscriptions.section.view-only')).toBeNull();
    const view = category('view');
    expect(within(view).getByTestId('subscriptions.section.total')).toHaveTextContent('2 subscriptions');
    expect(within(view).queryByTestId('subscriptions.section.usable')).toBeNull();
    expect(within(view).getByTestId('subscriptions.section.none')).toHaveTextContent('not measured yet');
    // what each category holds stands behind the (i) of its line
    expect(screen.queryByText(/Subscriptions sessions may use|Measured only/)).toBeNull();
    expect(infoTexts('subscriptions.section.info', workspace)).toEqual([
      expect.stringContaining('Subscriptions sessions may use'),
    ]);
    expect(infoTexts('subscriptions.section.info', view)).toEqual([expect.stringContaining('Measured only')]);
    // the overview lists none of them; the totals are no controls there
    expect(shownKeys()).toEqual([]);
    expect(within(workspace).getAllByRole('button')).toEqual([
      within(workspace).getByTestId('subscriptions.section.info'),
      within(workspace).getByTestId('subscriptions.section.why'),
    ]);
    cleanup();
    // the list has the one list and no totals: alphabetical, the own subscription first (one that does not verify by
    // its key)
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    expect(screen.queryByTestId('subscriptions.sections')).toBeNull();
    expect(document.querySelectorAll('[data-list]')).toHaveLength(1);
    expect(shownKeys()).toEqual([
      id(2),
      id(7),
      id(4),
      id(6),
      id(5),
      id(3),
      id(1),
      'operator:team-a',
      'operator:team-b',
    ]);
    // the ones only to look at say so in their row
    expect(shownKeys().filter((key) => account(key!).dataset.viewOnly === 'yes')).toEqual([id(6), id(3)]);
    expect(screen.getAllByTestId('subscriptions.account.view').map((found) => found.textContent)).toEqual([
      'view only',
      'view only',
    ]);
    expect(screen.queryByTestId('subscriptions.account.view-only')).toBeNull();
  });

  it('"Sorted by": alphabetical by default, least free or usable again by the hub\'s orders – sorting only', async () => {
    const t = await fullWorld();
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    // the full list stands in the shell of every full list (ADR-796): marker, order and search in the address
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    const control = screen.getByRole('combobox', { name: 'Sort by' });
    expect(control).toBe(screen.getByTestId('subscriptions.all.sort'));
    expect(control).toHaveValue('name');
    expect(
      within(control)
        .getAllByRole('option')
        .map((option) => [option.getAttribute('value'), option.textContent]),
    ).toEqual([
      ['name', 'alphabetical'],
      ['least-free', 'least free'],
      ['usable-again', 'usable again'],
      ['most-free', 'most free'],
      ['reset', 'next reset'],
      ['state', 'state'],
      ['name-desc', 'alphabetical, Z to A'],
      ['reset-desc', 'latest reset'],
      ['state-desc', 'state, Z to A'],
    ]);
    // the ones without a figure or a time stand last, by name
    const rest = [id(7), id(4), id(6), id(3), 'operator:team-b'];
    const order = (value: string) => {
      fireEvent.change(control, { target: { value } });
      // nothing is left out by an order
      expect(shownKeys()).toHaveLength(9);
      return shownKeys();
    };
    // by the hub's ranks; within one rank alphabetical (the one that does not verify by its key, which sorts first)
    expect(order('least-free')).toEqual([id(1), id(2), 'operator:team-a', id(5), ...rest]);
    // the usable ones share rank 0: the own one first, then Gamma, Team, team-a
    expect(order('usable-again')).toEqual([id(2), id(5), id(1), 'operator:team-a', ...rest]);
    expect(order('most-free')).toEqual([id(5), 'operator:team-a', id(2), id(1), ...rest]);
    // by the hub's time of the next reset
    expect(order('reset')).toEqual([id(1), id(5), 'operator:team-a', id(2), ...rest]);
    // by the word of the state: "Login needed", "not measured yet", "not verifiable", "usable"
    expect(order('state')).toEqual([
      id(4),
      id(6),
      id(3),
      'operator:team-b',
      id(7),
      id(2),
      id(5),
      id(1),
      'operator:team-a',
    ]);
    // the other way round, as a second click on a head of the former table: the own one first and the ones without a
    // time last all the same
    expect(order('name-desc')).toEqual([
      id(2),
      'operator:team-b',
      'operator:team-a',
      id(1),
      id(3),
      id(5),
      id(6),
      id(4),
      id(7),
    ]);
    expect(order('reset-desc')).toEqual([id(2), 'operator:team-a', id(5), id(1), ...rest]);
    expect(order('state-desc')).toEqual([
      id(2),
      id(5),
      id(1),
      'operator:team-a',
      id(7),
      id(6),
      id(3),
      'operator:team-b',
      id(4),
    ]);
    expect(order('name')[0]).toBe(id(2));
    cleanup();
    mount(t, ALL, '/subscriptions/all', 'de');
    const german = await screen.findByRole('combobox', { name: 'Sortieren nach' });
    expect(
      within(german)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual([
      'alphabetisch',
      'am wenigsten frei',
      'wieder nutzbar',
      'am meisten frei',
      'nächster Reset',
      'Zustand',
      'alphabetisch, Z bis A',
      'spätester Reset',
      'Zustand, Z bis A',
    ]);
  });

  it('searches the subscriptions by name: the rows of the one list', async () => {
    const t = await fullWorld();
    const { router } = mount(t, ALL, '/subscriptions/all');
    await openedRows();
    const count = () => screen.getByTestId('subscriptions.all.count');
    expect(count()).toHaveTextContent(/^9 entries$/);
    const search = screen.getByRole('searchbox', { name: 'Search subscriptions' });
    fireEvent.change(search, { target: { value: 'gamma' } });
    // in the state of the page only, never in the address (review of pull request 2260)
    expect(`${router.state.location.pathname}${router.state.location.search}${router.state.location.hash}`).toBe(
      '/subscriptions/all',
    );
    expect(shownKeys()).toEqual([id(5)]);
    expect(count()).toHaveTextContent(/^1 of 9 entries$/);
    // whatever its category: one list
    fireEvent.change(search, { target: { value: 'DELTA' } });
    expect(shownKeys()).toEqual([id(6)]);
    fireEvent.change(search, { target: { value: 'nobody' } });
    expect(shownKeys()).toEqual([]);
    expect(screen.getByTestId('subscriptions.all.none')).toHaveTextContent('No entry matches this selection.');
    // "Reset" clears it
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(shownKeys()).toHaveLength(9);
    expect(router.state.location.hash).toBe('');
    cleanup();
    // a link with a search of older pages takes nothing from the address: the field stays empty
    mount(t, ALL, '/subscriptions/all#q=gamma', 'de');
    await openedRows();
    expect(screen.getByRole('searchbox', { name: 'Abos suchen' })).toHaveValue('');
  });

  it('filters by the category and by the waiting ones, in the address, each a chip', async () => {
    const t = await fullWorld();
    const { router } = mount(t, ALL, '/subscriptions/all');
    await openedRows();
    // one provider only: no filter of it
    expect(screen.queryByRole('combobox', { name: 'Provider' })).toBeNull();
    fireEvent.change(filter('Category'), { target: { value: 'view' } });
    expect(router.state.location.search).toBe('?category=view');
    expect(shownKeys()).toEqual([id(6), id(3)]);
    expect(screen.getByTestId('subscriptions.all.count')).toHaveTextContent(/^2 of 9 entries$/);
    expect(screen.getByTestId('calm.filter.chip')).toHaveTextContent('Category: View only');
    // no waiting one is only to look at
    fireEvent.change(filter('Action needed'), { target: { value: '1' } });
    expect(router.state.location.search).toBe('?category=view&waiting=1');
    expect(shownKeys()).toEqual([]);
    fireEvent.change(filter('Category'), { target: { value: '' } });
    expect(shownKeys()).toEqual([id(4)]);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(router.state.location.search).toBe('');
    expect(shownKeys()).toHaveLength(9);
    cleanup();
    // a reload keeps it
    mount(t, ALL, '/subscriptions/all?category=view');
    await openedRows();
    expect(shownKeys()).toEqual([id(6), id(3)]);
  });

  it('keeps a chosen category or provider applied, shown and resettable while the list holds no other', async () => {
    const t = await threeWorld();
    // every one of the three is of "DFX Workspace" and of one provider: without a choice neither filter stands
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    expect(screen.queryByRole('combobox', { name: 'Category' })).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Provider' })).toBeNull();
    for (const [name, search, label, count] of [
      ['Category', '?category=workspace', 'DFX Workspace', 3],
      ['Category', '?category=view', 'View only', 0],
      ['Provider', '?provider=claude', 'Claude', 3],
      ['Provider', '?provider=other', 'other', 0],
    ] as const) {
      cleanup();
      const { router } = mount(t, ALL, `/subscriptions/all${search}`);
      // a choice nothing matches shows its sentence in place of the rows
      await screen.findByTestId(count === 0 ? 'subscriptions.all.none' : 'subscriptions.all.rows');
      await opened();
      expect(filter(name)).toHaveValue(search.split('=')[1]);
      expect(shownKeys()).toHaveLength(count);
      expect(screen.getByTestId('calm.filter.chip')).toHaveTextContent(`${name}: ${label}`);
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      expect(router.state.location.search).toBe('');
      expect(shownKeys()).toHaveLength(3);
      expect(screen.queryByRole('combobox', { name })).toBeNull();
    }
  });

  it.each([
    ['?category=view', ['Category: View only']],
    ['?provider=openai', ['Provider: ChatGPT']],
    ['?waiting=1', ['Action needed: Waiting for your login or check']],
    ['?category=workspace&provider=claude', ['Category: DFX Workspace', 'Provider: Claude']],
  ])('keeps the chosen filters shown and resettable while there is no subscription: %s', async (search, chips) => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    // the hub names none that waits: only then the general sentence stands in the view of the waiting ones too
    summary(t, asked(NOW, [], variant(NOW, [])));
    const { router } = mount(t, ALL, `/subscriptions/all${search}`);
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.getAllByTestId('calm.filter.chip').map((chip) => chip.textContent)).toEqual(chips);
    // nothing to search and to order, and no filter beyond the chosen ones
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(screen.queryByTestId('subscriptions.all.sort')).toBeNull();
    expect(screen.getAllByTestId('calm.filter.select')).toHaveLength(chips.length);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(screen.queryByTestId('calm.filter')).toBeNull();
    expect(screen.getByTestId('subscriptions.empty')).toBeVisible();
  });

  it('names the use of a subscription shared with several organizations by their number', async () => {
    const t = await fullWorld();
    await serveRecord(t, 5, { ...SUBSCRIPTION, name: 'Gamma', use: { pool: true, orgs: [t.org, id(90)] } });
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    toggle(account(id(5)), true);
    expect(fact(id(5), 'use')).toBe('pool, 2 organizations');
  });

  it('"Fable": every figure, the order and the totals of the variant `fable`', async () => {
    const t = await fullWorld();
    const fableOrder = [id(2), id(1), 'operator:team-a', id(5), id(3), id(4), id(6), id(7), 'operator:team-b'];
    // kept as it was, no answer the hub sends (`unchecked`): the order of the variant `fable` puts 24 % before 5 %, so
    // the test sees the page follow the variant's order and not a figure; written before the check of `answer`
    summary(
      t,
      unchecked(NOW, GENERAL, {
        ...FABLE,
        orders: { least_free: ranked(fableOrder), usable_again: ranked(fableOrder) },
      }),
    );
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    fireEvent.change(screen.getByTestId('subscriptions.all.sort'), { target: { value: 'least-free' } });
    expect(shownKeys()[0]).toBe(id(1));
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 40% free');
    // the other variant was read behind the shown one (SUB-VARIANT): the switch shows it at once, and the switch, the
    // search and the order stay while it reads it again
    await waitFor(() => expect(shownReads(t, 'fable')).toHaveLength(1));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(screen.getByTestId('subscriptions.fable')).toBeChecked();
    expect(screen.getByTestId('subscriptions.all.sort')).toBeInTheDocument();
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 24% free');
    expect(shownKeys()[0]).toBe(id(2));
    toggle(within(account(id(2))).getByTestId('subscriptions.account.details'), true);
    expect(
      within(account(id(2)))
        .getAllByTestId('subscriptions.account.window')
        .map((line) => line.dataset.window),
    ).toEqual(['five_hour', 'seven_day', 'weekly:Fable']);
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 40% free');
    // the totals of the overview follow the same variant
    await openedTotals(t, 'en', '?fable=1');
    expect(within(category('workspace')).getByTestId('subscriptions.section.free')).toHaveTextContent('net 44.8% free');
  });

  it('keeps the switch, the search and the order while the variant switched to is still read (SUB-VARIANT)', async () => {
    const t = await fullWorld();
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    const body = answer(NOW, GENERAL, FABLE);
    // the shown variant at once, the other one only once released
    t.client.on(SUMMARY, async (_body: unknown, target: string) => {
      if (target.includes('variant=fable')) await held;
      return body;
    });
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(screen.getByTestId('subscriptions.fable')).toBeChecked();
    expect(screen.getByTestId('subscriptions.all.sort')).toBeInTheDocument();
    expect(screen.queryByTestId('subscriptions.all.rows')).toBeNull();
    await act(async () => release());
    await screen.findByTestId('subscriptions.all.rows');
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 24% free');
  });

  it('keeps the shown figures when the other variant cannot be read, and reads it again with the switch', async () => {
    const t = await fullWorld();
    const body = answer(NOW, GENERAL, FABLE);
    let fails = true;
    t.client.on(SUMMARY, (_body: unknown, target: string) => {
      if (target.includes('variant=fable') && fails) throw new HubError('unavailable', 503);
      return body;
    });
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    await waitFor(() => expect(shownReads(t, 'fable')).toHaveLength(1));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    // no error for the variant not shown: the page stands with its figures
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    expect(screen.getByTestId('subscriptions.all.rows')).toBeInTheDocument();
    fails = false;
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    await screen.findByTestId('subscriptions.all.rows');
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 24% free');
    expect(shownReads(t, 'fable').length).toBeGreaterThanOrEqual(2);
  });

  it('never shows a variant of an earlier read: an other answer that comes after the next read is left out', async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
    const t = await fullWorld();
    const body = answer(NOW, GENERAL, FABLE);
    // every read of the other variant waits until the test releases it, in the order of the reads
    const others: ReturnType<typeof deferred<unknown>>[] = [];
    t.client.on(SUMMARY, (_body: unknown, target: string) => {
      if (!target.includes('variant=fable')) return body;
      const held = deferred<unknown>();
      others.push(held);
      return held.promise;
    });
    const settle = () =>
      act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 100));
      });
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    await settle();
    expect(others).toHaveLength(1);
    // the next read (the refresh): its shown answer is there, its other read held as well
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await settle();
    expect(others).toHaveLength(2);
    // the other answer of the first read comes late: it is of an earlier read and is left out
    await act(async () => others[0]!.resolve(body));
    await settle();
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(screen.queryByTestId('subscriptions.all.rows')).toBeNull();
    // the switch's own read shows the variant
    await settle();
    for (const held of others.slice(1)) await act(async () => held.resolve(body));
    await screen.findByTestId('subscriptions.all.rows');
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 24% free');
  });

  it('never shows a variant of an earlier read: after a refresh whose other read failed, the switch reads it', async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
    const t = await fullWorld();
    const body = answer(NOW, GENERAL, FABLE);
    let other: 'answer' | 'fail' | 'hold' = 'answer';
    const held = deferred<unknown>();
    t.client.on(SUMMARY, (_body: unknown, target: string) => {
      if (!target.includes('variant=fable') || other === 'answer') return body;
      if (other === 'fail') throw new HubError('unavailable', 503);
      return held.promise;
    });
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(shownReads(t, 'fable')).toHaveLength(1);
    // the next read: the shown variant again, its other read fails
    other = 'fail';
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    // (`waitFor` polls with `setInterval`, which this test fakes: real time passes instead)
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(shownReads(t, 'fable')).toHaveLength(2);
    // the switch now has no variant of this read to show: it reads it, and shows none of the first read meanwhile
    other = 'hold';
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(screen.queryByTestId('subscriptions.all.rows')).toBeNull();
    expect(screen.getByTestId('subscriptions.fable')).toBeChecked();
    await act(async () => held.resolve(body));
    await screen.findByTestId('subscriptions.all.rows');
    expect(within(account(id(2))).getByTestId('subscriptions.account.free')).toHaveTextContent('net 24% free');
  });

  it('titles every opened record with its address, and one that names none says so', async () => {
    const t = await fullWorld();
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    const title = (key: string) => within(account(key)).getByTestId('subscriptions.account.title');
    const detail = (key: string) => within(account(key)).queryByTestId('subscriptions.account.detail');
    // the own subscription: its address, its use beside it
    expect(title(id(2))).toHaveTextContent(/^claude@example\.com$/);
    expect(detail(id(2))).toHaveTextContent('own sessions');
    // a record that names none (one needing a login, a setup token): that fact with its ID, never another's address
    expect(title(id(4))).toHaveTextContent(`No address stored (subscription ${id(4)})`);
    expect(title(id(3))).toHaveTextContent(`No address stored (subscription ${id(3)})`);
    expect(within(account(id(4))).getByTestId('subscriptions.account.toggle')).not.toHaveTextContent('@');
    expect(document.body).not.toHaveTextContent(/Name not known yet/);
    // one that does not verify says nothing of its address
    expect(title(id(7))).toHaveTextContent('Address cannot be read');
  });

  it('names every use of a subscription, the own sessions beside the pool and the organizations', async () => {
    const t = await world();
    const orgs = [t.org, id(90)];
    t.client.on(LIST, () => ({ subscriptions: [item(1, { primary: true, own_use: true }), item(2), item(3)] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'All', use: { pool: true, orgs } });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'None' });
    t.client.on(`GET /v1/subscriptions/${id(3)}`, () => {
      throw new HubError('forbidden', 403);
    });
    const subs = [sub(id(1)), sub(id(2)), sub(id(3))];
    summary(t, asked(NOW, [], variant(NOW, subs)));
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    for (const found of screen.getAllByTestId('subscriptions.account.details')) toggle(found, true);
    const use = (key: string) => within(account(key)).getByTestId('subscriptions.account.fact.use');
    expect(use(id(1))).toHaveTextContent(/^own sessions, pool, 2 organizations$/);
    expect(use(id(2))).toHaveTextContent(/^measure only$/);
    // one that could not be loaded says nothing of its use
    expect(use(id(3))).toHaveTextContent(/^—$/);
  });

  it('shows in its opened rows everything the removed table showed, and "Log in now"', async () => {
    const t = await fullWorld();
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    for (const found of screen.getAllByTestId('subscriptions.account.details')) toggle(found, true);
    const facts = (key: string) =>
      within(account(key))
        .queryAllByTestId(/^subscriptions\.account\.fact\./)
        .map((found) => [found.dataset.testid!.slice('subscriptions.account.fact.'.length), found.textContent]);
    const own = within(account(id(2)));
    expect(own.getByTestId('subscriptions.account.toggle')).toHaveTextContent(
      'claude@example.com own sessions · Claude',
    );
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
    // every record is changed on "Manage subscriptions" (ADR-642), the one of the own sessions too
    expect(own.getByTestId('subscriptions.account.manage')).toHaveAttribute('href', '/subscriptions/manage');
    expect(own.getByTestId('subscriptions.account.manage')).toHaveTextContent(
      'Name, note, use, log out and remove: under “Manage subscriptions”',
    );
    expect(facts(id(1))).toEqual([
      ['status', 'logged in'],
      ['note', 'night shifts'],
      ['use', 'pool, 1 organization'],
      ['listed', 'listed'],
      ['plan', '—'],
      ['changed', '5 min ago'],
    ]);
    expect(within(account(id(1))).getByTestId('subscriptions.account.manage')).toHaveAttribute(
      'href',
      '/subscriptions/manage',
    );
    // the refusals and limits of every own record have their own page (SUB-LIMITS)
    expect(within(account(id(1))).getByTestId('subscriptions.account.limits')).toHaveAttribute(
      'href',
      `/subscriptions/limits/${id(1)}`,
    );
    expect(own.getByTestId('subscriptions.account.limits')).toHaveTextContent('Refusals and limits');
    // the old reading is marked on its line, and in its details with its age
    expect(within(account(id(1))).getByTestId('subscriptions.account.age')).toHaveAttribute('data-old', 'yes');
    expect(within(account(id(1))).getByTestId('subscriptions.account.age')).toHaveTextContent('measured 2 h ago');
    expect(within(account(id(1))).getByTestId('subscriptions.account.manage')).toHaveTextContent(
      'Name, note, use, log out and remove: under “Manage subscriptions”',
    );
    // Beta's line says its status (what is to be done): not again in its facts
    expect(within(account(id(4))).getByTestId('subscriptions.need')).toHaveTextContent(
      'Login needed – log in now · for 5 minthe provider does not show the quota · this subscription is logged in your own way',
    );
    expect(within(account(id(4))).getByTestId('subscriptions.account.none')).toHaveTextContent('no data');
    expect(facts(id(4))).toEqual([
      ['note', '—'],
      ['use', 'pool'],
      ['listed', 'listed'],
      ['plan', '—'],
      ['changed', '5 min ago'],
    ]);
    expect(facts(id(5))[2]).toEqual(['use', '1 organization']);
    expect(within(account(id(7))).getByTestId('subscriptions.account.none')).toHaveTextContent(
      'not verifiable (author_not_writer)',
    );
    expect(facts(id(7))).toEqual([
      ['note', '—'],
      ['use', '—'],
      ['listed', 'listed'],
      ['plan', '—'],
      ['changed', '—'],
    ]);
    // a token file: listed as such, its plan from its entry, no record to change
    expect(facts('operator:team-a')).toEqual([
      ['status', 'measured'],
      ['note', '—'],
      ['use', 'pool'],
      ['listed', 'token file'],
      ['plan', 'usable'],
      ['changed', '—'],
    ]);
    expect(within(account('operator:team-a')).queryByTestId('subscriptions.account.manage')).toBeNull();
    expect(facts('operator:team-b')[4]).toEqual(['plan', 'later']);
    expect(within(account('operator:team-b')).getByTestId('subscriptions.account.none')).toHaveTextContent(
      'not measured yet',
    );
    expect(fact(id(6), 'use')).toBe('measure only');
    expect(screen.getAllByTestId('subscriptions.account.login')).toHaveLength(1);
    expect(screen.getAllByTestId('subscriptions.need.action')).toHaveLength(1);
    const spare = within(account(id(3)));
    expect(spare.getByTestId('subscriptions.account.none')).toHaveTextContent(/^not logged in$/);
    fireEvent.click(spare.getByTestId('subscriptions.account.login'));
    const flow = await screen.findByTestId('subscriptions.login');
    expect(flow).toHaveAttribute('data-key', id(3));
    expect(within(flow).getByTestId('sublogin.flow')).toBeVisible();
    expect(spare.getByTestId('subscriptions.account.toggle')).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(within(flow).getByTestId('sublogin.close'));
    expect(screen.queryByTestId('subscriptions.login')).toBeNull();
    fireEvent.click(within(account(id(4))).getByTestId('subscriptions.need.action'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(4));
  });

  it('leaves out a record the hub has not counted yet and a subscription the browser has not listed', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1), item(2)] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Ada', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Bo', use: POOL });
    const parts = [part(id(1), 50), part(id(3), 10)];
    // kept as it was, no answer the hub sends (`unchecked`): figures without a reading; the test reads which rows the
    // page shows, written before the check of `answer`
    summary(
      t,
      unchecked(
        NOW,
        variant(NOW, [sub(id(1), { figure: figure(50, true) }), sub(id(3), { figure: figure(10, true) })], {
          sections: [section('workspace', parts, { headline: headline(30, 2, FRESH), counted: 2, usable: 2 })],
        }),
      ),
    );
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    expect(shownKeys()).toEqual([id(1)]);
  });

  it("lists the subscriptions of other owners after the own ones with the hub's figures and links the own use to Who used how much (ADR-703, E-61)", async () => {
    const t = await world();
    const mineOf = (tokens: number, estimated: number | null) => ({
      since: iso(FRESH),
      until: iso(NOW),
      measured: null,
      requests: tokens > 0 ? 3 : 0,
      tokens,
      sessions: tokens > 0 ? 2 : 0,
      token_share: tokens > 0 ? 0.25 : 0,
      estimated_percent: estimated,
    });
    const task = id(80);
    // the owner sealed the address of the organization share for the members (ADR-1892 section 6c); nobody can seal
    // the pool's for an organization without a platform operator as a member (Limit 2): the hub returns each with its
    // row
    const team71 = await sealedAddress(t.store, t.org, id(71), 'team-71@example.com');
    const shared = (n: number, tasks: unknown[]) => ({
      id: id(n),
      via: n === 70 ? POOL : { pool: false, orgs: [t.org] },
      // ADR-754: an organization share names its owner by ID, the operator's pool nobody
      owner_id: n === 70 ? null : t.ada.id,
      address: n === 70 ? missingAddress('outside') : team71,
      reading: {
        fetched_at: iso(FRESH),
        unreadable: false,
        windows: [{ window: 'five_hour', used_percent: 50, resets_at: iso(NOW + H) }],
      },
      state: { usable: true, binding: 'five_hour', release: null },
      fable_state: { usable: true, binding: 'five_hour', release: null },
      mine: { five_hour: mineOf(4000, 12.5), week: mineOf(0, null) },
      tasks,
    });
    const both = {
      subscriptions: [item(1)],
      shared: [
        {
          ...shared(70, [{ task_id: task, org_id: t.org, sessions: [id(81), id(82)], last_used_at: iso(FRESH) }]),
          tasks_truncated: true,
        },
        shared(71, []),
      ],
    };
    t.client.on(LIST, () => both);
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', use: POOL });
    // the hub lists and counts the shared ones with the own one: (100 + 50 + 50) / 3
    const counted = (key: string, free: number, source: string) =>
      sub(key, {
        source,
        measured_at: iso(FRESH),
        state: 'usable',
        figure: figure(free, true, NOW + H),
        factors: [factor('five_hour', 100 - free, NOW + H, free)],
      });
    const figures = (keys: readonly [string, number, string][]) =>
      answer(
        NOW,
        variant(
          NOW,
          keys.map(([key, free, source]) => counted(key, free, source)),
          {
            sections: [
              section(
                'workspace',
                keys.map(([key, free]) => part(key, free)),
                {
                  headline: headline(keys.reduce((sum, [, free]) => sum + free, 0) / keys.length, keys.length, FRESH),
                  counted: keys.length,
                  usable: keys.length,
                },
              ),
            ],
          },
        ),
      );
    const others: [string, number, string][] = [
      [id(70), 50, 'shared'],
      [id(71), 50, 'shared'],
    ];
    const found = figures([[id(1), 100, 'record'], ...others]);
    // the own record's item with the reading the hub's row of it comes from
    both.subscriptions = [item(1, { reading: listedReading(found, id(1)) })];
    summary(t, found);
    // the organization's member list names the owner (ADR-754) - no longer the title of a row
    names(t as never, { [t.ada.id]: 'Ada' });
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    // the own one first, then the ones of other owners, each with where it comes from: the operator's pool, the
    // organization
    expect(shownKeys()).toEqual([id(1), id(71), id(70)]);
    const origin = (key: string) => within(account(key)).queryByTestId('subscriptions.account.shared');
    expect(origin(id(1))).toBeNull();
    expect(origin(id(70))).toHaveAttribute('data-org', 'pool');
    expect(origin(id(70))).toHaveTextContent(/^The operator's pool$/);
    expect(origin(id(71))).toHaveAttribute('data-org', t.org);
    expect(origin(id(71))).toHaveTextContent(/^Shared with the organization \S+/);
    // what a shared one is, once above the list
    expect(screen.getByTestId('subscriptions.all.tools')).toHaveTextContent('Shared subscriptions');
    expect(within(account(id(1))).getByTestId('subscriptions.account.toggle')).toHaveTextContent('Team');
    // an organization share: its address, never its owner's name; its ID is not on the page but behind "Copy ID" of
    // the row's menu (ADR-796, C9)
    const owned = within(account(id(71)));
    await waitFor(() =>
      expect(owned.getByTestId('subscriptions.account.toggle')).toHaveTextContent(/^▶team-71@example\.com · Claude$/),
    );
    expect(screen.getByTestId('subscriptions.all.rows')).not.toHaveTextContent('Subscription of');
    const copy = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: copy }, configurable: true });
    openRowMenu(account(id(71)));
    expect(owned.queryByTestId('subscriptions.row.login')).toBeNull();
    fireEvent.click(owned.getByTestId('subscriptions.row.copy-id'));
    await waitFor(() => expect(copy).toHaveBeenCalledWith(id(71)));
    expect(owned.getByTestId('subscriptions.account.bar')).toHaveAccessibleName('team-71@example.com');
    // its (i) names it by its address
    fireEvent.click(owned.getByTestId('subscriptions.account.why'));
    const sheet = screen.getByTestId('subscriptions.account.why.sheet');
    expect(sheet).toHaveTextContent('team-71@example.com');
    expect(sheet).not.toHaveTextContent(id(71));
    fireEvent.click(screen.getByTestId('subscriptions.account.why.close'));
    const pooled = within(account(id(70)));
    // the operator's pool without a stored address: exactly why, with its ID and the step that works - never a name;
    // the operator is a member of none of the reader's organizations here, so only an admin's invitation lets it store
    // the address (Limit 2 of ADR-1892 section 6c; Review 1 of pull request 2260, D3)
    // Only the operator who owns the subscription can store it (Review 2 of #2312, finding 4), so the step names it
    const missing =
      `Address not stored (pool subscription ${id(70)}) – only the platform operator who owns this subscription ` +
      `can store it, and that operator is no member of this organization; an admin of this organization asks ` +
      `the platform's support, naming the subscription's ID, to add that operator as a member, whose next visit ` +
      `to “All subscriptions” stores it.`;
    expect(pooled.getByTestId('subscriptions.account.title')).toHaveTextContent(missing);
    expect(pooled.getByTestId('subscriptions.account.bar')).toHaveAccessibleName(missing);
    expect(pooled.getByTestId('subscriptions.account.free')).toHaveTextContent('net 50% free');
    toggle(account(id(70)), true);
    expect(fact(id(70), 'use')).toBe('pool');
    expect(fact(id(70), 'listed')).toBe('shared with you');
    expect(pooled.queryByTestId('subscriptions.account.manage')).toBeNull();
    // the user's own use of it and tasks on it are on "Who used how much", their one place (rule E-61): a link, never
    // the hub's `mine` and `tasks` a second time
    const mine = pooled.getByTestId('subscriptions.account.mine');
    expect(mine).toHaveTextContent('Your use of it and your tasks on it: Who used how much');
    expect(mine).toHaveAttribute('href', '/subscriptions/usage');
    expect(pooled.queryByText(/4000 tokens/)).toBeNull();
    expect(pooled.queryByRole('link', { name: /Loading the task/ })).toBeNull();
    expect(screen.queryByRole('link', { name: new RegExp(task) })).toBeNull();
    toggle(account(id(71)), true);
    expect(fact(id(71), 'use')).toBe('1 organization');
    // naming the owner opens nothing to change: no way to manage it, no login (ADR-754)
    expect(within(account(id(71))).queryByTestId('subscriptions.account.manage')).toBeNull();
    expect(within(account(id(71))).queryByTestId('subscriptions.account.login')).toBeNull();
    expect(within(account(id(71))).getByTestId('subscriptions.account.mine')).toHaveAttribute(
      'href',
      '/subscriptions/usage',
    );
    // an own subscription, opened, has no such link: "Who used how much" is reached from the page's own link
    toggle(account(id(1)), true);
    expect(within(account(id(1))).getByTestId('subscriptions.account.manage')).toBeInTheDocument();
    expect(within(account(id(1))).queryByTestId('subscriptions.account.mine')).toBeNull();
    // the hub's total counts the own and the shared ones
    await openedTotals(t);
    const workspace = category('workspace');
    expect(within(workspace).getByTestId('subscriptions.section.total')).toHaveTextContent('3 subscriptions');
    expect(within(workspace).getByTestId('subscriptions.section.usable')).toHaveTextContent('usable now: 3 of 3');
    expect(within(workspace).getByTestId('subscriptions.section.free')).toHaveTextContent('net 66.7% free');
    cleanup();
    // only shared ones: no own list above them (an older hub names no owner: the organization's share is then read as
    // one of the pool, and its `shared_truncated` is not read - no note of a cut, ADR-788 section 2 l)
    const older = both.shared.map((item) => ({ ...item, owner_id: undefined, address: undefined }));
    t.client.on(LIST, () => ({ subscriptions: [], shared: older, shared_truncated: true }));
    summary(t, figures(others));
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    expect(shownKeys()).toEqual([id(71), id(70)]);
    expect(screen.queryByText(/most recently changed/)).toBeNull();
    // the older hub returns no address with its rows: that fact, with the ID and the step that repairs it
    expect(within(account(id(71))).getByTestId('subscriptions.account.title')).toHaveTextContent(
      `Address not loaded (subscription ${id(71)}) – reload the page.`,
    );
  });

  it('lists every shared subscription, more than 100, in the one windowed list (ADR-788 section 2 l)', async () => {
    const t = await world();
    // record IDs of the form the sealed address binds (`id` has room for two digits only)
    const keys = Array.from(
      { length: 150 },
      (_, index) => `0190f000-0000-7000-8000-${String(5200 + index).padStart(12, '0')}`,
    );
    // every one's address, sealed by its owner for the members, which the hub returns with its row
    const sealed = await addresses(
      t.store,
      t.org,
      Object.fromEntries(keys.map((key, index) => [key, `shared-${index}@example.com`])),
    );
    const row = (key: string) => ({
      id: key,
      via: { pool: false, orgs: [t.org] },
      owner_id: t.ada.id,
      address: sealed[key],
      reading: { fetched_at: iso(FRESH), unreadable: false, windows: [] },
      state: { usable: true, binding: null, release: null },
      fable_state: { usable: true, binding: null, release: null },
      tasks: [],
    });
    t.client.on(LIST, () => ({ subscriptions: [], shared: keys.map(row) }));
    const counted = keys.map((key) =>
      sub(key, {
        source: 'shared',
        measured_at: iso(FRESH),
        state: 'usable',
        figure: figure(50, true, NOW + H),
        factors: [factor('five_hour', 50, NOW + H, 50)],
      }),
    );
    const parts = keys.map((key) => part(key, 50));
    summary(
      t,
      answer(
        NOW,
        variant(NOW, counted, {
          sections: [
            section('workspace', parts, {
              headline: headline(50, keys.length, FRESH),
              counted: keys.length,
              usable: 150,
            }),
          ],
        }),
      ),
    );
    const { router } = mount(t, ALL, '/subscriptions');
    const all = await screen.findByTestId('subscriptions.all.link');
    expect(all).toHaveTextContent('Show all 150 subscriptions');
    expect(within(category('workspace')).getByTestId('subscriptions.section.total')).toHaveTextContent(
      '150 subscriptions',
    );
    fireEvent.click(all);
    expect(router.state.location.pathname).toBe('/subscriptions/all');
    await openedRows();
    // every one is listed: no cut, no note of one
    expect(screen.getByTestId('subscriptions.all.count')).toHaveTextContent(/^150 entries$/);
    const list = screen.getByTestId('subscriptions.all.rows');
    // windowed (ADR-086 section 1): not every row is rendered at first
    expect(list).toHaveAttribute('data-total', '150');
    expect(list.closest('[data-list]')).toHaveAttribute('data-list', 'subscriptions.all');
    expect(shownKeys().length).toBeLessThan(150);
    expect(shownKeys()).toEqual(keys.slice(0, shownKeys().length));
    // further rows come by themselves near the end of the list, without a control (06-web.md §12.4)
    const before = shownKeys().length;
    expect(screen.getByTestId('subscriptions.all.rows.older')).not.toBeInstanceOf(HTMLButtonElement);
    readOn('subscriptions.all.rows');
    expect(shownKeys().length).toBeGreaterThan(before);
    // the name stands there once the browser opened the row's sealed address
    await waitFor(() => expect(account(keys[0]!)).toHaveTextContent('shared-0@example.com'));
    // no ID on the page, "Copy ID" in the menu of the row
    expect(list).not.toHaveTextContent(keys[0]!);
    openRowMenu(account(keys[0]!));
    expect(within(account(keys[0]!)).getByTestId('subscriptions.row.copy-id')).toBeEnabled();
    // the search reaches the ones the window does not render yet
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'shared-149@' } });
    expect(shownKeys()).toEqual([keys[149]]);
  });

  it('shows the page in German', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    summary(t, answer(NOW, variant(NOW, [])));
    mount(t, ALL, '/subscriptions/all', 'de');
    expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
    expect(screen.getByTestId('subscriptions.all')).not.toHaveTextContent('subscriptions.');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Alle Abos');
    expect(screen.getByTestId('subscriptions.all.back')).toHaveTextContent('Meine Abos');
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
   *  mailbox, its login ends soon; Own: the one of the own sessions, its owner logs it in; Auto: the platform is at
   *  work; a token file the operator logs in again. */
  async function needWorld(): Promise<CredWorld> {
    const t = await world();
    const since = iso(NOW - 13 * H);
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, {
          reading: measured({ unreadable: true }),
          need: { cause: 'token_expired', blocker: 'human_check', since },
        }),
        item(2, {
          reading: measured(),
          need: { cause: 'token_expiring', blocker: 'mailbox_missing', since: iso(NOW - 20 * 60_000) },
        }),
        item(3, {
          primary: true,
          need: { cause: 'token_refused', blocker: 'manual', since: iso(NOW - 2 * DAY) },
        }),
        item(4, {
          reading: measured({ unreadable: true }),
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
    const subs = [
      sub(id(1), { measured_at: iso(FRESH), unreadable: true }),
      sub(id(2), { measured_at: iso(FRESH), state: 'usable', figure: figure(90, true, NOW + H) }),
      sub(id(3)),
      sub(id(4), { measured_at: iso(FRESH), unreadable: true }),
    ];
    const parts = [
      part(id(1), null, 'unreadable'),
      part(id(2), 90),
      part(id(3), null, 'unmeasured'),
      part(id(4), null, 'unreadable'),
    ];
    const counts = { headline: headline(90, 1, FRESH), counted: 4, usable: 1, unreadable: 2 };
    // the hub names Night, Spare and Own (their needs name a blocker), not Auto, which the platform renews
    summary(
      t,
      asked(
        NOW,
        [id(1), id(2), id(3)],
        variant(NOW, subs, {
          sections: [section('workspace', parts, counts)],
        }),
      ),
    );
    await assertServedPair(t.client);
    return t;
  }

  it('opens the login at once from a link: automatic with the own mailbox, so the check is shown here', async () => {
    const t = await needWorld();
    const { router } = mount(
      t,
      [...ALL, { path: '/subscriptions/access', element: <p data-testid="settings">settings</p> }],
      // the address of a notification of before the list had a page of its own
      `/subscriptions?login=${id(1)}&list=1`,
    );
    const flow = await screen.findByTestId('subscriptions.login');
    expect(flow).toHaveAttribute('data-key', id(1));
    expect(flow).toHaveAttribute('data-mode', 'automatic');
    expect(within(flow).getByTestId('sublogin.flow')).toBeVisible();
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(router.state.location.pathname).toBe('/subscriptions/all');
    // the rows offer the one action a subscription asks for in their menu as well; every one is a row
    expect(new Set(shownKeys())).toEqual(new Set([id(1), id(2), id(3), id(4)]));
    const row = (key: string) => within(account(key));
    openRowMenu(account(id(1)));
    expect(row(id(1)).getByTestId('subscriptions.row.login')).toHaveTextContent('Check now');
    expect(row(id(1)).getByTestId('subscriptions.need.status')).toHaveTextContent('Check needed');
    // the platform logs this one in again by itself: no action
    expect(row(id(4)).queryByTestId('subscriptions.row.actions.more')).toBeNull();
    expect(row(id(4)).queryByTestId('subscriptions.need.action')).toBeNull();
    expect(row(id(4)).getByTestId('subscriptions.need.status')).toHaveTextContent('Login being renewed');
    openRowMenu(account(id(2)));
    fireEvent.click(row(id(2)).getByTestId('subscriptions.row.login'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-mode', 'manual');
    openRowMenu(account(id(3)));
    fireEvent.click(row(id(3)).getByTestId('subscriptions.row.login'));
    // the one of the own sessions on the same page, by its ID
    await waitFor(() => expect(screen.getByTestId('subscriptions.login')).toHaveAttribute('data-key', id(3)));
    expect(router.state.location.pathname).toBe('/subscriptions/all');
  });

  it('keeps a running login and the switch while the variant switched to is read (SUB-VARIANT)', async () => {
    const t = await needWorld();
    const original = t.client.routes.get(SUMMARY)!;
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    // the variant not shown first (general) is held: switching to it waits for its own read
    t.client.on(SUMMARY, async (body: unknown, target: string) => {
      if (target.includes('variant=general')) await held;
      return original(body, target);
    });
    mount(t, ALL, `/subscriptions/all?login=${id(1)}&fable=1`);
    const flow = await screen.findByTestId('sublogin.flow');
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(screen.getByTestId('subscriptions.fable')).not.toBeChecked();
    expect(screen.getByTestId('subscriptions.all.sort')).toBeInTheDocument();
    expect(screen.queryByTestId('subscriptions.all.rows')).toBeNull();
    // the same login, never a second one
    expect(screen.getByTestId('sublogin.flow')).toBe(flow);
    await act(async () => release());
    await screen.findByTestId('subscriptions.all.rows');
    expect(screen.getByTestId('sublogin.flow')).toBe(flow);
  });

  it('opens the login from a link, and from the line of a subscription', async () => {
    const t = await needWorld();
    const { router } = mount(
      t,
      [...ALL, { path: '/subscriptions/access', element: <p data-testid="settings">settings</p> }],
      `/subscriptions/all?login=${id(1)}&fable=1`,
    );
    const flow = await screen.findByTestId('subscriptions.login');
    expect(flow).toHaveAttribute('data-key', id(1));
    // the link is taken once; what else the address says stays
    await waitFor(() => expect(router.state.location.search).toBe('?fable=1'));
    expect(screen.getByTestId('subscriptions.fable')).toBeChecked();
    fireEvent.click(within(account(id(2))).getByTestId('subscriptions.need.action'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-mode', 'manual');
    fireEvent.click(within(account(id(3))).getByTestId('subscriptions.need.action'));
    await waitFor(() => expect(screen.getByTestId('subscriptions.login')).toHaveAttribute('data-key', id(3)));
    expect(router.state.location.pathname).toBe('/subscriptions/all');
  });

  it('a click after a check for humans ran out starts a new login with a new check', async () => {
    const t = await needWorld();
    features(t, PARALLEL);
    const d = device(t);
    mount(t, ALL, '/subscriptions/all');
    const action = async () => within(account(id(1))).getByTestId('subscriptions.need.action');
    await openedRows();
    fireEvent.click(await action());
    await waitFor(() => expect(d.sent).toHaveLength(1));
    const first = { mode: 'automatic', subscription_id: id(1), extended: true };
    expect(await d.opened(0)).toEqual(first);
    await d.verify(0, 1, IMAGE);
    expect(await screen.findByTestId('claude.verify.picture')).toBeVisible();
    await d.respond(0, { step: 'failed', code: 'timeout' }, true);
    expect(await screen.findByTestId('claude.failed')).toHaveAttribute('data-code', 'timeout');
    fireEvent.click(await action());
    await waitFor(() => expect(d.sent).toHaveLength(2));
    expect(await d.opened(1)).toEqual(first);
    expect(screen.queryByTestId('claude.failed')).toBeNull();
    await d.verify(1, 1, IMAGE);
    expect(await screen.findByTestId('claude.verify.picture')).toBeVisible();
    expect(screen.getAllByTestId('sublogin.flow')).toHaveLength(1);
  });

  it('a link to the one of the own sessions (its notification) opens its login on the list', async () => {
    const t = await needWorld();
    const { router } = mount(
      t,
      [...ALL, { path: '/subscriptions/access', element: <p data-testid="settings">settings</p> }],
      notificationTarget({
        kind: 'subscription.attention',
        org_id: null,
        target: { kind: 'subscriptions', subscription: id(3) },
      } as never),
    );
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(3));
    expect(router.state.location.pathname).toBe('/subscriptions/all');
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(screen.queryByTestId('settings')).toBeNull();
  });

  it('a link to a subscription that is not there opens nothing', async () => {
    const t = await needWorld();
    const { router } = mount(t, ALL, `/subscriptions/all?login=${id(9)}`);
    await screen.findByTestId('subscriptions.all.rows');
    await opened();
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(screen.queryByTestId('subscriptions.login')).toBeNull();
    expect(router.state.location.pathname).toBe('/subscriptions/all');
  });

  it('keeps the switch of an operator with token files only while the variant switched to is read', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    const file = sub('operator:team-a', {
      source: 'operator',
      measured_at: iso(FRESH),
      state: 'usable',
      figure: figure(60, true, NOW + 3 * H),
      factors: [factor('fullest', 40, NOW + 3 * H, 60)],
      entry: FILE_A,
    });
    const body = answer(NOW, variant(NOW, [file]));
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    // the other variant (the one switched to) waits until the test releases it
    t.client.on(SUMMARY, async (_body: unknown, target: string) => {
      if (target.includes('variant=fable')) await held;
      return body;
    });
    await operator(t);
    mount(t, ALL, '/subscriptions/all');
    // no own record: the page lists the token file of the figures only
    fireEvent.click(await screen.findByTestId('subscriptions.fable'));
    expect(screen.getByTestId('subscriptions.fable')).toBeChecked();
    expect(screen.getByTestId('subscriptions.all.sort')).toBeInTheDocument();
    await act(async () => release());
    expect(screen.getByTestId('subscriptions.fable')).toBeChecked();
  });

  it('shows an unreadable token file among the open ones that need an action, without a button', async () => {
    // the operator without an own record: the page lists the token files of the figures only
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    // as the hub sends them (`file_row`, `subscription`, `totals`), by label: one no device has read yet (no reading,
    // no figure, its part "unmeasured"), and a file read 30 hours ago that was not readable (its reading unreadable, no
    // figure, its part "unreadable"); both in the state `usable`, which the hub counts as usable
    const files = [
      sub('operator:new-file', {
        source: 'operator',
        state: 'usable',
        entry: entry('new-file', { readable: false }),
      }),
      sub('operator:night-file', {
        source: 'operator',
        measured_at: iso(NOW - 30 * H),
        unreadable: true,
        state: 'usable',
        entry: entry('night-file', { readable: false, fetched_at: iso(NOW - 30 * H) }),
      }),
    ];
    const parts = [part('operator:new-file', null, 'unmeasured'), part('operator:night-file', null, 'unreadable')];
    const counts = { counted: 2, unreadable: 1, usable: 2 };
    // the hub names both as asking (`owner_keys`: token files that cannot be read), in the order of its rows
    const keys = ['operator:new-file', 'operator:night-file'];
    summary(t, asked(NOW, keys, variant(NOW, files, { sections: [section('workspace', parts, counts)] })));
    await assertServedPair(t.client);
    await operator(t);
    mount(t, ALL, '/subscriptions/all?waiting=1');
    await screen.findByTestId('subscriptions.all.rows');
    // each says in its row that it needs its owner; the operator replaces a token file on the device (`rowAction`), so
    // their rows have no action
    expect(new Set(shownKeys())).toEqual(new Set(keys));
    for (const key of keys) {
      const file = within(account(key));
      expect(account(key)).toHaveAttribute('data-status', 'login_needed');
      expect(file.queryByTestId('subscriptions.need.action')).toBeNull();
      expect(file.queryByTestId('subscriptions.row.actions.more')).toBeNull();
    }
    // the one read: the cause of its need (the browser's, from the hub's `readable`)
    expect(within(account('operator:night-file')).getByTestId('subscriptions.need.why')).toHaveTextContent(
      /^the provider does not show the quota · /,
    );
    // the one never read has no need, so its status stands in place of its figure
    expect(within(account('operator:new-file')).queryByTestId('subscriptions.need')).toBeNull();
    expect(within(account('operator:new-file')).getByTestId('subscriptions.account.none')).toHaveTextContent(
      /^Login needed$/,
    );
    cleanup();
    mount(t, ALL, '/subscriptions');
    expect(await screen.findByTestId('subscriptions.waiting.link')).toHaveAttribute('data-total', '2');
  });

  it('lists the subscriptions that ask their owner for "Needs your decision", token files of the summary too', async () => {
    const t = await needWorld();
    // on purpose an answer of an older hub without `owner_requests`: "Needs your decision" of the home page reads only
    // the token files of the summary (`withFiles`), the records' statuses come from the list
    summary(
      t,
      answer(
        NOW,
        variant(NOW, [
          sub('operator:night-file', {
            source: 'operator',
            measured_at: iso(NOW - 30 * H),
            unreadable: true,
            entry: entry('night-file', { readable: false, fetched_at: iso(NOW - 30 * H) }),
          }),
        ]),
      ),
    );
    function Requests() {
      const { rows } = useSubscriptions();
      const read = useSummary(rows, null);
      return (
        <SubscriptionRequests
          rows={rows === null ? null : withFiles(rows, read.summary)}
          asking={read.summary?.asking ?? null}
          now={NOW}
        />
      );
    }
    mount(t, [{ path: '/', element: <Requests /> }], '/');
    await waitFor(() => expect(screen.getAllByTestId('attention.subscription')).toHaveLength(4));
    // the names follow once the records are opened
    await waitFor(() => expect(screen.getAllByTestId('attention.subscription')[2]).toHaveTextContent('Night'));
    const found = screen.getAllByTestId('attention.subscription');
    // the longest waiting first; the platform at work asks nobody
    expect(found.map((entry_) => entry_.dataset.key)).toEqual([id(3), 'operator:night-file', id(1), id(2)]);
    expect(found[2]).toHaveTextContent(
      'Subscription “claude@example.com (Night)”ClaudeCheck needed – pass the check now · for 13 h',
    );
    // every entry names its provider (SUB-PROVIDER), the own login of the second program too
    const providers = () =>
      screen.getAllByTestId('attention.subscription.provider').map((el) => [el.dataset.provider, el.textContent]);
    expect(providers()).toEqual(found.map(() => ['claude', 'Claude']));
    cleanup();
    const second: SubscriptionRow = {
      key: id(9),
      provider: 'openai',
      source: 'record',
      ownSessions: true,
      plainLogin: false,
      name: null,
      note: null,
      email: null,
      status: 'login_needed',
      code: null,
      use: { pool: false, orgs: [] },
      state: null,
      reading: null,
      changedAt: null,
      need: { cause: 'token_expired', blocker: 'manual', since: NOW - H },
      mailbox: false,
    };
    mount(t, [{ path: '/', element: <SubscriptionRequests rows={[second]} asking={null} now={NOW} /> }], '/');
    await waitFor(() => expect(providers()).toEqual([['openai', 'ChatGPT']]));
    cleanup();
    render(<SubscriptionRequests rows={null} asking={null} now={NOW} />);
    expect(screen.queryByTestId('attention.subscriptions')).toBeNull();
  });

  /** Four records whose needs name a blocker, none read yet, where the browser and the hub see them differently, as
   *  the hub can send them:
   *  - One opens, its login ended (a need its device stored, blocker `manual`): the hub names it, its status asks.
   *  - Two and Four are sealed by the user for the epoch 2 of the `CK`, which the hub holds but this browser has no key
   *    of yet (no wrap of it): the hub verifies them and names them (`verdict.py` does not ask whether a client holds
   *    the key of the epoch, step 4; `owner_keys`), the browser cannot open them (`epoch_stale` with its keys loaded),
   *    so their status is `unverifiable` and asks nobody.
   *  - Three opens with a check needed (a need its device stored, blocker `human_check`), which the hub does not name:
   *    the summary was read just before the device stored that need, the list just after - two reads of two instants,
   *    each as the hub gives it (`need_of`: no stored need, no block and no unreadable reading is no need, so
   *    `owner_keys` leaves the verified record out; a moment later `rows_for` lists the stored need).
   *  The hub names three, the browser's statuses ask for two. `named`: false for an older hub without
   *  `owner_requests`. */
  async function apartWorld(named: boolean): Promise<CredWorld> {
    const t = await world();
    const need = (cause: string, blocker: string, hours: number) => ({ cause, blocker, since: iso(NOW - hours * H) });
    const list = {
      subscriptions: [
        item(1, { need: need('token_expired', 'manual', 1) }),
        item(2, { need: need('token_expired', 'manual', 2) }),
        item(3, { need: need('token_expired', 'human_check', 4) }),
        item(4, { need: need('token_expired', 'manual', 3) }),
      ],
    };
    t.client.on(LIST, () => list);
    // sealed for an epoch whose key this browser does not hold
    const later = { epoch: 2, key: Secret.random() };
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'One', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Two', use: POOL }, later);
    await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Three', use: POOL });
    await serveRecord(t, 4, { ...SUBSCRIPTION, name: 'Four', use: POOL }, later);
    // every one verified and not read: no state, no figure, its part "unmeasured"; the section ("DFX Workspace", four
    // counted, none usable, no headline) and the line of the preview (no figure) as the hub gives them (`variant`)
    const general = variant(NOW, [sub(id(1)), sub(id(2)), sub(id(3)), sub(id(4))]);
    // two instants: Three's need was stored between the summary's read and the list's
    summary(t, named ? asked(NOW, [id(1), id(2), id(4)], general) : answer(NOW, general), { instants: 2 });
    await assertServedPair(t.client, { instants: 2 });
    return t;
  }

  it('counts "action needed" of a category by the subscriptions the hub names, not by the browser statuses', async () => {
    const t = await apartWorld(true);
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    // the browser's statuses differ from the hub's set in both directions
    expect([id(1), id(2), id(3), id(4)].map((key) => account(key).dataset.status)).toEqual([
      'login_needed',
      'unverifiable',
      'check_needed',
      'unverifiable',
    ]);
    // the total counts the hub's three, as the overview's "Action needed" does
    const [total] = await openedTotals(t);
    expect(within(total!).getByTestId('subscriptions.section.asking')).toHaveTextContent(/^action needed: 3$/);
    expect(await screen.findByTestId('subscriptions.waiting.link')).toHaveTextContent('Action needed: 3');
  });

  it('counts no "action needed" of a category from a hub that names none: the overview has no statuses', async () => {
    const t = await apartWorld(false);
    const [total] = await openedTotals(t);
    expect(within(total!).queryByTestId('subscriptions.section.asking')).toBeNull();
  });

  it('keeps the address of a record whose login expired, and shows none for one it cannot open', async () => {
    const t = await apartWorld(true);
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    // One: its login expired (`token_expired`, a login needed); its record still names its address, which is shown
    const one = within(account(id(1)));
    expect(account(id(1))).toHaveTextContent('One');
    expect(account(id(1)).dataset.status).toBe('login_needed');
    expect(one.getByTestId('subscriptions.account.title')).toHaveTextContent(/^claude@example\.com$/);
    // the login stays offered, in the row's menu
    openRowMenu(account(id(1)));
    expect(one.getByTestId('subscriptions.row.login')).toBeEnabled();
    // Two cannot be opened here: no address of another record, its title says why with its ID
    const two = within(account(id(2))).getByTestId('subscriptions.account.title');
    expect(two).not.toHaveTextContent('@');
    expect(two).toHaveTextContent(id(2));
    expect(document.body).not.toHaveTextContent(/Name not known yet/);
  });

  it('lists in "Needs your decision" the subscriptions the hub names, the longest waiting first', async () => {
    const t = await apartWorld(true);
    function Requests() {
      const { rows } = useSubscriptions();
      const read = useSummary(rows, null);
      return <SubscriptionRequests rows={rows} asking={read.summary?.asking ?? null} now={NOW} />;
    }
    mount(t, [{ path: '/', element: <Requests /> }], '/');
    // Three, whose status asks but which the hub does not name, is not there; Two and Four are
    await waitFor(() =>
      expect(screen.getAllByTestId('attention.subscription').map((found) => found.dataset.key)).toEqual([
        id(4),
        id(2),
        id(1),
      ]),
    );
  });

  it('reads the figures again at once when a notification says a subscription needs its owner', async () => {
    const t = await needWorld();
    mount(t, [{ path: '/', element: <SubscriptionsScreen /> }], '/');
    await screen.findByTestId('subscriptions.overview.figures');
    expect(t.client.of(LIST)).toHaveLength(0);
    expect(shownReads(t)).toHaveLength(1);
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
    await waitFor(() => expect(shownReads(t)).toHaveLength(2));
    // the overview reads no list, also then
    expect(t.client.of(LIST)).toHaveLength(0);
  });

  /** Refused: a further subscription the provider refused (`401`/`403`, the hub's `need` `provider_refused`): without
   *  a used-up window the hub sends it not usable without a known release, the figure 0 % until a new login (or until a reading or an answered request shows its current version works); the own
   *  subscription, read and refused as well, without a used-up window too; Checked: its login ends soon and the provider asks for a check for humans while its reading
   *  is still usable; Fine: nothing needed; with `expired` also that many further ones whose login ended (a stored need
   *  with the blocker `manual`) before any reading (`id(5)` on). Every answer as the hub computes it from these rows
   *  (`rows_for`, `need_of`, `subscription`, `totals`, `preview`, `owner_keys`). */
  async function refusedWorld(expired = 0): Promise<CredWorld> {
    const t = await world();
    const ended = { cause: 'token_expired', blocker: 'manual', since: iso(NOW - 3 * H) };
    const extra = Array.from({ length: expired }, (_, index) => index + 5);
    const later = extra.map((n) => item(n, { need: ended }));
    const need = { cause: 'provider_refused', blocker: 'manual', since: iso(NOW - 2 * H) };
    // the list row's `state` of a blocked one without a used-up window (`further_state`, `own_usage` of the hub)
    const blocked = { usable: false, binding: null, release: null };
    const used = (percent: number, resets: number) => ({
      windows: [{ window: 'five_hour', used_percent: percent, resets_at: iso(resets) }],
    });
    t.client.on(LIST, () => ({
      subscriptions: [
        item(1, { reading: measured(), need, state: blocked }),
        item(2, { primary: true, reading: measured(), need, state: blocked }),
        item(3, {
          reading: measured(used(30, NOW + 3 * H)),
          state: { usable: true, binding: 'five_hour', release: null },
        }),
        item(4, {
          reading: measured(used(40, NOW + 2 * H)),
          state: { usable: true, binding: 'five_hour', release: null },
          need: { cause: 'token_expiring', blocker: 'human_check', since: iso(NOW - H) },
        }),
        ...later,
      ],
    }));
    for (const n of extra) await serveRecord(t, n, { ...SUBSCRIPTION, name: `Ended ${n}`, use: POOL });
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Refused', use: POOL });
    t.client.on(`GET /v1/subscriptions/${id(2)}`, async () => ({
      owner_id: t.me.id,
      primary: true,
      record: await storedRecord(t, KIND, SUBSCRIPTION, { id: id(2) }),
    }));
    await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Fine', use: POOL });
    await serveRecord(t, 4, { ...SUBSCRIPTION, name: 'Checked', use: POOL });
    const subs = [
      sub(id(1), { measured_at: iso(FRESH), state: 'exhausted', release: null, figure: figure(0, false, null) }),
      sub(id(2), { measured_at: iso(FRESH), state: 'exhausted', release: null, figure: figure(0, false, null) }),
      sub(id(3), {
        measured_at: iso(FRESH),
        state: 'usable',
        figure: figure(70, true, NOW + 3 * H),
        factors: [factor('five_hour', 30, NOW + 3 * H, 70)],
      }),
      sub(id(4), {
        measured_at: iso(FRESH),
        state: 'usable',
        figure: figure(60, true, NOW + 2 * H),
        factors: [factor('five_hour', 40, NOW + 2 * H, 60)],
      }),
      // without a reading: no state, no figure, no part of the headline
      ...extra.map((n) => sub(id(n))),
    ];
    const parts = [
      part(id(1), 0),
      part(id(2), 0),
      part(id(3), 70),
      part(id(4), 60),
      ...extra.map((n) => part(id(n), null, 'unmeasured')),
    ];
    // the mean of the four figures: (0 + 0 + 70 + 60) ÷ 4
    const counts = { headline: headline(32.5, 4, FRESH), counted: 4 + expired, usable: 2 };
    // the two refused ones count at now and leave the line just after it (`held`); the others recover at their resets
    const line = {
      category: 'workspace',
      provider: 'claude',
      values: [32.5, 65, 85, 100, 100],
      milestones: [
        { mark: 50, at: iso(NOW + 1) },
        { mark: 75, at: iso(NOW + 2 * H) },
        { mark: 100, at: iso(NOW + 3 * H) },
      ],
      held: [{ reason: 'blocked', count: 2, subscriptions: [id(1), id(2)] }],
    };
    // the ones without a figure last
    const unfigured = expired > 0 ? [extra.map((n) => id(n))] : [];
    const general = variant(NOW, subs, {
      orders: {
        least_free: ranked([[id(1), id(2)], id(4), id(3), ...unfigured]),
        usable_again: ranked([[id(3), id(4)], [id(1), id(2)], ...unfigured]),
      },
      sections: [section('workspace', parts, counts)],
      preview: preview(NOW, [line], [NOW, NOW + 1, NOW + 2 * H, NOW + 3 * H, NOW + 7 * DAY]),
    });
    // the hub names every own record it verifies whose need names a blocker, in the order of its rows
    summary(t, asked(NOW, [id(1), id(2), id(4), ...extra.map((n) => id(n))], general));
    await assertServedPair(t.client);
    return t;
  }

  it('says in its row that the provider refused a subscription, with why and its login', async () => {
    const t = await refusedWorld();
    const { router } = mount(
      t,
      [...ALL, { path: '/subscriptions/access', element: <p data-testid="settings">settings</p> }],
      '/subscriptions/all',
    );
    await openedRows();
    expect(new Set(shownKeys())).toEqual(new Set([id(1), id(2), id(3), id(4)]));
    const refused = account(id(1));
    expect(refused).toHaveTextContent('Refused');
    expect(refused).toHaveAttribute('data-status', 'login_needed');
    // what it needs and why, by the hub's `need`
    expect(within(refused).getByTestId('subscriptions.need.status')).toHaveTextContent(/^Login needed$/);
    expect(within(refused).getByTestId('subscriptions.need.why')).toHaveTextContent(
      /^the provider refused the subscription · /,
    );
    expect(within(refused).getByTestId('subscriptions.account.free')).toHaveTextContent(/net 0% free$/);
    openRowMenu(refused);
    expect(within(refused).getByTestId('subscriptions.row.login')).toHaveTextContent('Log in now');
    // one that asks for a check while its figure is still usable: what it needs and why
    const checked = account(id(4));
    expect(within(checked).getByTestId('subscriptions.need.status')).toHaveTextContent(/^Check needed$/);
    expect(within(checked).getByTestId('subscriptions.need.why')).toHaveTextContent(/^the login ends soon · /);
    expect(within(checked).getByTestId('subscriptions.account.free')).toHaveTextContent(/net 60% free$/);
    openRowMenu(checked);
    expect(within(checked).getByTestId('subscriptions.row.login')).toHaveTextContent('Check now');
    // the one that needs nothing asks for nothing
    expect(within(account(id(3))).queryByTestId('subscriptions.need')).toBeNull();
    expect(within(account(id(3))).queryByTestId('subscriptions.row.actions.more')).toBeNull();
    // its login opens on the page, that of the own sessions like every other
    openRowMenu(refused);
    fireEvent.click(within(refused).getByTestId('subscriptions.row.login'));
    const flow = await screen.findByTestId('subscriptions.login');
    expect(flow).toHaveAttribute('data-key', id(1));
    expect(flow).toHaveAttribute('data-mode', 'manual');
    const own = account(id(2));
    expect(within(own).getByTestId('subscriptions.need.why')).toHaveTextContent(
      'the provider refused the subscription',
    );
    openRowMenu(own);
    fireEvent.click(within(own).getByTestId('subscriptions.row.login'));
    await waitFor(() => expect(screen.getByTestId('subscriptions.login')).toHaveAttribute('data-key', id(2)));
    expect(router.state.location.pathname).toBe('/subscriptions/all');
  });

  it.each([
    [0, 3],
    [2, 5],
  ])('counts the waiting ones exactly as the hub names them, refused ones included (%i more)', async (more, count) => {
    const t = await refusedWorld(more);
    mount(t, ALL, '/subscriptions');
    const link = await screen.findByTestId('subscriptions.waiting.link');
    expect(link).toHaveAttribute('data-total', String(count));
    // the category says it as well, by the hub's keys
    expect(await screen.findByTestId('subscriptions.section.asking')).toHaveTextContent(`action needed: ${count}`);
    fireEvent.click(link);
    await screen.findByTestId('subscriptions.all.rows');
    await opened();
    expect(shownKeys()).toHaveLength(count);
  });

  it('leads from the overview to the list of all waiting ones, which its way counts', async () => {
    // 16 waiting: the refused further and own one, the one asking for a check and 13 whose login ended
    const t = await refusedWorld(13);
    const all = [id(1), id(2), id(4), ...Array.from({ length: 13 }, (_, index) => id(index + 5))];
    const { router } = mount(t, ALL, '/subscriptions');
    const link = await screen.findByTestId('subscriptions.waiting.link');
    expect(link).toHaveTextContent('Action needed: 16');
    expect(link).toHaveAttribute('href', '/subscriptions/all?waiting=1');
    fireEvent.click(link);
    // exactly the 16 the way counts, each with its action, and its number
    await screen.findByTestId('subscriptions.all.rows');
    await opened();
    expect(router.state.location.pathname + router.state.location.search).toBe('/subscriptions/all?waiting=1');
    expect(screen.getByTestId('subscriptions.all.title')).toHaveTextContent('Waiting for your login or check');
    expect(screen.getByTestId('subscriptions.all.count')).toHaveTextContent('16 entries');
    expect(shownKeys()).toHaveLength(16);
    expect(new Set(shownKeys())).toEqual(new Set(all));
    for (const key of all) {
      expect(within(account(key)).getByTestId('subscriptions.need.action')).toBeInTheDocument();
      openRowMenu(account(key));
      expect(within(account(key)).getByTestId('subscriptions.row.login')).toHaveTextContent(
        key === id(4) ? 'Check now' : 'Log in now',
      );
    }
    // the search and "Sort by" stay (ADR-796 C4), the least free first
    // without a choice
    expect(screen.getByTestId('subscriptions.all.sort')).toHaveValue('least-free');
    expect(screen.getByTestId('calm.filter.search')).toBeInTheDocument();
    // its action opens the login on the page
    fireEvent.click(within(account(id(5))).getByTestId('subscriptions.need.action'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(5));
  });

  it("searches and orders the list of all waiting ones as the full list, never beyond the hub's set", async () => {
    const t = await refusedWorld(13);
    mount(t, ALL, '/subscriptions/all?waiting=1');
    await screen.findByTestId('subscriptions.all.rows');
    await opened();
    const keys = shownKeys;
    const count = () => screen.getByTestId('subscriptions.all.count');
    // without a choice the hub's order "least free first" (one rank by name, the own subscription first), its first
    // choice of "Sort by"
    expect(screen.getByTestId('subscriptions.all.sort')).toHaveValue('least-free');
    expect(keys().slice(0, 3)).toEqual([id(2), id(1), id(4)]);
    expect(keys()).toHaveLength(16);
    // alphabetical: the own subscription first, then by name ("Checked", "Ended 10", … "Refused" last)
    fireEvent.change(screen.getByTestId('subscriptions.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(keys().slice(0, 3)).toEqual([id(2), id(4), id(10)]));
    expect(keys().at(-1)).toBe(id(1));
    // usable again first: the one asking for a check is usable now, then the refused ones; the one that needs nothing
    // (usable now as well) is no waiting one and stays out
    fireEvent.change(screen.getByTestId('subscriptions.all.sort'), { target: { value: 'usable-again' } });
    await waitFor(() => expect(keys().slice(0, 3)).toEqual([id(4), id(2), id(1)]));
    expect(keys()).not.toContain(id(3));
    // the search narrows the hub's set only: the one that needs nothing is never found here
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'Fine' } });
    await waitFor(() => expect(keys()).toEqual([]));
    expect(screen.getByTestId('subscriptions.all.none')).toHaveTextContent('No entry matches this selection.');
    expect(count()).toHaveTextContent('0 of 16 entries');
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'Ended 1' } });
    await waitFor(() => expect(keys()).toHaveLength(8));
    expect(new Set(keys())).toEqual(new Set([10, 11, 12, 13, 14, 15, 16, 17].map(id)));
    expect(count()).toHaveTextContent('8 of 16 entries');
  });

  it('shows the waiting ones as a filter of the full list, with its chip and "Reset" back to the whole list', async () => {
    const t = await refusedWorld(13);
    const { router } = mount(t, ALL, '/subscriptions/all?waiting=1');
    await screen.findByTestId('subscriptions.all.rows');
    await opened();
    const chip = screen.getByTestId('calm.filter.chip');
    expect(chip).toHaveTextContent('Action needed: Waiting for your login or check');
    expect(chip).toHaveAttribute('data-key', 'waiting');
    // the chip removes the filter: the whole list
    fireEvent.click(chip);
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(screen.getByTestId('subscriptions.all.title')).toHaveTextContent('All subscriptions');
    expect(shownKeys()).toHaveLength(17);
    // the filter of the list sets it again
    fireEvent.change(screen.getByTestId('calm.filter.select'), { target: { value: '1' } });
    await waitFor(() => expect(shownKeys()).toHaveLength(16));
    expect(router.state.location.search).toBe('?waiting=1');
    // "Reset" clears it with the search
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(shownKeys()).toHaveLength(17);
  });

  it('keeps the switch "Fable" on the way to the list of all waiting ones', async () => {
    const t = await refusedWorld(13);
    mount(t, ALL, '/subscriptions?fable=1');
    expect(await screen.findByTestId('subscriptions.waiting.link')).toHaveAttribute(
      'href',
      '/subscriptions/all?waiting=1&fable=1',
    );
  });

  it('names one waiting one on its list as one entry', async () => {
    const t = await world();
    // one further subscription whose login ended before any reading: the hub names it
    const ended = { cause: 'token_expired', blocker: 'manual', since: iso(NOW - 3 * H) };
    t.client.on(LIST, () => ({ subscriptions: [item(1, { need: ended })] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Ended', use: POOL });
    const parts = [part(id(1), null, 'unmeasured')];
    summary(
      t,
      asked(NOW, [id(1)], variant(NOW, [sub(id(1))], { sections: [section('workspace', parts, { counted: 1 })] })),
    );
    await assertServedPair(t.client);
    mount(t, ALL, '/subscriptions/all?waiting=1');
    await screen.findByTestId('subscriptions.all.rows');
    await opened();
    expect(screen.getByTestId('subscriptions.all.count')).toHaveTextContent('1 entry');
    expect(shownKeys()).toEqual([id(1)]);
  });

  it('lists none on the list of the waiting ones when nothing waits', async () => {
    const t = await world();
    // one further subscription logged in and not read yet: it asks nobody, so the hub names none
    t.client.on(LIST, () => ({ subscriptions: [item(1)] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Fresh', use: POOL });
    const parts = [part(id(1), null, 'unmeasured')];
    summary(t, asked(NOW, [], variant(NOW, [sub(id(1))], { sections: [section('workspace', parts, { counted: 1 })] })));
    await assertServedPair(t.client);
    mount(t, ALL, '/subscriptions/all?waiting=1');
    expect(await screen.findByTestId('subscriptions.all.none')).toHaveTextContent(
      'No subscription is waiting for your login or check.',
    );
    expect(screen.getByTestId('subscriptions.all.count')).toHaveTextContent('0 entries');
  });

  it('says on the full list that the provider refused it, with its login', async () => {
    const t = await refusedWorld();
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    const need = within(account(id(1))).getByTestId('subscriptions.need');
    expect(need).toHaveAttribute('data-status', 'login_needed');
    expect(within(need).getByTestId('subscriptions.need.status')).toHaveTextContent('Login needed');
    expect(within(need).getByTestId('subscriptions.need.action')).toHaveTextContent('log in now');
    expect(within(need).getByTestId('subscriptions.need.why')).toHaveTextContent(
      /^the provider refused the subscription · this subscription is logged in your own way$/,
    );
    fireEvent.click(within(need).getByTestId('subscriptions.need.action'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(1));
  });

  it('says so in German as well', async () => {
    const t = await refusedWorld();
    mount(t, ALL, '/subscriptions', 'de');
    expect(await screen.findByTestId('subscriptions.waiting.link')).toHaveTextContent('Handlung nötig: 3');
    cleanup();
    mount(t, ALL, '/subscriptions/all', 'de');
    await openedRows();
    const refused = account(id(1));
    expect(within(refused).getByTestId('subscriptions.need.status')).toHaveTextContent(/^Anmeldung nötig$/);
    expect(within(refused).getByTestId('subscriptions.account.free')).toHaveTextContent(/netto 0\s?% frei$/);
    openRowMenu(refused);
    expect(within(refused).getByTestId('subscriptions.row.login')).toHaveTextContent('Jetzt anmelden');
    expect(within(account(id(1))).getByTestId('subscriptions.need.why')).toHaveTextContent(
      /^der Anbieter hat das Abo abgewiesen · dieses Abo meldest du auf deinem eigenen Weg an$/,
    );
  });
});

describe('the (i) of every figure (2026-12-02), with the numbers of the hub', () => {
  it('explains a total: the figures, the sum, the count and how many are left out, naming no subscription', async () => {
    const t = await fullWorld();
    await openedTotals(t);
    const why = explain(within(category('workspace')).getByTestId('subscriptions.section.why'));
    expect(why).toHaveAttribute('role', 'dialog');
    expect(within(why).getByTestId('subscriptions.why.sum')).toHaveTextContent('(5% + 40% + 90% + 60%) ÷ 4 = 48.8%');
    expect(texts(why, 'subscriptions.why.left')).toEqual([
      'not verifiable, never usable: 1',
      'not measured yet: 1',
      'last measurement not possible, none to count yet: 1',
    ]);
    // each one's own row on the list says its figure or why it has none
    for (const named of ['@', 'team-a', 'team-b', id(4), id(7)]) expect(why).not.toHaveTextContent(named);
    // a reading's figure and a token file's: each rule named
    expect(within(why).getByTestId('subscriptions.why.mode')).toHaveTextContent(
      'Each figure from a reading: 5 hours × week.',
    );
    expect(within(why).getByTestId('subscriptions.why.mode.file')).toHaveTextContent(
      'Each figure from a token file: the one fullest window it names.',
    );
    expect(within(why).getByTestId('subscriptions.why.scope')).toHaveTextContent(
      'Subscriptions only to look at never count here',
    );
    fireEvent.click(within(why).getByTestId('subscriptions.section.why.close'));
  });

  it.each([
    [
      'en',
      '1,234 subscriptions',
      'usable now: 1,100 of 1,200',
      '1,034 not verifiable',
      'action needed: 1,002',
      '÷ 1,150 =',
      'not measured yet: 1,050',
    ],
    [
      'de',
      '1.234 Abos',
      'jetzt nutzbar: 1.100 von 1.200',
      '1.034 nicht prüfbar',
      'Handlung nötig: 1.002',
      '÷ 1.150 =',
      'noch nicht gemessen: 1.050',
    ],
  ] as const)(
    'writes the numbers of a total above 1,000 as the language does: %s',
    async (language, total, usable, unverifiable, asking, sum, left) => {
      const t = await world();
      const one = sub(id(1), { measured_at: iso(FRESH), state: 'usable', figure: figure(70, true) });
      // no answer the hub sends (`unchecked`): the counts of thousands beside one row, for how they are written
      const counts = {
        headline: headline(70, 1150, FRESH),
        total: 1234,
        counted: 1200,
        usable: 1100,
        unverifiable: 1034,
        asking: 1002,
        left_out: { unverifiable: 0, unmeasured: 1050, unreadable: 0, 'no-figure': 0 },
      };
      const many = { sections: [section('workspace', [part(id(1), 70)], counts)] };
      summary(t, unchecked(NOW, variant(NOW, [one], many)));
      const [line] = await openedTotals(t, language);
      const said = (name: string) => within(line!).getByTestId(`subscriptions.section.${name}`);
      expect(said('total')).toHaveTextContent(total);
      expect(said('usable')).toHaveTextContent(usable);
      expect(said('unverifiable')).toHaveTextContent(unverifiable);
      expect(said('asking')).toHaveTextContent(asking);
      const why = explain(said('why'));
      expect(within(why).getByTestId('subscriptions.why.sum')).toHaveTextContent(sum);
      expect(texts(why, 'subscriptions.why.left')).toEqual([left]);
    },
  );

  it('explains the total of "View only" and, with "Fable", only the rule of the figures it counts', async () => {
    const t = await world();
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Look', use: { pool: false, orgs: [] } });
    const of = () =>
      variant(
        NOW,
        [sub(id(1), { category: 'view', measured_at: iso(FRESH), state: 'usable', figure: figure(70, true) })],
        {
          sections: [section('view', [part(id(1), 70)], { headline: headline(70, 1, FRESH), view_only: 1 })],
        },
      );
    const found = answer(NOW, of(), of());
    listWith(t, found, [1]);
    summary(t, found);
    await openedTotals(t);
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    const why = explain(screen.getByTestId('subscriptions.section.why'));
    expect(within(why).getByTestId('subscriptions.why.mode')).toHaveTextContent('with “Fable only”');
    expect(within(why).queryByTestId('subscriptions.why.mode.file')).toBeNull();
    expect(within(why).getByTestId('subscriptions.why.scope')).toHaveTextContent('No session uses these subscriptions');
    expect(within(why).queryAllByTestId('subscriptions.why.left')).toHaveLength(0);
    cleanup();
    mount(t, ALL, '/subscriptions/all?fable=1');
    await openedRows();
    const one = explain(within(account(id(1))).getByTestId('subscriptions.account.why'));
    expect(within(one).getByTestId('subscriptions.why.view')).toBeVisible();
  });

  it('explains a usable subscription: the factors, the formula, the window not multiplied and the ones not counted', async () => {
    const t = await fullWorld();
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    const why = explain(within(account(id(2))).getByTestId('subscriptions.account.why'));
    expect(why).toHaveTextContent('“net 40% free” – claude@example.com');
    expect(texts(why, 'subscriptions.why.factor')).toEqual(['5h: 20% used → 80% free', 'Week: 50% used → 50% free']);
    expect(within(why).getByTestId('subscriptions.why.formula')).toHaveTextContent('80% × 50% = 40%');
    expect(within(why).getByTestId('subscriptions.why.general')).toHaveTextContent('Counted: 5 hours × week.');
    expect(within(why).getByTestId('subscriptions.why.uncounted')).toHaveTextContent('Not counted: Week opus');
    expect(within(why).getByTestId('subscriptions.why.measured')).toHaveTextContent(
      'Measured 5 min ago · platform device.',
    );
    fireEvent.click(within(why).getByTestId('subscriptions.account.why.close'));
    // a window whose reset passed: free again, named so
    const gamma = explain(within(account(id(5))).getByTestId('subscriptions.account.why'));
    expect(texts(gamma, 'subscriptions.why.factor')[0]).toBe(
      `5h: 72% used, but its reset ${clockAt(NOW - 1000)} has passed → 100% free`,
    );
    fireEvent.click(within(gamma).getByTestId('subscriptions.account.why.close'));
    // with "Fable": the week of Fable binds, the week is within it
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    const fable = explain(within(account(id(2))).getByTestId('subscriptions.account.why'));
    expect(texts(fable, 'subscriptions.why.factor')).toEqual([
      '5h: 20% used → 80% free',
      'Week: 50% used → 50% free – not multiplied: the same 7 days, the fuller week counts',
      'Week Fable: 70% used → 30% free',
    ]);
    expect(within(fable).getByTestId('subscriptions.why.formula')).toHaveTextContent('80% × 30% = 24%');
    expect(within(fable).getByTestId('subscriptions.why.fable')).toHaveTextContent('“Fable only” is on: Fable use');
    fireEvent.click(within(fable).getByTestId('subscriptions.account.why.close'));
    // a reading without a week of Fable with the switch on
    const team = explain(within(account(id(1))).getByTestId('subscriptions.account.why'));
    expect(within(team).getByTestId('subscriptions.why.fable')).toHaveTextContent('this reading has no week of Fable');
    fireEvent.click(within(team).getByTestId('subscriptions.account.why.close'));
    // a token file names its fullest window, with the switch on too
    const file = explain(within(account('operator:team-a')).getByTestId('subscriptions.account.why'));
    expect(within(file).getByTestId('subscriptions.why.file')).toHaveTextContent(
      'the fullest of its 5 hours, week and week of Fable',
    );
    expect(within(file).getByTestId('subscriptions.why.measured')).toHaveTextContent('token file');
  });

  it('explains a window: what is used and free, a reset passed, and whether it is multiplied', async () => {
    const t = await fullWorld();
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    toggle(within(account(id(2))).getByTestId('subscriptions.account.details'), true);
    const windows = within(account(id(2))).getAllByTestId('subscriptions.account.window');
    const week = explain(within(windows[1]!).getByTestId('subscriptions.account.window.why'));
    expect(week).toHaveTextContent('“50% free” – Week of claude@example.com');
    expect(within(week).getByTestId('subscriptions.why.window')).toHaveTextContent('100% − 50% = 50%');
    expect(within(week).getByTestId('subscriptions.why.window.role')).toHaveTextContent('only the fuller of the two');
    expect(within(week).getByTestId('subscriptions.why.measured')).toBeVisible();
    fireEvent.click(within(week).getByTestId('subscriptions.account.window.why.close'));
    toggle(within(account(id(5))).getByTestId('subscriptions.account.details'), true);
    const reset = explain(
      within(within(account(id(5))).getAllByTestId('subscriptions.account.window')[0]!).getByTestId(
        'subscriptions.account.window.why',
      ),
    );
    expect(within(reset).getByTestId('subscriptions.why.window')).toHaveTextContent('has passed since');
    expect(within(reset).getByTestId('subscriptions.why.window.role')).toHaveTextContent('one factor');
  });

  it('explains a used-up subscription with and without a known release, and one the hub counts as neither', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1), item(2), item(3), item(4)] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Ada', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'Bo', use: POOL });
    await serveRecord(t, 3, { ...SUBSCRIPTION, name: 'Cy', use: POOL });
    await serveRecord(t, 4, { ...SUBSCRIPTION, name: 'Dee', use: POOL });
    const subs = [
      sub(id(1), {
        measured_at: iso(FRESH),
        state: 'exhausted',
        figure: figure(0, false, NOW + H),
        factors: [factor('seven_day', 100, NOW + H, 0)],
      }),
      // used up, no reading: no window, no measurement
      sub(id(2), { state: 'exhausted', figure: figure(0, false, null) }),
      // a record measured by a token file of its name that the hub counts as neither
      sub(id(3), {
        measured_at: iso(FRESH),
        state: 'other',
        figure: figure(0, false, null),
        factors: [factor('fullest', 30, null, 70)],
        by_file: true,
      }),
      // a record measured by a used-up token file of its name that names no window: no factor, still the file's rule
      sub(id(4), { measured_at: iso(FRESH), state: 'exhausted', figure: figure(0, false, null), by_file: true }),
      sub('operator:team-c', {
        source: 'operator',
        measured_at: iso(FRESH),
        state: 'other',
        figure: figure(0, false, null),
        entry: entry('team-c', { state: 'blocked', fetched_at: iso(FRESH) }),
      }),
    ];
    // kept as it was, no answer the hub sends (`unchecked`): every part 0 % although Bo has no reading
    // ("unmeasured") and the token file's row is counted; the test reads the (i) of each row, written before the check
    // of `answer`
    summary(
      t,
      unchecked(
        NOW,
        variant(NOW, subs, {
          sections: [
            section(
              'workspace',
              subs.map((found) => part(found.key as string, 0)),
              { headline: headline(0, 4, FRESH) },
            ),
          ],
        }),
      ),
    );
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    const ada = explain(within(account(id(1))).getByTestId('subscriptions.account.why'));
    expect(within(ada).getByTestId('subscriptions.why.exhausted')).toBeVisible();
    expect(within(ada).getByTestId('subscriptions.why.release')).toHaveTextContent(
      `usable again ${clockAt(NOW + H)} (in 1 hr)`,
    );
    expect(ada).toHaveTextContent('Measured windows:');
    expect(within(ada).queryByTestId('subscriptions.why.formula')).toBeNull();
    fireEvent.click(within(ada).getByTestId('subscriptions.account.why.close'));
    const bo = explain(within(account(id(2))).getByTestId('subscriptions.account.why'));
    expect(within(bo).getByTestId('subscriptions.why.release')).toHaveTextContent('not known when usable again');
    expect(bo).not.toHaveTextContent('Measured windows:');
    expect(within(bo).queryByTestId('subscriptions.why.measured')).toBeNull();
    fireEvent.click(within(bo).getByTestId('subscriptions.account.why.close'));
    const cy = explain(within(account(id(3))).getByTestId('subscriptions.account.why'));
    expect(within(cy).getByTestId('subscriptions.why.other')).toHaveTextContent(
      'This subscription is measured by the token file of its name',
    );
    expect(within(cy).getByTestId('subscriptions.why.file')).toHaveTextContent('fullest window');
    expect(cy).not.toHaveTextContent('null');
    fireEvent.click(within(cy).getByTestId('subscriptions.account.why.close'));
    for (const fable of [false, true]) {
      if (fable) fireEvent.click(screen.getByTestId('subscriptions.fable'));
      const dee = explain(within(account(id(4))).getByTestId('subscriptions.account.why'));
      expect(within(dee).queryAllByTestId('subscriptions.why.factor')).toHaveLength(0);
      expect(within(dee).getByTestId('subscriptions.why.file')).toHaveTextContent(
        fable ? 'the fullest of its 5 hours, week and week of Fable' : 'A token file names only its fullest window',
      );
      expect(within(dee).queryByTestId('subscriptions.why.general')).toBeNull();
      expect(within(dee).queryByTestId('subscriptions.why.fable')).toBeNull();
      fireEvent.click(within(dee).getByTestId('subscriptions.account.why.close'));
    }
    const file = explain(within(account('operator:team-c')).getByTestId('subscriptions.account.why'));
    expect(within(file).getByTestId('subscriptions.why.other')).toHaveTextContent('(“blocked”)');
    expect(within(file).getByTestId('subscriptions.why.file')).toBeVisible();
  });

  it('names an unnamed subscription by its address once and offers "Log in now" also with a last measurement', async () => {
    const t = await oneWorld(
      // logged out in the settings: no token, its last reading and the hub's figure stay
      { kind: 'setup_token', email: 'seat-9@example.com', use: POOL },
      { measured_at: iso(FRESH), state: 'usable', figure: figure(70, true) },
    );
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    const found = within(account(id(1)));
    expect(found.getByTestId('subscriptions.account.toggle')).toHaveTextContent(/^▶seat-9@example\.com · Claude$/);
    expect(found.getByTestId('subscriptions.account.free')).toHaveTextContent('net 70% free');
    fireEvent.click(found.getByTestId('subscriptions.account.login'));
    expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', id(1));
    toggle(found.getByTestId('subscriptions.account.details'), true);
    expect(fact(id(1), 'status')).toBe('not logged in');
  });

  it('gives a category with several providers a line per provider, each with its own total', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [item(1), item(2)] }));
    await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'c1', use: POOL });
    await serveRecord(t, 2, { ...SUBSCRIPTION, name: 'o1', use: POOL });
    const claude = totals([part(id(1), 80)], { headline: headline(80, 1, FRESH), counted: 1, usable: 1 });
    const openai = totals([part(id(2), 40)], { headline: headline(40, 1, FRESH), counted: 1, usable: 1 });
    // kept as it was, no answer the hub sends (`unchecked`): today's hub groups every row under one provider
    // (`groups`), and these figures have no reading; the page's layout for a second provider is tested ahead of it,
    // written before the check of `answer`
    summary(
      t,
      unchecked(
        NOW,
        variant(
          NOW,
          [sub(id(1), { figure: figure(80, true) }), sub(id(2), { provider: 'openai', figure: figure(40, true) })],
          {
            sections: [
              {
                category: 'workspace',
                ...totals([part(id(1), 80), part(id(2), 40)], {
                  headline: headline(60, 2, FRESH),
                  counted: 2,
                  usable: 2,
                }),
                groups: [
                  { provider: 'claude', ...claude },
                  { provider: 'openai', ...openai },
                ],
              },
            ],
          },
        ),
      ),
    );
    const [workspace] = await openedTotals(t);
    expect(within(workspace!).getByRole('heading', { level: 2 })).toHaveTextContent(/^DFX Workspace$/);
    expect(within(workspace!).getByTestId('subscriptions.section.free')).toHaveTextContent('net 60% free');
    const providers = screen.getAllByTestId('subscriptions.provider');
    expect(providers.map((found) => [found.dataset.provider, found.textContent])).toEqual([
      ['claude', expect.stringContaining('net 80% free')],
      ['openai', expect.stringContaining('net 40% free')],
    ]);
    expect(providers[1]).toHaveTextContent('ChatGPT');
    cleanup();
    // one list of both, narrowed by the filter of the provider
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    expect(shownKeys()).toEqual([id(1), id(2)]);
    fireEvent.change(filter('Provider'), { target: { value: 'openai' } });
    expect(shownKeys()).toEqual([id(2)]);
    expect(screen.getByTestId('calm.filter.chip')).toHaveTextContent('Provider: ChatGPT');
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(shownKeys()).toEqual([id(1), id(2)]);
    // each one names its provider in its line, the one the filter goes by
    for (const [key, provider] of [
      [id(1), '· Claude'],
      [id(2), '· ChatGPT'],
    ] as const)
      expect(within(account(key)).getByTestId('subscriptions.account.provider').textContent?.trim()).toBe(provider);
  });
});

describe('the addresses of the own records for the members (ADR-1892 section 6c)', () => {
  /** A page with one own record (version 1 sealed, the hub's `own_addresses` naming version 2 and the organization
   *  due) and its figures. */
  async function addressWorld() {
    const t = await oneWorld({ ...SUBSCRIPTION, name: 'Team', use: POOL }, { measured_at: iso(FRESH) });
    const own = { id: id(1), kind: KIND, version: 2, sealed: [], due: [t.org] };
    t.client.on(LIST, () => ({ subscriptions: [item(1, { reading: measured() })], own_addresses: [own] }));
    return t;
  }

  it('reads the list again when the hub refuses the write of an opened version a login replaced', async () => {
    // Review 1 of #2355: the list names version 2 while the record the page opened is version 1 (a login stored the new
    // one between the two reads); the write names 1, the hub refuses it, and the page reads its list again
    const t = await addressWorld();
    memberKey(t.store, t.org);
    const sent: number[] = [];
    let reads = 0;
    t.client.on(`PUT /v1/subscriptions/${id(1)}/addresses`, async (body) => {
      const { version } = body as { version: number };
      sent.push(version);
      if (version === 2) return { written: 1 };
      // the login's version is the one the hub holds now
      reads = t.client.of(LIST).length;
      await serveRecord(t, 1, { ...SUBSCRIPTION, name: 'Team', use: POOL }, { version: 2 });
      throw new HubError('version_conflict', 409);
    });
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(sent).toEqual([1, 2]));
    // the second write follows a second read of the list, which the refusal started
    expect(t.client.of(LIST).length).toBeGreaterThan(reads);
    await opened();
  });

  it('reads nothing again when the page is left before the hub refuses the write', async () => {
    const t = await addressWorld();
    memberKey(t.store, t.org);
    let refuse: () => void = () => undefined;
    const write = `PUT /v1/subscriptions/${id(1)}/addresses`;
    t.client.on(
      write,
      () => new Promise((_, reject) => (refuse = () => reject(new HubError('version_conflict', 409)))),
    );
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(t.client.of(write)).toHaveLength(1));
    cleanup();
    const reads = t.client.of(LIST).length;
    refuse();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
    expect(t.client.of(LIST)).toHaveLength(reads);
  });

  it('counts a refused write in one line with its step, and the record says why on its own row', async () => {
    // Review 2 of #2372 at 4ca9ea6, finding 1: no list of records above the subscriptions (calm pages C3) - one line
    // per kind with the count and the step, and the record's own row names why its address was not stored
    const t = await addressWorld();
    memberKey(t.store, t.org);
    t.client.on(`PUT /v1/subscriptions/${id(1)}/addresses`, () => {
      throw new HubError('forbidden', 403);
    });
    mount(t, ALL, '/subscriptions/all');
    const summary = await screen.findByTestId('subscriptions.addresses');
    const lines = within(summary).getAllByTestId('subscriptions.addresses.line');
    expect(lines.map((line) => [line.dataset.kind, line.dataset.code, line.dataset.count])).toEqual([
      ['failed', 'forbidden', '1'],
    ]);
    expect(lines[0]).toHaveTextContent('reload the page');
    expect(summary).not.toHaveTextContent(id(1));
    const note = within(account(id(1))).getByTestId('subscriptions.account.address');
    expect(note).toHaveAttribute('data-status', 'failed');
    expect(note).toHaveTextContent('Not stored for the members:');
    expect(note).not.toHaveTextContent(id(1));
    cleanup();
    // the overview opens no record, so it writes none and says nothing of it
    mount(t, ALL, '/subscriptions');
    await screen.findByTestId('subscriptions.overview.figures');
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByTestId('subscriptions.addresses')).toBeNull();
  });

  it('keeps the page when a write fails before it reaches the hub, and reads nothing again', async () => {
    const t = await addressWorld();
    // a member key that cannot seal (of another length): sealing the address throws, the write is dropped quietly
    const { epoch } = memberKey(t.store, t.org);
    addKeys(t.store, t.org, new Map([[epochKey(LOG_ORG, t.org, epoch), Secret.of(new Uint8Array(5))]]));
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    expect(within(account(id(1))).getByTestId('subscriptions.account.title')).toHaveTextContent('claude@example.com');
    const reads = t.client.of(LIST).length;
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(t.client.of(`PUT /v1/subscriptions/${id(1)}/addresses`)).toHaveLength(0);
    expect(t.client.of(LIST)).toHaveLength(reads);
  });

  it('drops the outcome of a write of an older list that arrives after a newer list', async () => {
    const t = await addressWorld();
    memberKey(t.store, t.org);
    const PUT = `PUT /v1/subscriptions/${id(1)}/addresses`;
    const first = deferred<unknown>();
    t.client.on(PUT, () => (t.client.of(PUT).length === 1 ? first.promise : { written: 1 }));
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(t.client.of(PUT)).toHaveLength(1));
    // a subscription starts to ask: the page reads its list again at once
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
    await waitFor(() => expect(t.client.of(PUT)).toHaveLength(2));
    await act(async () => {
      first.reject(new HubError('forbidden', 403));
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    // the newer list stored the address: the refusal of before is no failure of the page any more
    expect(screen.queryByTestId('subscriptions.addresses')).toBeNull();
    expect(within(account(id(1))).queryByTestId('subscriptions.account.address')).toBeNull();
  });

  it('keeps its rows when the writes cannot even be planned', async () => {
    const t = await addressWorld();
    memberKey(t.store, t.org);
    ownWrites.fail = true;
    try {
      mount(t, ALL, '/subscriptions/all');
      await openedRows();
      await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
      expect(within(account(id(1))).getByTestId('subscriptions.account.title')).toHaveTextContent('claude@example.com');
      expect(screen.queryByTestId('subscriptions.addresses')).toBeNull();
      expect(t.client.of(`PUT /v1/subscriptions/${id(1)}/addresses`)).toHaveLength(0);
    } finally {
      ownWrites.fail = false;
    }
  });

  /** A page with one own record of `body`, really sealed, whose address the hub holds sealed for the organization
   *  (`stored@example.com`, none due); the writes it sends, and the record it serves. */
  async function storedWorld(body: Record<string, unknown>) {
    const t = await oneWorld(body, { measured_at: iso(FRESH) });
    const record = await serveRecord(t, 1, body);
    const stored = await sealedAddress(t.store, t.org, id(1), 'stored@example.com');
    const own = { id: id(1), kind: KIND, version: 1, sealed: [stored.sealed], due: [] };
    t.client.on(LIST, () => ({ subscriptions: [item(1, { reading: measured() })], own_addresses: [own] }));
    const sent: unknown[] = [];
    t.client.on(`PUT /v1/subscriptions/${id(1)}/addresses`, (sentBody) => {
      sent.push(sentBody);
      return { written: 1 };
    });
    return { t, record, sent };
  }

  it.each([
    ['an address out of the form of an address', { ...SUBSCRIPTION, email: 'no address' }],
    ['a field the contract does not know', { ...SUBSCRIPTION, extra: 'x' }],
    ['a login kind the contract does not know', { ...SUBSCRIPTION, kind: 'other' }],
    ['no address field at all', { token: SUBSCRIPTION.token, kind: SUBSCRIPTION.kind }],
  ])('never ends the stored address of a record whose body has %s', async (_, body) => {
    // Review 2 of #2355, finding 2: the page reads such a body leniently for its row, but only a body that passes
    // `contracts/credentials/claude_subscription.json` enters the writer's records; the stored address stays
    const { t, sent } = await storedWorld(body);
    mount(t, ALL, '/subscriptions/all');
    await openedRows();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(sent).toEqual([]);
  });

  it('ends the stored address of a valid record that names none, bound to that record', async () => {
    const { t, record, sent } = await storedWorld({ ...SUBSCRIPTION, email: null });
    const { epoch } = memberKey(t.store, t.org);
    mount(t, ALL, '/subscriptions/all');
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual({ version: 1, sig: record.sig, addresses: [{ org_id: t.org, epoch, sealed: null }] });
  });
});

describe('the guard', () => {
  it('needs an unlocked identity for the page', () => {
    expect(needsUnlock('/subscriptions')).toBe(true);
    expect(needsUnlock('/subscriptions/x')).toBe(true);
    expect(needsUnlock('/subscriptionsx')).toBe(false);
  });
});

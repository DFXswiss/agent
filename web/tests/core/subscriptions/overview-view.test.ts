// U-WEB-subscriptions (KOR-68, calm pages ADR-796): how "My subscriptions" presents the hub's figures – the hub's order
// "least free first", the one word a row says about its use, the login a row offers, the figures the overview opens
// with, where its former addresses of the list lead and the orders of the list. Every share and count is the hub's, also
// who asks the owner to act (`owner_requests`).
import { describe, expect, it } from 'vitest';
import {
  alphabetical,
  inOrder,
  leastFreeFirst,
  LIST_ORDERS,
  measurementFailed,
  movedToList,
  rowAction,
  rowState,
  unfigured,
  waiting,
  WAITING_ORDERS,
  workspaceOf,
} from '../../../src/core/subscriptions/overview-view';
import type { Status, SubscriptionRow } from '../../../src/core/subscriptions/subscriptions';
import { entries, parseSummary } from '../../../src/core/subscriptions/summary';
import { account, asked, factor, figure, headline, iso, part, ranked, section, unchecked, variant } from './answer';

const NOW = Date.UTC(2026, 11, 8, 12);

const row = (key: string, status: Status = 'measured', extra: Partial<SubscriptionRow> = {}): SubscriptionRow => ({
  key,
  provider: 'claude',
  source: 'record',
  primary: false,
  name: key,
  note: null,
  email: null,
  status,
  code: null,
  use: { pool: true, orgs: [] },
  reading: null,
  changedAt: null,
  need: null,
  mailbox: false,
  ...extra,
});

const NEED = { cause: 'token_expired', blocker: 'manual', since: NOW };

function page() {
  const rows = [
    row('usable'),
    row('unusable'),
    row('view'),
    row('broken', 'unverifiable', { code: 'header_invalid' }),
    row('asking', 'login_needed', { need: NEED }),
    row('renewing', 'renewing', { need: { ...NEED, blocker: null } }),
    row('windows'),
    row('new', 'logged_in'),
    row('checked', 'check_needed', { need: { ...NEED, blocker: 'human_check' }, primary: true }),
    // the browser's row of a record carries no state; the hub's blocked state of the list (`further_state`: not
    // usable, no binding, no release) is the account's `exhausted`
    row('refused', 'login_needed', { need: { ...NEED, cause: 'provider_refused' } }),
    row('renewed', 'renewing', { need: { ...NEED, cause: 'token_expiring', blocker: null } }),
  ];
  const read = iso(NOW - 600_000);
  const reset = NOW + 3600_000;
  /** A read record the hub counts usable: its figure the free share of its one counted window (`account_free`). */
  const usable = (key: string, free: number, extra: Record<string, unknown> = {}) =>
    account(key, {
      measured_at: read,
      state: 'usable',
      figure: figure(free, true, reset),
      factors: [factor('five_hour', 100 - free, reset, free)],
      ...extra,
    });
  const subs = [
    usable('usable', 60),
    // read and used up for the week without a known release: 0 % (`account_free` of an exhausted one)
    account('unusable', {
      measured_at: read,
      state: 'exhausted',
      figure: figure(0, false, null),
      factors: [factor('seven_day', 100, null, 0)],
    }),
    usable('view', 90, { category: 'view' }),
    // a record the hub does not verify: no reading of it counts, no figure, its part "unverifiable"
    account('broken', { verdict: 'unverifiable' }),
    account('asking'),
    account('renewing'),
    // read, but without the hub's state: its windows, no figure, its part "no-figure"
    account('windows', { measured_at: read, factors: [factor('five_hour', 10, reset, 90)] }),
    account('new'),
    usable('checked', 30),
    // as the hub sends one the provider refused before any reading: no reading (so no used-up window), not usable
    // without a release, the figure 0 % (`account_free` of an exhausted one), but no part of the headline
    // ("failed") and never held
    account('refused', { state: 'exhausted', release: null, figure: figure(0, false, null) }),
    // the platform renews a login that ends soon; its reading is usable
    usable('renewed', 50),
    // counted by the hub, not listed by the browser yet
    account('unlisted', { category: 'view' }),
  ];
  // the sections as the hub's `totals` gives them for these rows: "DFX Workspace" with the parts of its ten rows -
  // a figure of usable (60), unusable (0), checked (30) and renewed (50), so the headline 35 % of 4; nine counted (all
  // but the one it does not verify), three usable (usable, checked and renewed); no release -, and "View only" with
  // the 90 % of view and the unlisted one not read
  const parts = (keys: readonly string[]) =>
    keys.map((key) => {
      const found = subs.find((sub) => sub.key === key)!;
      if (found.verdict !== 'verified') return part(key, null, 'unverifiable');
      if (found.measured_at === null) return part(key, null, 'failed');
      const share = (found.figure as { free_percent: number } | null)?.free_percent ?? null;
      return share === null ? part(key, null, 'no-figure') : part(key, share);
    });
  const own = subs.filter((found) => found.category !== 'view').map((found) => String(found.key));
  const workspace = section('workspace', parts(own), {
    headline: headline(35, 4, NOW - 600_000),
    counted: 9,
    usable: 3,
    unverifiable: 1,
  });
  const view = section('view', parts(['view', 'unlisted']), { headline: headline(90, 1, NOW - 600_000), view_only: 2 });
  // the hub's orders: "least free" by the figure ascending, one without a figure last; "usable again" the usable
  // ones first, then the ones not usable without a known time, then the ones without a figure (`orders`)
  const unfigured = ['broken', 'asking', 'renewing', 'windows', 'new', 'unlisted'];
  // the hub's `owner_requests` in the order of its rows: every own record it verifies whose need names a blocker -
  // also the one the browser has not listed yet
  const summary = parseSummary(
    asked(
      NOW,
      ['asking', 'checked', 'refused', 'unlisted'],
      variant(NOW, subs, {
        sections: [workspace, view],
        orders: {
          least_free: ranked([['unusable', 'refused'], 'checked', 'renewed', 'usable', 'view', unfigured]),
          usable_again: ranked([['usable', 'view', 'checked', 'renewed'], ['unusable', 'refused'], unfigured]),
        },
      }),
    ),
  );
  return {
    found: entries(rows, summary.general!),
    variant: summary.general!,
    asking: summary.asking,
    requests: summary.requests,
  };
}

describe('the rows of the overview', () => {
  it("come in the hub's order, the least free first, by name within one rank and the unranked ones last", () => {
    const { found, variant: general } = page();
    // 0 % (refused and unusable, one rank: by name), 30, 50, 60, 90 %, then the ones without a figure, one rank
    expect(leastFreeFirst(found, general).map((entry) => entry.row.key)).toEqual([
      'refused',
      'unusable',
      'checked',
      'renewed',
      'usable',
      'view',
      'asking',
      'broken',
      'new',
      'renewing',
      'windows',
    ]);
    // robustness only - the hub ranks every row it sends (`orders`): the rows an order does not name come after the
    // ones it names, none left out
    const partial = { ...general, orders: { ...general.orders, leastFree: new Map([['usable', 0]]) } };
    const ordered = leastFreeFirst(found, partial).map((entry) => entry.row.key);
    expect(ordered[0]).toBe('usable');
    expect(new Set(ordered)).toEqual(new Set(found.keys()));
  });

  it('say in one word whether a subscription can be used', () => {
    const { found } = page();
    const state = (key: string) => rowState(found.get(key)!);
    expect(state('usable')).toBe('usable');
    expect(state('unusable')).toBe('unusable');
    expect(state('view')).toBe('view');
    // never usable: a record that does not verify
    expect(state('broken')).toBe('unverifiable');
    expect(state('asking')).toBe('needs');
    // one that asks its owner says what it needs, also with a usable figure of the hub
    expect(state('checked')).toBe('needs');
    // and with the figure 0 % of this further one the provider refused: what it needs, not "not usable"
    expect(state('refused')).toBe('needs');
    expect(state('renewing')).toBe('needs');
    // the platform at work with a figure: what is left is what it says
    expect(state('renewed')).toBe('usable');
    expect(state('windows')).toBe('no-data');
    expect(state('new')).toBe('failed');
    // the status alone asks for a login (no need, no figure): before the branch of `asksOwner` it said that its
    // measurement failed
    const unread = { ...found.get('new')!, row: row('new', 'login_needed') };
    expect(rowState(unread)).toBe('needs');
  });

  it('say that a measurement failed on every row without a reading, never on one that does not verify', () => {
    const { found } = page();
    const failed = [...found.values()].filter(measurementFailed).map((entry) => entry.row.key);
    // also beside a login it asks for and beside 0 % of one the provider refused before any reading
    expect(failed.sort()).toEqual(['asking', 'new', 'refused', 'renewing']);
    // an older hub names no failure: only the row that has nothing else to say keeps the general one
    const older = [...found.values()]
      .map((entry) => ({ ...entry, account: { ...entry.account, failure: null } }))
      .filter(measurementFailed);
    expect(older.map((entry) => entry.row.key)).toEqual(['new']);
  });

  it('say beside a reading that a later measurement failed, and keep the state of the reading', () => {
    const { found } = page();
    const later = (key: string) => {
      const entry = found.get(key)!;
      return { ...entry, account: { ...entry.account, failure: { cause: 'unreachable', at: NOW } } };
    };
    for (const key of ['usable', 'unusable', 'view', 'checked', 'renewed', 'windows']) {
      expect([key, measurementFailed(found.get(key)!), measurementFailed(later(key))]).toEqual([key, false, true]);
      expect([key, rowState(later(key))]).toEqual([key, rowState(found.get(key)!)]);
      expect(rowState(later(key))).not.toBe('failed');
    }
    expect(measurementFailed(later('broken'))).toBe(false);
  });

  it('says "no data" for a reading without a window, not that it failed', () => {
    const { found } = page();
    const read = found.get('windows')!;
    const empty = { ...read, account: { ...read.account, factors: [] } };
    expect([rowState(empty), measurementFailed(empty)]).toEqual(['no-data', false]);
  });

  it('offer the login a subscription asks for: of a record only, a check where the provider asks for one', () => {
    expect(rowAction(row('a', 'login_needed'))).toBe('login');
    expect(rowAction(row('a', 'check_needed'))).toBe('check');
    expect(rowAction(row('a', 'not_logged_in'))).toBe('login');
    // the own subscription without a token is logged in in its credentials: no button for "not logged in"
    expect(rowAction(row('a', 'not_logged_in', { primary: true }))).toBeNull();
    expect(rowAction(row('a', 'login_needed', { primary: true }))).toBe('login');
    expect(rowAction(row('a', 'renewing'))).toBeNull();
    expect(rowAction(row('a', 'measured'))).toBeNull();
    // another owner's subscription offers no change
    expect(rowAction(row('a', 'not_logged_in', { source: 'shared' }))).toBeNull();
    expect(rowAction(row('a', 'login_needed', { source: 'shared', need: NEED }))).toBeNull();
  });
});

describe('the subscriptions waiting for their owner', () => {
  it('are the listed ones the hub names, the least free first', () => {
    const { found, variant: general, asking } = page();
    // the hub's keys the page lists (the record the browser has not listed yet is left out, as `entries` leaves it
    // out), in the order of the page; the browser adds none of its own
    expect(waiting(found, general, asking).map((entry) => entry.row.key)).toEqual(['refused', 'checked', 'asking']);
    // the summary is read apart from the list: a need that arrived or ended between both reads is the hub's word
    // all the same
    expect(waiting(found, general, ['usable']).map((entry) => entry.row.key)).toEqual(['usable']);
    expect(waiting(found, general, [])).toEqual([]);
  });

  it('are the rows whose status asks when an older hub names none', () => {
    const { found, variant: general } = page();
    expect(waiting(found, general, null).map((entry) => entry.row.key)).toEqual(['refused', 'checked', 'asking']);
  });
});

describe('the figures of the overview', () => {
  it("are the hub's counts, also of one the browser has not listed", () => {
    const { found, variant: general, requests } = page();
    expect(workspaceOf(general)).toMatchObject({
      total: 10,
      counted: 9,
      usable: 3,
      asking: 3,
      headline: { freePercent: 35, accounts: 4 },
      leftOut: { unverifiable: 1, failed: 4, unreadable: 0, 'no-figure': 1 },
    });
    expect(general.total).toBe(12);
    expect(found.size).toBe(11);
    expect(requests).toBe(4);
  });

  it('have no "DFX Workspace" without its section', () => {
    // robustness only, no answer the hub sends (`sections` gives a section for every category of the rows): the page
    // must stand without one all the same
    const summary = parseSummary(unchecked(NOW, variant(NOW, [account('a')], { sections: [] })));
    expect(workspaceOf(summary.general!)).toBeNull();
  });
});

describe('an address of before that names something of the list', () => {
  const to = (query: string) => movedToList(new URLSearchParams(query));

  it('leads to the list with every parameter the list reads', () => {
    expect(to('login=a%20b')).toBe('/subscriptions/all?login=a+b');
    expect(to('waiting=1')).toBe('/subscriptions/all?waiting=1');
    expect(to('sort=least-free')).toBe('/subscriptions/all?sort=least-free');
    expect(to('waiting=1&fable=1')).toBe('/subscriptions/all?waiting=1&fable=1');
    // what only opened a part of the former page is dropped
    expect(to('list=1')).toBe('/subscriptions/all');
    expect(to('list=1&charts=1&login=x')).toBe('/subscriptions/all?login=x');
  });

  it('stays on the overview when it names nothing of the list', () => {
    expect(to('')).toBeNull();
    expect(to('charts=1')).toBeNull();
    expect(to('fable=1')).toBeNull();
    expect(to('charts=1&fable=1')).toBeNull();
  });
});

describe('the orders of the list', () => {
  const ORG_A = '0193002d-0000-7000-8000-00000000000a';
  const ORG_B = '0193002d-0000-7000-8000-00000000000b';
  const reset = (hours: number) => NOW + hours * 3600_000;

  /** Three own subscriptions, one without a figure, two of organizations and one of the pool. */
  function list() {
    const shared = (key: string, org: string | null) =>
      row(key, 'measured', { source: 'shared', use: { pool: org === null, orgs: org === null ? [] : [org] } });
    const rows = [
      row('c-own'),
      row('a-own'),
      row('b-own'),
      row('none', 'logged_in'),
      shared('a-pool', null),
      shared('z-org', ORG_A),
      shared('b-org', ORG_B),
    ];
    const read = (key: string, free: number, at: number) =>
      account(key, {
        measured_at: iso(NOW - 600_000),
        state: 'usable',
        figure: figure(free, true, at),
        factors: [factor('five_hour', 100 - free, at, free)],
        ...(key.endsWith('own') ? {} : { source: 'shared' }),
      });
    const subs = [
      read('c-own', 10, reset(3)),
      read('a-own', 50, reset(2)),
      read('b-own', 90, reset(1)),
      account('none'),
      read('a-pool', 1, reset(0.1)),
      read('z-org', 2, reset(0.2)),
      read('b-org', 3, reset(0.3)),
    ];
    const summary = parseSummary(
      unchecked(
        NOW,
        variant(NOW, subs, {
          orders: {
            least_free: ranked(['a-pool', 'z-org', 'b-org', 'c-own', 'a-own', 'b-own', 'none']),
            usable_again: ranked([['a-pool', 'z-org', 'b-org', 'a-own', 'b-own', 'c-own'], 'none']),
          },
        }),
      ),
    );
    return { found: entries(rows, summary.general!), orders: summary.general!.orders };
  }

  it('put the own ones first in every order, then those of the organizations, the pool last (ADR-703)', () => {
    const { found, orders } = list();
    const word = (key: string) => ({ 'a-own': 'z', 'b-own': 'm', 'c-own': 'a' })[key] ?? 'n';
    const keys = (order: (typeof LIST_ORDERS)[number]) =>
      inOrder([...found.values()], order, orders, (entry) => word(entry.row.key), 'en').map((entry) => entry.row.key);
    const others = ['z-org', 'b-org', 'a-pool'];
    expect(keys('name')).toEqual(['a-own', 'b-own', 'c-own', 'none', ...others]);
    // the hub's rank, one without a figure last also the other way round
    expect(keys('least-free')).toEqual(['c-own', 'a-own', 'b-own', 'none', ...others]);
    expect(keys('most-free')).toEqual(['b-own', 'a-own', 'c-own', 'none', ...others]);
    expect(keys('usable-again')).toEqual(['a-own', 'b-own', 'c-own', 'none', ...others]);
    expect(keys('reset')).toEqual(['b-own', 'a-own', 'c-own', 'none', ...others]);
    expect(keys('state')).toEqual(['c-own', 'b-own', 'none', 'a-own', ...others]);
    // the other way round among the own ones and within each owner; one without a time stays last
    expect(keys('name-desc')).toEqual(['none', 'c-own', 'b-own', 'a-own', ...others]);
    expect(keys('reset-desc')).toEqual(['c-own', 'a-own', 'b-own', 'none', ...others]);
    expect(keys('state-desc')).toEqual(['a-own', 'none', 'b-own', 'c-own', ...others]);
  });

  it('put one the hub ranks nowhere last by its rank, and behind every ranked one the other way round', () => {
    const { found, orders } = list();
    const unranked = { ...orders, leastFree: new Map([...orders.leastFree].filter(([key]) => key !== 'a-own')) };
    const own = (order: (typeof LIST_ORDERS)[number]) =>
      inOrder([...found.values()], order, unranked, () => '', 'en')
        .map((entry) => entry.row.key)
        .slice(0, 4);
    expect(own('least-free')).toEqual(['c-own', 'b-own', 'none', 'a-own']);
    expect(own('most-free')).toEqual(['b-own', 'c-own', 'a-own', 'none']);
  });

  it("put one without the hub's figures by its name, and behind every one with them in an order by figures", () => {
    const { found, orders } = list();
    const listed = [...found.values(), { row: row('aa-new'), account: null }];
    const own = (order: (typeof LIST_ORDERS)[number]) =>
      inOrder(listed, order, orders, (entry) => entry.row.key, 'en')
        .map((entry) => entry.row.key)
        .slice(0, 5);
    expect(own('name')).toEqual(['a-own', 'aa-new', 'b-own', 'c-own', 'none']);
    expect(own('least-free')).toEqual(['c-own', 'a-own', 'b-own', 'none', 'aa-new']);
    for (const order of ['most-free', 'reset', 'reset-desc'] as const)
      expect(own(order).slice(3), order).toEqual(['aa-new', 'none']);
  });

  it('hold at an older hub every row its figures do not, and none of another hub', () => {
    const { found } = list();
    const rows = [...found.values()].map((entry) => entry.row);
    const added = row('added');
    expect(unfigured([...rows, added], true, found)).toEqual([added]);
    expect(unfigured(rows, true, null)).toEqual(rows);
    expect(unfigured([], true, null)).toEqual([]);
    expect(unfigured(null, true, null)).toBeNull();
    expect(unfigured(rows, false, null)).toBeNull();
    const order = [...rows].reverse().sort(alphabetical);
    expect(order.map((one) => one.key)).toEqual(['a-own', 'b-own', 'c-own', 'none', 'z-org', 'b-org', 'a-pool']);
  });

  it('offer the same choices for the waiting ones, "least free" first', () => {
    expect(new Set(WAITING_ORDERS)).toEqual(new Set(LIST_ORDERS));
    expect(LIST_ORDERS[0]).toBe('name');
    expect(WAITING_ORDERS[0]).toBe('least-free');
  });
});

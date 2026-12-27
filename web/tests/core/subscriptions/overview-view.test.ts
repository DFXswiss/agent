// U-WEB-subscriptions (KOR-68, calm pages ADR-796): how "My subscriptions" presents the hub's figures – the hub's order
// "least free first", the one word a row says about its use, the login a row offers, the figures the overview opens
// with, where its former addresses of the list lead and the orders of the list. Every share and count is the hub's, also
// who asks the owner to act (`owner_requests`).
import { describe, expect, it } from 'vitest';
import {
  hubCounts,
  inOrder,
  leastFreeFirst,
  LIST_ORDERS,
  movedToList,
  overviewCounts,
  rowAction,
  rowState,
  waiting,
  WAITING_ORDERS,
  waitingPlaces,
} from '../../../src/core/subscriptions/overview-view';
import type { Status, SubscriptionRow } from '../../../src/core/subscriptions/subscriptions';
import { entries, parseSummary } from '../../../src/core/subscriptions/summary';
import {
  account,
  asked,
  entry,
  factor,
  figure,
  headline,
  iso,
  part,
  ranked,
  section,
  unchecked,
  variant,
} from './answer';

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
  state: null,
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
    // the browser's row of a record carries no state (`recordRow` sets `state` null for every record); the hub's
    // blocked state of the list (`further_state`: not usable, no binding, no release) is the account's `exhausted`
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
    // ("unmeasured") and never held
    account('refused', { state: 'exhausted', release: null, figure: figure(0, false, null) }),
    // the platform renews a login that ends soon; its reading is usable
    usable('renewed', 50),
    // counted by the hub, not listed by the browser yet
    account('unlisted', { category: 'view' }),
    // after every record (the hub's rows: records, then token files): a token file no device has read, not readable,
    // as the hub sends it (`file_row`): no reading, no figure, its part "unmeasured"; its row is the browser's
    // (`operatorRow`): it asks for a login by its status, without a need
    account('operator:file', { source: 'operator', state: 'usable', entry: entry('file', { readable: false }) }),
  ];
  // the sections as the hub's `totals` gives them for these rows: "DFX Workspace" with the parts of its eleven rows -
  // a figure of usable (60), unusable (0), checked (30) and renewed (50), so the headline 35 % of 4; ten counted (all
  // but the one it does not verify), four usable (usable, checked, renewed and the token file); no release -, and
  // "View only" with the 90 % of view and the unlisted one not read
  const parts = (keys: readonly string[]) =>
    keys.map((key) => {
      const found = subs.find((sub) => sub.key === key)!;
      if (found.verdict !== 'verified') return part(key, null, 'unverifiable');
      if (found.measured_at === null) return part(key, null, 'unmeasured');
      const share = (found.figure as { free_percent: number } | null)?.free_percent ?? null;
      return share === null ? part(key, null, 'no-figure') : part(key, share);
    });
  const own = subs.filter((found) => found.category !== 'view').map((found) => String(found.key));
  const workspace = section('workspace', parts(own), {
    headline: headline(35, 4, NOW - 600_000),
    counted: 10,
    usable: 4,
    unverifiable: 1,
  });
  const view = section('view', parts(['view', 'unlisted']), { headline: headline(90, 1, NOW - 600_000), view_only: 2 });
  // the hub's orders: "least free" by the figure ascending, one without a figure last; "usable again" the usable
  // ones first, then the ones not usable without a known time, then the ones without a figure (`orders`)
  const unfigured = ['broken', 'asking', 'renewing', 'windows', 'new', 'unlisted', 'operator:file'];
  // the hub's `owner_requests` in the order of its rows (own records, token files): every own record it verifies
  // whose need names a blocker - also the one the browser has not listed yet - and the token file that cannot be read
  const summary = parseSummary(
    asked(
      NOW,
      ['asking', 'checked', 'refused', 'unlisted', 'operator:file'],
      variant(NOW, subs, {
        sections: [workspace, view],
        orders: {
          least_free: ranked([['unusable', 'refused'], 'checked', 'renewed', 'usable', 'view', unfigured]),
          usable_again: ranked([['usable', 'view', 'checked', 'renewed'], ['unusable', 'refused'], unfigured]),
        },
      }),
    ),
  );
  return { found: entries(rows, summary.general!), variant: summary.general!, asking: summary.asking };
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
      'operator:file',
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
    expect(state('new')).toBe('not-measured');
    // a token file no device has read asks for a login by its status (no need, no figure): before the branch of
    // `asksOwner` it said "not measured yet"
    expect(state('operator:file')).toBe('needs');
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
    // a token file is replaced by the operator on the device; another owner's subscription offers no change
    expect(rowAction(row('a', 'login_needed', { source: 'operator' }))).toBeNull();
    expect(rowAction(row('a', 'not_logged_in', { source: 'shared' }))).toBeNull();
  });
});

describe('the subscriptions waiting for their owner', () => {
  it('are the listed ones the hub names, the least free first', () => {
    const { found, variant: general, asking } = page();
    // the hub's keys the page lists (the record the browser has not listed yet is left out, as `entries` leaves it
    // out), in the order of the page; the browser adds none of its own
    expect(waiting(found, general, asking).map((entry) => entry.row.key)).toEqual([
      'refused',
      'checked',
      'asking',
      'operator:file',
    ]);
    // the summary is read apart from the list: a need that arrived or ended between both reads is the hub's word
    // all the same
    expect(waiting(found, general, ['usable']).map((entry) => entry.row.key)).toEqual(['usable']);
    expect(waiting(found, general, [])).toEqual([]);
  });

  it('are the rows whose status asks when an older hub names none', () => {
    const { found, variant: general } = page();
    expect(waiting(found, general, null).map((entry) => entry.row.key)).toEqual([
      'refused',
      'checked',
      'asking',
      'operator:file',
    ]);
  });
});

describe('the places of what waits for the reader', () => {
  it("is the hub's number for everybody but an admin", () => {
    expect(waitingPlaces(3, ['a'], false, true)).toEqual({ own: 3, orgs: false });
    // before the number is read: the keys of the figures
    expect(waitingPlaces(0, ['a', 'b'], false, false)).toEqual({ own: 2, orgs: false });
    expect(waitingPlaces(0, null, false, true)).toEqual({ own: 0, orgs: false });
  });

  it("splits it for an admin: the keys of the figures are the own ones, more than them are an organization's", () => {
    expect(waitingPlaces(3, ['a', 'b'], true, true)).toEqual({ own: 2, orgs: true });
    expect(waitingPlaces(2, ['a', 'b'], true, true)).toEqual({ own: 2, orgs: false });
    expect(waitingPlaces(1, [], true, true)).toEqual({ own: 0, orgs: true });
    expect(waitingPlaces(0, ['a'], true, true)).toEqual({ own: 1, orgs: false });
  });

  it('names both places to an admin while the figures name none, and nothing before they were read', () => {
    expect(waitingPlaces(2, null, true, true)).toEqual({ own: 2, orgs: true });
    expect(waitingPlaces(0, null, true, true)).toEqual({ own: 0, orgs: false });
    expect(waitingPlaces(2, null, true, false)).toEqual({ own: 0, orgs: false });
  });
});

describe('the figures of the overview', () => {
  it("are the hub's totals of DFX Workspace, the listed subscriptions and who asks the owner to act", () => {
    const { found, variant: general, asking } = page();
    const counts = overviewCounts(found, general, asking);
    expect(counts.all).toBe(12);
    expect(counts.workspace).toMatchObject({ counted: 10, usable: 4, headline: { freePercent: 35 } });
    // one only to look at is listed; the one the browser has not listed yet is not counted
    expect(counts.view).toBe(1);
    // "Action needed" is the number of the waiting list's entries, whatever the hub names
    expect(counts.asking).toBe(4);
    for (const keys of [asking, ['usable'], [], null]) {
      expect(overviewCounts(found, general, keys).asking).toBe(waiting(found, general, keys).length);
    }
    expect(overviewCounts(found, general, ['usable']).asking).toBe(1);
  });

  it('has neither a total nor a count without the sections', () => {
    // robustness only, no answer the hub sends (`sections` gives a section for every category of the rows): the page
    // must stand without one all the same
    const summary = parseSummary(unchecked(NOW, variant(NOW, [account('a')], { sections: [] })));
    const found = entries([row('a')], summary.general!);
    expect(overviewCounts(found, summary.general!, summary.asking)).toEqual({
      all: 1,
      workspace: null,
      view: 0,
      asking: 0,
    });
  });
});

describe('the figures of the overview from the summary alone', () => {
  it("are the hub's: every subscription it names, its totals and its number of the waiting ones", () => {
    const { variant: general } = page();
    const counts = hubCounts(general, 7);
    // also the one the browser has not listed: the page reads no list and leaves none out
    expect(counts.all).toBe(general.accounts.length);
    expect(counts.all).toBe(13);
    expect(counts.workspace).toMatchObject({ counted: 10, usable: 4, headline: { freePercent: 35 } });
    expect(counts.view).toBe(2);
    expect(counts.asking).toBe(7);
  });

  it('stand without the sections', () => {
    const summary = parseSummary(unchecked(NOW, variant(NOW, [account('a')], { sections: [] })));
    expect(hubCounts(summary.general!, 0)).toEqual({ all: 1, workspace: null, view: 0, asking: 0 });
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
  });

  it('offer the same choices for the waiting ones, "least free" first', () => {
    expect(new Set(WAITING_ORDERS)).toEqual(new Set(LIST_ORDERS));
    expect(LIST_ORDERS[0]).toBe('name');
    expect(WAITING_ORDERS[0]).toBe('least-free');
  });
});

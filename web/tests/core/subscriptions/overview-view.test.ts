// U-WEB-subscriptions (KOR-68, calm pages ADR-796): how the landing page of "My subscriptions" presents the hub's
// figures – the hub's order "least free first", the one word a row says about its use, the login a row offers and the
// figures the page opens with. Every share and count is the hub's, also who asks the owner to act (`owner_requests`).
import { describe, expect, it } from 'vitest';
import {
  leastFreeFirst,
  measurementFailed,
  overviewCounts,
  rowAction,
  rowState,
  waiting,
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
    // ("failed") and never held
    account('refused', { state: 'exhausted', release: null, figure: figure(0, false, null) }),
    // the platform renews a login that ends soon; its reading is usable
    usable('renewed', 50),
    // counted by the hub, not listed by the browser yet
    account('unlisted', { category: 'view' }),
    // after every record (the hub's rows: records, then token files): a token file no device has read, not readable,
    // as the hub sends it (`file_row`): no reading, no figure, its part "failed"; its row is the browser's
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
      if (found.measured_at === null) return part(key, null, 'failed');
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
    expect(state('new')).toBe('failed');
    // a token file no device has read asks for a login by its status (no need, no figure): before the branch of
    // `asksOwner` it said only that it has no reading
    expect(state('operator:file')).toBe('needs');
  });

  it('say that a measurement failed on every row without a reading, never on one that does not verify', () => {
    const { found } = page();
    const failed = [...found.values()].filter(measurementFailed).map((entry) => entry.row.key);
    // also beside a login it asks for and beside 0 % of one the provider refused before any reading
    expect(failed.sort()).toEqual(['asking', 'new', 'operator:file', 'refused', 'renewing']);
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

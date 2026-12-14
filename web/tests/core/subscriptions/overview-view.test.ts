// U-WEB-subscriptions (KOR-68, calm pages ADR-796): how the landing page of "My subscriptions" presents the hub's
// figures – the hub's order "least free first", the one word a row says about its use, the login a row offers and the
// figures the page opens with. Every share and count is the hub's, also who asks the owner to act (`owner_requests`).
import { describe, expect, it } from 'vitest';
import {
  leastFreeFirst,
  overviewCounts,
  rowAction,
  rowState,
  waiting,
} from '../../../src/core/subscriptions/overview-view';
import type { Status, SubscriptionRow } from '../../../src/core/subscriptions/subscriptions';
import { entries, parseSummary } from '../../../src/core/subscriptions/summary';
import { account, answer, asked, entry, factor, figure, headline, iso, part, ranked, section, variant } from './answer';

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
  const subs = [
    account('usable', { figure: figure(60, true, NOW) }),
    account('unusable', { figure: figure(0, false, null) }),
    account('view', { category: 'view', figure: figure(90, true, NOW) }),
    account('broken', { verdict: 'unverifiable', figure: figure(50, true) }),
    account('asking'),
    account('renewing'),
    account('windows', { factors: [factor('five_hour', 10, NOW, 90)] }),
    account('new'),
    account('checked', { figure: figure(30, true) }),
    // as the hub sends one the provider refused before any reading: no reading (so no used-up window), not usable
    // without a release, the figure 0 % (`account_free` of an exhausted one), but no part of the headline
    // ("unmeasured") and never held
    account('refused', { state: 'exhausted', release: null, figure: figure(0, false, null) }),
    // the platform renews a login that ends soon; its reading is usable
    account('renewed', {
      measured_at: iso(NOW),
      state: 'usable',
      figure: figure(50, true, NOW + 3600_000),
      factors: [factor('five_hour', 50, NOW + 3600_000, 50)],
    }),
    // counted by the hub, not listed by the browser yet
    account('unlisted', { category: 'view' }),
    // after every record (the hub's rows: records, then token files): a token file no device has read, not readable,
    // as the hub sends it (`file_row`): no reading, no figure, its part "unmeasured"; its row is the browser's
    // (`operatorRow`): it asks for a login by its status, without a need
    account('operator:file', { source: 'operator', state: 'usable', entry: entry('file', { readable: false }) }),
  ];
  const workspace = section(
    'workspace',
    subs
      .filter((found) => found.category !== 'view')
      .map((found) =>
        found.key === 'refused' || found.key === 'operator:file'
          ? part(String(found.key), null, 'unmeasured')
          : found.key === 'renewed'
            ? part('renewed', 50)
            : part(String(found.key), 10),
      ),
    { headline: headline(41.5, 3, NOW), counted: 6, usable: 2, next_release: null },
  );
  const view = section('view', [part('view', 90), part('unlisted', null, 'unmeasured')]);
  // the hub's `owner_requests` in the order of its rows (own records, token files): every own record it verifies
  // whose need names a blocker - also the one the browser has not listed yet - and the token file that cannot be read
  const summary = parseSummary(
    asked(
      NOW,
      ['asking', 'checked', 'refused', 'unlisted', 'operator:file'],
      variant(NOW, subs, {
        sections: [workspace, view],
        orders: {
          least_free: ranked(['unusable', ['usable', 'view'], 'checked']),
          usable_again: ranked([]),
        },
      }),
    ),
  );
  return { found: entries(rows, summary.general!), variant: summary.general!, asking: summary.asking };
}

describe('the rows of the overview', () => {
  it("come in the hub's order, the least free first, by name within one rank and the unranked ones last", () => {
    const { found, variant: general } = page();
    expect(leastFreeFirst(found, general).map((entry) => entry.row.key)).toEqual([
      'unusable',
      'usable',
      'view',
      'checked',
      'asking',
      'broken',
      'operator:file',
      'new',
      'refused',
      'renewed',
      'renewing',
      'windows',
    ]);
  });

  it('say in one word whether a subscription can be used', () => {
    const { found } = page();
    const state = (key: string) => rowState(found.get(key)!);
    expect(state('usable')).toBe('usable');
    expect(state('unusable')).toBe('unusable');
    expect(state('view')).toBe('view');
    // never usable, whatever the hub's figure says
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
      'checked',
      'asking',
      'operator:file',
      'refused',
    ]);
    // the summary is read apart from the list: a need that arrived or ended between both reads is the hub's word
    // all the same
    expect(waiting(found, general, ['usable']).map((entry) => entry.row.key)).toEqual(['usable']);
    expect(waiting(found, general, [])).toEqual([]);
  });

  it('are the rows whose status asks when an older hub names none', () => {
    const { found, variant: general } = page();
    expect(waiting(found, general, null).map((entry) => entry.row.key)).toEqual([
      'checked',
      'asking',
      'operator:file',
      'refused',
    ]);
  });
});

describe('the figures of the overview', () => {
  it("are the hub's totals of DFX Workspace, the listed subscriptions and who asks the owner to act", () => {
    const { found, variant: general, asking } = page();
    const counts = overviewCounts(found, general, asking);
    expect(counts.all).toBe(12);
    expect(counts.workspace).toMatchObject({ counted: 6, usable: 2, headline: { freePercent: 41.5 } });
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
    const summary = parseSummary(answer(NOW, variant(NOW, [account('a')])));
    const found = entries([row('a')], summary.general!);
    expect(overviewCounts(found, summary.general!, summary.asking)).toEqual({
      all: 1,
      workspace: null,
      view: 0,
      asking: 0,
    });
  });
});

// U-WEB-subscriptions (KOR-69, calm pages ADR-796): how "Manage subscriptions" presents the user's subscriptions –
// which ones need a login, the order "needs attention first", the uses in a word each and the counts the page
// opens with.
import { describe, expect, it } from 'vitest';
import type { Subscription, SubscriptionStatus } from '../../../src/core/credentials/subscriptions';
import {
  attention,
  MANAGE_STATUSES,
  manageCounts,
  needsLogin,
  shortList,
  USE_KINDS,
  usesOf,
} from '../../../src/core/subscriptions/manage-view';

const sub = (id: string, status: SubscriptionStatus, extra: Partial<Subscription> = {}): Subscription => ({
  id,
  provider: 'claude',
  ownSessions: false,
  plainLogin: false,
  status,
  code: null,
  name: id,
  note: null,
  email: null,
  use: { pool: false, orgs: [] },
  reading: null,
  failure: null,
  mailbox: null,
  ...extra,
});

describe('the subscriptions that need attention', () => {
  it('asks for a login where there is no token or the provider no longer reads it', () => {
    expect(MANAGE_STATUSES.filter(needsLogin)).toEqual(['login_needed', 'not_logged_in']);
  });

  it('orders them first: a login, then the unverified ones, then the logged-in ones in the order given', () => {
    const items = [
      sub('a', 'logged_in'),
      sub('b', 'unchecked'),
      sub('c', 'not_logged_in'),
      sub('d', 'logged_in'),
      sub('e', 'unverifiable'),
      sub('f', 'login_needed'),
    ];
    expect([...items].sort(attention).map((item) => item.id)).toEqual(['f', 'c', 'e', 'b', 'a', 'd']);
    expect(MANAGE_STATUSES).toEqual(['login_needed', 'not_logged_in', 'unverifiable', 'unchecked', 'logged_in']);
  });
});

describe('the short list', () => {
  const rows = ['a', 'b', 'c', 'd'].map((id) => ({ item: sub(id, 'logged_in') }));
  const short = (open: string[], room: number) => {
    const { shown, limit } = shortList(rows, new Set(open), room);
    return [shown.map((row) => row.item.id).join(''), limit];
  };

  it('shows the first rows, and one with an open form in place of the last one without', () => {
    expect(short([], 2)).toEqual(['ab', 2]);
    expect(short(['a'], 2)).toEqual(['ab', 2]);
    expect(short(['d'], 2)).toEqual(['ad', 2]);
    expect(short(['d'], 9)).toEqual(['abcd', 9]);
    // one that is no longer listed takes no room
    expect(short(['gone'], 2)).toEqual(['ab', 2]);
  });

  it('is longer than its room only by open forms', () => {
    expect(short([], 0)).toEqual(['', 0]);
    expect(short(['b', 'd'], 0)).toEqual(['bd', 2]);
    expect(short(['b', 'c', 'd'], 2)).toEqual(['bcd', 3]);
  });
});

describe('the use of a subscription', () => {
  it('is the own sessions, shared with sessions, only measured, or unknown for a record that does not open', () => {
    const uses = (extra: Partial<Subscription> = {}) => usesOf(sub('a', 'logged_in', extra));
    expect(uses({ ownSessions: true })).toEqual(['own']);
    expect(uses({ use: { pool: true, orgs: [] } })).toEqual(['shared']);
    expect(uses({ use: { pool: false, orgs: ['org'] } })).toEqual(['shared']);
    // both at once: the own sessions are a use like the others
    expect(uses({ ownSessions: true, use: { pool: true, orgs: [] } })).toEqual(['own', 'shared']);
    expect(uses()).toEqual(['measure']);
    expect(uses({ use: null })).toEqual([]);
    expect(uses({ ownSessions: true, use: null })).toEqual([]);
    expect(USE_KINDS).toEqual(['own', 'shared', 'measure']);
  });
});

describe('the counts of the page', () => {
  it('counts all and, per status, the rows that carry exactly that status (rule E-58: no rule of the page)', () => {
    const items = [
      sub('a', 'logged_in', { ownSessions: true }),
      sub('b', 'login_needed', { use: { pool: true, orgs: [] } }),
      sub('c', 'not_logged_in'),
      sub('d', 'unverifiable', { use: null }),
      sub('e', 'unchecked', { use: null }),
      sub('f', 'logged_in'),
    ];
    expect(manageCounts(items)).toEqual({
      all: 6,
      status: { login_needed: 1, not_logged_in: 1, unverifiable: 1, unchecked: 1, logged_in: 2 },
    });
    expect(manageCounts([])).toEqual({
      all: 0,
      status: { login_needed: 0, not_logged_in: 0, unverifiable: 0, unchecked: 0, logged_in: 0 },
    });
  });
});

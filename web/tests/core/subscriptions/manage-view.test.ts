// U-WEB-subscriptions (KOR-69, calm pages ADR-796): how "Manage subscriptions" presents the user's subscriptions –
// which ones need a login, the order "needs attention first" of the full list and the use in one word.
import { describe, expect, it } from 'vitest';
import type { Subscription, SubscriptionStatus } from '../../../src/core/credentials/subscriptions';
import {
  attention,
  MANAGE_STATUSES,
  needsLogin,
  shortList,
  USE_KINDS,
  kindOfUse,
} from '../../../src/core/subscriptions/manage-view';

const sub = (id: string, status: SubscriptionStatus, extra: Partial<Subscription> = {}): Subscription => ({
  id,
  provider: 'claude',
  primary: false,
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
  const ME = 'user';

  it('is the own sessions, shared or both, only measured, or unknown for a record that does not open', () => {
    expect(kindOfUse(sub('a', 'logged_in', { primary: true, use: null }), ME)).toBe('own');
    expect(kindOfUse(sub('a', 'logged_in', { use: { pool: true, orgs: [] } }), ME)).toBe('shared');
    expect(kindOfUse(sub('a', 'logged_in', { use: { pool: false, orgs: ['org'] } }), ME)).toBe('shared');
    expect(kindOfUse(sub('a', 'logged_in'), ME)).toBe('measure');
    expect(kindOfUse(sub('a', 'unverifiable', { use: null }), ME)).toBeNull();
    // a use that names the person itself is the one for the own sessions, never an organization
    const named = (user: string | null, pool: boolean, ...orgs: string[]) =>
      kindOfUse(sub('a', 'logged_in', { use: { pool, orgs } }), user);
    expect(named(ME, false, ME)).toBe('own');
    expect(named(ME, false, ME, 'org')).toBe('own-shared');
    expect(named(ME, true, ME)).toBe('own-shared');
    expect(USE_KINDS).toEqual(['own', 'own-shared', 'shared', 'measure']);
  });
});

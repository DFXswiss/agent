// U-WEB-core-pull-filters (ADR-1516 sections 6, 9 and 11): what the two filters of the one page "Pull Requests" say in
// an address (`core/pulls/filters.ts`): "All" has a value of its own, an absent, empty or unknown value names none, and
// the addresses of something that promises every pull request name both filters.
import { describe, expect, it } from 'vitest';
import {
  ALL,
  DEFAULT_AGE,
  DEFAULT_PERSON,
  everythingQuery,
  HIDDEN,
  isGroup,
  namedAge,
  namedPerson,
  NOBODY,
  withEverything,
} from '../../../src/core/pulls/filters';
import { createStore } from '../../../src/core/store/store';

const ID = '0190f000-0000-7000-8000-0000000000e1';

describe('the filters of the pull requests in the address', () => {
  it('starts with the own pull requests older than 24 hours', () => {
    expect([DEFAULT_PERSON, DEFAULT_AGE, ALL]).toEqual(['mine', '24h', 'all']);
  });

  it('reads a person: all, mine, an ID in lower case, the two groups without one, and nothing else', () => {
    expect(['all', 'mine', ID, ID.toUpperCase()].map(namedPerson)).toEqual(['', 'mine', ID, ID]);
    expect([NOBODY, HIDDEN]).toEqual(['none', 'hidden']);
    expect([NOBODY, HIDDEN].map(namedPerson)).toEqual([NOBODY, HIDDEN]);
    expect([NOBODY, HIDDEN, 'mine', ID, ''].map(isGroup)).toEqual([true, true, false, false, false]);
    expect(['', 'nobody', 'ALL', `${ID}0`].map(namedPerson)).toEqual([null, null, null, null]);
  });

  it('reads an age: all, the three choices and the former stale, and nothing else', () => {
    expect(['all', '24h', '3d', '7d', 'stale'].map(namedAge)).toEqual(['', '24h', '3d', '7d', '24h']);
    expect(['', '30d', 'ALL'].map(namedAge)).toEqual([null, null, null]);
  });

  it('fills only the filters an address does not name, the age only on a page that has one', () => {
    expect(withEverything('', true)).toBe('?person=all&age=all');
    expect(withEverything('', false)).toBe('?person=all');
    expect(withEverything('?person=mine&state=red', true)).toBe('?person=mine&state=red&age=all');
    expect(withEverything('?age=stale', true)).toBe('?age=stale&person=all');
    expect(withEverything('?person=&age=30d', true)).toBe('?person=all&age=all');
  });

  it('adds to a link what the switches of the hub know', () => {
    const store = createStore();
    const set = (features: Record<string, boolean>) =>
      store.update('config', (config) => ({ ...config, config: { ...config.config, features } as never }));
    expect(everythingQuery(store.getState())).toBe('');
    set({ pulls_one_page: false, pulls_age_filter: true });
    expect(everythingQuery(store.getState())).toBe('');
    set({ pulls_one_page: true, pulls_age_filter: false });
    expect(everythingQuery(store.getState())).toBe('?person=all');
    set({ pulls_one_page: true, pulls_age_filter: true });
    expect(everythingQuery(store.getState())).toBe('?person=all&age=all');
  });
});

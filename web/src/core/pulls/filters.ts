// The two filters at the top of the one page "Pull Requests" (`/o/:org/pulls`, ADR-1516 sections 6, 9 and 11) in the
// address: the responsible person (`person`) and the age (`age`). This is the one place that says what an address
// chooses:
//
// - a value names a choice: `all` everyone or every age, `mine` or a user ID, and `24h`, `3d`, `7d` (the former `stale`
//   reads as `24h`). `all` is a value of the address only: the reads send no `person` and no `age` for it.
// - an absent, empty or unknown value names none. The one page then takes its default, the person's own pull requests
//   (`DEFAULT_PERSON`) older than 24 hours (`DEFAULT_AGE`), each filter for itself; every other page shows all. An
//   address of the one page that leads to the numbers per person (`#people`) or names "No task" (`otask=none`) starts
//   with everyone instead of the person's own (`ui/screens/open-pulls/filters.ts`).
//
// A link that promises more than the default names both filters (`everythingQuery`, `withEverything`).
import type { StoreState } from '../store/store';
import { pullsAgeFilterActive, pullsOnePageOn } from '../work/features';
import { AGE_KEY, type AgeChoice, ageOf } from './age';

/** The key of the responsible person in the address, the same on every page of the pull requests. */
export const PERSON_KEY = 'person';
/** The value of either key for "All", named so that the default of the one page does not apply. */
export const ALL = 'all';
/** The person of the reader. */
export const MINE = 'mine';

/** What the one page shows while the address names no person and no age. */
export const DEFAULT_PERSON = MINE;
export const DEFAULT_AGE: AgeChoice = '24h';

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The person a value of the address names: '' for "All", `mine` or a user ID, null when it names none. */
export function namedPerson(value: string): string | null {
  if (value === ALL) return '';
  if (value === MINE) return MINE;
  return UUID_RE.test(value) ? value.toLowerCase() : null;
}

/** The age a value of the address names: '' for "All" or a choice, null when it names none. */
export const namedAge = (value: string): '' | AgeChoice | null => (value === ALL ? '' : ageOf(value));

/** The query `search` (`?a=b` or '') in which each of the two filters it does not name is `all`: the address of
 *  something that promises everything. With `aged` false the page has no age filter and the query gets no age. */
export function withEverything(search: string, aged: boolean): string {
  const query = new URLSearchParams(search.replace(/^\?/, ''));
  if (namedPerson(query.get(PERSON_KEY) ?? '') === null) query.set(PERSON_KEY, ALL);
  if (aged && namedAge(query.get(AGE_KEY) ?? '') === null) query.set(AGE_KEY, ALL);
  return `?${query.toString()}`;
}

/** What a link to the one page adds to its address to show every pull request; '' while the hub has the one page off,
 *  whose pages of before show all without it. */
export const everythingQuery = (state: StoreState): string =>
  pullsOnePageOn(state) ? withEverything('', pullsAgeFilterActive(state)) : '';

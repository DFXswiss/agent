// The state of a calm sub-page in its address (ADR-796, C4 and C5), so a link leads to the same view: the order
// (`?sort=`), every filter under its own key and an opened detail stand in the query. The search text stands in the
// fragment (`#q=…`, decision D-796-4): it usually is part of a sealed name, and a browser never sends the fragment,
// while a query would reach the hub on a reload. The text of a query of the query language (`#query=…`, ADR-906
// section 6, WM-11) names sealed names and title words as well, so it stands in the fragment too (`FRAGMENT_KEYS`).
// Only the two parts of the address are computed here; the hooks of `ui/calm/useQuery.ts` read and write them through
// the router.
import type { Locale } from '../i18n/locale';

/** The key of the search text (in the fragment) and of the order (in the query) of a sub-page. */
export const SEARCH_KEY = 'q';
export const SORT_KEY = 'sort';
/** The key of the text of a query of the query language (in the fragment; the task overview, WM-11). */
export const QUERY_TEXT_KEY = 'query';
/** The keys whose values stand in the fragment, never in the query: texts that may hold sealed names. */
export const FRAGMENT_KEYS: ReadonlySet<string> = new Set([SEARCH_KEY, QUERY_TEXT_KEY]);

/** The query (`?a=b`, or '') and the fragment (`#q=text`, or '') of an address. */
export interface AddressParts {
  readonly search: string;
  readonly hash: string;
}

const params = (text: string): URLSearchParams => new URLSearchParams(text.replace(/^[?#]/, ''));
const written = (mark: string, values: URLSearchParams): string => {
  const text = values.toString();
  return text === '' ? '' : `${mark}${text}`;
};

/** Changes of an address, any number of keys at once: null or an empty text removes a key, a key not named stays. */
export type AddressChanges = Readonly<Record<string, string | null>>;

/** A copy of `values` with `changes` applied: null or an empty text removes its key, every other key stays. */
export function withQuery(values: URLSearchParams, changes: AddressChanges): URLSearchParams {
  const next = new URLSearchParams(values);
  for (const [key, value] of Object.entries(changes)) {
    if (value === null || value === '') next.delete(key);
    else next.set(key, value);
  }
  return next;
}

/** The value of each of `keys` in an address ('' when it is not set): the texts of `FRAGMENT_KEYS` from the fragment,
 *  every other key from the query. */
export function readAddress(address: AddressParts, keys: readonly string[]): Record<string, string> {
  const query = params(address.search);
  const fragment = params(address.hash);
  return Object.fromEntries(keys.map((key) => [key, (FRAGMENT_KEYS.has(key) ? fragment : query).get(key) ?? '']));
}

/** The parts of an address with `changes` applied (null or '' removes a key): the texts of `FRAGMENT_KEYS` go to the
 *  fragment, every other key to the query; what else stands in either part stays. */
export function withAddress(address: AddressParts, changes: AddressChanges): AddressParts {
  const inFragment = Object.entries(changes).filter(([key]) => FRAGMENT_KEYS.has(key));
  const inQuery = Object.entries(changes).filter(([key]) => !FRAGMENT_KEYS.has(key));
  return {
    search: written('?', withQuery(params(address.search), Object.fromEntries(inQuery))),
    hash: written('#', withQuery(params(address.hash), Object.fromEntries(inFragment))),
  };
}

/** The address `to` (a path, with or without a query and a fragment) with `changes` applied: a link that takes the
 *  chosen filters along. */
export function addressWith(to: string, changes: AddressChanges): string {
  const [, path, search = '', hash = ''] = /^([^?#]*)(\?[^#]*)?(#.*)?$/s.exec(to)!;
  const next = withAddress({ search, hash }, changes);
  return `${path!}${next.search}${next.hash}`;
}

/** Those of `keys` that have a value, in their order. */
export function activeKeys(values: Readonly<Record<string, string>>, keys: readonly string[]): string[] {
  return keys.filter((key) => (values[key] ?? '') !== '');
}

/** Whether `text` contains the search `query` (trimmed, without case, anywhere); an empty search matches all. */
export function searchMatches(text: string, query: string, locale: Locale): boolean {
  return text.toLocaleLowerCase(locale).includes(query.trim().toLocaleLowerCase(locale));
}

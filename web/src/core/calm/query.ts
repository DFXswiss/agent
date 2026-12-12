// The state of a calm sub-page in its address (ADR-796, C4 and C5), so a link leads to the same view: the order
// (`?sort=`), every filter under its own key and an opened detail stand in the query. The search text stands in the
// fragment (`#q=…`, decision D-796-4): it usually is part of a sealed name, and a browser never sends the fragment,
// while a query would reach the hub on a reload. Only the two parts of the address are computed here; the hooks of
// `ui/calm/useQuery.ts` read and write them through the router.
import type { Locale } from '../i18n/locale';

/** The key of the search text (in the fragment) and of the order (in the query) of a sub-page. */
export const SEARCH_KEY = 'q';
export const SORT_KEY = 'sort';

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

/** The value of each of `keys` in an address ('' when it is not set): the search text from the fragment, every other
 *  key from the query. */
export function readAddress(address: AddressParts, keys: readonly string[]): Record<string, string> {
  const query = params(address.search);
  const fragment = params(address.hash);
  return Object.fromEntries(keys.map((key) => [key, (key === SEARCH_KEY ? fragment : query).get(key) ?? '']));
}

/** The parts of an address with `changes` applied (null or '' removes a key): the search text goes to the fragment,
 *  every other key to the query; what else stands in either part stays. */
export function withAddress(address: AddressParts, changes: AddressChanges): AddressParts {
  const { [SEARCH_KEY]: text, ...rest } = changes;
  return {
    search: written('?', withQuery(params(address.search), rest)),
    hash: written(
      '#',
      text === undefined ? params(address.hash) : withQuery(params(address.hash), { [SEARCH_KEY]: text }),
    ),
  };
}

/** Those of `keys` that have a value, in their order. */
export function activeKeys(values: Readonly<Record<string, string>>, keys: readonly string[]): string[] {
  return keys.filter((key) => (values[key] ?? '') !== '');
}

/** Whether `text` contains the search `query` (trimmed, without case, anywhere); an empty search matches all. */
export function searchMatches(text: string, query: string, locale: Locale): boolean {
  return text.toLocaleLowerCase(locale).includes(query.trim().toLocaleLowerCase(locale));
}

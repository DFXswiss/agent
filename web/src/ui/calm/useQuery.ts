// The state of a calm sub-page in its address (ADR-796, C4 and C5), read and written through the router: one value
// under a key (the order, an opened detail) and the search with the filters of a filter bar. The search text (`q`)
// stands in the fragment, which a browser never sends, every other key in the query (`core/calm/query.ts`). Every
// change replaces the history entry, so "back" leaves the page instead of undoing one keystroke of a search.
import { useCallback, useMemo } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { activeKeys, readAddress, withAddress } from '../../core/calm/query';

type Changes = Readonly<Record<string, string | null>>;

/** The query and the fragment of the address, and a writer of changes to them (null or '' removes a key). */
function useAddress() {
  const { search, hash } = useLocation();
  const navigate = useNavigate();
  const address = useMemo(() => ({ search, hash }), [search, hash]);
  const write = useCallback(
    // at once, not as a transition (the router's `v7_startTransition`): the address is the state of controlled inputs
    // – a search field, a switch, a choice –, and an input whose value follows its event only later shows the old
    // value for a moment (a checkbox that looks unchanged, a search field that loses what was typed)
    (changes: Changes) => void navigate(withAddress(address, changes), { replace: true, flushSync: true }),
    [address, navigate],
  );
  return [address, write] as const;
}

/** The value of `key` in the address ('' when it is not set) and its setter (null or '' removes the key). */
export function useQueryParam(key: string): readonly [string, (value: string | null) => void] {
  const [address, write] = useAddress();
  const set = useCallback((value: string | null) => write({ [key]: value }), [key, write]);
  return [readAddress(address, [key])[key]!, set];
}

export interface UrlFilters {
  /** The value of every key, '' for one that is not set. */
  readonly values: Readonly<Record<string, string>>;
  /** The keys that have a value. */
  readonly active: readonly string[];
  readonly set: (key: string, value: string) => void;
  /** Removes every one of the keys from the address. */
  readonly reset: () => void;
}

/** The search (`q`) and the filters of a sub-page under `keys` (a stable array, defined at module level or
 *  memoized). */
export function useUrlFilters(keys: readonly string[]): UrlFilters {
  const [address, write] = useAddress();
  const values = useMemo(() => readAddress(address, keys), [address, keys]);
  const set = useCallback((key: string, value: string) => write({ [key]: value }), [write]);
  const reset = useCallback(() => write(Object.fromEntries(keys.map((key) => [key, null]))), [keys, write]);
  return { values, active: activeKeys(values, keys), set, reset };
}

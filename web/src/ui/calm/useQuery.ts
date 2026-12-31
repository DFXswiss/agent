// The state of a calm sub-page in its address (ADR-796, C4 and C5), read and written through the router: one value
// under a key (the order, an opened detail) and the search with the filters of a filter bar. The search text (`q`)
// stands in the fragment, which a browser never sends, every other key in the query (`core/calm/query.ts`). A change
// may name several keys: they are written in one step, so a "Reset" or a saved view never leaves the address half
// changed. A change replaces the history entry by default, so "back" leaves the page instead of undoing one keystroke
// of a search.
import { useCallback, useMemo } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { activeKeys, type AddressChanges, readAddress, withAddress } from '../../core/calm/query';

/**
 * How a change reaches the address: `replace` (the default) replaces the history entry and is applied at once; `push`
 * adds an entry instead, for a step "back" should undo (a saved view that was applied); `effect` replaces the entry
 * without the synchronous update, for a change made from an effect, where React allows none.
 */
export type WriteMode = 'replace' | 'push' | 'effect';

/** Writes changes to the address, every key of one call in one step. */
export type AddressWriter = (changes: AddressChanges, mode?: WriteMode) => void;

/** The query and the fragment of the address, and a writer of changes to them (null or '' removes a key). */
function useAddress() {
  const { search, hash, state } = useLocation() as { search: string; hash: string; state: unknown };
  const navigate = useNavigate();
  const address = useMemo(() => ({ search, hash }), [search, hash]);
  const write = useCallback<AddressWriter>(
    // at once, not as a transition (the router's `v7_startTransition`): the address is the state of controlled inputs
    // – a search field, a switch, a choice –, and an input whose value follows its event only later shows the old
    // value for a moment (a checkbox that looks unchanged, a search field that loses what was typed).
    // What the page was handed in its history entry goes along: it is the same page with another choice
    (changes, mode = 'replace') =>
      void navigate(withAddress(address, changes), { replace: mode !== 'push', flushSync: mode !== 'effect', state }),
    [address, navigate, state],
  );
  return [address, write] as const;
}

/** The value of `key` in the address ('' when it is not set) and its setter (null or '' removes the key; `mode` as
 *  `AddressWriter`'s, `effect` for a change made from an effect). */
export function useQueryParam(key: string): readonly [string, (value: string | null, mode?: WriteMode) => void] {
  const [address, write] = useAddress();
  const set = useCallback((value: string | null, mode?: WriteMode) => write({ [key]: value }, mode), [key, write]);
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
  /** Writes several keys in one change of the address (also keys beyond `keys`; null or '' removes one). */
  readonly write: AddressWriter;
}

/** The search (`q`) and the filters of a sub-page under `keys` (a stable array, defined at module level or
 *  memoized). */
export function useUrlFilters(keys: readonly string[]): UrlFilters {
  const [address, write] = useAddress();
  const values = useMemo(() => readAddress(address, keys), [address, keys]);
  const set = useCallback((key: string, value: string) => write({ [key]: value }), [write]);
  const reset = useCallback(() => write(Object.fromEntries(keys.map((key) => [key, null]))), [keys, write]);
  return { values, active: activeKeys(values, keys), set, reset, write };
}

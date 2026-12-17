// The locks of the collapsible monitoring sections for React (`core/calm/collapse.ts`): `AppCollapseLocks` gives the
// app those of the signed-in user in this browser's preferences (`App`), a test may give others
// (`CollapseLocksProvider`). Outside them and without a signed-in user there are none, and a section shows no lock.
import { createContext, type ReactNode, useContext, useEffect, useMemo, useSyncExternalStore } from 'react';
import { collapseLocksKey, type Prefs } from '../../core/account/prefs';
import { type CollapseLocks, type Pin, prefsCollapseLocks } from '../../core/calm/collapse';
import type { Store } from '../../core/store';
import { useStore } from '../hooks/useStore';

const CollapseLocksContext = createContext<CollapseLocks | null>(null);

/** Gives the sections below these locks. */
export const CollapseLocksProvider = CollapseLocksContext.Provider;

/** The locks of the sections of this page, null where there are none. */
export function useCollapseLocks(): CollapseLocks | null {
  return useContext(CollapseLocksContext);
}

/** The locks of the signed-in user of `store` in `prefs`, followed across the tabs of this browser. */
export function AppCollapseLocks({
  store,
  prefs,
  children,
}: {
  readonly store: Store;
  readonly prefs: Pick<Prefs, 'collapseLocks' | 'setCollapseLocks' | 'onCollapseLocks' | 'collapseLocksChanged'>;
  readonly children: ReactNode;
}) {
  const userId = useStore((state) => state.me.userId, store);
  const locks = useMemo(() => (userId === null ? null : prefsCollapseLocks(prefs, userId)), [prefs, userId]);
  // a lock set in another tab of this browser reaches this one through the `storage` event
  useEffect(() => {
    if (userId === null) return;
    const key = collapseLocksKey(userId);
    const changed = (event: StorageEvent) => {
      if (event.key === key || event.key === null) prefs.collapseLocksChanged();
    };
    window.addEventListener('storage', changed);
    return () => window.removeEventListener('storage', changed);
  }, [prefs, userId]);
  return <CollapseLocksProvider value={locks}>{children}</CollapseLocksProvider>;
}

const never = () => () => undefined;

/** The pin of section `id` (null: not locked, no locks or no ID), kept current with every change of a lock. */
export function usePin(locks: CollapseLocks | null, id: string | undefined): Pin | null {
  return useSyncExternalStore(locks?.subscribe ?? never, () =>
    locks === null || id === undefined ? null : locks.pin(id),
  );
}

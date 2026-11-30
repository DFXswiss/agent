// Navigation entries discovered at `src/ui/screens/<area>/nav.ts` (each exports `nav: NavEntry[]`, ADR-027
// section 4), sorted by `order`, then `id`. An entry may hide itself and carry a badge count from the store
// (14-community.md section 6: the community's unread messages); `useNavState` reads both for the shell. An entry
// may also bring its own badge component (Home: the decisions waiting for the user, KOR-39).
import { type ComponentType, useMemo } from 'react';
import { collect, hasShape, ordered, type ModuleMap, type Ordered } from '../core/registry';
import type { Store, StoreState } from '../core/store';
import { useStore } from './hooks/useStore';

export interface NavEntry extends Ordered {
  /** Sidebar group; the responsive row keeps the registry order without headings. */
  readonly group: 'work' | 'org';
  /** Route path, e.g. `/notifications`; `:org` is filled in by the shell. */
  readonly to: string;
  /** Message key `<area>.<key>` of the label. */
  readonly labelKey: string;
  /** Marked as the current page also on the pages below its path (`/subscriptions/usage`), not only on its own. */
  readonly nested?: boolean;
  /** Hides the entry while true (e.g. signed out, or the hub lacks the area). */
  readonly hidden?: (state: StoreState) => boolean;
  /** A count shown as a badge ("99+" above 99); none at 0. */
  readonly badge?: (state: StoreState) => number;
  /** A badge next to the label (shown with an active org), e.g. Home's count of decisions (KOR-39). */
  readonly Badge?: ComponentType<{ readonly org: string }>;
}

const navModules: ModuleMap = import.meta.glob('./screens/*/nav.ts', { eager: true });

const isNavList = (value: unknown): value is NavEntry[] =>
  Array.isArray(value) &&
  value.every(
    (entry) =>
      hasShape(entry, { id: 'string', order: 'number', group: 'string', to: 'string', labelKey: 'string' }) &&
      (entry.group === 'work' || entry.group === 'org') &&
      (entry.Badge === undefined || hasShape(entry, { Badge: 'component' })),
  );

export function navEntries(modules: ModuleMap = navModules): NavEntry[] {
  return ordered(collect(modules, 'nav', isNavList).flatMap((entry) => entry.value));
}

/** The badge text of a count: none at 0, "99+" above 99. */
export function badgeText(count: number): string | null {
  if (count <= 0) return null;
  return count > 99 ? '99+' : String(count);
}

/** The visible entries with their badge counts, re-rendered when either changes. */
export function useNavState(
  entries: readonly NavEntry[],
  store: Store,
): { readonly visible: readonly NavEntry[]; readonly badges: ReadonlyMap<string, number> } {
  // one primitive per render (stable for unchanged state): `-` for a hidden entry, else its count
  const key = useStore(
    (state) => entries.map((entry) => (entry.hidden?.(state) ? '-' : String(entry.badge?.(state) ?? 0))).join(','),
    store,
  );
  return useMemo(() => {
    const parts = key.split(',');
    const visible = entries.filter((_, index) => parts[index] !== '-');
    const badges = new Map(visible.map((entry) => [entry.id, Number(parts[entries.indexOf(entry)])]));
    return { visible, badges };
  }, [key, entries]);
}

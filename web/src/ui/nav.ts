// Navigation entries discovered at `src/ui/screens/<area>/nav.ts` (each exports `nav: NavEntry[]`, ADR-027
// section 4), sorted by `order`, then `id`. An entry may hide itself and carry a badge count from the store
// (14-community.md section 6: the community's unread messages); `useNavState` reads both for the shell. An entry
// may also bring its own badge component (Home: the decisions waiting for the user, KOR-39).
//
// The navigation is a tree (ADR-642, rule E-61: every view in one place, pages grouped by category): an entry with a
// `category` is a page of that category (`ui/categories.ts`); the main navigation shows the category once, and the
// pages of the category are the sub-navigation of its pages (`shell/CategoryNav.tsx`). An entry without a category is
// a top-level entry of its own.
import { type ComponentType, useMemo } from 'react';
import { matchPath } from 'react-router-dom';
import { collect, hasShape, ordered, type ModuleMap, type Ordered } from '../core/registry';
import type { Store, StoreState } from '../core/store';
import { CATEGORIES, type NavCategory } from './categories';
import { useStore } from './hooks/useStore';

export interface NavEntry extends Ordered {
  /** Route path, e.g. `/notifications`; `:org` is filled in by the shell. */
  readonly to: string;
  /** Message key `<area>.<key>` of the label. */
  readonly labelKey: string;
  /** Marked as the current page also on the pages below its path (`/o/:org/monitoring/unassigned`), not only on its own. */
  readonly nested?: boolean;
  /** Further route patterns on which this entry is the current page (a workgroup's own page of an org-wide one). */
  readonly also?: readonly string[];
  /** The category (`ui/categories.ts`) the page belongs to; none: a top-level entry of its own. */
  readonly category?: string;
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
      hasShape(entry, { id: 'string', order: 'number', to: 'string', labelKey: 'string' }) &&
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

/** Whether `pathname` is a page of `entry`: its own path (and the pages below it when `nested`) or one of `also`. */
export function isCurrent(entry: NavEntry, pathname: string): boolean {
  if (matchPath({ path: entry.to, end: entry.nested !== true }, pathname) !== null) return true;
  return (entry.also ?? []).some((path) => matchPath({ path, end: true }, pathname) !== null);
}

/** One item of the main navigation: a top-level entry, or a category with its pages (in their order). */
export type MenuItem =
  | { readonly kind: 'entry'; readonly id: string; readonly order: number; readonly entry: NavEntry }
  | {
      readonly kind: 'category';
      readonly id: string;
      readonly order: number;
      readonly category: NavCategory;
      readonly pages: readonly NavEntry[];
    };

/**
 * The items of the main navigation for the visible entries: every entry without a category, and every category of the
 * menu that has a visible page, in the order of `order`, then `id`. A category leads to its first visible page.
 */
export function menuItems(visible: readonly NavEntry[], categories: readonly NavCategory[] = CATEGORIES): MenuItem[] {
  const items: MenuItem[] = visible
    .filter((entry) => entry.category === undefined)
    .map((entry) => ({ kind: 'entry', id: entry.id, order: entry.order, entry }));
  for (const category of categories) {
    const pages = visible.filter((entry) => entry.category === category.id);
    if (category.menu && pages.length > 0)
      items.push({ kind: 'category', id: category.id, order: category.order, category, pages });
  }
  return ordered(items);
}

/** Whether `pathname` is a page that belongs to `category` without being one of its tabs (`NavCategory.also`). */
export function inCategory(category: NavCategory, pathname: string): boolean {
  return (category.also ?? []).some((path) => matchPath({ path, end: true }, pathname) !== null);
}

/** The category whose page `pathname` is, with its visible pages, or null (a top-level page, or none); a page that
 *  belongs to a category without being its tab (`NavCategory.also`) has that category, with no page current. */
export function currentCategory(
  visible: readonly NavEntry[],
  pathname: string,
  categories: readonly NavCategory[] = CATEGORIES,
): { readonly category: NavCategory; readonly pages: readonly NavEntry[] } | null {
  const page = visible.find((entry) => entry.category !== undefined && isCurrent(entry, pathname));
  const category =
    categories.find((item) => item.id === page?.category) ??
    (page === undefined ? categories.find((item) => inCategory(item, pathname)) : undefined);
  if (category === undefined) return null;
  return { category, pages: visible.filter((entry) => entry.category === category.id) };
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

// The orders of a full list the hub answers in pages (calm pages C4): the hub's own order first, that order the other way
// round where it is one of time, and by name. An order other than the hub's is one of the whole list, so the further
// pages are read for it (`useWholeList`).
import '../../../../core/i18n/lazy/calm';
import { useMemo } from 'react';
import type { SortDef } from '../../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../../calm/orders';
import { useI18n } from '../../../i18n';

export interface ListOrders<T> {
  /** The hub's order: the newest entry first, or the words of another one. */
  readonly given: 'newest' | { readonly label: string };
  /** The hub's order the other way round: the oldest entry first behind `newest`, else the words of it. */
  readonly back?: boolean | { readonly label: string };
  /** What an entry is ordered by "by name", and the words of that order where they are others. */
  readonly name?: (item: T) => string;
  readonly nameLabel?: string;
  /** Further orders of the page's own behind these, of the whole list as well (`columnSorts`). */
  readonly others?: readonly SortDef<T>[];
}

/** What the page reads on with (`PagedList.paging`). */
export interface Paging {
  readonly hasMore: boolean;
  readonly loading: boolean;
  readonly failed: boolean;
  readonly loadMore: () => void;
}

/** The orders of `items` (`getKey` is module-level); `paging` absent: the page holds the whole list. */
export function useListSorts<T>(
  items: readonly T[],
  getKey: (item: T) => string,
  { given, back, name, nameLabel, others = [] }: ListOrders<T>,
  paging?: Paging,
): readonly SortDef<T>[] {
  const { t, locale } = useI18n();
  // two entries may have the same time: the place in the hub's order decides, never a time compared here
  const places = useMemo(() => new Map(items.map((item, index) => [getKey(item), index])), [items, getKey]);
  // the page orders `items` itself, so each of them has its place
  const place = (item: T): number => places.get(getKey(item))!;
  const sorts: SortDef<T>[] = [
    given === 'newest'
      ? { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven }
      : { id: 'given', label: given.label, compare: asGiven },
  ];
  if (back !== undefined && back !== false)
    sorts.push({
      id: back === true ? 'oldest' : 'reverse',
      label: back === true ? t('calm.list.sort.oldest') : back.label,
      compare: (a, b) => place(b) - place(a),
    });
  if (name !== undefined)
    sorts.push({ id: 'name', label: nameLabel ?? t('calm.list.sort.name'), compare: byText(name, locale) });
  sorts.push(...others);
  useWholeList(sorts, paging);
  return sorts;
}

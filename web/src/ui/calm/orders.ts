// The orders of a list page the hub answers in pages (calm pages C4). The hub's own order is the first choice and
// compares nothing. Any other order is one of the whole list, never of the rows read so far: while it is chosen, the
// further pages are read one after the other.
import { useEffect } from 'react';
import { SORT_KEY } from '../../core/calm/query';
import type { SortChoice } from './FullListPage';
import { useQueryParam } from './useQuery';

/** Keeps the order the rows came in (a stable sort that compares nothing). */
export const asGiven = (): number => 0;

/** By a text in the reader's language, the rows without one last. */
export const byText =
  <T>(text: (item: T) => string, locale: string) =>
  (a: T, b: T): number => {
    const [one, other] = [text(a), text(b)];
    return Number(one === '') - Number(other === '') || one.localeCompare(other, locale);
  };

/** By a stored time (Unix ms), the latest first, the rows without one last. */
export const byLatest =
  <T>(time: (item: T) => number | null) =>
  (a: T, b: T): number =>
    (time(b) ?? 0) - (time(a) ?? 0);

/** Reads on while the address names another order than the first of `sorts`; `read` undefined: the list is whole. */
export function useWholeList(
  sorts: readonly SortChoice[],
  read:
    | {
        readonly hasMore: boolean;
        readonly loading: boolean;
        readonly failed: boolean;
        readonly loadMore: () => void;
      }
    | undefined,
): void {
  const [chosen] = useQueryParam(SORT_KEY);
  const other = sorts.slice(1).some(({ id }) => id === chosen);
  const further = read !== undefined && other && read.hasMore && !read.loading && !read.failed;
  const loadMore = read?.loadMore;
  useEffect(() => {
    if (further) loadMore!();
  }, [further, loadMore]);
}

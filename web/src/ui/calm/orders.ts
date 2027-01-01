// The orders of a list page the hub answers in pages (calm pages C4). The hub's own order is the first choice and
// compares nothing. Any other order is one of the whole list, never of the rows read so far: while it is chosen, the
// further pages are read one after the other. An order by name (`byText`, `ofWhole`) applies only once the last page is
// read: until then the page shell keeps the order the rows came in and says so (`FullListPage.tsx`).
import { useEffect } from 'react';
import { SORT_KEY } from '../../core/calm/query';
import type { Compare, SortChoice } from './FullListPage';
import { useQueryParam } from './useQuery';

/** Keeps the order the rows came in (a stable sort that compares nothing). */
export const asGiven = (): number => 0;

/** An order that applies only over the whole list (`Compare.whole`). */
export const ofWhole = <T>(compare: (a: T, b: T) => number): Compare<T> => Object.assign(compare, { whole: true });

/** By a text in the reader's language, the rows without one last; only over the whole list. */
export const byText = <T>(text: (item: T) => string, locale: string): Compare<T> =>
  ofWhole((a, b) => {
    const [one, other] = [text(a), text(b)];
    return Number(one === '') - Number(other === '') || one.localeCompare(other, locale);
  });

/** Reads on while the address names another order than the first of `sorts`, or while the caller needs the whole list for
 *  something else (`also`: a search over it); `read` undefined: the list is whole. */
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
  also = false,
): void {
  const [chosen] = useQueryParam(SORT_KEY);
  const other = sorts.slice(1).some(({ id }) => id === chosen);
  const further = read !== undefined && (other || also) && read.hasMore && !read.loading && !read.failed;
  const loadMore = read?.loadMore;
  useEffect(() => {
    if (further) loadMore!();
  }, [further, loadMore]);
}

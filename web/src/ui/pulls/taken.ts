// The two orders of the lists of the tasks that took part in a pull request (`InvolvedAll.tsx`, `OthersAll.tsx`): the
// task that took part last first, or the other way round (`?sort=oldest`). Both are the hub's over every task it reads
// for the total, never the browser's over the pages read so far: the rows come in the order chosen. An order by title or
// person there is none, for the hub holds both only sealed.
import '../../core/i18n/lazy/calm';
import { useMemo } from 'react';
import { SORT_KEY } from '../../core/calm/query';
import type { SortDef } from '../calm/FullListPage';
import { asGiven } from '../calm/orders';
import { useQueryParam } from '../calm/useQuery';
import { useI18n } from '../i18n';

/** Whether the address asks for the oldest first, which the hub is then asked for, and the orders to choose from. */
export function useTakenOrder<T>(): { readonly oldest: boolean; readonly sorts: readonly SortDef<T>[] } {
  const { t } = useI18n();
  const oldest = useQueryParam(SORT_KEY)[0] === 'oldest';
  const sorts = useMemo(
    () => [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      { id: 'oldest', label: t('calm.list.sort.oldest'), compare: asGiven },
    ],
    [t],
  );
  return { oldest, sorts };
}

/** `rows` with each task once: with the oldest first, one that took part again between two pages stands on both, and its
 *  place is the later one. */
export function atLastPlace<T>(rows: readonly T[], keyOf: (row: T) => string): T[] {
  const place = new Map(rows.map((row, index) => [keyOf(row), index]));
  return rows.filter((row, index) => place.get(keyOf(row)) === index);
}

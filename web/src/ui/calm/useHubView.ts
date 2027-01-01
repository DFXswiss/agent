// The view of a list page the hub orders, searches and filters (`core/lists/view.ts`), from the address of the page: the
// order (`?sort=oldest`), the filters and the search text (`#q=`, which a browser never sends as an address; D-796-4).
// Only values the page offers reach the hub. A typed text is asked for once the reader pauses; it goes to the hub in the
// body of a request, never in its address (`core/lists/view.ts`).
//
// The page shows the controls only after the hub took a view (`took`): an older hub takes none, and then the page reads
// the list as it is and offers neither an order nor a search nor a filter (contracts/changes/LISTS-VIEWS.md).
import '../../core/i18n/lazy/calm';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { SEARCH_KEY, SORT_KEY } from '../../core/calm/query';
import { type HubView, isNarrowed, NEWEST, OLDEST, searchText } from '../../core/lists/view';
import type { ListPage } from '../../core/org/pages';
import { useI18n } from '../i18n';
import type { FilterDef } from './FilterBar';
import type { ByHub, SortDef } from './FullListPage';
import { asGiven } from './orders';
import { useQueryParam, useUrlFilters } from './useQuery';

/** The pause of the typing after which the hub is asked. */
export const SEARCH_REST_MS = 300;

const NONE: readonly FilterDef[] = [];

/** The search text once it stayed the same for a moment; the one of the opened address at once. */
export function useRested(text: string): string {
  const [rested, setRested] = useState(text);
  useEffect(() => {
    if (text === rested) return;
    const timer = setTimeout(() => setRested(text), SEARCH_REST_MS);
    return () => clearTimeout(timer);
  }, [text, rested]);
  return rested;
}

/** What the read of a list takes of its page's view; the ten newest of another page have none. */
export interface AskedView {
  /** What every read of the page asks for (stable while nothing changed). */
  readonly view: HubView;
  /** Takes what an answer says of the view, and gives the answer back (stable). */
  readonly took: <P extends Pick<ListPage<unknown>, 'viewed'>>(page: P) => P;
}

export interface HubListView<T> extends AskedView {
  /** What the page passes to `FullListPage`. */
  readonly controls: {
    readonly byHub: ByHub;
    readonly filters: readonly FilterDef[];
    readonly sorts?: readonly SortDef<T>[];
  };
}

type Order = HubView['sort'];

/** `searched`: the hub searches this list; `filters`: the ones the hub knows, each with its values as options (a stable
 *  array); `first`: the order the hub gives the list by itself, which leaves the address as it is. */
export function useHubView<T>(
  searched = false,
  filters: readonly FilterDef[] = NONE,
  first: Order = NEWEST,
): HubListView<T> {
  const { t } = useI18n();
  const [offered, setOffered] = useState(false);
  const second = first === NEWEST ? OLDEST : NEWEST;
  const sort = useQueryParam(SORT_KEY)[0] === second ? second : first;
  const { values } = useUrlFilters(useMemo(() => [SEARCH_KEY, ...filters.map((filter) => filter.key)], [filters]));
  const typed = searched ? searchText(values[SEARCH_KEY]!) : '';
  const text = useRested(typed);
  const chosen = useMemo(
    () =>
      Object.fromEntries(
        filters.flatMap(({ key, options }) =>
          options.some((option) => option.value === values[key]) ? [[key, values[key]!]] : [],
        ),
      ),
    [filters, values],
  );
  // the address gives a new object with every change, also one of something else: the view changes with its content only
  const asked = JSON.stringify({ sort, text, filters: chosen } satisfies HubView);
  const view = useMemo(() => JSON.parse(asked) as HubView, [asked]);
  const took = useCallback(<P extends Pick<ListPage<unknown>, 'viewed'>>(page: P): P => {
    setOffered(page.viewed === true);
    return page;
  }, []);
  const sorts = useMemo(
    (): readonly SortDef<T>[] =>
      [first, second].map((id) => ({ id, label: t(`calm.list.sort.${id}`), compare: asGiven })),
    [t, first, second],
  );
  return {
    view,
    took,
    controls: {
      byHub: { searched: searched && offered, narrowed: offered && isNarrowed(view), asked, resting: typed !== text },
      filters: offered ? filters : NONE,
      ...(offered && { sorts }),
    },
  };
}

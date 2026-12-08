// The shell of a calm sub-page (ADR-796): the whole list a landing page shows only the first rows of. The link back
// to the landing page, the heading, an optional introduction of the caller (the scope of the list, the facts of the
// thing it belongs to), the filter bar (search and filters), the number of results, the order and the rows
// in the shared windowed list (a window, "Load more" only on request), or the empty state. Search, order and filters
// live in the address (`?sort=`, a key per filter, the search text in the fragment `#q=`, which a browser never sends:
// D-796-4), so a link leads to the same view. The shell searches, filters
// and orders the items it is given; the caller renders one row.
import '../../core/i18n/lazy/calm';
import { type ComponentType, type ReactNode, useId, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { SEARCH_KEY, searchMatches, SORT_KEY } from '../../core/calm/query';
import { formatNumber } from '../../core/i18n';
import type { ListId } from '../../core/lists/ids';
import { useI18n } from '../i18n';
import { type RowAttributes, type RowProps, WindowedList } from '../lists/WindowedList';
import { FilterBar, type FilterDef } from './FilterBar';
import { useQueryParam, useUrlFilters } from './useQuery';

/** An order of the list; the first one is the default and leaves the address as it is. */
export interface SortDef<T> {
  readonly id: string;
  readonly label: string;
  readonly compare: (a: T, b: T) => number;
}

export interface FullListPageProps<T> {
  readonly title: string;
  /** The landing page this list belongs to. */
  readonly back: { readonly to: string; readonly label: string };
  /** The id of the list in the closed set `core/lists/ids.ts`. */
  readonly listId: ListId;
  /** Every loaded item, in the default order. */
  readonly items: readonly T[];
  readonly getKey: (item: T) => string;
  /** One row (a stable component, defined at module level). */
  readonly Row: ComponentType<RowProps<T>>;
  readonly same?: (a: T, b: T) => boolean;
  readonly rowAttributes?: (item: T) => RowAttributes;
  /** The text the search matches; without it the page has no search. */
  readonly text?: (item: T) => string;
  /** The accessible name of the search field (default "Search"). */
  readonly searchLabel?: string;
  /** The orders to choose from; without them the page has no order control. */
  readonly sorts?: readonly SortDef<T>[];
  /** The filters (a stable array) and whether an item passes the chosen values. */
  readonly filters?: readonly FilterDef[];
  readonly matches?: (item: T, values: Readonly<Record<string, string>>) => boolean;
  /** Shown instead of the list when there is no item at all. */
  readonly empty: ReactNode;
  /** What the sub-page says about its list as a whole, between the heading and the filters: the scope the list is
   *  read for (a period switch), the facts of the thing whose items it lists. Never a second list. */
  readonly intro?: ReactNode;
  /** False while the items are not read yet (default true): the page then shows `empty` – the caller's loading or
   *  failure state – in place of the number of results, the order and the list, so it never says "0 entries" of a
   *  list it does not know. Heading, introduction and filters stay. */
  readonly ready?: boolean;
  /** Rows added by a move of the window (default 25) and the most rows rendered (default 200). */
  readonly page?: number;
  readonly maxRows?: number;
  /** Server paging of the windowed list. */
  readonly hasMore?: boolean;
  readonly loading?: boolean;
  readonly onLoadMore?: () => void;
  /** Prefix of the test ids: `<testId>.back`, `.title`, `.intro`, `.count`, `.sort`, `.rows`, `.none`. */
  readonly testId?: string;
}

const NO_FILTERS: readonly FilterDef[] = [];

export function FullListPage<T>(props: FullListPageProps<T>) {
  const { title, back, items, text, sorts, filters = NO_FILTERS, matches, testId = 'calm.list' } = props;
  const { t, locale } = useI18n();
  const searched = text !== undefined;
  const keys = useMemo(
    () => [...(searched ? [SEARCH_KEY] : []), ...filters.map((filter) => filter.key)],
    [searched, filters],
  );
  const { values, active, set, reset } = useUrlFilters(keys);
  const [sortValue] = useQueryParam(SORT_KEY);
  const sort = sorts?.find((found) => found.id === sortValue) ?? sorts?.[0];
  const query = text === undefined ? '' : values[SEARCH_KEY]!;
  const shown = useMemo(() => {
    const found = items.filter(
      (item) =>
        (text === undefined || searchMatches(text(item), query, locale)) &&
        (matches === undefined || matches(item, values)),
    );
    return sort === undefined ? found : [...found].sort(sort.compare);
  }, [items, text, query, locale, matches, values, sort]);
  return (
    // the marker tells the calm-page guard that this is a full-list sub-page, which may be long (`e2e/volume/calm.ts`)
    <main
      className="mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-4 p-4"
      data-calm-page="full-list"
      data-testid={testId}
    >
      <header className="flex flex-col gap-1">
        <Link
          className="inline-flex min-h-11 items-center gap-1 self-start text-sm text-blue-800 underline"
          to={back.to}
          data-testid={`${testId}.back`}
        >
          <span aria-hidden="true">←</span>
          {back.label}
        </Link>
        <h1 className="text-2xl font-semibold" data-testid={`${testId}.title`}>
          {title}
        </h1>
      </header>
      {props.intro !== undefined && (
        <div className="flex min-w-0 flex-col gap-3" data-testid={`${testId}.intro`}>
          {props.intro}
        </div>
      )}
      {(text !== undefined || filters.length > 0) && (
        <FilterBar
          {...(text !== undefined && { search: { label: props.searchLabel ?? t('calm.list.search') } })}
          filters={filters}
          values={values}
          onChange={set}
          onReset={reset}
        />
      )}
      {props.ready === false ? props.empty : <Listed {...props} shown={shown} filtered={active.length > 0} />}
    </main>
  );
}

/** The number of results, the order and the rows of a page whose items are read. */
function Listed<T>(props: FullListPageProps<T> & { readonly shown: readonly T[]; readonly filtered: boolean }) {
  const { items, sorts, shown, testId = 'calm.list' } = props;
  const { t, locale } = useI18n();
  const sortId = useId();
  const [sortValue, setSort] = useQueryParam(SORT_KEY);
  const sort = sorts?.find((found) => found.id === sortValue) ?? sorts?.[0];
  const count = (value: number) => formatNumber(value, locale);
  return (
    <>
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <p className="text-sm text-gray-600" role="status" data-testid={`${testId}.count`} data-count={shown.length}>
          {props.filtered
            ? t('calm.list.count.filtered', { shown: count(shown.length), total: count(items.length) })
            : items.length === 1
              ? t('calm.list.count.one')
              : t('calm.list.count', { count: count(items.length) })}
        </p>
        {sort !== undefined && (
          <span className="flex min-h-11 min-w-0 items-center gap-2 text-sm">
            <label htmlFor={sortId}>{t('calm.list.sort')}</label>
            <select
              id={sortId}
              className="min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2"
              value={sort.id}
              onChange={(event) => setSort(event.target.value === sorts![0]!.id ? null : event.target.value)}
              data-testid={`${testId}.sort`}
            >
              {sorts!.map((found) => (
                <option key={found.id} value={found.id}>
                  {found.label}
                </option>
              ))}
            </select>
          </span>
        )}
      </div>
      <WindowedList<T>
        listId={props.listId}
        items={shown}
        getKey={props.getKey}
        Row={props.Row}
        {...(props.same !== undefined && { same: props.same })}
        {...(props.rowAttributes !== undefined && { rowAttributes: props.rowAttributes })}
        newest="start"
        page={props.page ?? 25}
        maxRows={props.maxRows ?? 200}
        testId={`${testId}.rows`}
        className="flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white"
        // a row whose action menu is open (`ActionGroup`) must paint beyond its own box: the list's rows skip layout
        // and paint off screen (`content-visibility: auto`), which would cut the menu at the row's edge
        rowClassName="min-w-0 px-3 py-2 [&:has([role=menu])]:[content-visibility:visible]"
        {...(props.hasMore !== undefined && { hasMore: props.hasMore })}
        {...(props.loading !== undefined && { loading: props.loading })}
        {...(props.onLoadMore !== undefined && { onLoadMore: props.onLoadMore })}
        empty={
          items.length === 0 ? (
            props.empty
          ) : (
            <p className="text-sm text-gray-600" data-testid={`${testId}.none`}>
              {t('calm.list.none')}
            </p>
          )
        }
      />
    </>
  );
}

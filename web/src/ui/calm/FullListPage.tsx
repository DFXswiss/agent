// The shell of a list page (ADR-796): the whole list a landing page shows only the first rows of, or a list that is
// the page of a menu entry itself (the audit log, the notifications), which has no way back. The link back
// to the landing page, the heading, an optional introduction of the caller (the scope of the list, the facts of the
// thing it belongs to), the filter bar (search and filters), the number of results, the order and the rows
// in the shared windowed list (a window that brings further rows by itself), or the empty state. Search, order and filters
// live in the address (`?sort=`, a key per filter, the search text in the fragment `#q=`, which a browser never sends:
// D-796-4), so a link leads to the same view; a page with `localSearch` keeps its search text in its own state
// only, never in the address, because the text may be an e-mail address (the subscription pages). The shell
// searches, filters and orders the items it is given; the caller renders one row. A sub-page whose full list is not
// one flat list (the three levels of "My subscriptions") gives its own body instead of the rows (`FullListBodyProps`): the shell, the
// marker and the address state are the same, the body gets the chosen view.
// A sub-page with filters that are no single choice passes their controls, their chips and their part in "Reset"
// through the shell (`custom`): the shell's one filter bar holds them, so the body needs no filter bar, no "More
// filters" and no "Reset" of its own.
// A page that shows everything itself (a `Page` with `fullList`, the owner's one page "Pull Requests" of ADR-1516
// section 9) holds its whole list as a section (`FullListSection`): the same bar, number, order and rows under an
// `<h2>`, without the head and the way back of a sub-page.
import '../../core/i18n/lazy/calm';
import { type ComponentType, type ReactNode, useCallback, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { activeKeys, type AddressChanges, SEARCH_KEY, searchMatches, SORT_KEY } from '../../core/calm/query';
import { formatNumber } from '../../core/i18n';
import type { ListId } from '../../core/lists/ids';
import { useI18n } from '../i18n';
import { PickerSelect } from '../lists/PickerSelect';
import { type RowAttributes, type RowProps, WindowedList } from '../lists/WindowedList';
import { type CustomFilters, FilterBar, type FilterBarProps, type FilterDef } from './FilterBar';
import { PAGE, PAGE_TITLE } from './Page';

/** The way back of a sub-page: the design's quiet button (a line, radius 8, 44 px on a phone). */
const BACK =
  'inline-flex min-h-11 shrink-0 items-center rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium ' +
  'text-gray-900 hover:bg-gray-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-10';
import { useQueryParam, useUrlFilters } from './useQuery';

/** An order to choose from; the first one is the default and leaves the address as it is. */
export interface SortChoice {
  readonly id: string;
  readonly label: string;
}

/** An order of the list the shell sorts itself. */
export interface SortDef<T> extends SortChoice {
  readonly compare: (a: T, b: T) => number;
}

/** The filters of a sub-page with controls of its own, as the shell's filter bar holds them (`CustomFilters`), and
 *  what the bar's one "Reset" clears of them. */
export interface PageFilters extends CustomFilters {
  /** What "Reset" changes in the address beyond the search and the filters of the shell (null or '' removes a key):
   *  written with them in one change of the address. */
  readonly reset?: AddressChanges;
  /** What "Reset" clears in the state of the page (a filter that never stands in the address). */
  readonly onReset?: () => void;
}

/** What every sub-page of this shell has. */
interface ShellProps {
  readonly title: string;
  /** The (i) of the heading (`calm/Info.tsx`), beside it: how the list works, never a sentence in `intro`. */
  readonly info?: ReactNode;
  /** The controls at the right of the heading that act on the list as a whole ("Mark all read"). */
  readonly tools?: ReactNode;
  /** The landing page this list belongs to; none for a list that is the page of a menu entry itself. */
  readonly back?: { readonly to: string; readonly label: string };
  /** The accessible name of the search field (default "Search"). */
  readonly searchLabel?: string;
  /** What the empty search field says it searches (default "Search"). */
  readonly searchPlaceholder?: string;
  /** Keeps the search text in the state of the page only, never in the address (no query, no fragment, no history
   *  entry): for a search whose text may be an e-mail address (the subscription pages, review of pull request 2260). */
  readonly localSearch?: boolean;
  /** The filters (a stable array). */
  readonly filters?: readonly FilterDef[];
  /** The filters with controls of the page's own: behind "More filters" of the shell's bar, with their chips. */
  readonly custom?: PageFilters;
  /** Keeps the open state of "More filters" in the address under this key (`1` open, else closed), so a link opens
   *  the filters; without it the bar keeps the state itself. */
  readonly moreKey?: string;
  /** What the sub-page says about its list as a whole, between the heading and the filters: the scope the list is
   *  read for (a period switch), the facts of the thing whose items it lists. Never a second list. */
  readonly intro?: ReactNode;
  /** Prefix of the test ids: `<testId>.back`, `.title`, `.intro`, `.count`, `.sort`, `.rows`, `.none`. */
  readonly testId?: string;
}

/** The view a person chose in the address, as a sub-page with a body of its own gets it. */
export interface ListView {
  /** The search text ('' without a search or without a text): from the address, or from the page's state with
   *  `localSearch`. */
  readonly query: string;
  /** The id of the chosen order, the first one by default; null without orders. */
  readonly sort: string | null;
  /** The chosen value per filter key ('' for none). */
  readonly values: Readonly<Record<string, string>>;
}

/** A sub-page whose full list is not one flat list of rows (levels that open, groups with their own sums): the shell
 *  keeps the way back, the heading, the marker of a full-list sub-page, the search, the filters and the order, all in
 *  the address as on every sub-page (the search text in the page's state with `localSearch`), and the caller renders
 *  the body for the chosen view – and searches, filters and orders what it shows itself. */
export interface FullListBodyProps extends ShellProps {
  /** Whether the page has a search field. */
  readonly search?: boolean;
  /** The orders to choose from; without them the page has no order control. */
  readonly sorts?: readonly SortChoice[];
  /** The body of the page for the chosen view (a stable function). */
  readonly body: (view: ListView) => ReactNode;
}

export interface FullListPageProps<T> extends ShellProps {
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
  /** The orders to choose from; without them the page has no order control. */
  readonly sorts?: readonly SortDef<T>[];
  /** Whether an item passes the chosen values of the filters. */
  readonly matches?: (item: T, values: Readonly<Record<string, string>>) => boolean;
  /** The hub filtered the items: nobody knows how many there are without the filters, so the page names the number of
   *  these alone. */
  readonly filteredByHub?: boolean;
  /** Shown instead of the list when there is no item at all. */
  readonly empty: ReactNode;
  /** False while the items are not read yet (default true): the page then shows `empty` – the caller's loading or
   *  failure state – in place of the number of results, the order and the list, so it never says "0 entries" of a
   *  list it does not know. Heading, introduction and filters stay. */
  readonly ready?: boolean;
  /** Rows added by a move of the window (default 25) and the most rows rendered (default 200). */
  readonly page?: number;
  readonly maxRows?: number;
  /** Server paging of the windowed list. While `hasMore` is true the loaded items are not the whole list, so the page
   *  states no number of results, and where none of them is shown it says so of the loaded ones only (never `empty`)
   *  and reads on. */
  readonly hasMore?: boolean;
  readonly loading?: boolean;
  readonly onLoadMore?: () => void;
  /** Whether the last read of a page failed (always given with `onLoadMore`): the list never guesses it. */
  readonly failed?: boolean;
  /** The head of the columns of a list whose rows lay their cells out as a table (the design's card table): the rows
   *  and this head stand in one card, the head on its surface with a line below it. Absent: the plain list. */
  readonly tableHead?: ReactNode;
  /** The rows are the lines of a tree whose branches bring their own cards ("Who started whom"): no frame and no
   *  padding around them, and no number of entries, since a line is no entry of its own. */
  readonly tree?: boolean;
}

const NO_FILTERS: readonly FilterDef[] = [];

/** The look of a row in the list's own frame; one whose menu or dialog is open paints beyond its box (`Listed`). */
const ROW_CLASS =
  'min-w-0 px-4 py-2 [&:has([role=dialog])]:[content-visibility:visible] ' +
  '[&:has([role=menu])]:[content-visibility:visible]';

/** The order the address names among the ones to choose from: the first one by default. */
function chosen<S extends SortChoice>(sorts: readonly S[] | undefined, value: string): S | undefined {
  return sorts?.find((found) => found.id === value) ?? sorts?.[0];
}

/** The filter bar with the open state of "More filters" in the address under `urlKey`. */
function AddressedBar({ urlKey, ...bar }: FilterBarProps & { readonly urlKey: string }) {
  const [value, setValue] = useQueryParam(urlKey);
  return <FilterBar {...bar} more={{ open: value === '1', onChange: (open) => setValue(open ? '1' : null) }} />;
}

/** The search, the filters and the bar of a full list, all in the address (module comment); with `localSearch` the
 *  search text only in the state of the page. */
function useListBar(
  searched: boolean,
  filters: readonly FilterDef[],
  custom: PageFilters | undefined,
  labels: {
    readonly searchLabel?: string | undefined;
    readonly searchPlaceholder?: string | undefined;
    readonly localSearch?: boolean | undefined;
  },
) {
  const { t } = useI18n();
  const local = searched && labels.localSearch === true;
  const keys = useMemo(
    () => [...(searched && !local ? [SEARCH_KEY] : []), ...filters.map((filter) => filter.key)],
    [searched, local, filters],
  );
  const addressed = useUrlFilters(keys);
  const { write } = addressed;
  const [typed, setTyped] = useState('');
  // a filter whose "All" has a value of its own (`FilterDef.all`) is not set with it, no more than without a value
  const values = useMemo(() => {
    const unset = filters.filter((filter) => filter.all !== undefined && addressed.values[filter.key] === filter.all);
    return {
      ...addressed.values,
      ...Object.fromEntries(unset.map((filter) => [filter.key, ''])),
      ...(local && { [SEARCH_KEY]: typed }),
    };
  }, [local, addressed.values, typed, filters]);
  const active = activeKeys(values, local ? [SEARCH_KEY, ...keys] : keys);
  const setAddressed = addressed.set;
  const set = useCallback(
    (key: string, value: string) => (local && key === SEARCH_KEY ? setTyped(value) : setAddressed(key, value)),
    [local, setAddressed],
  );
  // with a search, `values` always holds its key: the typed text, or the address's text ('' without one)
  const query = searched ? values[SEARCH_KEY]! : '';
  const bar: FilterBarProps = {
    ...(searched && {
      search: {
        label: labels.searchLabel ?? t('calm.list.search'),
        ...(labels.searchPlaceholder !== undefined && { placeholder: labels.searchPlaceholder }),
      },
    }),
    filters,
    values,
    onChange: set,
    // the one "Reset": the search and the filters of the shell and what the page names, in one change of the address
    onReset: () => {
      write({ ...Object.fromEntries(keys.map((key) => [key, null])), ...custom?.reset });
      if (local) setTyped('');
      custom?.onReset?.();
    },
    ...(custom !== undefined && { custom }),
  };
  const filtered = active.length > 0 || (custom !== undefined && (custom.chips.length > 0 || custom.active === true));
  return { bar, values, query, filtered };
}

/** The heading of a list with its (i) beside it; whatever stands after it moves to the right. */
function Titled({ heading, info }: { readonly heading: ReactNode; readonly info: ReactNode }) {
  return (
    <div className="mr-auto flex min-w-0 items-center gap-x-1">
      {heading}
      {info}
    </div>
  );
}

export function FullListPage<T = never>(props: FullListPageProps<T> | FullListBodyProps) {
  const { title, back, filters = NO_FILTERS, custom, moreKey, testId = 'calm.list' } = props;
  const searched = 'body' in props ? props.search === true : props.text !== undefined;
  const { bar, values, query, filtered } = useListBar(searched, filters, custom, props);
  const [sortValue] = useQueryParam(SORT_KEY);
  return (
    // the marker tells the calm-page guard that this is a full-list sub-page, which may be long (`e2e/volume/calm.ts`)
    <main className={PAGE} data-calm-page="full-list" data-testid={testId}>
      {/* the design's head of a sub-page (`PageHead`'s look): the heading at the left, the way back to the page it
          belongs to as a quiet button named by that page at the right, wrapping below the heading where the row is
          too narrow */}
      <header className="flex min-w-0 flex-wrap items-center gap-4 md:-mb-2">
        <Titled
          heading={
            <h1 className={PAGE_TITLE} data-testid={`${testId}.title`}>
              {title}
            </h1>
          }
          info={props.info}
        />
        {props.tools}
        {back !== undefined && (
          <Link className={BACK} to={back.to} data-testid={`${testId}.back`}>
            {back.label}
          </Link>
        )}
      </header>
      {props.intro !== undefined && (
        <div className="flex min-w-0 flex-col gap-4" data-testid={`${testId}.intro`}>
          {props.intro}
        </div>
      )}
      {(searched || filters.length > 0 || custom !== undefined) &&
        (moreKey === undefined ? <FilterBar {...bar} /> : <AddressedBar {...bar} urlKey={moreKey} />)}
      {'body' in props ? (
        <>
          {props.sorts !== undefined && props.sorts.length > 0 && (
            <div className="flex min-w-0 justify-end">
              <SortSelect sorts={props.sorts} testId={testId} />
            </div>
          )}
          {props.body({ query, sort: chosen(props.sorts, sortValue)?.id ?? null, values })}
        </>
      ) : props.ready === false ? (
        props.empty
      ) : (
        <Listed {...props} query={query} values={values} filtered={filtered} />
      )}
    </main>
  );
}

export interface FullListSectionProps<T> extends Omit<FullListPageProps<T>, 'back' | 'moreKey' | 'tools'> {
  /** The id of the section's element: the fragment of an address that leads to it (`#<id>`). */
  readonly id: string;
  /** Controls at the right of the section's heading. */
  readonly tools?: ReactNode;
  /** False: no filter bar of its own; the section still takes the search text of the address (`text`), when the
   *  page's search stands in another section of it (default true). */
  readonly bar?: boolean;
  /** The text the search matches: a section always has the page's search. */
  readonly text: (item: T) => string;
  /** The page shows something below the section: rows come on request only (`WindowedList`, an open place). */
  readonly byHand?: boolean;
}

/** The whole list as a section of a page that shows everything itself (a `Page` with `fullList`, the one page "Pull
 *  Requests" of ADR-1516 section 9): the same filter bar, number of results, order and windowed rows as
 *  `FullListPage`, all in the address, under an `<h2>` instead of the head and the way back of a sub-page. */
export function FullListSection<T>(props: FullListSectionProps<T>) {
  const { id, title, filters = NO_FILTERS, custom, testId = 'calm.list' } = props;
  const { bar, values, query, filtered } = useListBar(true, filters, custom, props);
  const heading = `${id}-title`;
  return (
    <section id={id} aria-labelledby={heading} className="flex min-w-0 scroll-mt-4 flex-col gap-4" data-testid={testId}>
      <header className="flex min-w-0 flex-wrap items-center gap-4">
        <Titled
          heading={
            <h2 id={heading} className="min-w-0 text-lg font-bold text-gray-900" data-testid={`${testId}.title`}>
              {title}
            </h2>
          }
          info={props.info}
        />
        {props.tools}
      </header>
      {props.intro !== undefined && (
        <div className="flex min-w-0 flex-col gap-4" data-testid={`${testId}.intro`}>
          {props.intro}
        </div>
      )}
      {props.bar !== false && <FilterBar {...bar} />}
      {props.ready === false ? props.empty : <Listed {...props} query={query} values={values} filtered={filtered} />}
    </section>
  );
}

/** The control of the order (`?sort=`; the first order leaves the address as it is), or nothing without orders. */
function SortSelect({ sorts, testId }: { readonly sorts: readonly SortChoice[] | undefined; readonly testId: string }) {
  const { t } = useI18n();
  const sortId = useId();
  const [sortValue, setSort] = useQueryParam(SORT_KEY);
  const sort = chosen(sorts, sortValue);
  if (sorts === undefined || sort === undefined) return null;
  return (
    <span className="flex min-h-11 min-w-0 items-center gap-2 text-sm">
      <label htmlFor={sortId}>{t('calm.list.sort')}</label>
      <PickerSelect
        id={sortId}
        className="min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2"
        options={sorts.map((found) => ({ value: found.id, label: found.label }))}
        value={sort.id}
        onChange={(id) => setSort(id === sorts[0]!.id ? null : id)}
        testId={`${testId}.sort`}
        overlay
      />
    </span>
  );
}

/** The number of results, the order and the rows of a page whose items are read. */
function Listed<T>(
  props: Omit<FullListPageProps<T>, 'back'> & {
    readonly query: string;
    readonly values: Readonly<Record<string, string>>;
    readonly filtered: boolean;
    readonly byHand?: boolean;
  },
) {
  const { items, text, matches, sorts, query, values, testId = 'calm.list' } = props;
  const { t, locale } = useI18n();
  const [sortValue] = useQueryParam(SORT_KEY);
  const sort = chosen(sorts, sortValue);
  const shown = useMemo(() => {
    const found = items.filter(
      (item) =>
        (text === undefined || searchMatches(text(item), query, locale)) &&
        (matches === undefined || matches(item, values)),
    );
    return sort === undefined ? found : [...found].sort(sort.compare);
  }, [items, text, query, locale, matches, values, sort]);
  const count = (value: number) => formatNumber(value, locale);
  // while the hub has a further page the loaded items are not the whole list: the page states no number of them
  const partial = props.hasMore === true;
  const tree = props.tree === true;
  return (
    <>
      {!tree && (
        <div
          className={`flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 ${
            partial ? 'justify-end' : 'justify-between'
          }`}
        >
          {!partial && (
            <p
              className="text-sm text-gray-600"
              role="status"
              data-testid={`${testId}.count`}
              data-count={shown.length}
            >
              {props.filtered && props.filteredByHub !== true
                ? t('calm.list.count.filtered', { shown: count(shown.length), total: count(items.length) })
                : items.length === 1
                  ? t('calm.list.count.one')
                  : t('calm.list.count', { count: count(items.length) })}
            </p>
          )}
          <SortSelect sorts={sorts} testId={testId} />
        </div>
      )}
      <TableFrame head={props.tableHead}>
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
          className={
            tree
              ? 'flex flex-col'
              : props.tableHead === undefined
                ? 'flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white'
                : 'flex flex-col divide-y divide-gray-200'
          }
          // a row whose action menu is open (`ActionGroup`) must paint beyond its own box: the list's rows skip layout
          // and paint off screen (`content-visibility: auto`), which would cut the menu at the row's edge
          rowClassName={tree ? '' : ROW_CLASS}
          {...(tree && { rowHeight: 'sm' as const })}
          {...(props.hasMore !== undefined && { hasMore: props.hasMore })}
          {...(props.loading !== undefined && { loading: props.loading })}
          {...(props.onLoadMore !== undefined && { onLoadMore: props.onLoadMore })}
          {...(props.failed !== undefined && { failed: props.failed })}
          {...(props.byHand !== undefined && { byHand: props.byHand })}
          loaded={items.length}
          empty={
            partial ? (
              // no loaded item is shown while the hub has a further page: the page says nothing about the whole list
              // (neither "no entry matches" nor the caller's "no item at all"); the windowed list
              // reads on below this text
              items.length > 0 && (
                <p className="text-sm text-gray-600" data-testid={`${testId}.none-loaded`}>
                  {t('calm.list.none.loaded')}
                </p>
              )
            ) : items.length === 0 ? (
              props.empty
            ) : (
              <p className="text-sm text-gray-600" data-testid={`${testId}.none`}>
                {t('calm.list.none')}
              </p>
            )
          }
        />
      </TableFrame>
    </>
  );
}

/** The card around a list with a head of columns (`tableHead`); without a head the list is its own frame. */
function TableFrame({ head, children }: { readonly head: ReactNode; readonly children: ReactNode }) {
  if (head === undefined) return <>{children}</>;
  return (
    <div className="min-w-0 rounded-lg border border-gray-200 bg-white" data-testid="calm.list.table">
      {head}
      {children}
    </div>
  );
}

// The shell of a list page (ADR-796): the whole list a landing page shows only the first rows of, or a list that is
// the page of a menu entry itself (the audit log, the notifications), which has no way back. The link back
// to the landing page, the heading, an optional introduction of the caller (the scope of the list, the facts of the
// thing it belongs to), the filter bar (search and filters), the number of entries, the order and the rows
// in the shared windowed list (a window that brings further rows by itself), or the empty state. Under a search or a
// filter the page states no number: the hub stores none of the hits, and a count the client makes of them, also of a
// sealed text only the client can search, would be a figure of its own (KONZEPT E-101, 06-web.md §12.3c C4). A screen
// reader hears in its place that the list was updated or that no entry matches (`ListChange`). Search, order and filters
// live in the address (`?sort=`, a key per filter, the search text in the fragment `#q=`, which a browser never sends:
// D-796-4), so a link leads to the same view; a page with `localSearch` keeps its search text in its own state
// only, never in the address, because the text may be an e-mail address (the subscription pages). The shell
// searches, filters and orders the items it is given; the caller renders one row. A sub-page whose full list is not
// one flat list (the three levels of "My subscriptions") gives its own body instead of the rows (`FullListBodyProps`): the shell, the
// marker and the address state are the same, the body gets the chosen view.
// A sub-page with filters that are no single choice passes their controls, their chips and their part in "Reset"
// through the shell (`custom`): the shell's one filter bar holds them, so the body needs no filter bar, no "More
// filters" and no "Reset" of its own.
import '../../core/i18n/lazy/calm';
import { type ComponentType, type ReactNode, useCallback, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { activeKeys, type AddressChanges, SEARCH_KEY, searchMatches, SORT_KEY } from '../../core/calm/query';
import { formatNumber } from '../../core/i18n';
import type { ListId } from '../../core/lists/ids';
import { COUNTED_MAX } from '../../core/org/pages';
import { useI18n } from '../i18n';
import { PickerSelect } from '../lists/PickerSelect';
import { type RowAttributes, type RowProps, WindowedList } from '../lists/WindowedList';
import { type CustomFilters, FilterBar, type FilterBarProps, type FilterDef } from './FilterBar';
import { ListChange } from './ListChange';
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

/** How two items compare. */
export interface Compare<T> {
  (a: T, b: T): number;
  /** The order is one of the whole list alone (every order by name): while a further page is not read yet, or could not
   *  be, the items keep the order they came in and the page says so (`calm/orders.ts`). */
  readonly whole?: boolean;
}

/** An order of the list the shell sorts itself. */
export interface SortDef<T> extends SortChoice {
  readonly compare: Compare<T>;
}

/** What the hub does to the list of a page. */
export interface ByHub {
  /** It searches the list: the page has the search field. */
  readonly searched: boolean;
  /** A search or a filter leaves rows out: the page states no number, for the hub names none (KONZEPT E-101), and
   *  without a row it says that none matches, never `empty`. */
  readonly narrowed: boolean;
  /** The view it is asked for (the search, the filters and the order) as one text: a screen reader hears the answer to
   *  it, never what is typed. */
  readonly asked: string;
  /** A typed text waits to be asked for: nothing is said of the rows that still stand. */
  readonly resting: boolean;
}

/** The hub's number of the whole list, null when it names none. */
interface HubTotal {
  readonly total: number | null;
  /** The hub counts this list to its end: a number above `COUNTED_MAX` is the number itself, not "more than" that. */
  readonly exact?: boolean;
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
  /** Prefix of the test ids: `<testId>.back`, `.title`, `.intro`, `.changed`, `.count`, `.sort`, `.reading`, `.rows`,
   *  `.none`. */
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
  /** Whether an item stays whatever the search, the filters and the window say (a stable function): a row a person
   *  works in, which is rendered wherever the window stands (`kept` of `WindowedList`). */
  readonly held?: (item: T) => boolean;
  /** The orders to choose from; without them the page has no order control. */
  readonly sorts?: readonly SortDef<T>[];
  /** Whether an item passes the chosen values of the filters. */
  readonly matches?: (item: T, values: Readonly<Record<string, string>>) => boolean;
  /** The hub holds no number of the entries: the page states none, also when every item is read (KONZEPT E-101). */
  readonly uncounted?: boolean;
  /** The value of a filter that stands outside the shell (the age of the pull requests), '' or absent while it is not
   *  set: it narrows the list like one of the shell, so the page states no number, and a change of it is said. */
  readonly narrowedBy?: string;
  /** Entries are left out that no further page brings (the caller says so in `intro`): the page states no number, and
   *  where no item is shown it says so of the loaded ones only, never `empty`. */
  readonly incomplete?: boolean;
  /** The hub orders, searches and filters the whole list (`useHubView.ts`): the page has a search field without `text`,
   *  the rows stand as they came, and the control of the order stays while the chosen view is read. The only number the
   *  page states is the hub's `total` of the list without a search and a filter, also while further pages follow; it
   *  never counts the loaded rows. */
  readonly byHub?: ByHub & HubTotal;
  /** The hub makes some of `sorts` and the shell the others: the control of the order stays while a chosen one is read,
   *  as with `byHub`. */
  readonly sortStays?: boolean;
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
}

const NO_FILTERS: readonly FilterDef[] = [];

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
  // blanks search nothing (`searchMatches`)
  const narrowing = active.filter((key) => key !== SEARCH_KEY || query.trim() !== '');
  const filtered =
    narrowing.length > 0 || (custom !== undefined && (custom.chips.length > 0 || custom.active === true));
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
  const searched = 'body' in props ? props.search === true : props.text !== undefined || props.byHub?.searched === true;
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
      ) : (
        <Listed {...props} query={query} values={values} filtered={filtered} />
      )}
    </main>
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

/** The number of results, the order and the rows of a page whose items are read, or the caller's state while they are
 *  not; and in both cases the one live region that says a changed list. */
function Listed<T>(
  props: Omit<FullListPageProps<T>, 'back'> & {
    readonly query: string;
    readonly values: Readonly<Record<string, string>>;
    readonly filtered: boolean;
  },
) {
  const { items, text, held, matches, sorts, query, values, testId = 'calm.list' } = props;
  const { t, locale } = useI18n();
  const [sortValue] = useQueryParam(SORT_KEY);
  const wanted = chosen(sorts, sortValue);
  // an order of the whole list waits for its last page, also after a failed read; until then the items stand as given
  const waiting = props.hasMore === true && wanted?.compare.whole === true;
  const sort = waiting ? undefined : wanted;
  const reading = props.ready === false;
  const shown = useMemo(() => {
    if (reading) return [];
    const found = items.filter(
      (item) =>
        held?.(item) === true ||
        ((text === undefined || searchMatches(text(item), query, locale)) &&
          (matches === undefined || matches(item, values))),
    );
    return sort === undefined ? found : [...found].sort(sort.compare);
  }, [reading, items, text, held, query, locale, matches, values, sort]);
  const there = new Set(shown);
  const count = (value: number) => formatNumber(value, locale);
  // while the hub has a further page, or entries are left out, the loaded items are not the whole list: the page states
  // no number of them
  const partial = props.hasMore === true || props.incomplete === true;
  // the number of a list the hub orders and searches is the hub's or none; of any other one that of the items; under a
  // search or a filter there is none, whoever applied it (module comment)
  const byHub = props.byHub;
  // while the hub's view is read again the control of the order stays; else the caller's state stands alone
  const ordered = !reading || ((byHub !== undefined || props.sortStays === true) && sorts !== undefined);
  const outside = props.narrowedBy ?? '';
  const filtered = props.filtered || outside !== '';
  const narrowed = byHub?.narrowed ?? filtered;
  const total = narrowed ? null : byHub === undefined ? items.length : byHub.total;
  const counted = !reading && total !== null && (byHub !== undefined || (!partial && props.uncounted !== true));
  // the hub counts most lists up to its bound: one more says "more than" that
  const over = byHub !== undefined && byHub.exact !== true && total !== null && total > COUNTED_MAX;
  // the sentence of a list without a row to show, null where the caller's own words stand (`empty`) or none do: while
  // the hub has a further page or entries are left out, the page says nothing about the whole list (neither "no entry
  // matches" nor the caller's "no item at all"), and the windowed list reads on below while there is a page
  const own = items.length === 0 && (partial || byHub?.narrowed !== true);
  const none = shown.length > 0 || own ? null : partial ? 'calm.list.none.loaded' : 'calm.list.none';
  // a filter the hub applied can leave no item at all: the caller's words stand, and a screen reader hears that none
  // matches
  const left = none ?? (own && !partial && narrowed ? 'calm.list.none' : null);
  // the search, the filters of the shell and of the page, and the order: a change of it is said to a screen reader; an
  // order that waits is one once it applies. The hub is asked for a typed text only after a pause, so the view of its
  // list is the one it was asked for
  const view = JSON.stringify([
    byHub?.asked ?? [{ ...values, [SEARCH_KEY]: query.trim() }, (sort ?? sorts?.[0])?.id ?? ''],
    (props.custom?.chips ?? []).map((chip) => [chip.key, chip.value]),
    outside,
  ]);
  // one element whether the view is read or not: the control is the same one before, while and after
  const head = (
    <div
      className={`flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 ${counted ? 'justify-between' : 'justify-end'}`}
    >
      {counted && (
        <p className="text-sm text-gray-600" role="status" data-testid={`${testId}.count`} data-count={total}>
          {total === 1
            ? t('calm.list.count.one')
            : t('calm.list.count', {
                count: over ? t('calm.list.over', { count: count(COUNTED_MAX) }) : count(total),
              })}
        </p>
      )}
      <SortSelect sorts={sorts} testId={testId} />
    </div>
  );
  return (
    <>
      <ListChange
        view={view}
        none={left}
        ready={!reading}
        resting={byHub?.resting === true}
        testId={`${testId}.changed`}
      />
      {ordered && head}
      {waiting && !reading && (
        <p role="status" className="text-sm text-gray-600" data-testid={`${testId}.reading`}>
          {t('calm.list.sort.reading')}
        </p>
      )}
      {reading ? (
        props.empty
      ) : (
        <TableFrame head={props.tableHead}>
          <WindowedList<T>
            listId={props.listId}
            items={shown}
            {...(sort !== undefined && {
              order: sort.id,
              sent: items.filter((item) => there.has(item)).map(props.getKey),
            })}
            getKey={props.getKey}
            Row={props.Row}
            {...(props.same !== undefined && { same: props.same })}
            {...(props.rowAttributes !== undefined && { rowAttributes: props.rowAttributes })}
            newest="start"
            page={props.page ?? 25}
            maxRows={props.maxRows ?? 200}
            {...(held !== undefined && { kept: held })}
            testId={`${testId}.rows`}
            className={
              props.tableHead === undefined
                ? 'flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white'
                : 'flex flex-col divide-y divide-gray-200'
            }
            // a row whose action menu is open (`ActionGroup`) must paint beyond its own box: the list's rows skip layout
            // and paint off screen (`content-visibility: auto`), which would cut the menu at the row's edge
            rowClassName="min-w-0 px-4 py-2 [&:has([role=dialog])]:[content-visibility:visible] [&:has([role=menu])]:[content-visibility:visible]"
            {...(props.hasMore !== undefined && { hasMore: props.hasMore })}
            {...(props.loading !== undefined && { loading: props.loading })}
            {...(props.onLoadMore !== undefined && { onLoadMore: props.onLoadMore })}
            {...(props.failed !== undefined && { failed: props.failed })}
            loaded={items.length}
            {...(byHub !== undefined && total !== null && !over && { total })}
            uncounted={props.uncounted === true || props.incomplete === true || total === null || over}
            empty={
              none !== null ? (
                <p
                  className="text-sm text-gray-600"
                  data-testid={`${testId}.${none === 'calm.list.none' ? 'none' : 'none-loaded'}`}
                >
                  {t(none)}
                </p>
              ) : partial ? null : (
                props.empty
              )
            }
          />
        </TableFrame>
      )}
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

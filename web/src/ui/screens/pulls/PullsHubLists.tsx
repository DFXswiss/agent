// The list pages of a workgroup's pull requests while the hub has the feature `pulls_one_page` on (ADR-1516 section 12):
// the pages "Show all {n}" of the one page `/o/:org/pulls` leads to, each with one list as its single purpose.
//
// - `HubAll` (`/o/:org/w/:wg/pulls/all`): the open pull requests linked to tasks of the workgroup, with the filters
//   "Responsible person" and "Age" of the one page, "State" and "Auto-merge", and the orders.
// - `HubObligations` (`…/pulls/obligations`): the merged ones with reviews or fixes pending, of the chosen person and age,
//   in the hub's order (newest first) or the oldest first, which the page orders once it holds the whole list.
// - `HubPeople` (`…/pulls/people`): every person with open pull requests and the hub's two numbers of each.
//
// The hub filters, orders and counts (`core/pulls/queries.ts`); the total stands in the introduction, and further rows
// come while scrolling. Search text never leaves the browser (D-796-4), so the search takes the rows that are read and
// reads on. These pages have no defaults: a filter the address does not name is "All", and every link names both
// (`useNamedChoices`). With the feature off the pages stay as they were (`PullsAllScreen`, `PullsObligationsScreen`,
// `PullsPeopleScreen`).
import { type ReactNode, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { SORT_KEY, withAddress } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { LINKS_COUNTED } from '../../../core/pulls/links';
import { pullLabel } from '../../../core/pulls/address';
import { AGE_KEY } from '../../../core/pulls/age';
import { PERSON_KEY } from '../../../core/pulls/filters';
import { byAge } from '../../../core/pulls/order';
import { LINK_PAGE, LINK_SORTS, type LinkQuery, linkSort } from '../../../core/pulls/queries';
import type { StalePerson } from '../../../core/pulls/state';
import { pullsAgeFilterActive } from '../../../core/work/features';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { asGiven, useWholeList } from '../../calm/orders';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import { type LinkEntry, LinkError, linkKey, LinkRow, type Links, LinkState } from '../../pulls/LinkList';
import { PullHead } from '../../pulls/PullRow';
import { useLinkQuery } from '../../pulls/useLinkQuery';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { sameValue } from '../members/lists';
import { AgeFilter } from '../open-pulls/age';
import { useAgeChoice, useNamedChoices, usePersonChoice } from '../open-pulls/filters';
import { useLinkFilters } from '../open-pulls/LinkedPulls';
import { onePageAddress, type Section } from '../open-pulls/onePage';
import { usePersonFilter, withPerson } from '../open-pulls/OpenPullsScreen';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { Levels, type PullsPage, type PullsScope, useLocked } from './parts';
import { PERSON_LINK } from './StalePeople';

/** The most rows a list of pull requests renders: its rows are heavy (KOR-35, `LinkList` `PULLS_MAX_ROWS`). */
const MAX_ROWS = 100;

/** What the search matches: the pull request's address (a link without details has none). */
const searchText = (entry: LinkEntry): string => (entry.link.pull === null ? '' : pullLabel(entry.link.pull));

/** The way back to the section of the one page the list belongs to, with the chosen workgroup, person and age. */
function useBack(scope: PullsScope, section: Section) {
  const { t } = useI18n();
  const named = useNamedChoices();
  return {
    to: onePageAddress(scope.org, scope.wg, withPerson('', named.person, named.age), '', section),
    label: t('pulls.all.back'),
  };
}

/** The scope whose level bar leads to the same list of another workgroup with the chosen person and age. */
function useListScope(scope: PullsScope): PullsScope {
  const named = useNamedChoices();
  return { ...scope, path: (wg, page) => withPerson(scope.path(wg, page), named.person, named.age) };
}

/** What stands above every list: the workgroups, the age filter, the hub's total, and a failure after rows were read. */
function Intro({
  scope,
  page,
  links,
  locked,
  children,
}: {
  readonly scope: PullsScope;
  readonly page: PullsPage;
  readonly links: Links;
  readonly locked: boolean;
  readonly children?: ReactNode;
}) {
  const { t, locale } = useI18n();
  const { total, status } = links.list;
  return (
    <>
      <Levels scope={useListScope(scope)} all={page} />
      <AgeFilter />
      {children}
      {total !== undefined && (
        <p
          className="text-sm text-gray-700"
          data-testid={`pulls.${page}.total`}
          data-total={Math.min(total, LINKS_COUNTED)}
        >
          {t('pulls.list.total', {
            count:
              total > LINKS_COUNTED
                ? t('calm.list.over', { count: formatNumber(LINKS_COUNTED, locale) })
                : formatNumber(total, locale),
          })}
        </p>
      )}
      {!locked && status === 'error' && links.items.length > 0 && <LinkError links={links} />}
    </>
  );
}

const NO_FILTERS: readonly FilterDef[] = [];
const NO_SORTS: readonly SortDef<LinkEntry>[] = [];

/** One list of links as a page (module comment). */
function LinkListPage({
  scope,
  page,
  query,
  title,
  info,
  empty,
  own = NO_FILTERS,
  sorts,
  sortedHere = false,
}: {
  readonly scope: PullsScope;
  readonly page: 'all' | 'obligations';
  /** The list's own part of the query; the person, the age and the page's size are added here. */
  readonly query: Pick<LinkQuery, 'obligations' | 'sort' | 'kept' | 'auto'>;
  readonly title: string;
  readonly info?: string;
  readonly empty: string;
  readonly own?: readonly FilterDef[];
  readonly sorts: readonly SortDef<LinkEntry>[];
  /** The page makes the orders after the first one itself, so it reads the whole list for them; else the hub orders. */
  readonly sortedHere?: boolean;
}) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const locked = useLocked(org, wg);
  const { person, ready } = usePersonChoice();
  const { age } = useAgeChoice();
  const back = useBack(scope, page === 'all' ? 'list' : 'obligations');
  // read once the workgroup's key is there: a body read without it never opens. The page shows no numbers per person,
  // so it asks for the fewest the hub answers (`people`)
  const links = useLinkQuery(org, wg, locked || !ready ? null : { ...query, person, age, limit: LINK_PAGE, people: 1 });
  const { list, items } = links;
  const hasMore = list.nextCursor !== null;
  const loading = list.status === 'loading';
  const failed = list.status === 'error';
  useWholeList(sortedHere ? sorts : NO_SORTS, { hasMore, loading, failed, loadMore: links.more });
  // the hub's order until the whole list is read: the page never orders a part of it
  const orders = useMemo(
    () => (sortedHere && hasMore ? sorts.map((sort) => ({ ...sort, compare: asGiven })) : sorts),
    [sorts, sortedHere, hasMore],
  );
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
    [items, org, writer],
  );
  const personFilter = usePersonFilter(org);
  const filters = useMemo(() => [personFilter, ...own], [personFilter, own]);
  return (
    <FullListPage<LinkEntry>
      title={title}
      {...(info !== undefined && {
        info: (
          <Info topic={title} testId={`pulls.${page}.info`}>
            {info}
          </Info>
        ),
      })}
      back={back}
      intro={<Intro scope={scope} page={page} links={links} locked={locked} />}
      searchLabel={t('pulls.all.search')}
      searchPlaceholder={t('pulls.all.search')}
      filters={filters}
      filteredByHub
      sorts={orders}
      listId="pulls"
      items={entries}
      getKey={linkKey}
      Row={LinkRow}
      tableHead={<PullHead />}
      same={sameValue}
      text={searchText}
      ready={!locked && (list.status === 'ready' || items.length > 0)}
      empty={locked ? <Unlocking org={org} wg={wg} /> : <LinkState links={links} empty={empty} />}
      maxRows={MAX_ROWS}
      hasMore={hasMore}
      loading={loading}
      failed={failed}
      onLoadMore={links.more}
      testId={`pulls.${page}`}
    />
  );
}

export function HubAll({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const [sortValue] = useQueryParam(SORT_KEY);
  const [kept] = useQueryParam('state');
  const [auto] = useQueryParam('auto');
  const own = useLinkFilters();
  const sorts = useMemo(
    // the hub orders the list: a stable sort that compares nothing keeps its order
    () => LINK_SORTS.map((id): SortDef<LinkEntry> => ({ id, label: t(`pulls.sort.${id}`), compare: () => 0 })),
    [t],
  );
  return (
    <LinkListPage
      scope={scope}
      page="all"
      query={{ sort: linkSort(sortValue), kept, auto }}
      title={t('pulls.all.title', { wg: scope.wgName(scope.wg) })}
      empty={t('pulls.empty')}
      own={own}
      sorts={sorts}
    />
  );
}

export function HubObligations({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const sorts = useMemo(
    (): readonly SortDef<LinkEntry>[] => [
      // the hub's order; it takes no other one for this list (`linkSearch`)
      { id: 'newest', label: t('pulls.sort.newest'), compare: asGiven },
      { id: 'oldest', label: t('pulls.sort.oldest'), compare: (a, b) => byAge(a.link, b.link) },
    ],
    [t],
  );
  return (
    <LinkListPage
      scope={scope}
      page="obligations"
      query={{ obligations: true }}
      title={t('pulls.obligations.title', { wg: scope.wgName(scope.wg) })}
      info={t('pulls.obligations.intro')}
      empty={t('pulls.obligations.empty')}
      sorts={sorts}
      sortedHere
    />
  );
}

/** One person of the list: the hub's entry, the name the rows show and the way to their pull requests. */
interface PersonEntry extends StalePerson {
  readonly name: string;
  readonly to: string;
  /** False with the age filter: the numbers follow the chosen age, and "older than 24 h" is no number of its own. */
  readonly old: boolean;
}

function PersonRow({ item }: RowProps<PersonEntry>) {
  const { t, locale } = useI18n();
  const stale = item.stale ?? 0;
  return (
    <div
      className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1"
      data-testid="pulls.people.row"
      data-person={item.person}
    >
      <Link
        className={`${PERSON_LINK} mr-auto min-w-0 [overflow-wrap:anywhere]`}
        to={item.to}
        data-testid="pulls.people.link"
      >
        {item.name}
      </Link>
      <span className="shrink-0 text-sm tabular-nums" data-testid="pulls.people.number">
        {t('pulls.one.people.open', { count: formatNumber(item.count, locale) })}
      </span>
      {item.old && (
        <span
          className={`shrink-0 text-sm tabular-nums ${stale > 0 ? 'text-red-800' : 'text-gray-600'}`}
          data-testid="pulls.people.stale"
        >
          {t('pulls.one.people.stale', { count: formatNumber(stale, locale) })}
          {stale > 0 && ` · ${t('pulls.one.people.goal')}`}
        </span>
      )}
    </div>
  );
}

export function HubPeople({ scope }: { readonly scope: PullsScope }) {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  const { org, wg } = scope;
  const locked = useLocked(org, wg);
  const { age } = useAgeChoice();
  const aged = useStore(pullsAgeFilterActive, app.store);
  const named = useNamedChoices();
  const back = useBack(scope, 'people');
  // only the hub's numbers per person are wanted: one row of the open list, which the page does not show
  const links = useLinkQuery(org, wg, locked ? null : { age, limit: 1 }, false);
  const { list } = links;
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const all = scope.path(wg, 'all');
  const entries = useMemo(() => {
    // the whole list of persons brings the older ones as a list of its own (`stale_people`)
    const stale = new Map((list.stalePeople ?? []).map((entry) => [entry.person, entry.count]));
    return (list.openPeople ?? []).map((entry): PersonEntry => {
      const to = withAddress({ search: '', hash: '' }, { [PERSON_KEY]: entry.person, [AGE_KEY]: named.age });
      return {
        ...entry,
        stale: stale.get(entry.person) ?? 0,
        name: personName(t, directory, entry.person),
        to: `${all}${to.search}`,
        old: !aged && list.stalePeople !== undefined,
      };
    });
  }, [list.openPeople, list.stalePeople, t, directory, all, named.age, aged]);
  const sorts = useMemo(
    (): SortDef<PersonEntry>[] => [
      // the hub's order, the most first: a stable sort that compares nothing keeps it
      { id: 'count', label: t('pulls.people.sort.count'), compare: () => 0 },
      { id: 'name', label: t('pulls.people.sort.name'), compare: (a, b) => a.name.localeCompare(b.name, locale) },
    ],
    [t, locale],
  );
  return (
    <FullListPage<PersonEntry>
      title={t('pulls.one.people.label', { wg: scope.wgName(wg) })}
      back={back}
      intro={
        <>
          <Levels scope={useListScope(scope)} all="people" />
          <AgeFilter />
        </>
      }
      searchLabel={t('pulls.people.search')}
      searchPlaceholder={t('pulls.people.search')}
      sorts={sorts}
      listId="pulls.people"
      items={entries}
      getKey={(entry) => entry.person}
      Row={PersonRow}
      text={(entry) => entry.name}
      ready={!locked && (list.status === 'ready' || entries.length > 0)}
      empty={
        locked ? (
          <Unlocking org={org} wg={wg} />
        ) : list.status === 'ready' ? (
          // without the hub's numbers nothing is known about the persons: never "no person"
          <p className="text-sm text-gray-600" data-testid="pulls.people.empty">
            {t(list.openPeople === undefined ? 'pulls.people.unavailable' : 'pulls.one.people.none')}
          </p>
        ) : (
          <LinkState links={links} empty={t('pulls.one.people.none')} />
        )
      }
      testId="pulls.people"
    />
  );
}

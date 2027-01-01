// The list pages of a workgroup's pull requests while the hub has the feature `pulls_one_page` on (ADR-1516 section 12):
// the pages the figures of the overview `/o/:org/pulls` lead to, each with one list as its single purpose.
//
// - `HubAll` (`/o/:org/w/:wg/pulls/all`): the open pull requests linked to tasks of the workgroup, with the filters
//   "Responsible person" and "Age" of the one page, "State" and "Auto-merge", and the orders. With `?held=unknown` it
//   lists the linked ones whose state the hub does not know, which stand in no open list and no open figure
//   (contracts/changes/PULLS-LINK-STATES.md), with the filter "Why" (`reason`); the open list names their number and
//   leads there. A writer links a further pull request on the open list (`LinkControl`), whose rows it adds to.
// - `HubObligations` (`…/pulls/obligations`): the merged ones with reviews or fixes pending, of the chosen person and age,
//   newest first or the oldest first.
// - `HubPeople` (`…/pulls/people`): every person with open pull requests and the hub's two numbers of each, in the hub's
//   one order, the most first.
//
// The hub filters, orders and counts (`core/pulls/queries.ts`). The one number of a list is the total the hub stored for
// exactly its filters, in the introduction; where it stores none the page shows no number, and it never counts its
// rows. Further rows come while scrolling. Search text never leaves the browser (D-796-4), so the search takes the rows
// that are read and reads on. These pages have no defaults: a filter the address does not name is "All", and every link
// names both (`useNamedChoices`). With the feature off the pages stay as they were (`PullsAllScreen`,
// `PullsObligationsScreen`, `PullsPeopleScreen`).
import { type ReactNode, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { addressWith, SORT_KEY, withAddress } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { pullLabel } from '../../../core/pulls/address';
import { AGE_KEY } from '../../../core/pulls/age';
import { isGroup, PERSON_KEY } from '../../../core/pulls/filters';
import { LINK_PAGE, LINK_SORTS, type LinkQuery, type LinkSort, linkSort } from '../../../core/pulls/queries';
import type { StalePerson } from '../../../core/pulls/state';
import { UNKNOWN_REASONS } from '../../../core/store/slices/pulls';
import { pullsAgeFilterActive } from '../../../core/work/features';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { asGiven } from '../../calm/orders';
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
import { FormerLists } from '../open-pulls/FormerLists';
import { useLinkFilters } from '../open-pulls/LinkedPulls';
import { onePageAddress, type Section } from '../open-pulls/onePage';
import { usePersonFilter, withPerson } from '../open-pulls/OpenPullsScreen';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { LinkControl } from './LinkControl';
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

/** The key of the address that names what the hub holds of the listed pull requests, and its one value: absent, the list
 *  holds the open ones. */
export const HELD_KEY = 'held';
export const UNKNOWN = 'unknown';
/** The key of the filter why the state is unknown. */
export const REASON_KEY = 'reason';

/** The scope whose level bar leads to the same list of another workgroup with the chosen person and age. */
function useListScope(scope: PullsScope): PullsScope {
  const named = useNamedChoices();
  const [held] = useQueryParam(HELD_KEY);
  const kept = { [PERSON_KEY]: named.person, [AGE_KEY]: named.age, [HELD_KEY]: held };
  return { ...scope, path: (wg, page) => addressWith(scope.path(wg, page), kept) };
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
      <FormerLists />
      {children}
      {total !== undefined && (
        <p className="text-sm text-gray-700" data-testid={`pulls.${page}.total`} data-total={total}>
          {t('pulls.list.total', { count: formatNumber(total, locale) })}
        </p>
      )}
      {!locked && status === 'error' && links.items.length > 0 && <LinkError links={links} />}
    </>
  );
}

/** Whether a list without a row is read once more: what the hub `named` of it stays while the read runs, so the page
 *  still knows that it is empty, and a filter chosen again is said once, not a second time after its read. */
const readAgain = ({ status }: Links['list'], named: unknown): boolean => status === 'loading' && named !== undefined;

const NO_FILTERS: readonly FilterDef[] = [];
/** The orders of the merged ones and of those of an unknown state: the hub knows no need of them. */
const TIME_SORTS = ['newest', 'oldest'] as const satisfies readonly LinkSort[];
const timeSort = (value: string): LinkSort => TIME_SORTS.find((sort) => sort === value) ?? TIME_SORTS[0];

/** These orders of the hub, which the page keeps as they come. */
function useHubSorts(ids: readonly LinkSort[]): readonly SortDef<LinkEntry>[] {
  const { t } = useI18n();
  return useMemo(
    () => ids.map((id): SortDef<LinkEntry> => ({ id, label: t(`pulls.sort.${id}`), compare: asGiven })),
    [ids, t],
  );
}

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
  control,
}: {
  readonly scope: PullsScope;
  readonly page: 'all' | 'obligations';
  /** The list's own part of the query; the person, the age and the page's size are added here. */
  readonly query: Pick<LinkQuery, 'obligations' | 'unknown' | 'sort' | 'kept' | 'auto'>;
  readonly title: string;
  readonly info: string;
  readonly empty: string;
  readonly own?: readonly FilterDef[];
  readonly sorts: readonly SortDef<LinkEntry>[];
  /** What a writer does with the whole list, not shown while the workgroup is being unlocked: a link is sealed with the
   *  key of its current epoch. */
  readonly control?: ReactNode;
}) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const locked = useLocked(org, wg);
  const { choice, person, ready } = usePersonChoice();
  // no link of a workgroup is of the two choices without a person: nothing is read, and the page says so
  const none = isGroup(choice);
  const { age } = useAgeChoice();
  const back = useBack(scope, page === 'all' ? 'list' : 'obligations');
  // read once the workgroup's key is there: a body read without it never opens. The page shows no numbers per person,
  // so it asks for the fewest the hub answers (`people`)
  const wanted = { ...query, person, age, limit: LINK_PAGE, people: 1 };
  const links = useLinkQuery(org, wg, locked || !ready || none ? null : wanted);
  const { list, items } = links;
  const hasMore = list.nextCursor !== null;
  const loading = list.status === 'loading';
  const failed = list.status === 'error';
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
    [items, org, writer],
  );
  const personFilter = usePersonFilter(org, false);
  const filters = useMemo(() => [personFilter, ...own], [personFilter, own]);
  return (
    <FullListPage<LinkEntry>
      title={title}
      info={
        <Info topic={title} testId={`pulls.${page}.info`}>
          {info}
        </Info>
      }
      back={back}
      intro={
        <Intro scope={scope} page={page} links={links} locked={locked}>
          {control !== undefined && writer && !locked && <div className="flex min-w-0">{control}</div>}
          <UnknownLink scope={scope} count={list.counts?.unknown ?? 0} />
        </Intro>
      }
      searchLabel={t('pulls.all.search')}
      searchPlaceholder={t('pulls.all.search')}
      filters={filters}
      // the hub's stored total is the one number of the page
      uncounted
      sorts={sorts}
      listId="pulls"
      items={entries}
      // the age filter stands outside the shell; the hub's total stays in the introduction
      narrowedBy={age ?? ''}
      getKey={linkKey}
      Row={LinkRow}
      tableHead={<PullHead />}
      same={sameValue}
      text={searchText}
      ready={!locked && (list.status === 'ready' || items.length > 0 || readAgain(list, list.total))}
      empty={
        locked ? (
          <Unlocking org={org} wg={wg} />
        ) : none ? (
          <p className="text-sm text-gray-600" data-testid="pulls.list.nobody">
            {t('pulls.one.linked.nobody')}
          </p>
        ) : (
          <LinkState links={links} empty={empty} />
        )
      }
      maxRows={MAX_ROWS}
      hasMore={hasMore}
      loading={loading}
      failed={failed}
      onLoadMore={links.more}
      testId={`pulls.${page}`}
    />
  );
}

/** The hub's number of the linked pull requests of an unknown state with the chosen person and age, the way to their
 *  list; nothing without any. Only the answer of the open list names it. */
function UnknownLink({ scope, count }: { readonly scope: PullsScope; readonly count: number }) {
  const { t, locale } = useI18n();
  const named = useNamedChoices();
  if (count === 0) return null;
  const to = addressWith(scope.path(scope.wg, 'all'), {
    [PERSON_KEY]: named.person,
    [AGE_KEY]: named.age,
    [HELD_KEY]: UNKNOWN,
  });
  return (
    <Link
      className="inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline"
      to={to}
      data-testid="pulls.unknown.link"
      data-count={count}
    >
      {t('pulls.unknown.link', { count: formatNumber(count, locale) })}
    </Link>
  );
}

/** The linked pull requests: the open ones, or with `?held=unknown` those whose state the hub does not know. */
export function HubAll({ scope }: { readonly scope: PullsScope }) {
  const [held] = useQueryParam(HELD_KEY);
  return held === UNKNOWN ? <HubUnknown scope={scope} /> : <HubOpen scope={scope} />;
}

function HubUnknown({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const [sortValue] = useQueryParam(SORT_KEY);
  const [named] = useQueryParam(REASON_KEY);
  // a reason the filter does not know counts as not chosen: the hub refuses it
  const reason = UNKNOWN_REASONS.find((value) => value === named) ?? '';
  const sorts = useHubSorts(TIME_SORTS);
  const own = useMemo(
    (): FilterDef[] => [
      {
        key: REASON_KEY,
        label: t('pulls.unknown.filter'),
        options: UNKNOWN_REASONS.map((value) => ({ value, label: t(`pulls.unknown.reason.${value}`) })),
      },
    ],
    [t],
  );
  return (
    <LinkListPage
      scope={scope}
      page="all"
      query={{ unknown: { reason }, sort: timeSort(sortValue) }}
      title={t('pulls.unknown.title', { wg: scope.wgName(scope.wg) })}
      info={t('pulls.unknown.intro')}
      empty={t('pulls.unknown.empty')}
      own={own}
      sorts={sorts}
    />
  );
}

function HubOpen({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const [sortValue] = useQueryParam(SORT_KEY);
  const [kept] = useQueryParam('state');
  const [auto] = useQueryParam('auto');
  const own = useLinkFilters();
  const sorts = useHubSorts(LINK_SORTS);
  return (
    <LinkListPage
      scope={scope}
      page="all"
      query={{ sort: linkSort(sortValue), kept, auto }}
      title={t('pulls.all.title', { wg: scope.wgName(scope.wg) })}
      info={t('pulls.every.linked.intro')}
      empty={t('pulls.empty')}
      own={own}
      sorts={sorts}
      control={<LinkControl scope={scope} />}
    />
  );
}

export function HubObligations({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
  const [sortValue] = useQueryParam(SORT_KEY);
  const sorts = useHubSorts(TIME_SORTS);
  return (
    <LinkListPage
      scope={scope}
      page="obligations"
      query={{ obligations: true, sort: timeSort(sortValue) }}
      title={t('pulls.obligations.title', { wg: scope.wgName(scope.wg) })}
      info={t('pulls.obligations.intro')}
      empty={t('pulls.obligations.empty')}
      sorts={sorts}
    />
  );
}

/** One person of the list: the hub's entry, the name the rows show and the way to their pull requests. */
interface PersonEntry extends StalePerson {
  readonly name: string;
  readonly to: string;
}

const personOf = (entry: PersonEntry): string => entry.person;
const personText = (entry: PersonEntry): string => entry.name;

function PersonRow({ item }: RowProps<PersonEntry>) {
  const { t, locale } = useI18n();
  const { stale } = item;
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
      {stale !== undefined && (
        <span className="shrink-0 text-sm tabular-nums text-red-800" data-testid="pulls.people.stale">
          {t('pulls.one.people.stale', { count: formatNumber(stale, locale) })} · {t('pulls.one.people.goal')}
        </span>
      )}
    </div>
  );
}

export function HubPeople({ scope }: { readonly scope: PullsScope }) {
  const { t } = useI18n();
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
    // the whole list of persons brings the older ones as a list of its own (`stale_people`), which names only persons
    // that have any: nobody else gets a number. With the age filter the numbers follow the chosen age, and "older than
    // 24 h" is no number of its own
    const old = new Map((aged ? [] : (list.stalePeople ?? [])).map((entry) => [entry.person, entry.count]));
    return (list.openPeople ?? []).map((entry): PersonEntry => {
      const to = withAddress({ search: '', hash: '' }, { [PERSON_KEY]: entry.person, [AGE_KEY]: named.age });
      const stale = old.get(entry.person);
      return {
        person: entry.person,
        count: entry.count,
        ...(stale !== undefined && { stale }),
        name: personName(t, directory, entry.person),
        to: `${all}${to.search}`,
      };
    });
  }, [list.openPeople, list.stalePeople, t, directory, all, named.age, aged]);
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
      // the hub names no number of the persons
      uncounted
      listId="pulls.people"
      items={entries}
      // the age filter stands outside the shell
      narrowedBy={age ?? ''}
      getKey={personOf}
      Row={PersonRow}
      text={personText}
      ready={!locked && (list.status === 'ready' || entries.length > 0 || readAgain(list, list.openPeople))}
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

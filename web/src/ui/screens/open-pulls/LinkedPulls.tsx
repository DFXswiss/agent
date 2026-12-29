// The previews of a workgroup's linked pull requests on the one page "Pull Requests" (ADR-1516 sections 9 and 12): the
// open ones linked to its tasks (`#list`) and the merged ones with reviews or fixes pending (`#obligations`). Each shows
// the first ten entries the hub answers for the chosen person, age, filters and order - no more are read - and leads
// with "Show all {n}", the hub's total of exactly that list, to its list page, which takes the choices along
// (`../pulls/PullsHubLists.tsx`). The search stands on the list page: here it would search ten entries only. "Search pull
// requests" beside the heading leads there however few entries there are.
//
// The figures of the workgroup above set the filters "State" and "Auto-merge" of the first preview (`OnePullsPage`).
import { type ReactNode, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { addressWith, SORT_KEY } from '../../../core/calm/query';
import { AGE_KEY } from '../../../core/pulls/age';
import { PERSON_KEY } from '../../../core/pulls/filters';
import { AUTO_FILTERS, STATE_FILTERS } from '../../../core/pulls/order';
import { LINK_SORTS, type LinkQuery, linkSort } from '../../../core/pulls/queries';
import { FilterBar, type FilterDef } from '../../calm/FilterBar';
import { Info } from '../../calm/Info';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { useQueryParam, useUrlFilters } from '../../calm/useQuery';
import { LINKS_COUNTED } from '../../../core/pulls/links';
import { useI18n } from '../../i18n';
import { type LinkEntry, linkKey, LinkRow, type Links, LinkState } from '../../pulls/LinkList';
import { PullHead } from '../../pulls/PullRow';
import type { PullsPage, PullsScope } from '../pulls/parts';
import { useNamedChoices } from './filters';

const H2 = 'min-w-0 text-lg font-bold text-gray-900 [overflow-wrap:anywhere]';
/** The keys of the address of the filters of the open list. */
export const LINK_FILTER_KEYS = ['state', 'auto'] as const;

/** The queries of both previews as the address names them, null while the page reads nothing (`ready` false: the chosen
 *  person is not known yet, or the workgroup is being unlocked). */
export function usePreviewQueries(
  person: string | null,
  age: string | null,
  ready: boolean,
): { readonly open: LinkQuery | null; readonly owed: LinkQuery | null } {
  const { values } = useUrlFilters(LINK_FILTER_KEYS);
  const [sort] = useQueryParam(SORT_KEY);
  if (!ready) return { open: null, owed: null };
  const base = { person, age, limit: OVERVIEW_LIMIT };
  return {
    open: {
      ...base,
      sort: linkSort(sort),
      // the address names every key of the filters ('' for one that is not set)
      kept: values.state!,
      auto: values.auto!,
      // the hub answers its numbers per person with every read of the open list: never those of everybody
      people: OVERVIEW_LIMIT,
    },
    owed: { ...base, obligations: true },
  };
}

/** The filters "State" and "Auto-merge" of the open list, the same on the preview and on the list page. */
export function useLinkFilters(): readonly FilterDef[] {
  const { t } = useI18n();
  return useMemo(
    () => [
      {
        key: 'state',
        label: t('pulls.filter.state'),
        options: STATE_FILTERS.map((value) => ({ value, label: t(`pulls.filter.state.${value}`) })),
      },
      {
        key: 'auto',
        label: t('pulls.filter.auto'),
        options: AUTO_FILTERS.map((value) => ({ value, label: t(`pulls.filter.auto.${value}`) })),
      },
    ],
    [t],
  );
}

/** One preview: its heading with the (i), the controls of the caller, the rows and the way to the whole list. */
function Preview({
  id,
  title,
  info,
  page,
  scope,
  links,
  filters,
  empty,
  testId,
  children,
}: {
  readonly id: string;
  readonly title: string;
  readonly info: string;
  /** The list page the preview leads to. */
  readonly page: PullsPage;
  readonly scope: PullsScope;
  readonly links: Links;
  /** The list's own choices the link takes along. */
  readonly filters?: Readonly<Record<string, string | null>>;
  readonly empty: string;
  readonly testId: string;
  readonly children?: ReactNode;
}) {
  const { t } = useI18n();
  const { org, wg, writer } = scope;
  const { list, items } = links;
  const named = useNamedChoices();
  const choices = { ...filters, [PERSON_KEY]: named.person, [AGE_KEY]: named.age };
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: true })),
    [items, org, writer],
  );
  return (
    <section
      id={id}
      aria-labelledby={`${id}-title`}
      className="flex min-w-0 scroll-mt-4 flex-col gap-4"
      data-testid={testId}
    >
      <div className="flex min-w-0 items-center gap-x-1">
        <h2 id={`${id}-title`} className={H2} data-testid={`${testId}.title`}>
          {title}
        </h2>
        <Info topic={title} testId={`${testId}.info`}>
          {info}
        </Info>
        <Link
          className="ml-auto inline-flex min-h-11 shrink-0 items-center text-sm text-blue-800 underline"
          to={addressWith(scope.list(wg, page), choices)}
          // both previews have this link: its name says which list it searches (the visible text comes first)
          aria-label={`${t('pulls.all.search')}: ${title}`}
          data-testid={`${testId}.search.open`}
        >
          {t('pulls.all.search')}
        </Link>
      </div>
      {children}
      <LinkState links={links} empty={empty} />
      {entries.length > 0 && (
        <Overview
          total={list.total ?? null}
          bound={LINKS_COUNTED}
          more={list.nextCursor !== null}
          allTo={scope.list(wg, page)}
          filters={choices}
          testId={`${testId}.overview`}
        >
          <div className="min-w-0 rounded-lg border border-gray-200 bg-white">
            <PullHead />
            <OverviewList<LinkEntry>
              label={title}
              items={entries}
              getKey={linkKey}
              Row={LinkRow}
              framed={false}
              testId={`${testId}.rows`}
            />
          </div>
        </Overview>
      )}
    </section>
  );
}

/** The open pull requests linked to tasks of the workgroup (module comment). */
export function LinkedPreview({ scope, links }: { readonly scope: PullsScope; readonly links: Links }) {
  const { t } = useI18n();
  const { values, set, write } = useUrlFilters(LINK_FILTER_KEYS);
  const [sortValue, setSort] = useQueryParam(SORT_KEY);
  const sort = linkSort(sortValue);
  const filters = useLinkFilters();
  const chosen = sort === LINK_SORTS[0] ? null : sort;
  return (
    <Preview
      id="list"
      title={t('pulls.every.linked.title', { wg: scope.wgName(scope.wg) })}
      info={t('pulls.every.linked.intro')}
      page="all"
      scope={scope}
      links={links}
      filters={{ ...values, [SORT_KEY]: chosen }}
      empty={t('pulls.empty')}
      testId="pulls.all"
    >
      <FilterBar
        filters={filters}
        values={values}
        onChange={set}
        onReset={() => write({ state: null, auto: null })}
        testId="pulls.all.filter"
      />
      <div className="flex min-w-0 justify-end">
        <label className="flex min-h-11 min-w-0 items-center gap-2 text-sm">
          {t('pulls.every.sort')}
          <select
            className="min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2"
            value={sort}
            onChange={(event) => setSort(event.target.value === LINK_SORTS[0] ? null : event.target.value)}
            data-testid="pulls.all.sort"
          >
            {LINK_SORTS.map((id) => (
              <option key={id} value={id}>
                {t(`pulls.sort.${id}`)}
              </option>
            ))}
          </select>
        </label>
      </div>
    </Preview>
  );
}

/** The merged pull requests whose reviews or fixes are pending (ADR-1153), which the open list never holds. */
export function ObligationsPreview({ scope, links }: { readonly scope: PullsScope; readonly links: Links }) {
  const { t } = useI18n();
  return (
    <Preview
      id="obligations"
      title={t('pulls.obligations.title', { wg: scope.wgName(scope.wg) })}
      info={t('pulls.obligations.intro')}
      page="obligations"
      scope={scope}
      links={links}
      empty={t('pulls.obligations.empty')}
      testId="pulls.obligations"
    />
  );
}

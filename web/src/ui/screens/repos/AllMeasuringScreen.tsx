// Every measuring run of an organization (ADR-2852): `/o/:org/repos/measuring/runs/all`, the list page of
// `MeasuringScreen.tsx`. The newest first, the further ones come while scrolling, or by repository, which applies to the
// whole list alone, so the further pages are read for it (`calm/orders.ts`); the search and the filters are over the
// runs read so far. An administrator of the organization stops a run here as well.
import '../../../core/i18n/lazy/measuring';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { nameOf, RUN_STATES } from '../../../core/measuring/runs';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../calm/orders';
import { useI18n } from '../../i18n';
import { Failure, type Item, RunLine, useMeasuring } from './measuringRuns';
import { measuringPath } from './parts';

/** What the search looks through: the repository, who started or stopped the run, its commit and its pull request. */
const text = (item: Item): string =>
  [nameOf(item), item.by, item.stopper, item.head, item.number === null ? undefined : `#${item.number}`]
    .filter((part) => part !== undefined)
    .join(' ');

const matches = (item: Item, values: Readonly<Record<string, string>>): boolean =>
  (!values.repo || nameOf(item) === values.repo) && (!values.state || item.state === values.state);

function AllMeasuring({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const { runs, items, dialog } = useMeasuring(org, true);
  const { page } = runs;
  const filters = useMemo<FilterDef[]>(() => {
    // a repository that is not entered any more still has its runs
    const names = [...new Set([...(page?.repositories ?? []), ...(page?.runs ?? [])].map(nameOf))].sort();
    return [
      {
        key: 'repo',
        label: t('measuring.filter.repo'),
        options: names.map((name) => ({ value: name, label: name })),
      },
      {
        key: 'state',
        label: t('measuring.filter.state'),
        options: RUN_STATES.map((state) => ({ value: state, label: t(`measuring.state.${state}`) })),
      },
    ];
  }, [page, t]);
  const sorts = useMemo<SortDef<Item>[]>(
    () => [
      { id: 'newest', label: t('measuring.sort.newest'), compare: asGiven },
      // the runs of one repository stay in their order, the newest first
      { id: 'repo', label: t('measuring.sort.repo'), compare: byText<Item>(nameOf, locale) },
    ],
    [t, locale],
  );
  const paging = {
    hasMore: page !== null && page.next !== null,
    loading: runs.more === 'reading',
    failed: runs.more === 'failed',
    loadMore: runs.loadMore,
  };
  useWholeList(sorts, paging);
  return (
    <>
      <FullListPage<Item>
        title={t('measuring.all.title')}
        back={{ to: measuringPath(org), label: t('measuring.title') }}
        listId="repos.measuring"
        items={items}
        getKey={(item) => item.id}
        Row={RunLine}
        text={text}
        searchPlaceholder={t('measuring.all.search')}
        filters={filters}
        matches={matches}
        sorts={sorts}
        ready={page !== null}
        hasMore={paging.hasMore}
        loading={paging.loading}
        failed={paging.failed}
        onLoadMore={paging.loadMore}
        intro={page !== null && runs.code !== null ? <Failure runs={runs} old /> : undefined}
        empty={
          page === null && runs.code !== null ? (
            <Failure runs={runs} old={false} />
          ) : (
            <p className="text-sm text-gray-600" data-testid="measuring.empty">
              {t(page === null ? 'measuring.loading' : 'measuring.empty')}
            </p>
          )
        }
        testId="measuring.all"
      />
      {dialog}
    </>
  );
}

export function AllMeasuringScreen() {
  const { org } = useParams() as { readonly org: string };
  return <AllMeasuring key={org} org={org} />;
}

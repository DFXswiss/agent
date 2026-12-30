// Every night of an organization in which a measured repository got no measuring run (ADR-2852):
// `/o/:org/repos/measuring/nights/all`, the list page of the card "Nights without a run" of `MeasuringScreen.tsx`. The
// newest or the oldest first, the further ones come while scrolling: both orders and their pages are the hub's
// (`useHubView`), and the page states no number, because the hub names none (KONZEPT E-101). The search and the filters
// are over the nights read so far. A night that is over changes no more, so nothing is read again.
import '../../../core/i18n/lazy/measuring';
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { loadNights, type Night, type NightPage, nameOf } from '../../../core/measuring/runs';
import { formatDay } from '../../../core/work/days';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { useHubView } from '../../calm/useHubView';
import { useI18n } from '../../i18n';
import { useHubPages } from '../../merges/pages';
import { ListState } from '../../merges/parts';
import { useAppEnv } from '../../shell/context';
import { NIGHT_REASONS, NightLine, nightReason } from './measuringNights';
import { measuringPath } from './parts';

const matches = (item: Night, values: Readonly<Record<string, string>>): boolean =>
  (!values.repo || nameOf(item) === values.repo) && (!values.reason || item.reason === values.reason);

const keyOf = (item: Night): string => item.id;

function AllNights({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const { view, took, controls } = useHubView<Night>();
  const read = useHubPages<NightPage>(`${org}|${view.sort}`, (before) =>
    loadNights(app.tasks, org, before, view).then(took),
  );
  const { pages } = read;
  const items = pages.flatMap((page) => page.nights);
  const filters = useMemo<FilterDef[]>(() => {
    // a repository that is not entered any more still has its nights
    const names = new Set(pages.flatMap((page) => [...page.repositories, ...page.nights]).map(nameOf));
    return [
      {
        key: 'repo',
        label: t('measuring.filter.repo'),
        options: [...names].map((name) => ({ value: name, label: name })),
      },
      {
        key: 'reason',
        label: t('measuring.filter.reason'),
        options: NIGHT_REASONS.map((reason) => ({ value: reason, label: t(nightReason(reason)) })),
      },
    ];
  }, [pages, t]);
  const text = useCallback(
    (item: Night) => [nameOf(item), item.night, formatDay(item.night, locale), t(nightReason(item.reason))].join(' '),
    [t, locale],
  );
  return (
    <FullListPage<Night>
      title={t('measuring.nights.all.title')}
      back={{ to: measuringPath(org), label: t('measuring.title') }}
      listId="repos.measuring.nights"
      items={items}
      getKey={keyOf}
      Row={NightLine}
      text={text}
      searchPlaceholder={t('measuring.nights.all.search')}
      filters={filters}
      matches={matches}
      {...(controls.sorts !== undefined && { sorts: controls.sorts })}
      sortStays
      uncounted
      ready={read.status === 'ready'}
      hasMore={read.hasMore}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      empty={
        <ListState
          on
          read={read}
          words={{
            loading: 'measuring.nights.loading',
            failed: 'measuring.nights.failed',
            none: 'measuring.nights.empty',
          }}
          testId="measuring.nights.all"
        />
      }
      testId="measuring.nights.all"
    />
  );
}

export function AllNightsScreen() {
  const { org } = useParams() as { readonly org: string };
  return <AllNights key={org} org={org} />;
}

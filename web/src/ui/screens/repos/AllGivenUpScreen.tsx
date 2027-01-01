// Every row of develop that needs a person before it is too old (ADR-2852, "The renewal between the nights"):
// `/o/:org/repos/measuring/given/all`, the list page of the card "Values that wait for a person" of
// `MeasuringScreen.tsx`.
// The first that is too old first, as the hub stored them, or by repository; the further ones come while scrolling. The
// search, the filters and the order are over the rows read so far, and the page counts nothing itself (KONZEPT E-101).
// It reads the rows again when the hub says by a live frame that it stored them anew (`store/slices/repos.ts`), and after
// a reconnect, which may have missed one; the rows shown stay until the answer is there.
import '../../../core/i18n/lazy/measuring';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { useParams } from 'react-router-dom';
import { type GivenUpPage, type GivenUpRow, LISTS, loadGivenUp, nameOf } from '../../../core/measuring/runs';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useHubPages } from '../../merges/pages';
import { ListState } from '../../merges/parts';
import { useAppEnv } from '../../shell/context';
import { GivenUpLine, givenUpKey, givenUpReason } from './measuringGivenUp';
import { measuringPath } from './parts';

const matches = (item: GivenUpRow, values: Readonly<Record<string, string>>): boolean =>
  (!values.repo || nameOf(item) === values.repo) && (!values.list || item.list === values.list);

function AllGivenUp({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const read = useHubPages<GivenUpPage>(org, (from) => loadGivenUp(app.tasks, org, from));
  const { pages, refresh } = read;
  const told = useStore((state) => state.repos.measuring[org] ?? 0, app.store);
  const heard = useRef(told);
  useEffect(() => {
    if (heard.current === told) return;
    heard.current = told;
    refresh();
  }, [told, refresh]);
  useLiveReload(app.store, refresh);
  // the hub may store the list anew between two pages, and a row then stands on both
  const items = [...new Map(pages.flatMap((page) => page.rows).map((item) => [givenUpKey(item), item])).values()];
  const filters = useMemo<FilterDef[]>(() => {
    const names = new Set(pages.flatMap((page) => page.rows).map(nameOf));
    return [
      {
        key: 'repo',
        label: t('measuring.filter.repo'),
        options: [...names].map((name) => ({ value: name, label: name })),
      },
      {
        key: 'list',
        label: t('measuring.filter.list'),
        options: LISTS.map((list) => ({ value: list, label: t(`measuring.given.list.${list}`) })),
      },
    ];
  }, [pages, t]);
  const sorts = useMemo<SortDef<GivenUpRow>[]>(
    () => [
      { id: 'due', label: t('measuring.given.sort.due'), compare: () => 0 },
      // the rows of one repository stay in their order, the first that is too old first
      { id: 'repo', label: t('measuring.sort.repo'), compare: (a, b) => nameOf(a).localeCompare(nameOf(b)) },
    ],
    [t],
  );
  const text = useCallback(
    (item: GivenUpRow) => [nameOf(item), item.entry, t(givenUpReason(item.reason))].join(' '),
    [t],
  );
  return (
    <FullListPage<GivenUpRow>
      title={t('measuring.given.all.title')}
      back={{ to: measuringPath(org), label: t('measuring.title') }}
      listId="repos.measuring.given"
      items={items}
      getKey={givenUpKey}
      Row={GivenUpLine}
      text={text}
      searchPlaceholder={t('measuring.given.all.search')}
      filters={filters}
      matches={matches}
      sorts={sorts}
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
            loading: 'measuring.given.loading',
            failed: 'measuring.given.failed',
            none: 'measuring.given.empty',
          }}
          testId="measuring.given.all"
        />
      }
      testId="measuring.given.all"
    />
  );
}

export function AllGivenUpScreen() {
  const { org } = useParams() as { readonly org: string };
  return <AllGivenUp key={org} org={org} />;
}

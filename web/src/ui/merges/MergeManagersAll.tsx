// The list page of the merge managers of an organization (the owner's decision of 2026-12-18; right `org:member`),
// below the settings of the workgroup it was opened from, whose card (`MergeManagersSection.tsx`) shows the newest ten
// who manage merges now: everyone or, with `?state=`, only the present or only the former ones, newest first, the
// hub's pages one after the other while scrolling. The search is over the rows read so far. An admin of the
// organization ends a right here as on the card; the row then says so in its place. While the hub has the switch
// `merge_requests` off the page says so and reads nothing.
import { useCallback, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { endManager, listManagers, type ManagerList, type ManagerState } from '../../core/merges/api';
import type { MergeManager } from '../../core/merges/model';
import { mergeRequestsOn } from '../../core/work/features';
import type { FilterDef } from '../calm/FilterBar';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../calm/orders';
import { useQueryParam } from '../calm/useQuery';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { knownPersonName } from '../names/names';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { type ManagerItem, managerKey, managerRow, useManagerColumns } from './MergeManagersSection';
import { PAGE_ROWS, useHubPages } from './pages';
import { ChangeFailed, ColumnsLine, ListState, useChange } from './parts';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/wg-settings';

const STATE = 'state';
const STATES: readonly ManagerState[] = ['live', 'ended'];

function ManagerRow({ item }: RowProps<ManagerItem>) {
  return <ColumnsLine columns={useManagerColumns(true)} item={item} />;
}

export function MergeManagersAllScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const { state: log, userId } = useOrgView(org);
  const admin = log !== null && userId !== null && log.isAdmin(userId);
  const directory = useDirectory(org, on);
  const [asked] = useQueryParam(STATE);
  const state = STATES.find((known) => known === asked) ?? null;
  const read = useHubPages<ManagerList>(
    `${org} ${state ?? ''}`,
    on ? (before) => listManagers(app.tasks, org, { state, limit: PAGE_ROWS, before }) : null,
  );
  const { busy, failed, act } = useChange();
  // the rights ended here: their rows say it in their place
  const [ended, setEnded] = useState<Readonly<Record<string, MergeManager>>>({});
  const items = read.pages
    .flatMap((page) => page.managers)
    .map((manager) => ({
      org,
      manager: ended[manager.id] ?? manager,
      admin,
      busy,
      onEnd: (id: string) =>
        void act(
          () => endManager(app.tasks, org, id),
          (answer) => setEnded((known) => ({ ...known, [answer.id]: answer })),
        ),
    }));
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: STATE,
        label: t('merge.managers.col.state'),
        options: STATES.map((value) => ({ value, label: t(`merge.managers.filter.${value}`) })),
      },
    ],
    [t],
  );
  const text = useCallback(
    ({ manager }: ManagerItem) => knownPersonName(t, directory, manager.person_id) ?? manager.person_id,
    [t, directory],
  );
  const sorts = useMemo<readonly SortDef<ManagerItem>[]>(
    () => [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      {
        id: 'name',
        label: t('calm.list.sort.name'),
        compare: byText(({ manager }) => knownPersonName(t, directory, manager.person_id) ?? '', locale),
      },
    ],
    [t, directory, locale],
  );
  useWholeList(sorts, read);
  return (
    <FullListPage<ManagerItem>
      title={t('merge.managers.title')}
      back={{
        to: `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/settings`,
        label: t('wg-settings.title'),
      }}
      listId="merge.managers"
      items={items}
      getKey={managerKey}
      Row={ManagerRow}
      rowAttributes={managerRow}
      text={text}
      searchLabel={t('merge.managers.person.search')}
      searchPlaceholder={t('merge.managers.person.search')}
      filters={filters}
      sorts={sorts}
      filteredByHub
      {...(failed !== null && { intro: <ChangeFailed failure={failed} testId="merge.managers.all.action_failed" /> })}
      ready={read.status === 'ready'}
      hasMore={read.hasMore}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      testId="merge.managers.all"
      empty={
        <ListState
          on={on}
          read={read}
          words={{
            loading: 'merge.managers.loading',
            failed: 'merge.managers.failed',
            none: 'merge.managers.all.none',
          }}
          testId="merge.managers.all"
        />
      }
    />
  );
}

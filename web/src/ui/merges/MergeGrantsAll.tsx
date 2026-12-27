// The list page of the merge grants of a workgroup (ADR-1660 section 1; right `wg:read`), below the workgroup's
// settings, whose card (`MergeGrantsSection.tsx`) shows the newest ten open ones: every grant or, with `?state=`, only
// the open or only the revoked ones, newest first, the hub's pages one after the other while scrolling. The search is
// over the rows read so far. A merge manager (the hub's `can_manage`) revokes a grant here as on the card; the row then
// says so in its place. While the hub has the switch `merge_requests` off the page says so and reads nothing.
import { useCallback, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { type GrantList, type GrantState, listGrants, revokeGrant } from '../../core/merges/api';
import type { MergeGrant } from '../../core/merges/model';
import { mergeRequestsOn } from '../../core/work/features';
import type { FilterDef } from '../calm/FilterBar';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../calm/orders';
import { useQueryParam } from '../calm/useQuery';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { knownPersonName } from '../names/names';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { type GrantItem, grantKey, grantRow, useGrantColumns } from './MergeGrantsSection';
import { PAGE_ROWS, useHubPages } from './pages';
import { ChangeFailed, ColumnsLine, ListState, useChange } from './parts';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/wg-settings';

const STATE = 'state';
const STATES: readonly GrantState[] = ['open', 'revoked'];

function GrantRow({ item }: RowProps<GrantItem>) {
  return <ColumnsLine columns={useGrantColumns(true)} item={item} />;
}

export function MergeGrantsAllScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const directory = useDirectory(org, on);
  const [asked] = useQueryParam(STATE);
  const state = STATES.find((known) => known === asked) ?? null;
  const read = useHubPages<GrantList>(
    `${wg} ${state ?? ''}`,
    on ? (before) => listGrants(app.tasks, wg, { state, limit: PAGE_ROWS, before }) : null,
  );
  const { busy, failed, act } = useChange();
  // the grants revoked here: their rows say it in their place
  const [revoked, setRevoked] = useState<Readonly<Record<string, MergeGrant>>>({});
  const manage = read.pages[0]?.canManage === true;
  const items = read.pages
    .flatMap((page) => page.grants)
    .map((grant) => ({
      org,
      grant: revoked[grant.id] ?? grant,
      manage,
      busy,
      onRevoke: (id: string) =>
        void act(
          () => revokeGrant(app.tasks, wg, id),
          (answer) => setRevoked((known) => ({ ...known, [answer.id]: answer })),
        ),
    }));
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: STATE,
        label: t('merge.grants.col.state'),
        options: STATES.map((value) => ({ value, label: t(`merge.grants.filter.${value}`) })),
      },
    ],
    [t],
  );
  const text = useCallback(
    ({ grant }: GrantItem) =>
      [
        knownPersonName(t, directory, grant.person_id) ?? grant.person_id,
        t('merge.grants.target', { repo: grant.repo, base: grant.base }),
      ].join(' '),
    [t, directory],
  );
  const sorts = useMemo<readonly SortDef<GrantItem>[]>(
    () => [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      {
        id: 'name',
        label: t('calm.list.sort.name'),
        compare: byText(({ grant }) => knownPersonName(t, directory, grant.person_id) ?? '', locale),
      },
    ],
    [t, directory, locale],
  );
  useWholeList(sorts, read);
  return (
    <FullListPage<GrantItem>
      title={t('merge.grants.title')}
      back={{
        to: `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/settings`,
        label: t('wg-settings.title'),
      }}
      listId="merge.grants"
      items={items}
      getKey={grantKey}
      Row={GrantRow}
      rowAttributes={grantRow}
      text={text}
      searchLabel={t('merge.grants.search')}
      searchPlaceholder={t('merge.grants.search')}
      filters={filters}
      sorts={sorts}
      filteredByHub
      {...(failed !== null && { intro: <ChangeFailed failure={failed} testId="merge.grants.all.action_failed" /> })}
      ready={read.status === 'ready'}
      hasMore={read.hasMore}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      testId="merge.grants.all"
      empty={
        <ListState
          on={on}
          read={read}
          words={{ loading: 'merge.grants.loading', failed: 'merge.grants.failed', none: 'merge.grants.all.none' }}
          testId="merge.grants.all"
        />
      }
    />
  );
}

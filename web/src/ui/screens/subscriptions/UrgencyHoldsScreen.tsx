// Every organization of the user that holds a task by its urgency now (ADR-1148 section 7.3), the list page
// `/subscriptions/paused` below "My subscriptions": the most held tasks first, as the hub orders them, or by name, read
// page by page (`part=urgency_holds` of the summary) as the list is scrolled, each the link to the paused tasks of that
// organization (`OrgHoldsLink`). While the feature `urgency_quota_pause` is off there is no such page, as there is no
// such line.
import '../../../core/i18n/lazy/lists';
import { useCallback, useMemo, useState } from 'react';
import { LIMIT } from '../../../core/org/pages';
import { readOrgHolds } from '../../../core/subscriptions/paused';
import type { OrgHolds } from '../../../core/urgency/hold';
import { urgencyQuotaPauseOn } from '../../../core/work/features';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { OrgHoldsLink } from '../../subscriptions/UrgencyHolds';
import { useTexts } from '../../subscriptions/texts';
import { REFRESH_MS } from '../../subscriptions/useSubscriptions';
import { NotAvailable } from '../errors/pages';
import { usePagedList } from '../members/usePagedList';
import { useListSorts } from '../task/work/sorts';
import { useDirectories } from '../tasks/hooks';

interface HoldsItem {
  readonly org: OrgHolds;
  readonly name: string;
}

const orgId = (org: OrgHolds): string => org.orgId;
const holdsKey = (item: HoldsItem): string => item.org.orgId;
const holdsText = (item: HoldsItem): string => item.name;

function HoldsRow({ item }: RowProps<HoldsItem>) {
  return <OrgHoldsLink org={item.org} name={item.name} />;
}

const READ = {
  failed: 'subscriptions.urgency.failed',
  loading: 'lists.loading',
  testId: 'subscriptions.paused',
} as const;

export function UrgencyHoldsScreen() {
  const { app } = useAppEnv();
  const { t } = useTexts();
  const on = useStore(urgencyQuotaPauseOn, app.store);
  const [turn, setTurn] = useState(0);
  const again = useCallback(() => setTurn((value) => value + 1), []);
  const read = useCallback((before: string | null) => readOrgHolds(app.tasks, before, LIMIT), [app]);
  const { rows, code, paging } = usePagedList(read, orgId, turn, on);
  useFreshReload(app.store, again, REFRESH_MS);
  const directories = useDirectories(useMemo(() => (rows ?? []).map(orgId), [rows]));
  const items = useMemo(
    () =>
      (rows ?? []).map((org): HoldsItem => ({
        org,
        name: directories.get(org.orgId)?.orgName ?? t('attention.overview.org.unnamed'),
      })),
    [rows, directories, t],
  );
  const sorts = useListSorts(
    items,
    holdsKey,
    { given: { label: t('subscriptions.urgency.sort.most') }, name: holdsText },
    paging,
  );
  const view = { answer: rows, error: code, reload: again };
  if (!on) return <NotAvailable testId="subscriptions.paused.not-available" />;
  return (
    <FullListPage<HoldsItem>
      listId="subscriptions.paused"
      title={t('subscriptions.urgency.label')}
      info={
        <Info topic={t('subscriptions.urgency.label')} testId="subscriptions.paused.info">
          {t('subscriptions.urgency.held')}
        </Info>
      }
      back={{ to: '/subscriptions', label: t('subscriptions.title') }}
      intro={<StaleFailure read={view} {...READ} />}
      items={items}
      getKey={holdsKey}
      Row={HoldsRow}
      text={holdsText}
      sorts={sorts}
      searchLabel={t('subscriptions.urgency.search')}
      localSearch
      ready={rows !== null}
      empty={
        rows === null ? (
          <ReadState read={view} {...READ} />
        ) : (
          <p className="text-gray-600" data-testid="subscriptions.paused.none">
            {t('subscriptions.urgency.none')}
          </p>
        )
      }
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      testId="subscriptions.paused"
    />
  );
}

// Every GitHub identity of the platform with its free share now (the sub-page `/o/:org/github-quota`, calm pages ADR-796
// C4; the owner's order of 2026-12-28): the full list whose first ten rows the section "GitHub quota" of "Model
// availability" shows (`GitHubQuotaChart.tsx`), in the sub-page shell with the way back to Home, a search over the names
// and the shared windowed list (`home.github-quota`), the scarcest first or by name: both orders are the hub's, which the
// page asks for (`GET /v1/platform/github-quota/identities`) and never works out itself (E-101). The identities are those
// of the period the section showed (`?range=`, the last 24 hours without one). Where the hub's kept order is not the
// current one, the page says so above the list. Only for platform admins, whose right the hub's route asks for: for anyone
// else the neutral "not available" page, and nothing is asked for.
import '../../../core/i18n/lazy/home';
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { SORT_KEY } from '../../../core/calm/query';
import { QUOTA_SORTS, type QuotaRowItem } from '../../../core/platform/github-quota';
import { historyRange } from '../../../core/subscriptions/summary';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven } from '../../calm/orders';
import { ReadState } from '../../calm/ReadState';
import { useQueryParam } from '../../calm/useQuery';
import {
  QuotaInfo,
  quotaKey,
  quotaName,
  QuotaNote,
  QuotaRow,
  useQuotaIdentities,
} from '../../subscriptions/GitHubQuotaChart';
import { useTexts } from '../../subscriptions/texts';
import { NotAvailable } from '../errors/pages';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';

export function GitHubQuotaScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useTexts();
  const admin = usePlatformAdmin();
  const [range] = useQueryParam('range');
  const [order] = useQueryParam(SORT_KEY);
  const sort = QUOTA_SORTS.find((id) => id === order) ?? QUOTA_SORTS[0];
  const { read, error, reload } = useQuotaIdentities(admin === true, historyRange(range).id, sort);
  const name = useCallback((item: QuotaRowItem) => quotaName(t, item), [t]);
  // both orders are the hub's: the page asks for the chosen one and keeps what it gets
  const sorts = useMemo<readonly SortDef<QuotaRowItem>[]>(
    () => [
      { id: 'scarcest', label: t('subscriptions.github.sort.scarcest'), compare: asGiven },
      { id: 'name', label: t('calm.list.sort.name'), compare: asGiven },
    ],
    [t],
  );
  if (admin === false) return <NotAvailable testId="home.github-quota.forbidden" />;
  const outdated = read !== null && read.kept.state !== 'current' && read.kept.state !== 'none';
  return (
    <FullListPage<QuotaRowItem>
      title={t('subscriptions.github.all')}
      info={<QuotaInfo />}
      back={{ to: `/o/${encodeURIComponent(org)}`, label: t('home.nav') }}
      testId="home.github-quota.page"
      {...(outdated && { intro: <QuotaNote kept={read.kept} /> })}
      searchLabel={t('subscriptions.github.search')}
      listId="home.github-quota"
      items={read?.identities ?? []}
      getKey={quotaKey}
      Row={QuotaRow}
      text={name}
      sorts={sorts}
      uncounted
      ready={read !== null}
      empty={
        read === null ? (
          <ReadState
            read={{ answer: read, error, reload }}
            failed="subscriptions.github.failed"
            loading="subscriptions.github.loading"
            testId="home.github-quota"
          />
        ) : (
          <p className="text-sm text-gray-600" data-testid="home.github-quota.empty">
            {t('subscriptions.github.empty')}
          </p>
        )
      }
    />
  );
}

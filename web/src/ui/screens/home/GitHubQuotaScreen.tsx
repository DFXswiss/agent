// Every GitHub identity of the platform with its free share now (the sub-page `/o/:org/github-quota`, calm pages ADR-796
// C4; the owner's order of 2026-12-28): the full list whose first ten rows the section "GitHub quota" of "Model
// availability" shows (`GitHubQuotaChart.tsx`), in the sub-page shell with the way back to Home, a search over the names,
// the order by name and the shared windowed list (`home.github-quota`), the scarcest first. The identities are those of
// the period the section showed (`?range=`, the last 24 hours without one). Only for platform admins, whose right the
// hub's route asks for: for anyone else the neutral "not available" page, and nothing is asked for.
import '../../../core/i18n/lazy/home';
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { type QuotaLine, scarcestFirst } from '../../../core/platform/github-quota';
import { historyRange } from '../../../core/subscriptions/summary';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven, byText } from '../../calm/orders';
import { ReadState } from '../../calm/ReadState';
import { useQueryParam } from '../../calm/useQuery';
import { QuotaInfo, quotaKey, quotaName, QuotaRow, useGitHubQuota } from '../../subscriptions/GitHubQuotaChart';
import { useTexts } from '../../subscriptions/texts';
import { NotAvailable } from '../errors/pages';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';

export function GitHubQuotaScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useTexts();
  const admin = usePlatformAdmin();
  const [range] = useQueryParam('range');
  const { read, error, reload } = useGitHubQuota(admin === true, historyRange(range).id);
  const items = useMemo(() => (read === null ? [] : scarcestFirst(read)), [read]);
  const name = useCallback((line: QuotaLine) => quotaName(t, line), [t]);
  const sorts = useMemo<readonly SortDef<QuotaLine>[]>(
    () => [
      { id: 'scarcest', label: t('subscriptions.github.sort.scarcest'), compare: asGiven },
      { id: 'name', label: t('calm.list.sort.name'), compare: byText(name, locale) },
    ],
    [t, name, locale],
  );
  if (admin === false) return <NotAvailable testId="home.github-quota.forbidden" />;
  return (
    <FullListPage<QuotaLine>
      title={t('subscriptions.github.all')}
      info={<QuotaInfo />}
      back={{ to: `/o/${encodeURIComponent(org)}`, label: t('home.nav') }}
      testId="home.github-quota.page"
      searchLabel={t('subscriptions.github.search')}
      listId="home.github-quota"
      items={items}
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
